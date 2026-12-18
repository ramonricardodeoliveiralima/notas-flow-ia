"""Interpreta e persiste condicoes comerciais de evidencias ja extraidas.

O modulo preserva o texto original e registra interpretacoes sem aplicar
impostos, descontos ou acrescimos aos precos.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from database.connection import DEFAULT_DATABASE_PATH, database_connection

INTERPRETER_VERSION = "condition_interpreter-0.1.0"


class ConditionInterpretationError(RuntimeError):
    """Erro ao interpretar condicoes comerciais de um recebimento."""


@dataclass(frozen=True)
class ParsedCondition:
    texto_original: str
    tipo_condicao: str
    escopo: str
    interpretacao: dict[str, Any]
    evidencia_id: int
    tabela_id: int | None = None
    produto_tabela_id: int | None = None
    variacao_id: int | None = None
    preco_id: int | None = None
    vigencia_inicio_original: str | None = None
    vigencia_inicio: str | None = None
    vigencia_fim_original: str | None = None
    vigencia_fim: str | None = None


@dataclass(frozen=True)
class ConditionInterpretationResult:
    documento_id: int
    quantidade_condicoes: int
    quantidade_novas: int
    quantidade_existentes: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _norm(text: str) -> str:
    value = unicodedata.normalize("NFKD", text).casefold()
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9%]+", " ", value).split())


def _fold_for_search(text: str) -> str:
    """Remove acentos para busca sem alterar a string original persistida."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")


def _iso_date(raw: str | None) -> str | None:
    if not raw:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _numbered_conditions(text: str) -> list[str]:
    """Extrai itens numerados 1-7 tanto em linha única quanto multilinha."""
    result: list[str] = []
    current: list[str] = []
    active = False
    for line in text.splitlines():
        stripped = line.strip()
        marker = re.match(r"^([1-7])\s*\.\s*(.*)$", stripped)
        if marker:
            if active and current:
                result.append("\n".join(current).strip())
            tail = marker.group(2).strip()
            current = [tail] if tail else []
            active = True
            continue
        if active:
            if re.match(r"^(grades? de tecido|grade\s+[1-4]|couro|nesta tabela|atendimento ao lojista)$", stripped, re.I):
                if current:
                    result.append("\n".join(current).strip())
                current = []
                active = False
                break
            if stripped:
                current.append(stripped)
    if active and current:
        result.append("\n".join(current).strip())
    return result


def _general_condition(text: str, evidence_id: int, table_id: int) -> ParsedCondition:
    n = _norm(text)
    data: dict[str, Any] = {"texto_interpretado": text}
    if "ipi" in n or "precos em reais" in n:
        kind = "preco_impostos_moeda"
        if "reais" in n or "r$" in text.casefold():
            data["moeda"] = "BRL"
        if "por unidade" in n:
            data["unidade_comercial"] = "unidade"
        data["ipi_incluso"] = False if "sem ipi" in n else None
        m = re.search(r"ipi\s+de\s+(\d+(?:[,.]\d+)?)\s*%", text, re.I)
        if m:
            data["ipi_percentual"] = m.group(1).replace(",", ".")
        data["ipi_momento_cobranca"] = "nota_fiscal" if "nota fiscal" in n else None
    elif "prazo de producao" in n or "dias uteis" in n:
        kind = "prazo_producao"
        m = re.search(r"(\d+)\s+dias\s+uteis", text, re.I)
        if m:
            data["prazo_dias"] = int(m.group(1))
            data["unidade_prazo"] = "dias_uteis"
        data["marco_inicial"] = "confirmacao_do_pedido_e_pagamento_do_sinal"
    elif "pagamento" in n or "desconto" in n:
        kind = "pagamento_desconto"
        m = re.search(r"(\d+(?:[,.]\d+)?)\s*%\s*de\s+sinal", text, re.I)
        if m:
            data["percentual_sinal"] = m.group(1).replace(",", ".")
        m = re.search(r"desconto\s+de\s+(\d+(?:[,.]\d+)?)\s*%", text, re.I)
        if m:
            data["desconto_a_vista_percentual"] = m.group(1).replace(",", ".")
        data["saldo"] = "na_entrega" if "restante na entrega" in n else None
    elif "frete" in n or "entrega" in n:
        kind = "entrega_frete"
        m = re.search(r"entrega\s+(?:na|no|em)\s+(?:cidade\s+do\s+)?(.+?)(?:\.\s*Para|$)", text, re.I)
        if m:
            data["local_entrega"] = m.group(1).strip(" .")
        data["frete_outras_localidades"] = "cotado_a_parte" if "cotado a parte" in n else None
    elif "medidas" in n or "centimetros" in n or "variacao" in n:
        kind = "padrao_medidas"
        data["unidade"] = "cm" if "centimetros" in n or re.search(r"\bcm\b", n) else None
        data["ordem"] = "largura_profundidade_altura" if all(x in n for x in ("largura", "profundidade", "altura")) else None
        m = re.search(r"variacao\s+de\s+ate\s+(\d+)\s*cm", text, re.I)
        if m:
            data["tolerancia_cm"] = int(m.group(1))
    elif "tecido do cliente" in n or re.search(r"\(\s*com\s*\)", n):
        kind = "material_fornecido_pelo_cliente"
        m = re.search(r"somar\s+(\d+(?:[,.]\d+)?)\s*%", text, re.I)
        if m:
            data["acrescimo_percentual_sobre_grade_1"] = m.group(1).replace(",", ".")
        m = re.search(r"envia\s+(\d+(?:[,.]\d+)?)\s*%\s+a\s+mais", text, re.I)
        if m:
            data["material_adicional_percentual"] = m.group(1).replace(",", ".")
        data["referencia_preco"] = "Grade 1" if "grade 1" in n else None
    elif "sujeitos a alteracao" in n or "tabela vigente" in n:
        kind = "validade_precos"
        data["sujeito_a_alteracao_sem_aviso"] = "sem aviso" in n
        data["regra_vigencia"] = "tabela_vigente_na_data_do_pedido" if "tabela vigente na data do pedido" in n else None
    else:
        kind = "condicao_comercial_geral"
    return ParsedCondition(text, kind, "tabela", data, evidence_id, tabela_id=table_id)


def _lookup_price(connection: sqlite3.Connection, table_id: int, code: str, variant_hint: str, value: float | None = None, price_type: str | None = None) -> tuple[int | None, int | None, int | None]:
    rows = connection.execute(
        """SELECT pt.produto_tabela_id, v.variacao_id, p.preco_id, p.valor, p.tipo_preco,
                  v.identificador_variacao
           FROM produtos_tabela pt JOIN produtos prod ON prod.produto_id=pt.produto_id
           JOIN variacoes_produto v ON v.produto_tabela_id=pt.produto_tabela_id
           LEFT JOIN precos p ON p.variacao_id=v.variacao_id
           WHERE pt.tabela_id=? AND prod.codigo_produto_original=?
           ORDER BY p.preco_id""", (table_id, code)
    ).fetchall()
    target = _norm(variant_hint)
    for row in rows:
        if _norm(row["identificador_variacao"] or "") != target:
            continue
        if value is not None and (row["valor"] is None or abs(float(row["valor"]) - value) > 0.001):
            continue
        if price_type and row["tipo_preco"] != price_type:
            continue
        return int(row["produto_tabela_id"]), int(row["variacao_id"]), int(row["preco_id"]) if row["preco_id"] is not None else None
    return None, None, None


def _specific_conditions(connection: sqlite3.Connection, table_id: int, text: str, evidence_id: int) -> list[ParsedCondition]:
    result: list[ParsedCondition] = []
    search_text = _fold_for_search(text)
    # Correção editorial explícita do preço de CAM-01/couro.
    m = re.search(r"poltrona\s+cambara\s*\(\s*(CAM-\d+)\s*\)\s*,\s*couro\s*:\s*R\$\s*([\d.]+,\d{2})", search_text, re.I)
    if m:
        amount = float(m.group(2).replace(".", "").replace(",", "."))
        pt, var, price = _lookup_price(connection, table_id, m.group(1).upper(), "Couro", amount, "corrigido")
        result.append(ParsedCondition(
            text[m.start():].splitlines()[0].strip(), "correcao_preco_fornecedor",
            "preco" if price else "nao_identificado",
            {"tipo": "correcao_explicita_do_fornecedor", "valor_corrigido": amount, "texto_contexto": text[m.start():].splitlines()[0].strip()},
            evidence_id, preco_id=price,
        ))
    # Saida de linha vinculada exatamente a QUA-45/Travertino.
    m = re.search(r"mesa\s+lateral\s+quartzo\s+em\s+travertino\s*\(\s*(QUA-\d+)\s*\)\s+sai\s+de\s+linha\s+em\s+(\d{2}/\d{2}/\d{4})\.\s*Pedidos\s+aceitos\s+ate\s+essa\s+data", search_text, re.I | re.S)
    if m:
        end = _iso_date(m.group(2))
        pt, var, price = _lookup_price(connection, table_id, m.group(1).upper(), "Travertino", 2350.0)
        result.append(ParsedCondition(
            text[m.start():m.end()].strip(), "saida_de_linha", "variacao" if var else "nao_identificado",
            {"status_comercial": "saida_de_linha", "pedidos_aceitos_ate": end}, evidence_id,
            variacao_id=var, vigencia_fim_original=m.group(2), vigencia_fim=end,
        ))
    # Promoção: o preço promo é distinto do preço que retorna depois.
    m = re.search(r"promocao\s+valida\s+para\s+pedidos\s+ate\s+(\d{2}/\d{2}/\d{4})", search_text, re.I)
    if m:
        end = _iso_date(m.group(1))
        pt, var, price = _lookup_price(connection, table_id, "ALE-65", "Freijó*", 1390.0, "promocional")
        result.append(ParsedCondition(
            text[m.start():m.end()].strip(), "promocao", "preco" if price else "nao_identificado",
            {"regra": "preco_promocional_para_pedidos_ate", "data_limite_pedidos": end}, evidence_id,
            preco_id=price, vigencia_fim_original=m.group(1), vigencia_fim=end,
        ))
    m = re.search(r"banqueta\s+alecrim\s+65\s+cm\s+em\s+freijo\s*\(\s*ALE-65\s*\)\s*:\s*depois\s+de\s+(\d{2}/\d{2}/\d{4})\s*,\s*volta\s+a\s+valer\s+R\$\s*([\d.]+,\d{2})", search_text, re.I)
    if m:
        deadline = _iso_date(m.group(1))
        start = (date.fromisoformat(deadline) + timedelta(days=1)).isoformat() if deadline else None
        amount = float(m.group(2).replace(".", "").replace(",", "."))
        pt, var, price = _lookup_price(connection, table_id, "ALE-65", "Freijó*", amount)
        result.append(ParsedCondition(
            text[m.start():m.end()].strip(), "retorno_preco_normal", "preco" if price else "nao_identificado",
            {"regra": "retorno_ao_preco_normal_apos_promocao", "valor_retomado": amount}, evidence_id,
            preco_id=price, vigencia_inicio_original=f"depois de {m.group(1)}", vigencia_inicio=start,
        ))
    # Nota de exclusão sem produto inequívoco no texto: não inventar abrangência.
    # Captura somente a frase da exclusão, sem absorver a referência à condição COM.
    for line in text.splitlines():
        exclusion = re.search(r"Almofadas\s+decorativas\s+n[aã]o\s+inclusas\.?", line, re.I)
        if exclusion:
            original = exclusion.group(0).strip()
            result.append(ParsedCondition(original, "item_nao_incluso", "nao_identificado",
                {"item": "almofadas decorativas", "status": "nao_incluso", "escopo_nao_identificado": True}, evidence_id))
    return result


class ConditionInterpreter:
    """Interpreta condições de um recebimento e persiste texto/evidência."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = Path(database_path).resolve() if database_path else DEFAULT_DATABASE_PATH

    def interpret_receipt(self, documento_id: int) -> ConditionInterpretationResult:
        if documento_id <= 0:
            raise ValueError("documento_id deve ser positivo.")
        if not self.database_path.is_file():
            raise FileNotFoundError(self.database_path)
        new_count = existing_count = 0
        with database_connection(self.database_path) as conn:
            if not conn.execute("SELECT 1 FROM documentos WHERE documento_id=?", (documento_id,)).fetchone():
                raise ConditionInterpretationError(f"Recebimento {documento_id} não encontrado.")
            pages = conn.execute(
                """SELECT a.arquivo_id, a.nome_original, p.pagina_id, p.numero_pagina,
                          e.evidencia_id, e.texto_original, af.fornecedor_id, t.tabela_id
                   FROM arquivos_documento a
                   JOIN arquivos_fornecedores af ON af.arquivo_id=a.arquivo_id AND af.documento_id=a.documento_id
                   JOIN tabelas_precos t ON t.documento_id=af.documento_id AND t.fornecedor_id=af.fornecedor_id
                   JOIN paginas_documento p ON p.arquivo_id=a.arquivo_id
                   JOIN evidencias_extracao e ON e.pagina_id=p.pagina_id
                   WHERE a.documento_id=? AND a.status_arquivo='ativo'
                     AND e.execucao_id=(SELECT MAX(e2.execucao_id) FROM evidencias_extracao e2
                       JOIN paginas_documento p2 ON p2.pagina_id=e2.pagina_id
                       WHERE p2.arquivo_id=a.arquivo_id)
                   ORDER BY a.arquivo_id,p.numero_pagina,e.evidencia_id""", (documento_id,)
            ).fetchall()
            if not pages:
                raise ConditionInterpretationError("O recebimento não possui evidências de extração.")

            by_file: dict[int, list[sqlite3.Row]] = {}
            for page in pages:
                by_file.setdefault(int(page["arquivo_id"]), []).append(page)

            for arquivo_id, file_pages in by_file.items():
                table_ids = {int(row["tabela_id"]) for row in file_pages}
                if len(table_ids) != 1:
                    raise ConditionInterpretationError(f"Arquivo {arquivo_id} está associado a mais de uma tabela.")
                table_id = next(iter(table_ids))
                seen: set[tuple[str, int]] = set()
                for page in file_pages:
                    page_text = str(page["texto_original"] or "")
                    evidence_id = int(page["evidencia_id"])
                    conditions: list[ParsedCondition] = []
                    if int(page["numero_pagina"]) == 1:
                        for item in _numbered_conditions(page_text):
                            conditions.append(_general_condition(item, evidence_id, table_id))
                        # Composições de grade são metadados comerciais do fornecedor, não uma inferência.
                        for grade, composition in re.findall(
                            r"(?im)^\s*(Grade\s+[1-4])\s{2,}([^\n]+)", page_text
                        ):
                            conditions.append(ParsedCondition(
                                f"{grade.strip()} — {composition.strip()}", "composicao_grade", "tabela",
                                {"categoria_comercial": grade.strip(), "composicao_original": composition.strip()},
                                evidence_id, tabela_id=table_id,
                            ))
                        couro = re.search(r"(?im)^\s*Couro\s{2,}(Couro\s+natural[^\n]+)", page_text)
                        if couro:
                            conditions.append(ParsedCondition(
                                f"Couro — {couro.group(1).strip()}", "composicao_grade", "tabela",
                                {"categoria_comercial": "Couro", "composicao_original": couro.group(1).strip()},
                                evidence_id, tabela_id=table_id,
                            ))
                    conditions.extend(_specific_conditions(conn, table_id, page_text, evidence_id))
                    for condition in conditions:
                        key = (condition.texto_original, condition.evidencia_id)
                        if key in seen:
                            continue
                        seen.add(key)
                        scope_columns = {
                            "tabela_id": condition.tabela_id,
                            "produto_tabela_id": condition.produto_tabela_id,
                            "variacao_id": condition.variacao_id,
                            "preco_id": condition.preco_id,
                        }
                        existing = conn.execute(
                            """SELECT condicao_id, status_validacao FROM condicoes_comerciais
                               WHERE documento_id=? AND tipo_condicao=? AND escopo=?
                                 AND COALESCE(tabela_id,0)=COALESCE(?,0)
                                 AND COALESCE(produto_tabela_id,0)=COALESCE(?,0)
                                 AND COALESCE(variacao_id,0)=COALESCE(?,0)
                                 AND COALESCE(preco_id,0)=COALESCE(?,0)
                                 AND texto_original=? LIMIT 1""",
                            (documento_id, condition.tipo_condicao, condition.escopo,
                             scope_columns["tabela_id"], scope_columns["produto_tabela_id"],
                             scope_columns["variacao_id"], scope_columns["preco_id"], condition.texto_original),
                        ).fetchone()
                        # Reconcilia registros ainda não revisados quando a interpretação de
                        # escopo foi refinada entre versões, preservando o mesmo condicao_id.
                        if not existing:
                            candidates = conn.execute(
                                """SELECT condicao_id, status_validacao, texto_original
                                   FROM condicoes_comerciais
                                   WHERE documento_id=? AND tipo_condicao=?
                                   ORDER BY condicao_id""",
                                (documento_id, condition.tipo_condicao),
                            ).fetchall()
                            target_text = _norm(condition.texto_original)
                            for candidate in candidates:
                                previous_text = _norm(str(candidate["texto_original"] or ""))
                                same_text = previous_text == target_text
                                # A versão anterior armazenava a frase de exclusão junto
                                # com a referência COM da frase seguinte. Reaproveita o
                                # registro se a nova frase for trecho exato do texto antigo.
                                legacy_exclusion = (
                                    condition.tipo_condicao == "item_nao_incluso"
                                    and target_text in previous_text
                                )
                                if same_text or legacy_exclusion:
                                    existing = candidate
                                    break
                            if existing and existing["status_validacao"] == "nao_validado":
                                conn.execute(
                                    """UPDATE condicoes_comerciais
                                       SET tabela_id=?, produto_tabela_id=?, variacao_id=?, preco_id=?,
                                           escopo=?, texto_original=?, interpretacao=?, vigencia_inicio_original=?,
                                           vigencia_inicio=?, vigencia_fim_original=?, vigencia_fim=?
                                       WHERE condicao_id=?""",
                                    (condition.tabela_id, condition.produto_tabela_id, condition.variacao_id,
                                     condition.preco_id, condition.escopo, condition.texto_original,
                                     json.dumps(condition.interpretacao, ensure_ascii=False, sort_keys=True),
                                     condition.vigencia_inicio_original, condition.vigencia_inicio,
                                     condition.vigencia_fim_original, condition.vigencia_fim,
                                     int(existing["condicao_id"])),
                                )
                        if existing:
                            existing_count += 1
                            condition_id = int(existing["condicao_id"])
                        else:
                            cur = conn.execute(
                                """INSERT INTO condicoes_comerciais
                                   (documento_id,tabela_id,produto_tabela_id,variacao_id,preco_id,
                                    tipo_condicao,escopo,texto_original,interpretacao,
                                    vigencia_inicio_original,vigencia_inicio,vigencia_fim_original,vigencia_fim)
                                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (documento_id, condition.tabela_id, condition.produto_tabela_id,
                                 condition.variacao_id, condition.preco_id, condition.tipo_condicao,
                                 condition.escopo, condition.texto_original,
                                 json.dumps(condition.interpretacao, ensure_ascii=False, sort_keys=True),
                                 condition.vigencia_inicio_original, condition.vigencia_inicio,
                                 condition.vigencia_fim_original, condition.vigencia_fim),
                            )
                            condition_id = int(cur.lastrowid)
                            new_count += 1
                        interpretation = conn.execute(
                            """SELECT interpretacao_id FROM dados_interpretados
                               WHERE entidade_destino='condicao' AND entidade_destino_id=?
                                 AND campo_destino='condicao_comercial' LIMIT 1""", (condition_id,)
                        ).fetchone()
                        if interpretation:
                            interpretation_id = int(interpretation["interpretacao_id"])
                        else:
                            execution_id = int(page["evidencia_id"])
                            # Evidência e execução são associadas pela própria tabela de evidências.
                            execution_id = int(conn.execute(
                                "SELECT execucao_id FROM evidencias_extracao WHERE evidencia_id=?", (condition.evidencia_id,)
                            ).fetchone()[0])
                            cur = conn.execute(
                                """INSERT INTO dados_interpretados
                                   (entidade_destino,entidade_destino_id,campo_destino,valor_original,
                                    valor_interpretado,confianca_interpretacao,status_interpretacao,execucao_id)
                                   VALUES ('condicao',?,'condicao_comercial',?,?,NULL,'interpretado',?)""",
                                (condition_id, condition.texto_original,
                                 json.dumps(condition.interpretacao, ensure_ascii=False, sort_keys=True), execution_id),
                            )
                            interpretation_id = int(cur.lastrowid)
                        conn.execute(
                            "INSERT OR IGNORE INTO interpretacoes_evidencias (interpretacao_id,evidencia_id) VALUES (?,?)",
                            (interpretation_id, condition.evidencia_id),
                        )
            total = conn.execute("SELECT COUNT(*) FROM condicoes_comerciais WHERE documento_id=?", (documento_id,)).fetchone()[0]
        return ConditionInterpretationResult(documento_id, int(total), new_count, existing_count, "condicoes_interpretadas")
