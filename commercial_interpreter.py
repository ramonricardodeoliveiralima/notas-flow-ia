"""Interpreta os metadados de fornecedor e tabela de um recebimento PriceFlow AI.

Esta primeira entrega da Fase 3 identifica apenas fornecedor e tabela de preços.
Ela nao interpreta produtos, variacoes, dimensoes, precos ou condicoes comerciais.
As informacoes originais permanecem preservadas nas evidencias de extracao.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

from database.connection import DEFAULT_DATABASE_PATH, database_connection

INTERPRETER_VERSION = "commercial_interpreter-0.1.1"


class CommercialInterpretationError(RuntimeError):
    """Erro quando os metadados comerciais nao podem ser identificados com seguranca."""


@dataclass(frozen=True)
class SupplierTableMetadata:
    supplier_name: str
    table_number: str
    validity_start_original: str | None
    validity_start_iso: str | None
    supersedes_table_number: str | None
    cnpj_original: str | None
    address_original: str | None
    contact_original: str | None
    supplier_evidence_id: int
    table_evidence_id: int
    validity_evidence_id: int | None
    supersedes_evidence_id: int | None
    cnpj_evidence_id: int | None
    address_evidence_id: int | None
    contact_evidence_id: int | None


@dataclass(frozen=True)
class InterpretedFileResult:
    arquivo_id: int
    fornecedor_id: int
    tabela_id: int
    fornecedor: str
    numero_tabela: str
    vigencia_inicio: str | None


@dataclass(frozen=True)
class ReceiptInterpretationResult:
    documento_id: int
    arquivos_interpretados: tuple[InterpretedFileResult, ...]
    status: str

    def to_dict(self) -> dict:
        return {
            "documento_id": self.documento_id,
            "status": self.status,
            "quantidade_arquivos": len(self.arquivos_interpretados),
            "arquivos_interpretados": [asdict(item) for item in self.arquivos_interpretados],
        }


_TABLE_PATTERN = re.compile(
    r"\btabela\s+de\s+pre[cç]os\s*(?:n[º°o.]\s*)?([A-Z0-9][A-Z0-9./_-]*)",
    re.IGNORECASE,
)
_VALIDITY_PATTERN = re.compile(
    r"vig[eê]ncia\s+a\s+partir\s+de\s*(\d{2}[/-]\d{2}[/-]\d{4})",
    re.IGNORECASE,
)
_SUPERSEDES_PATTERN = re.compile(
    r"substitui\s+a?\s*tabela\s*(?:n[º°o.]\s*)?([A-Z0-9][A-Z0-9./_-]*)",
    re.IGNORECASE,
)
_CNPJ_PATTERN = re.compile(r"\bCNPJ\s*[:\-]?\s*([\d./-]{14,18})", re.IGNORECASE)
_EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_PATTERN = re.compile(r"\(?\d{2}\)?\s*\d{4,5}[-. ]?\d{4}")


def _normalize_for_matching(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = unicodedata.normalize("NFD", value)
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return " ".join(value.split())


def _parse_date(value: str | None) -> str | None:
    if not value:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _is_plausible_supplier_name(candidate: str) -> bool:
    """Rejeita linhas de conteudo comercial que nao podem ser nome de fornecedor."""
    candidate = candidate.strip(" \t\r\n·•|-")
    normalized = _normalize_for_matching(candidate)
    if not candidate or len(candidate) > 120:
        return False
    if re.match(r"^\d+\s*[.)-]\s*", candidate):
        return False
    if re.search(r"\d{2}[/-]\d{2}[/-]\d{4}", candidate):
        return False
    forbidden = (
        "pagina ", "tabela", "vigencia", "documento ficticio", "condicoes gerais",
        "precos em", "precos para", "prazo de producao", "pagamento:",
        "tecido do cliente", "medidas em", "lancamentos", "estofados",
        "mesas, cadeiras", "codigo", "produto", "atendimento ao lojista",
        "gráde", "grade 1", "grade 2", "grade 3", "grade 4",
    )
    if any(token in normalized for token in forbidden):
        return False
    if re.search(r"(?:R\$|\bIPI\b|\bfrete\b|\bdesconto\b)", candidate, re.IGNORECASE):
        return False
    return True


def _supplier_name_from_pages(pages: list[sqlite3.Row]) -> tuple[str, int] | None:
    """Identifica o fornecedor pelo prefixo do cabecalho de tabela nas paginas.

    Nao presume que as primeiras linhas do PDF sejam o cabecalho: PDFs comerciais
    podem intercalar colunas, numeracao de condicoes e texto ao ordenar os blocos.
    """
    ordered_pages = sorted(pages, key=lambda row: (row["arquivo_id"], row["numero_pagina"]))
    header_candidates: list[tuple[str, int]] = []

    for page in ordered_pages:
        lines = [line.strip(" \t\r\n·•") for line in str(page["texto_original"]).splitlines()]
        lines = [line for line in lines if line]
        for index, line in enumerate(lines):
            marker = _TABLE_PATTERN.search(line)
            if marker:
                candidate = line[:marker.start()].strip(" -:·|\t")
                candidate = re.sub(r"\s*[·|]\s*.*$", "", candidate).strip()
                if not candidate and index > 0:
                    candidate = lines[index - 1].strip(" -:·|\t")
                if _is_plausible_supplier_name(candidate):
                    header_candidates.append((candidate, int(page["evidencia_id"])))

    if header_candidates:
        by_name: dict[str, list[tuple[str, int]]] = {}
        for candidate, evidence_id in header_candidates:
            by_name.setdefault(_normalize_for_matching(candidate), []).append((candidate, evidence_id))
        if len(by_name) > 1:
            summaries = sorted({items[0][0] for items in by_name.values()})
            raise CommercialInterpretationError(
                "Foram identificados nomes de fornecedor conflitantes nos cabecalhos: "
                + "; ".join(summaries)
                + ". Revisao necessaria."
            )
        candidates = next(iter(by_name.values()))
        # Usa a ocorrencia mais completa, sem alterar o texto original da evidencia.
        candidate, evidence_id = max(candidates, key=lambda item: len(item[0]))
        return candidate, evidence_id

    # Fallback conservador: somente linhas iniciais curtas e nao numeradas.
    # Se houver duvida, solicita revisao em vez de gravar uma condicao como fornecedor.
    for page in ordered_pages:
        lines = [line.strip(" \t\r\n·•") for line in str(page["texto_original"]).splitlines()]
        lines = [line for line in lines if line]
        for line in lines[:3]:
            if _is_plausible_supplier_name(line):
                return line, int(page["evidencia_id"])
    return None


def parse_supplier_table_metadata(pages: Iterable[sqlite3.Row]) -> SupplierTableMetadata:
    """Extrai metadados do fornecedor/tabela de evidencias ordenadas por pagina."""
    ordered_pages = sorted(list(pages), key=lambda row: (row["arquivo_id"], row["numero_pagina"]))
    if not ordered_pages:
        raise CommercialInterpretationError("O recebimento nao possui evidencias de extracao.")

    supplier = _supplier_name_from_pages(ordered_pages)
    if supplier is None:
        raise CommercialInterpretationError("Nao foi possivel identificar o nome do fornecedor no documento.")
    supplier_name, supplier_evidence_id = supplier

    table_matches: list[tuple[str, int]] = []
    validity_matches: list[tuple[str, int]] = []
    supersedes_matches: list[tuple[str, int]] = []
    cnpj_matches: list[tuple[str, int]] = []
    address_matches: list[tuple[str, int]] = []
    contact_matches: list[tuple[str, int]] = []

    for page in ordered_pages:
        text = str(page["texto_original"])
        evidence_id = int(page["evidencia_id"])
        table_matches.extend((m.group(1).strip(), evidence_id) for m in _TABLE_PATTERN.finditer(text))
        validity_matches.extend((m.group(1).strip(), evidence_id) for m in _VALIDITY_PATTERN.finditer(text))
        supersedes_matches.extend((m.group(1).strip(), evidence_id) for m in _SUPERSEDES_PATTERN.finditer(text))
        cnpj_matches.extend((m.group(1).strip(), evidence_id) for m in _CNPJ_PATTERN.finditer(text))

        for line in text.splitlines():
            line = line.strip()
            if re.search(r"\bRua\b|\bAvenida\b|\bAv\.\b|\bRodovia\b", line, re.IGNORECASE):
                address_matches.append((line, evidence_id))
            email = _EMAIL_PATTERN.search(line)
            phone = _PHONE_PATTERN.search(line)
            if email or phone:
                contact_matches.append((line, evidence_id))

    unique_table_numbers = list(dict.fromkeys(value for value, _ in table_matches))
    if not unique_table_numbers:
        raise CommercialInterpretationError("Nao foi possivel identificar o numero da tabela de precos.")
    if len(unique_table_numbers) > 1:
        raise CommercialInterpretationError(
            "O mesmo arquivo apresenta mais de um numero de tabela. A separacao precisa de revisao antes da interpretacao automatica."
        )

    table_number = unique_table_numbers[0]
    table_evidence_id = next(evidence_id for value, evidence_id in table_matches if value == table_number)

    unique_validity = list(dict.fromkeys(value for value, _ in validity_matches))
    if len(unique_validity) > 1:
        raise CommercialInterpretationError("Foram encontradas datas de inicio de vigencia conflitantes no mesmo arquivo.")
    validity_original = unique_validity[0] if unique_validity else None
    validity_evidence_id = next(
        (evidence_id for value, evidence_id in validity_matches if value == validity_original), None
    )

    unique_superseded = list(dict.fromkeys(value for value, _ in supersedes_matches))
    if len(unique_superseded) > 1:
        raise CommercialInterpretationError("Foram identificadas referencias conflitantes a tabelas substituidas.")
    superseded_number = unique_superseded[0] if unique_superseded else None
    superseded_evidence_id = next(
        (evidence_id for value, evidence_id in supersedes_matches if value == superseded_number), None
    )

    return SupplierTableMetadata(
        supplier_name=supplier_name,
        table_number=table_number,
        validity_start_original=validity_original,
        validity_start_iso=_parse_date(validity_original),
        supersedes_table_number=superseded_number,
        cnpj_original=cnpj_matches[0][0] if cnpj_matches else None,
        address_original=address_matches[0][0] if address_matches else None,
        contact_original=" | ".join(dict.fromkeys(value for value, _ in contact_matches)) or None,
        supplier_evidence_id=supplier_evidence_id,
        table_evidence_id=table_evidence_id,
        validity_evidence_id=validity_evidence_id,
        supersedes_evidence_id=next(
            (evidence_id for value, evidence_id in supersedes_matches if value == superseded_number), None
        ),
        cnpj_evidence_id=cnpj_matches[0][1] if cnpj_matches else None,
        address_evidence_id=address_matches[0][1] if address_matches else None,
        contact_evidence_id=contact_matches[0][1] if contact_matches else None,
    )


class CommercialInterpreter:
    """Interpreta e persiste fornecedor/tabela por arquivo em um recebimento PF."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = Path(database_path).resolve() if database_path else DEFAULT_DATABASE_PATH

    def interpret_receipt(self, documento_id: int) -> ReceiptInterpretationResult:
        if documento_id <= 0:
            raise ValueError("documento_id deve ser um inteiro positivo.")
        if not self.database_path.is_file():
            raise FileNotFoundError(f"Banco SQLite nao encontrado: {self.database_path}")

        with database_connection(self.database_path) as connection:
            document = connection.execute(
                "SELECT documento_id FROM documentos WHERE documento_id = ?", (documento_id,)
            ).fetchone()
            if document is None:
                raise CommercialInterpretationError(f"Recebimento {documento_id} nao encontrado.")

            file_rows = connection.execute(
                """SELECT arquivo_id, nome_original
                   FROM arquivos_documento
                   WHERE documento_id = ? AND status_arquivo = 'ativo'
                   ORDER BY arquivo_id""",
                (documento_id,),
            ).fetchall()
            if not file_rows:
                raise CommercialInterpretationError("O recebimento nao possui arquivos ativos para interpretar.")

            results: list[InterpretedFileResult] = []
            for file_row in file_rows:
                pages = connection.execute(
                    """SELECT e.evidencia_id, e.texto_original, p.numero_pagina, p.arquivo_id
                       FROM evidencias_extracao e
                       JOIN paginas_documento p ON p.pagina_id = e.pagina_id
                       WHERE p.arquivo_id = ? AND e.texto_original <> ''
                       ORDER BY p.numero_pagina, e.evidencia_id""",
                    (file_row["arquivo_id"],),
                ).fetchall()
                metadata = parse_supplier_table_metadata(pages)
                fornecedor_id = self._get_or_create_supplier(
                    connection,
                    metadata,
                    documento_id=documento_id,
                    arquivo_id=int(file_row["arquivo_id"]),
                )
                self._link_supplier_to_receipt(connection, documento_id, fornecedor_id)
                self._link_supplier_to_file(connection, int(file_row["arquivo_id"]), documento_id, fornecedor_id)
                tabela_id = self._get_or_create_table(connection, documento_id, fornecedor_id, metadata)
                self._save_interpretations(connection, metadata, fornecedor_id, tabela_id, pages)
                results.append(
                    InterpretedFileResult(
                        arquivo_id=int(file_row["arquivo_id"]),
                        fornecedor_id=fornecedor_id,
                        tabela_id=tabela_id,
                        fornecedor=metadata.supplier_name,
                        numero_tabela=metadata.table_number,
                        vigencia_inicio=metadata.validity_start_iso,
                    )
                )

            return ReceiptInterpretationResult(documento_id, tuple(results), "metadados_interpretados")

    @staticmethod
    def _get_or_create_supplier(
        connection: sqlite3.Connection,
        metadata: SupplierTableMetadata,
        *,
        documento_id: int,
        arquivo_id: int,
    ) -> int:
        if metadata.cnpj_original:
            rows = connection.execute(
                "SELECT fornecedor_id, nome_fantasia, razao_social, status_cadastro "
                "FROM fornecedores WHERE cnpj = ? ORDER BY fornecedor_id",
                (metadata.cnpj_original,),
            ).fetchall()
        else:
            target = _normalize_for_matching(metadata.supplier_name)
            rows = [
                row for row in connection.execute(
                    "SELECT fornecedor_id, nome_fantasia, razao_social, status_cadastro FROM fornecedores ORDER BY fornecedor_id"
                ).fetchall()
                if target in {
                    _normalize_for_matching(value)
                    for value in (row["nome_fantasia"], row["razao_social"])
                    if value
                }
            ]

        if len(rows) > 1:
            raise CommercialInterpretationError(
                f"O fornecedor '{metadata.supplier_name}' corresponde a mais de um cadastro. Revisao necessaria."
            )

        if rows:
            supplier_id = int(rows[0]["fornecedor_id"])
            current_name = rows[0]["nome_fantasia"] or rows[0]["razao_social"]
            if current_name and _normalize_for_matching(current_name) != _normalize_for_matching(metadata.supplier_name):
                if not CommercialInterpreter._reconcile_unreviewed_supplier_name(
                    connection, supplier_id, documento_id, metadata.supplier_name
                ):
                    raise CommercialInterpretationError(
                        f"O CNPJ {metadata.cnpj_original or '(nao informado)'} ja esta associado ao fornecedor "
                        f"'{current_name}', mas o documento identifica '{metadata.supplier_name}'. "
                        "O cadastro nao foi sobrescrito porque pode exigir revisao humana."
                    )
            connection.execute(
                """UPDATE fornecedores SET
                       nome_fantasia = COALESCE(nome_fantasia, ?),
                       cnpj = COALESCE(cnpj, ?),
                       endereco_original = COALESCE(endereco_original, ?),
                       contato_original = COALESCE(contato_original, ?)
                   WHERE fornecedor_id = ?""",
                (metadata.supplier_name, metadata.cnpj_original, metadata.address_original,
                 metadata.contact_original, supplier_id),
            )
            return supplier_id

        # Se este arquivo ja estiver ligado a um fornecedor por uma execucao
        # anterior, corrige apenas um nome comprovadamente gerado pelo sistema
        # e ainda nao revisado por uma pessoa. Isso repara a interpretacao errada
        # sem apagar o historico nem criar um segundo fornecedor para o mesmo PDF.
        linked = connection.execute(
            """SELECT f.fornecedor_id, f.nome_fantasia, f.razao_social, f.status_cadastro
               FROM arquivos_fornecedores af
               JOIN fornecedores f ON f.fornecedor_id = af.fornecedor_id
               WHERE af.arquivo_id = ? ORDER BY f.fornecedor_id""",
            (arquivo_id,),
        ).fetchall()
        if len(linked) > 1:
            raise CommercialInterpretationError(
                "O arquivo ja esta vinculado a mais de um fornecedor. Revisao necessaria antes de corrigir o cadastro."
            )
        if linked:
            supplier_id = int(linked[0]["fornecedor_id"])
            current_name = linked[0]["nome_fantasia"] or linked[0]["razao_social"]
            if current_name and _normalize_for_matching(current_name) != _normalize_for_matching(metadata.supplier_name):
                if not CommercialInterpreter._reconcile_unreviewed_supplier_name(
                    connection, supplier_id, documento_id, metadata.supplier_name
                ):
                    raise CommercialInterpretationError(
                        f"O arquivo ja esta vinculado ao fornecedor '{current_name}'. "
                        "Como nao foi possivel provar que o nome veio de uma interpretacao automatica nao revisada, "
                        "o cadastro foi preservado para revisao humana."
                    )
            connection.execute(
                """UPDATE fornecedores SET
                       nome_fantasia = COALESCE(?, nome_fantasia),
                       cnpj = COALESCE(cnpj, ?),
                       endereco_original = COALESCE(endereco_original, ?),
                       contato_original = COALESCE(contato_original, ?)
                   WHERE fornecedor_id = ?""",
                (metadata.supplier_name, metadata.cnpj_original, metadata.address_original,
                 metadata.contact_original, supplier_id),
            )
            return supplier_id

        cursor = connection.execute(
            """INSERT INTO fornecedores
               (nome_fantasia, cnpj, endereco_original, contato_original, status_cadastro, data_criacao)
               VALUES (?, ?, ?, ?, 'pendente', ?)""",
            (metadata.supplier_name, metadata.cnpj_original, metadata.address_original,
             metadata.contact_original, datetime.now().astimezone().isoformat(timespec="seconds")),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _reconcile_unreviewed_supplier_name(
        connection: sqlite3.Connection,
        fornecedor_id: int,
        documento_id: int,
        corrected_name: str,
    ) -> bool:
        supplier = connection.execute(
            "SELECT nome_fantasia, status_cadastro FROM fornecedores WHERE fornecedor_id = ?",
            (fornecedor_id,),
        ).fetchone()
        if supplier is None or supplier["status_cadastro"] == "confirmado":
            return False

        interpretations = connection.execute(
            """SELECT di.interpretacao_id, di.valor_interpretado
               FROM dados_interpretados di
               JOIN execucoes_processamento ep ON ep.execucao_id = di.execucao_id
               WHERE ep.documento_id = ?
                 AND di.entidade_destino = 'fornecedor'
                 AND di.entidade_destino_id = ?
                 AND di.campo_destino = 'nome_fantasia'
                 AND di.status_interpretacao = 'interpretado'
               ORDER BY di.interpretacao_id DESC""",
            (documento_id, fornecedor_id),
        ).fetchall()
        if not interpretations:
            return False

        current_name = supplier["nome_fantasia"]
        latest_interpretation = interpretations[0]
        if not current_name or latest_interpretation["valor_interpretado"] != current_name:
            return False

        interpretation_ids = [int(row["interpretacao_id"]) for row in interpretations]
        placeholders = ",".join("?" for _ in interpretation_ids)
        reviewed = connection.execute(
            f"SELECT 1 FROM revisoes_humanas WHERE interpretacao_id IN ({placeholders}) LIMIT 1",
            interpretation_ids,
        ).fetchone()
        if reviewed:
            return False

        # Preserva a interpretacao anterior, marcando-a como rejeitada por erro
        # do algoritmo. A nova interpretacao correta sera registrada separadamente.
        connection.execute(
            f"UPDATE dados_interpretados SET status_interpretacao = 'rejeitado' "
            f"WHERE interpretacao_id IN ({placeholders})",
            interpretation_ids,
        )
        connection.execute(
            "UPDATE fornecedores SET nome_fantasia = ? WHERE fornecedor_id = ?",
            (corrected_name, fornecedor_id),
        )
        return True

    @staticmethod
    def _link_supplier_to_receipt(
        connection: sqlite3.Connection, documento_id: int, fornecedor_id: int
    ) -> None:
        connection.execute(
            """INSERT INTO fornecedores_documento (documento_id, fornecedor_id, status_identificacao)
               VALUES (?, ?, 'pendente')
               ON CONFLICT(documento_id, fornecedor_id) DO NOTHING""",
            (documento_id, fornecedor_id),
        )

    @staticmethod
    def _link_supplier_to_file(
        connection: sqlite3.Connection, arquivo_id: int, documento_id: int, fornecedor_id: int
    ) -> None:
        connection.execute(
            """INSERT INTO arquivos_fornecedores (arquivo_id, documento_id, fornecedor_id, status_identificacao)
               VALUES (?, ?, ?, 'pendente')
               ON CONFLICT(arquivo_id, fornecedor_id) DO NOTHING""",
            (arquivo_id, documento_id, fornecedor_id),
        )

    @staticmethod
    def _get_or_create_table(
        connection: sqlite3.Connection,
        documento_id: int,
        fornecedor_id: int,
        metadata: SupplierTableMetadata,
    ) -> int:
        existing = connection.execute(
            """SELECT tabela_id FROM tabelas_precos
               WHERE documento_id = ? AND fornecedor_id = ? AND numero_tabela_original = ?
               ORDER BY tabela_id""",
            (documento_id, fornecedor_id, metadata.table_number),
        ).fetchall()
        if len(existing) > 1:
            raise CommercialInterpretationError(
                f"Existem tabelas duplicadas com numero {metadata.table_number} para o mesmo fornecedor e recebimento."
            )

        superseded_id = None
        if metadata.supersedes_table_number:
            previous = connection.execute(
                """SELECT tabela_id FROM tabelas_precos
                   WHERE fornecedor_id = ? AND numero_tabela_original = ?
                   ORDER BY tabela_id""",
                (fornecedor_id, metadata.supersedes_table_number),
            ).fetchall()
            if len(previous) == 1:
                superseded_id = int(previous[0]["tabela_id"])

        if existing:
            tabela_id = int(existing[0]["tabela_id"])
            connection.execute(
                """UPDATE tabelas_precos SET
                       vigencia_inicio_original = COALESCE(vigencia_inicio_original, ?),
                       vigencia_inicio = COALESCE(vigencia_inicio, ?),
                       tabela_substituida_id = COALESCE(tabela_substituida_id, ?)
                   WHERE tabela_id = ?""",
                (metadata.validity_start_original, metadata.validity_start_iso, superseded_id, tabela_id),
            )
            return tabela_id

        cursor = connection.execute(
            """INSERT INTO tabelas_precos
               (fornecedor_id, documento_id, numero_tabela_original,
                vigencia_inicio_original, vigencia_inicio, tabela_substituida_id, status_validacao)
               VALUES (?, ?, ?, ?, ?, ?, 'nao_validado')""",
            (fornecedor_id, documento_id, metadata.table_number, metadata.validity_start_original,
             metadata.validity_start_iso, superseded_id),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _save_interpretations(
        connection: sqlite3.Connection,
        metadata: SupplierTableMetadata,
        fornecedor_id: int,
        tabela_id: int,
        pages: list[sqlite3.Row],
    ) -> None:
        mappings = [
            ("fornecedor", fornecedor_id, "nome_fantasia", metadata.supplier_name,
             metadata.supplier_name, metadata.supplier_evidence_id),
            ("tabela", tabela_id, "numero_tabela_original", metadata.table_number,
             metadata.table_number, metadata.table_evidence_id),
        ]
        optional_mappings = [
            ("tabela", tabela_id, "vigencia_inicio", metadata.validity_start_original,
             metadata.validity_start_iso, metadata.validity_evidence_id),
            ("tabela", tabela_id, "tabela_substituida_numero_original", metadata.supersedes_table_number,
             metadata.supersedes_table_number, metadata.supersedes_evidence_id),
            ("fornecedor", fornecedor_id, "cnpj", metadata.cnpj_original,
             metadata.cnpj_original, metadata.cnpj_evidence_id),
            ("fornecedor", fornecedor_id, "endereco_original", metadata.address_original,
             metadata.address_original, metadata.address_evidence_id),
            ("fornecedor", fornecedor_id, "contato_original", metadata.contact_original,
             metadata.contact_original, metadata.contact_evidence_id),
        ]
        mappings.extend(item for item in optional_mappings if item[3] is not None and item[5] is not None)

        for entity, entity_id, field, original, interpreted, evidence_id in mappings:
            existing = connection.execute(
                """SELECT interpretacao_id FROM dados_interpretados
                   WHERE execucao_id = (
                       SELECT execucao_id FROM evidencias_extracao WHERE evidencia_id = ?
                   )
                     AND entidade_destino = ?
                     AND entidade_destino_id = ?
                     AND campo_destino = ?
                     AND valor_original IS ?
                     AND valor_interpretado IS ?
                   ORDER BY interpretacao_id LIMIT 1""",
                (evidence_id, entity, entity_id, field, original, interpreted),
            ).fetchone()
            if existing:
                interpretation_id = int(existing["interpretacao_id"])
            else:
                exec_row = connection.execute(
                    "SELECT execucao_id FROM evidencias_extracao WHERE evidencia_id = ?", (evidence_id,)
                ).fetchone()
                if exec_row is None:
                    raise CommercialInterpretationError(
                        f"Evidencia {evidence_id} nao encontrada ao registrar interpretacao."
                    )
                cursor = connection.execute(
                    """INSERT INTO dados_interpretados
                       (entidade_destino, entidade_destino_id, campo_destino, valor_original,
                        valor_interpretado, status_interpretacao, execucao_id)
                       VALUES (?, ?, ?, ?, ?, 'interpretado', ?)""",
                    (entity, entity_id, field, original, interpreted, int(exec_row["execucao_id"])),
                )
                interpretation_id = int(cursor.lastrowid)

            connection.execute(
                """INSERT INTO interpretacoes_evidencias (interpretacao_id, evidencia_id)
                   VALUES (?, ?)
                   ON CONFLICT(interpretacao_id, evidencia_id) DO NOTHING""",
                (interpretation_id, evidence_id),
            )
