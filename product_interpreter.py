"""Interpretacao inicial de produtos, dimensoes e variacoes comerciais.

O modulo trabalha sobre evidencias ja persistidas pelo PDFProcessor e sobre
fornecedor/tabela identificados pelo CommercialInterpreter. Nao interpreta
precos nem condicoes comerciais nesta etapa.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from database.connection import DEFAULT_DATABASE_PATH, database_connection
from commercial_interpreter import CommercialInterpreter, CommercialInterpretationError

INTERPRETER_VERSION = "product_interpreter-0.2.0"


class ProductInterpretationError(RuntimeError):
    """Falha ao identificar produtos ou associar suas evidencias."""


@dataclass(frozen=True)
class ProductOccurrence:
    code: str
    name: str | None
    name_original: str | None
    page_id: int
    page_number: int
    evidence_id: int
    name_evidence_id: int
    dimensions_original: str | None
    unit_original: str | None
    descriptions_original: str | None
    variations: tuple[str | None, ...]
    source_text: str


@dataclass(frozen=True)
class InterpretedProductFile:
    arquivo_id: int
    fornecedor_id: int
    tabela_id: int
    quantidade_produtos: int
    quantidade_variacoes: int
    quantidade_ocorrencias: int


@dataclass(frozen=True)
class ProductInterpretationResult:
    documento_id: int
    arquivos_interpretados: tuple[InterpretedProductFile, ...]
    status: str

    def to_dict(self) -> dict:
        return {
            "documento_id": self.documento_id,
            "status": self.status,
            "quantidade_arquivos": len(self.arquivos_interpretados),
            "arquivos_interpretados": [asdict(item) for item in self.arquivos_interpretados],
        }


_CODE_RE = re.compile(r"\b([A-Z]{2,5}-\d{2,4})\b")
_DIMENSION_RE = re.compile(
    r"(?:Ø\s*)?\d+(?:[.,]\d+)?\s*[×xX]\s*\d+(?:[.,]\d+)?"
    r"(?:\s*[×xX]\s*\d+(?:[.,]\d+)?)?\s*(?:cm|mm)?",
    re.IGNORECASE,
)
_SEAT_HEIGHT_RE = re.compile(r"assento\s+a\s*(\d+(?:[.,]\d+)?)\s*(cm|mm)", re.IGNORECASE)
_MONEY_RE = re.compile(r"(?:R\$\s*)?\d{1,3}(?:\.\d{3})*(?:,\d{2})|(?:R\$\s*)?\d+(?:,\d{2})", re.IGNORECASE)
_GRADE_RE = re.compile(r"\bGrade\s*[1-4]\b", re.IGNORECASE)


_SECTION_WORDS = (
    "estofados", "mesas, cadeiras", "correcoes desta edicao", "lançamentos",
    "lancamentos", "condicoes gerais", "grades de tecido", "pagina ",
    "continua na proxima pagina", "atendimento ao lojista", "precos em",
    "medidas (cm)", "codigo produto", "produto codigo", "acabamento preco",
)
_CONFIG_RE = re.compile(
    r"^(?:\d+\s+lugares?(?:\s+.*)?|unica|única|com braços|sem braços|"
    r"m[oó]dulo(?:\s+.*)?|pufe do m[oó]dulo|redondo\s+.*|"
    r"assento a\s+\d+\s*(?:cm|mm).*)$",
    re.IGNORECASE,
)


def _norm(value: str) -> str:
    return " ".join(value.casefold().split())


def _clean_line(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" \t\r\n·•")


def _is_heading(value: str) -> bool:
    line = _clean_line(value)
    normalized = _norm(line)
    if not line or len(line) > 90 or line.startswith("*") or _CODE_RE.search(line) or _DIMENSION_RE.search(line):
        return False
    if any(word in normalized for word in _SECTION_WORDS):
        return False
    if ";" in line or "R$" in line or _MONEY_RE.search(line):
        return False
    if re.search(r"(?:\.{2,}|(?:\s+\.\s*){2,})", line):
        return False
    if _CONFIG_RE.match(line):
        return False
    # Fragmentos finais de descrições podem virar blocos isolados pelo PDF
    # (ex.: "preta."). Não os trate como nome de produto.
    words = re.findall(r"[A-Za-zÀ-ÿ]+", line)
    if len(words) == 1 and line.endswith((".", ",")) and not line[0].isupper():
        return False
    if re.match(r"^(?:grade\s*[1-4]|couro|freijo|freijó|nogueira|travertino|marmore|mármore|preto fosco|laca)\b", normalized):
        return False
    return bool(re.search(r"[A-Za-zÀ-ÿ]{3,}", line))


def _extract_dimensions(block_lines: list[str]) -> tuple[str | None, dict, str | None]:
    for line in block_lines:
        match = _DIMENSION_RE.search(line)
        if match:
            original = _clean_line(match.group(0))
            raw = match.group(0)
            numbers = [float(value.replace(",", ".")) for value in re.findall(r"\d+(?:[.,]\d+)?", raw)]
            values: dict[str, float] = {}
            if "Ø" in raw or "ø" in raw:
                if numbers:
                    values["diametro"] = numbers[0]
                if len(numbers) > 1:
                    values["altura"] = numbers[1]
            else:
                for key, number in zip(("largura", "profundidade", "altura"), numbers):
                    values[key] = number
            unit = re.search(r"\b(cm|mm)\b", raw, re.IGNORECASE)
            return original, values, unit.group(1).lower() if unit else None
    for line in block_lines:
        match = _SEAT_HEIGHT_RE.search(line)
        if match:
            original = _clean_line(match.group(0))
            number = float(match.group(1).replace(",", "."))
            return original, {"altura_assento": number}, match.group(2).lower()
    return None, {}, None


def _variation_labels_for_page(text: str) -> list[str]:
    labels: list[str] = []
    for grade in range(1, 5):
        if re.search(rf"\bGrade\s*{grade}\b", text, re.IGNORECASE):
            labels.append(f"Grade {grade}")
    if re.search(r"\bCouro\b", text, re.IGNORECASE) and len(labels) >= 3:
        labels.append("Couro")
    return labels


def _option_from_line(line: str) -> str | None:
    value = _clean_line(line)
    if not value or value.startswith("*") or "promoção válida" in _norm(value) or "promocao valida" in _norm(value):
        return None
    if _CODE_RE.search(value) or "R$" in value and not re.search(r"[A-Za-zÀ-ÿ]{3,}", value):
        return None
    if any(word in _norm(value) for word in ("precos em", "medidas", "correcoes desta edicao", "vigencia", "pagina ")):
        return None

    # Uma linha só vira opção comercial quando contém preço, consulta ou
    # líderes pontilhados. Isso impede capturar o título/descrição do próximo item.
    dotted = re.search(r"(?:\s*\.\s*){2,}|\.{2,}", value)
    has_price = bool(_MONEY_RE.search(value)) or "sob consulta" in _norm(value)
    if not dotted and not has_price:
        return None
    if dotted:
        value = value[:dotted.start()].strip()
    else:
        # OCR pode colocar a opção e o preço na mesma linha sem líderes.
        money = _MONEY_RE.search(value)
        if money:
            value = value[:money.start()].strip()
    value = value.strip(" .·\t")
    if not value or not re.search(r"[A-Za-zÀ-ÿ]{3,}", value):
        return None
    if _norm(value).rstrip(".:;") == "sob consulta":
        return None
    if _DIMENSION_RE.search(value) or _CONFIG_RE.match(value):
        return None
    if value.casefold() in {"frete", "preço", "preco", "produto", "código", "codigo"}:
        return None
    return value


def _native_column_texts(page: sqlite3.Row) -> list[str] | None:
    """Reconstrói a ordem de leitura de páginas nativas com colunas paralelas.

    PyMuPDF com sort=True ordena blocos por posição vertical e depois horizontal.
    Em páginas comerciais de duas colunas, isso intercala produtos diferentes.
    As coordenadas persistidas pelo PDFProcessor permitem recuperar cada coluna.
    """
    try:
        raw_coordinates = page["coordenadas"]
    except (KeyError, IndexError, TypeError):
        return None
    if not raw_coordinates:
        return None

    try:
        data = json.loads(raw_coordinates) if isinstance(raw_coordinates, str) else raw_coordinates
    except (TypeError, json.JSONDecodeError):
        return None

    if data.get("coordinate_system") != "pdf_points":
        return None
    raw_blocks = data.get("blocks")
    if not isinstance(raw_blocks, list):
        return None

    blocks: list[dict] = []
    code_blocks: list[dict] = []
    for item in raw_blocks:
        if not isinstance(item, dict) or not isinstance(item.get("bbox"), list) or len(item["bbox"]) < 4:
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        try:
            x0, y0, x1, y1 = (float(value) for value in item["bbox"][:4])
        except (TypeError, ValueError):
            continue
        block = {"text": text, "x0": x0, "y0": y0, "x1": x1, "y1": y1}
        blocks.append(block)
        normalized_text = _norm(text)
        is_correction_block = (
            text.lstrip().startswith(("•", "*"))
            or "correções desta edição" in normalized_text
            or "correcoes desta edicao" in normalized_text
        )
        if _CODE_RE.search(text) and not is_correction_block:
            code_blocks.append(block)

    if len(code_blocks) < 2:
        return None

    # Agrupa os pontos de início dos blocos que contêm códigos comerciais.
    # Duas colunas reais ficam espacialmente separadas; variações de recuo
    # dentro da mesma coluna permanecem no mesmo grupo.
    clusters: list[dict] = []
    for block in sorted(code_blocks, key=lambda item: item["x0"]):
        cluster = next(
            (item for item in clusters if abs(block["x0"] - item["center"]) <= 80.0),
            None,
        )
        if cluster is None:
            clusters.append({"center": block["x0"], "values": [block["x0"]], "codes": [block]})
        else:
            cluster["values"].append(block["x0"])
            cluster["codes"].append(block)
            cluster["center"] = sum(cluster["values"]) / len(cluster["values"])

    if len(clusters) < 2:
        return None

    # A ordenação por colunas só é aplicada quando os grupos de códigos
    # possuem evidência espacial suficiente de serem colunas independentes.
    column_texts: list[str] = []
    for cluster in sorted(clusters, key=lambda item: item["center"]):
        code_y = [item["y0"] for item in cluster["codes"]]
        min_y = min(code_y) - 90.0
        max_y = max(code_y) + 110.0
        center_x = cluster["center"]
        selected = [
            block for block in blocks
            if min_y <= block["y0"] <= max_y
            and abs(block["x0"] - center_x) <= 55.0
            and "correções desta edição" not in _norm(block["text"])
            and "correcoes desta edicao" not in _norm(block["text"])
        ]
        selected.sort(key=lambda item: (item["y0"], item["x0"]))
        text = "\n".join(item["text"] for item in selected).strip()
        if _CODE_RE.search(text):
            column_texts.append(text)

    return column_texts if len(column_texts) >= 2 else None


def _parse_page_occurrences(page: sqlite3.Row, family_names: dict[str, tuple[str, int]]) -> list[ProductOccurrence]:
    """Interpreta a página; quando há colunas, processa cada coluna separadamente."""
    column_texts = _native_column_texts(page)
    if column_texts:
        page_id = int(page["pagina_id"])
        page_number = int(page["numero_pagina"])
        evidence_id = int(page["evidencia_id"])
        parsed: list[ProductOccurrence] = []
        for column_text in column_texts:
            column_page = {
                "pagina_id": page_id,
                "numero_pagina": page_number,
                "evidencia_id": evidence_id,
                "texto_original": column_text,
            }
            parsed.extend(_parse_page_occurrences_linear(column_page, family_names))
        return parsed
    return _parse_page_occurrences_linear(page, family_names)


def _parse_page_occurrences_linear(page: sqlite3.Row, family_names: dict[str, tuple[str, int]]) -> list[ProductOccurrence]:
    lines = [_clean_line(line) for line in str(page["texto_original"]).splitlines()]
    lines = [line for line in lines if line]
    code_positions: list[tuple[int, re.Match[str]]] = []
    corrections_index = next((i for i, line in enumerate(lines) if "correções desta edição" in _norm(line) or "correcoes desta edicao" in _norm(line)), len(lines))
    for index, line in enumerate(lines[:corrections_index]):
        for match in _CODE_RE.finditer(line):
            code_positions.append((index, match))

    if not code_positions:
        return []

    grade_labels = _variation_labels_for_page(str(page["texto_original"]))
    parsed: list[ProductOccurrence] = []
    for position, (line_index, match) in enumerate(code_positions):
        next_index = code_positions[position + 1][0] if position + 1 < len(code_positions) else corrections_index
        block = lines[line_index:next_index]
        code_line = lines[line_index]
        code = match.group(1)
        prefix = code.split("-", 1)[0]
        trailing = code_line[match.end():].strip(" ·|\t")
        block_after_code = [trailing] if trailing else []
        block_after_code.extend(block[1:])

        dimensions_original, dimension_values, unit = _extract_dimensions(block_after_code)
        # O título pode estar na mesma linha do código (OCR/página 5) ou logo após o código (páginas 2 e 3).
        pre_dimension: list[str] = []
        for candidate in block_after_code:
            dimension_match = _DIMENSION_RE.search(candidate) or _SEAT_HEIGHT_RE.search(candidate)
            if dimension_match:
                prefix_text = candidate[:dimension_match.start()].strip(" ·|\t")
                if prefix_text:
                    pre_dimension.append(prefix_text)
                break
            pre_dimension.append(candidate)

        explicit_name: str | None = None
        for candidate in pre_dimension:
            candidate = _clean_line(candidate)
            if _is_heading(candidate):
                explicit_name = candidate
                break

        # Na página 4, o título vem antes da linha do código, junto à descrição do produto.
        if explicit_name is None and "·" in code_line and dimensions_original:
            for previous in reversed(lines[:line_index]):
                if _is_heading(previous):
                    explicit_name = _clean_line(previous)
                    break

        name_evidence_id = int(page["evidencia_id"])
        if explicit_name:
            product_name = explicit_name
            family_names[prefix] = (product_name, name_evidence_id)
        elif prefix in family_names:
            product_name, name_evidence_id = family_names[prefix]
        else:
            product_name = None

        # Descrições são preservadas na ocorrência, sem substituir a redação do fornecedor.
        description_lines = [
            _clean_line(item) for item in pre_dimension
            if item and item != explicit_name and (";" in item or re.search(r"encosto|estrutura|tampo|assento|modular|p[eé]s em", item, re.IGNORECASE))
        ]
        if not description_lines and explicit_name and "·" in code_line and dimensions_original:
            # Para layouts em que a descrição está entre o título e o código.
            previous_heading_index = None
            for idx in range(line_index - 1, -1, -1):
                if _clean_line(lines[idx]) == explicit_name:
                    previous_heading_index = idx
                    break
            if previous_heading_index is not None:
                for prior in lines[previous_heading_index + 1:line_index]:
                    if (prior and not _CODE_RE.search(prior) and not _DIMENSION_RE.search(prior)
                            and not _MONEY_RE.search(prior) and ";" in prior):
                        description_lines.append(prior)

        # O cabeçalho de grades só vale até o próximo cabeçalho comercial.
        # A página 5, por exemplo, tem uma tabela de grades (Juçara) e outra
        # de acabamentos (Calcário) na mesma página.
        preceding_lines = lines[:line_index + 1]
        last_grade_header = max(
            (idx for idx, value in enumerate(preceding_lines) if _GRADE_RE.search(value) and (
                len(re.findall(r"Grade\s*[1-4]", value, re.IGNORECASE)) >= 2
                or value.casefold().strip().startswith("grade")
                or "couro" in value.casefold()
            )),
            default=-1,
        )
        last_finish_header = max(
            (idx for idx, value in enumerate(preceding_lines) if re.search(r"\bacabamento\b", value, re.IGNORECASE)),
            default=-1,
        )
        active_grade_labels = grade_labels if last_grade_header > last_finish_header else []
        if active_grade_labels:
            variation_labels: list[str | None] = list(active_grade_labels)
        else:
            variation_labels = []
            # Opções podem aparecer na mesma linha do código depois das dimensões (OCR).
            if dimensions_original:
                dim_line_index = next(
                    (idx for idx, item in enumerate(block_after_code) if _DIMENSION_RE.search(item) or _SEAT_HEIGHT_RE.search(item)),
                    None,
                )
                if dim_line_index is not None:
                    dim_line = block_after_code[dim_line_index]
                    dim_match = _DIMENSION_RE.search(dim_line) or _SEAT_HEIGHT_RE.search(dim_line)
                    if dim_match:
                        suffix = dim_line[dim_match.end():].strip()
                        inline_option = _option_from_line(suffix)
                        if inline_option:
                            variation_labels.append(inline_option)
                    for option_line in block_after_code[dim_line_index + 1:]:
                        option = _option_from_line(option_line)
                        if option and option not in variation_labels:
                            variation_labels.append(option)
            else:
                for option_line in block_after_code:
                    option = _option_from_line(option_line)
                    if option and option not in variation_labels:
                        variation_labels.append(option)

        # Rejeita cabeçalhos com códigos de rodapé ou referências sem dados mínimos.
        if not product_name:
            # Não inventa nome; o produto será mantido como pendência para revisão posterior.
            product_name = None

        if dimensions_original and unit is None:
            page_text_lower = str(page["texto_original"]).casefold()
            if re.search(r"medidas?[^\n]{0,30}\bcm\b|\bcm\b", page_text_lower):
                unit = "cm"
            elif re.search(r"medidas?[^\n]{0,30}\bmm\b|\bmm\b", page_text_lower):
                unit = "mm"

        parsed.append(ProductOccurrence(
            code=code,
            name=product_name,
            name_original=explicit_name,
            page_id=int(page["pagina_id"]),
            page_number=int(page["numero_pagina"]),
            evidence_id=int(page["evidencia_id"]),
            name_evidence_id=name_evidence_id if product_name else int(page["evidencia_id"]),
            dimensions_original=dimensions_original,
            unit_original=unit,
            descriptions_original="\n".join(dict.fromkeys(description_lines)) or None,
            variations=tuple(variation_labels or [None]),
            source_text="\n".join(block),
        ))
    return parsed


class ProductInterpreter:
    """Identifica produtos, ocorrências, dimensões e opções de variação do recebimento."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = Path(database_path).resolve() if database_path else DEFAULT_DATABASE_PATH

    def interpret_receipt(self, documento_id: int) -> ProductInterpretationResult:
        if documento_id <= 0:
            raise ValueError("documento_id deve ser um inteiro positivo")
        if not self.database_path.is_file():
            raise FileNotFoundError(f"Banco SQLite nao encontrado: {self.database_path}")

        # Garante que fornecedor e tabela estejam interpretados antes dos produtos.
        CommercialInterpreter(self.database_path).interpret_receipt(documento_id)

        file_results: list[InterpretedProductFile] = []
        with database_connection(self.database_path) as connection:
            files = connection.execute(
                """SELECT af.arquivo_id, af.fornecedor_id, t.tabela_id
                   FROM arquivos_fornecedores af
                   JOIN tabelas_precos t
                     ON t.documento_id = af.documento_id AND t.fornecedor_id = af.fornecedor_id
                   JOIN dados_interpretados di
                     ON di.entidade_destino = 'tabela'
                    AND di.entidade_destino_id = t.tabela_id
                    AND di.campo_destino = 'numero_tabela_original'
                   JOIN interpretacoes_evidencias ie ON ie.interpretacao_id = di.interpretacao_id
                   JOIN evidencias_extracao e ON e.evidencia_id = ie.evidencia_id
                   JOIN paginas_documento p ON p.pagina_id = e.pagina_id
                   WHERE af.documento_id = ?
                     AND p.arquivo_id = af.arquivo_id
                     AND af.arquivo_id IN (
                         SELECT arquivo_id FROM arquivos_documento
                         WHERE documento_id = ? AND status_arquivo = 'ativo'
                     )
                   GROUP BY af.arquivo_id, af.fornecedor_id, t.tabela_id
                   ORDER BY af.arquivo_id""",
                (documento_id, documento_id),
            ).fetchall()
            if not files:
                raise ProductInterpretationError("Nenhum arquivo do recebimento possui fornecedor e tabela identificados.")

            for file_row in files:
                arquivo_id = int(file_row["arquivo_id"])
                fornecedor_id = int(file_row["fornecedor_id"])
                tabela_id = int(file_row["tabela_id"])
                pages = connection.execute(
                    """SELECT p.pagina_id, p.numero_pagina, e.evidencia_id,
                              e.texto_original, e.coordenadas, e.metodo_extracao, e.execucao_id
                       FROM paginas_documento p
                       JOIN evidencias_extracao e ON e.pagina_id = p.pagina_id
                       JOIN arquivos_documento a ON a.arquivo_id = p.arquivo_id
                       WHERE p.arquivo_id = ?
                         AND e.execucao_id = (
                             SELECT MAX(e2.execucao_id)
                             FROM evidencias_extracao e2
                             JOIN paginas_documento p2 ON p2.pagina_id = e2.pagina_id
                             WHERE p2.arquivo_id = ?
                         )
                         AND e.texto_original <> ''
                       ORDER BY p.numero_pagina, e.evidencia_id""",
                    (arquivo_id, arquivo_id),
                ).fetchall()
                family_names: dict[str, tuple[str, int]] = {}
                occurrences: list[ProductOccurrence] = []
                for page in pages:
                    occurrences.extend(_parse_page_occurrences(page, family_names))
                if not occurrences:
                    raise ProductInterpretationError(
                        f"Nenhum produto com codigo reconhecivel foi identificado no arquivo {arquivo_id}."
                    )

                product_ids: dict[str, int] = {}
                product_table_ids: dict[str, int] = {}
                variation_ids: dict[tuple[str, str | None], int] = {}
                expected_variations: dict[str, set[str | None]] = {}
                for item in occurrences:
                    expected_variations.setdefault(item.code, set()).update(item.variations)
                for occurrence_order, item in enumerate(occurrences, start=1):
                    product_id = self._get_or_create_product(connection, fornecedor_id, item.code, item.name)
                    product_table_id = self._get_or_create_product_table(connection, product_id, tabela_id)
                    occurrence_id = self._get_or_create_occurrence(connection, product_table_id, item)
                    product_ids[item.code] = product_id
                    product_table_ids[item.code] = product_table_id
                    self._save_interpretation(
                        connection, entity="produto", entity_id=product_id,
                        field="codigo_produto_original", original=item.code,
                        interpreted=item.code, evidence_id=item.evidence_id,
                    )
                    if item.name:
                        self._save_interpretation(
                            connection, entity="produto", entity_id=product_id,
                            field="nome_interpretado", original=item.name_original,
                            interpreted=item.name, evidence_id=item.name_evidence_id,
                        )
                    if item.dimensions_original:
                        dimension_id = self._get_or_create_dimension(
                            connection, product_table_id, item.dimensions_original,
                            item.unit_original, item.page_id, item.evidence_id,
                        )
                        self._save_interpretation(
                            connection, entity="dimensao", entity_id=dimension_id,
                            field="dimensoes_original", original=item.dimensions_original,
                            interpreted=item.dimensions_original, evidence_id=item.evidence_id,
                        )
                    for label in item.variations:
                        variation_id = self._get_or_create_variation(connection, product_table_id, label)
                        variation_ids[(item.code, label)] = variation_id
                        if label is not None:
                            self._get_or_create_attribute(connection, variation_id, label)
                            self._save_interpretation(
                                connection, entity="variacao", entity_id=variation_id,
                                field="identificador_variacao", original=label,
                                interpreted=label, evidence_id=item.evidence_id,
                            )

                # Variações antigas, geradas por uma leitura anterior incorreta,
                # não são apagadas: ficam rejeitadas quando ainda não passaram por
                # validação humana. A evidência bruta continua preservada.
                for code, product_table_id in product_table_ids.items():
                    self._reject_stale_unreviewed_variations(
                        connection, product_table_id, expected_variations.get(code, set())
                    )

                file_results.append(InterpretedProductFile(
                    arquivo_id=arquivo_id,
                    fornecedor_id=fornecedor_id,
                    tabela_id=tabela_id,
                    quantidade_produtos=len(product_ids),
                    quantidade_variacoes=len(variation_ids),
                    quantidade_ocorrencias=len(occurrences),
                ))

            return ProductInterpretationResult(documento_id, tuple(file_results), "produtos_interpretados")

    @staticmethod
    def _get_or_create_product(connection: sqlite3.Connection, supplier_id: int, code: str, name: str | None) -> int:
        row = connection.execute(
            "SELECT produto_id, nome_interpretado FROM produtos WHERE fornecedor_id = ? AND codigo_produto_original = ?",
            (supplier_id, code),
        ).fetchone()
        if row:
            product_id = int(row["produto_id"])
            if name and row["nome_interpretado"] != name:
                status_row = connection.execute(
                    "SELECT status_identificacao FROM produtos WHERE produto_id = ?", (product_id,)
                ).fetchone()
                # Corrige somente identificação automática ainda não revisada.
                # Cadastros confirmados nunca são sobrescritos pelo reprocessamento.
                if status_row and status_row["status_identificacao"] == "pendente":
                    connection.execute(
                        "UPDATE produtos SET nome_interpretado = ? WHERE produto_id = ?",
                        (name, product_id),
                    )
            return product_id
        cursor = connection.execute(
            "INSERT INTO produtos (fornecedor_id, codigo_produto_original, nome_interpretado, status_identificacao) VALUES (?, ?, ?, 'pendente')",
            (supplier_id, code, name),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _get_or_create_product_table(connection: sqlite3.Connection, product_id: int, table_id: int) -> int:
        row = connection.execute(
            "SELECT produto_tabela_id FROM produtos_tabela WHERE produto_id = ? AND tabela_id = ?",
            (product_id, table_id),
        ).fetchone()
        if row:
            return int(row["produto_tabela_id"])
        cursor = connection.execute(
            "INSERT INTO produtos_tabela (produto_id, tabela_id, status_validacao) VALUES (?, ?, 'nao_validado')",
            (product_id, table_id),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _get_or_create_occurrence(
        connection: sqlite3.Connection, product_table_id: int, item: ProductOccurrence
    ) -> int:
        rows = connection.execute(
            """SELECT ocorrencia_id, texto_linha_original FROM ocorrencias_produto_tabela
               WHERE produto_tabela_id = ? AND pagina_id = ? AND codigo_original = ?
               ORDER BY ocorrencia_id""",
            (product_table_id, item.page_id, item.code),
        ).fetchall()
        exact = next((row for row in rows if row["texto_linha_original"] == item.source_text), None)
        if exact:
            return int(exact["ocorrencia_id"])
        if len(rows) == 1:
            occurrence_id = int(rows[0]["ocorrencia_id"])
            connection.execute(
                """UPDATE ocorrencias_produto_tabela
                   SET nome_original = ?, descricao_original = ?, texto_linha_original = ?
                   WHERE ocorrencia_id = ?""",
                (item.name_original, item.descriptions_original, item.source_text, occurrence_id),
            )
            return occurrence_id
        cursor = connection.execute(
            """INSERT INTO ocorrencias_produto_tabela
               (produto_tabela_id, pagina_id, nome_original, codigo_original,
                descricao_original, texto_linha_original, coordenadas, ordem_na_pagina)
               VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)""",
            (product_table_id, item.page_id, item.name_original, item.code,
             item.descriptions_original, item.source_text),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _get_or_create_dimension(
        connection: sqlite3.Connection, product_table_id: int, original: str, unit_hint: str | None,
        page_id: int, evidence_id: int,
    ) -> int:
        row = connection.execute(
            "SELECT dimensao_id FROM dimensoes WHERE produto_tabela_id = ? AND variacao_id IS NULL AND dimensoes_original = ?",
            (product_table_id, original),
        ).fetchone()
        if row:
            return int(row["dimensao_id"])
        # Reinterpreta a forma original para preencher somente componentes comprovados.
        page = connection.execute(
            "SELECT texto_original FROM evidencias_extracao WHERE evidencia_id = ?", (evidence_id,)
        ).fetchone()
        lines = str(page["texto_original"]).splitlines() if page else []
        raw_line = next((line for line in lines if original in line), original)
        _, values, unit = _extract_dimensions([raw_line])
        unit = unit or unit_hint
        columns = ["largura", "profundidade", "altura", "diametro", "comprimento", "espessura", "altura_assento"]
        selected = {key: values[key] for key in columns if key in values}
        column_sql = ", ".join(selected)
        placeholder_sql = ", ".join("?" for _ in selected)
        if selected:
            sql = (
                "INSERT INTO dimensoes (produto_tabela_id, dimensoes_original, unidade_original, status_dimensoes, "
                f"{column_sql}) VALUES (?, ?, ?, 'informado', {placeholder_sql})"
            )
            params = (product_table_id, original, unit, *selected.values())
        else:
            sql = "INSERT INTO dimensoes (produto_tabela_id, dimensoes_original, status_dimensoes) VALUES (?, ?, 'informado')"
            params = (product_table_id, original)
        cursor = connection.execute(sql, params)
        return int(cursor.lastrowid)

    @staticmethod
    def _reject_stale_unreviewed_variations(
        connection: sqlite3.Connection, product_table_id: int, expected_labels: set[str | None]
    ) -> None:
        rows = connection.execute(
            "SELECT variacao_id, identificador_variacao, status_validacao FROM variacoes_produto WHERE produto_tabela_id = ?",
            (product_table_id,),
        ).fetchall()
        for row in rows:
            if row["identificador_variacao"] not in expected_labels and row["status_validacao"] == "nao_validado":
                connection.execute(
                    "UPDATE variacoes_produto SET status_validacao = 'rejeitado' WHERE variacao_id = ?",
                    (int(row["variacao_id"]),),
                )

    @staticmethod
    def _get_or_create_variation(connection: sqlite3.Connection, product_table_id: int, label: str | None) -> int:
        row = connection.execute(
            "SELECT variacao_id FROM variacoes_produto WHERE produto_tabela_id = ? AND identificador_variacao IS ? ORDER BY variacao_id LIMIT 1",
            (product_table_id, label),
        ).fetchone()
        if row:
            return int(row["variacao_id"])
        cursor = connection.execute(
            "INSERT INTO variacoes_produto (produto_tabela_id, identificador_variacao, status_validacao) VALUES (?, ?, 'nao_validado')",
            (product_table_id, label),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _get_or_create_attribute(connection: sqlite3.Connection, variation_id: int, label: str) -> None:
        row = connection.execute(
            "SELECT atributo_id FROM atributos_variacao WHERE variacao_id = ? AND nome_original = ? AND valor_interpretado = ? LIMIT 1",
            (variation_id, label, label),
        ).fetchone()
        if not row:
            connection.execute(
                "INSERT INTO atributos_variacao (variacao_id, nome_original, tipo_interpretado, funcao, valor_interpretado) VALUES (?, ?, 'opcao_comercial', NULL, ?)",
                (variation_id, label, label),
            )

    @staticmethod
    def _save_interpretation(
        connection: sqlite3.Connection, *, entity: str, entity_id: int,
        field: str, original: str | None, interpreted: str | None, evidence_id: int,
    ) -> None:
        evidence = connection.execute(
            "SELECT execucao_id FROM evidencias_extracao WHERE evidencia_id = ?", (evidence_id,)
        ).fetchone()
        if evidence is None:
            raise ProductInterpretationError(f"Evidencia {evidence_id} nao encontrada.")
        row = connection.execute(
            """SELECT interpretacao_id FROM dados_interpretados
               WHERE execucao_id = ? AND entidade_destino = ? AND entidade_destino_id = ?
                 AND campo_destino = ? AND valor_original IS ? AND valor_interpretado IS ?
               ORDER BY interpretacao_id LIMIT 1""",
            (int(evidence["execucao_id"]), entity, entity_id, field, original, interpreted),
        ).fetchone()
        if row:
            interpretation_id = int(row["interpretacao_id"])
        else:
            cursor = connection.execute(
                """INSERT INTO dados_interpretados
                   (entidade_destino, entidade_destino_id, campo_destino, valor_original,
                    valor_interpretado, status_interpretacao, execucao_id)
                   VALUES (?, ?, ?, ?, ?, 'interpretado', ?)""",
                (entity, entity_id, field, original, interpreted, int(evidence["execucao_id"])),
            )
            interpretation_id = int(cursor.lastrowid)
        connection.execute(
            "INSERT INTO interpretacoes_evidencias (interpretacao_id, evidencia_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (interpretation_id, evidence_id),
        )
