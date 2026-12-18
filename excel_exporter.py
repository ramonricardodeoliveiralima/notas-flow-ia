"""Exporta dados comerciais em formato tabular amigável a Excel e Power Query."""
from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

from database.connection import DEFAULT_DATABASE_PATH, database_connection


# As primeiras 34 colunas seguem o modelo de saída fornecido pelo usuário.
HEADERS = [
    "fornecedor", "numero_tabela", "vigencia_inicio", "tabela_substituida", "moeda",
    "unidade_preco", "ipi_percentual", "ipi_observacao", "entrega_base", "frete_outras_cidades",
    "prazo_producao", "pagamento", "desconto_avista_percentual", "tecido_cliente_regra",
    "medidas_unidade", "ordem_medidas", "tolerancia_medidas_cm", "regra_vigencia",
    "observacao_precos", "arquivo_origem", "categoria", "codigo_produto", "produto",
    "configuracao", "medidas", "variacao_comercial", "preco", "status_preco",
    "observacoes_produto", "correcao_aplicada", "vigencia_variacao_inicio",
    "vigencia_variacao_fim", "pagina_origem", "status_validacao",
    # Campos adicionais preservam o código PF e a rastreabilidade do processo.
    "codigo_pf", "recebimento_id", "id_variacao", "id_preco", "metodo_extracao",
    "confianca_ocr", "coordenadas_origem", "texto_origem", "composicao_variacao",
    "condicoes_adicionais", "status_condicoes_adicionais",
]

CONFIG_RE = re.compile(
    r"(?i)\b(?:\d+\s+lugares?\s+com\s+chaise|\d+\s+lugares?|"
    r"\u00fanica|unica|com\s+bra\u00e7os|sem\s+bra\u00e7os|"
    r"m[o\u00f3]dulo(?:\s+de)?\s+(?:canto|central|chaise)|"
    r"pufe\s+do\s+m[o\u00f3]dulo|redondo\s+(?:\u00f8|di\u00e2metro\s*)?\s*\d+(?:[.,]\d+)?|"
    r"assento\s+a\s*\d+\s*(?:cm|mm))\b"
)
DIMENSION_RE = re.compile(r"\d+(?:[.,]\d+)?\s*[x\u00d7]\s*\d+(?:[.,]\d+)?", re.I)
MONEY_RE = re.compile(r"(?:R\$\s*)?\d{1,3}(?:\.\d{3})*(?:,\d{2})")
CATEGORY_NAMES = (
    "Estofados", "Mesas", "Cadeiras", "Banquetas", "Aparadores", "Lan\u00e7amentos",
)


class ExportNotReadyError(RuntimeError):
    """Indica dados pendentes ou ausentes para uma exportação segura."""


def _safe_name(value: str) -> str:
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch))
    return re.sub(r"[^A-Za-z0-9_-]+", "_", folded).strip("_") or "fornecedor"


def _safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).casefold()
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _as_date(value: str | None):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        try:
            return datetime.strptime(str(value), "%d/%m/%Y").date()
        except ValueError:
            return value


def _json_dict(value: str | None) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _number(value):
    if value is None:
        return None
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _general_metadata(conditions: list[dict]) -> tuple[dict, dict[str, str]]:
    relevant = [item for item in conditions if item["escopo"] in {"documento", "tabela"}]
    by_type: dict[str, list[dict]] = {}
    for item in relevant:
        by_type.setdefault(item["tipo_condicao"], []).append(item)

    def first(kind: str) -> dict:
        return by_type.get(kind, [{}])[0]

    price_meta = _json_dict(first("preco_impostos_moeda").get("interpretacao"))
    delivery_meta = _json_dict(first("entrega_frete").get("interpretacao"))
    payment_meta = _json_dict(first("pagamento_desconto").get("interpretacao"))
    measures_meta = _json_dict(first("padrao_medidas").get("interpretacao"))
    validity_meta = _json_dict(first("validade_precos").get("interpretacao"))
    price_text = str(first("preco_impostos_moeda").get("texto_original") or "")
    delivery_text = str(first("entrega_frete").get("texto_original") or "")
    payment_text = str(first("pagamento_desconto").get("texto_original") or "")
    measures_text = str(first("padrao_medidas").get("texto_original") or "")
    validity_text = str(first("validade_precos").get("texto_original") or "")
    fabric_text = str(first("material_fornecido_pelo_cliente").get("texto_original") or "")
    production_text = str(first("prazo_producao").get("texto_original") or "")

    ipi_percent = _number(price_meta.get("ipi_percentual"))
    if ipi_percent is None:
        m = re.search(r"IPI\s+de\s+(\d+(?:[,.]\d+)?)\s*%", price_text, re.I)
        ipi_percent = _number(m.group(1)) if m else None
    ipi_observation = None
    if ipi_percent is not None:
        moment = price_meta.get("ipi_momento_cobranca")
        moment_display = "na nota fiscal" if moment == "nota_fiscal" else str(moment or "")
        inclusion = "incluído" if price_meta.get("ipi_incluso") else "sem IPI"
        ipi_observation = f"Preço {inclusion}; {ipi_percent:g}% destacado {moment_display}".strip()

    payment = payment_text
    payment = re.sub(r"(?is)^\s*pagamento\s*:\s*", "", payment)
    payment = re.sub(r"(?is)\.?\s*desconto\s+de\s+\d+(?:[,.]\d+)?\s*%.*$", "", payment).strip(" .") or None
    measures_order = measures_meta.get("ordem")
    measures_order = measures_order.replace("_", " × ") if measures_order else None
    tolerance = measures_meta.get("tolerancia_cm")
    if tolerance is None:
        m = re.search(r"(?:at\u00e9|tol\.?\s*)\s*(\d+(?:[,.]\d+)?)\s*cm", measures_text, re.I)
        tolerance = _number(m.group(1)) if m else None
    validity_rule = validity_meta.get("regra_vigencia")
    validity_rule = ("Vale a tabela vigente na data do pedido"
                     if validity_rule == "tabela_vigente_na_data_do_pedido"
                     else validity_rule.replace("_", " ") if validity_rule else None)
    observation = None
    m = re.search(r"(?i)(pre\u00e7os?\s+sujeitos?\s+a[^.]+\.)", validity_text)
    if m:
        observation = m.group(1).strip()
    elif validity_text:
        observation = validity_text.strip()
    fabric_text = re.sub(r"(?is)^\s*tecido\s+do\s+cliente\s*\(COM\)\s*:\s*", "", fabric_text).strip() or None
    production_match = re.search(r"(?i)(\d+\s+dias?\s+\u00fa?teis[^.]*)", production_text)
    production = production_match.group(1).strip() if production_match else production_text.strip() or None

    metadata = {
        "moeda": price_meta.get("moeda"),
        "unidade_preco": price_meta.get("unidade_comercial"),
        "ipi_percentual": ipi_percent,
        "ipi_observacao": ipi_observation,
        "entrega_base": delivery_meta.get("local_entrega"),
        "frete_outras_cidades": "Cotado à parte" if delivery_meta.get("frete_outras_localidades") == "cotado_a_parte" else delivery_meta.get("frete_outras_localidades"),
        "prazo_producao": production,
        "pagamento": payment,
        "desconto_avista_percentual": _number(payment_meta.get("desconto_a_vista_percentual")),
        "tecido_cliente_regra": fabric_text,
        "medidas_unidade": measures_meta.get("unidade"),
        "ordem_medidas": measures_order,
        "tolerancia_medidas_cm": tolerance,
        "regra_vigencia": validity_rule,
        "observacao_precos": observation,
    }
    grades: dict[str, str] = {}
    for item in by_type.get("composicao_grade", []):
        data = _json_dict(item.get("interpretacao"))
        label, composition = data.get("categoria_comercial"), data.get("composicao_original")
        if label and composition:
            grades[str(label).casefold()] = str(composition)
    return metadata, grades


def _configuration(name: str | None, source_text: str | None, product_code: str | None) -> str | None:
    text = source_text or ""
    if product_code and product_code in text:
        text = text[text.find(product_code) + len(product_code):]
    cut_positions = [m.start() for pattern in (DIMENSION_RE, MONEY_RE)
                     if (m := pattern.search(text))]
    if cut_positions:
        text = text[:min(cut_positions)]
    match = CONFIG_RE.search(text)
    if match:
        return re.sub(r"\s+", " ", match.group(0)).strip()
    match = CONFIG_RE.search(name or "")
    return re.sub(r"\s+", " ", match.group(0)).strip() if match else None


def _clean_product_name(name: str | None) -> str | None:
    if not name:
        return None
    cleaned = CONFIG_RE.sub("", name)
    return re.sub(r"\s+", " ", cleaned).strip(" -,") or name


def _category(page_text: str | None, product_code: str | None) -> str | None:
    if not page_text or not product_code or product_code not in page_text:
        return None
    before = page_text[:page_text.find(product_code)].casefold()
    found = [(before.rfind(label.casefold()), label) for label in CATEGORY_NAMES]
    found = [(position, label) for position, label in found if position >= 0]
    return max(found, default=(-1, None))[1]


def _conditions(conn, document_id: int, supplier_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT cc.condicao_id,cc.tipo_condicao,cc.escopo,cc.texto_original,cc.interpretacao,
                  cc.status_validacao,cc.tabela_id,cc.variacao_id,cc.preco_id
           FROM condicoes_comerciais cc
           WHERE cc.documento_id=? AND (
              (cc.escopo IN ('documento','tabela') AND
               (cc.escopo='documento' OR cc.tabela_id IN
                (SELECT tabela_id FROM tabelas_precos WHERE documento_id=? AND fornecedor_id=?)))
              OR cc.preco_id IN (SELECT p.preco_id FROM precos p JOIN variacoes_produto v USING(variacao_id)
                 JOIN produtos_tabela pt USING(produto_tabela_id) JOIN tabelas_precos t USING(tabela_id)
                 WHERE t.documento_id=? AND t.fornecedor_id=?)
              OR cc.variacao_id IN (SELECT v.variacao_id FROM variacoes_produto v JOIN produtos_tabela pt USING(produto_tabela_id)
                 JOIN tabelas_precos t USING(tabela_id) WHERE t.documento_id=? AND t.fornecedor_id=?))
           ORDER BY cc.condicao_id""",
        (document_id, document_id, supplier_id, document_id, supplier_id, document_id, supplier_id),
    ).fetchall()
    return [dict(row) for row in rows]


def _prices(conn, document_id: int, supplier_id: int, *, include_pending: bool = False) -> dict[int, list[dict]]:
    validation_filter = "IN ('validado','corrigido')" if not include_pending else "<>'rejeitado'"
    variation_filter = "IN ('validado','corrigido')" if not include_pending else "<>'rejeitado'"
    rows = conn.execute(
        f"""SELECT p.preco_id,p.variacao_id,p.valor,p.moeda,p.status_preco,p.tipo_preco,
                  p.unidade_comercial_original,p.quantidade_comercial,p.vigencia_inicio,
                  p.vigencia_fim,p.vigencia_inicio_original,p.vigencia_fim_original,
                  p.texto_original,p.status_validacao
           FROM precos p JOIN variacoes_produto v USING(variacao_id)
           JOIN produtos_tabela pt USING(produto_tabela_id) JOIN tabelas_precos t USING(tabela_id)
           WHERE t.documento_id=? AND t.fornecedor_id=?
             AND v.status_validacao {variation_filter}
             AND p.status_validacao {validation_filter}
           ORDER BY p.variacao_id,p.vigencia_inicio,p.preco_id""",
        (document_id, supplier_id),
    ).fetchall()
    grouped: dict[int, list[dict]] = {}
    for row in rows:
        grouped.setdefault(int(row["variacao_id"]), []).append(dict(row))
    return grouped


def _price_labels(price: dict | None, linked_conditions: list[dict], anomaly_ids: set[int]) -> tuple[str, str]:
    if price is None:
        return "Não informado", "Requer revisão"
    price_id = int(price["preco_id"])
    kind = str(price.get("status_preco") or "")
    validation = str(price.get("status_validacao") or "")
    temporal = bool(price.get("preco_vigencia_inicio") or price.get("preco_vigencia_fim")
                    or price.get("tipo_preco") == "promocional")
    if price_id in anomaly_ids:
        return "Valor atípico", "Requer revisão"
    if kind == "sob_consulta":
        return "Sob consulta", "Requer revisão"
    if kind == "nao_informado":
        return "Não informado", "Requer revisão"
    if temporal:
        return "Regra temporal", "Requer revisão"
    if validation == "rejeitado":
        return "Rejeitado", "Rejeitado"
    if validation == "corrigido" or any(c["tipo_condicao"] == "correcao_preco_fornecedor" for c in linked_conditions):
        return "Corrigido por nota da edição", "Validado" if validation == "corrigido" else "Requer revisão"
    if validation == "validado":
        return "Extraído", "Validado"
    return "Extraído", "Extraído; conferir"


class ExportNotReadyError(RuntimeError):
    """Indica dados pendentes ou ausentes para uma exportação segura."""


def export_receipt(
    document_id: int,
    supplier_id: int,
    *,
    database_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    allow_pending: bool = False,
) -> tuple[Path, int]:
    db_path = Path(database_path or DEFAULT_DATABASE_PATH).resolve()
    destination_dir = Path(output_dir) if output_dir else db_path.parent.parent / "outputs" / ("previews" if allow_pending else "exports")
    destination_dir.mkdir(parents=True, exist_ok=True)
    with database_connection(db_path) as conn:
        receipt = conn.execute(
            """SELECT d.codigo_pf,d.data_recebimento,f.razao_social,f.nome_fantasia,f.cnpj,f.status_cadastro
               FROM documentos d JOIN fornecedores_documento fd ON fd.documento_id=d.documento_id
               JOIN fornecedores f ON f.fornecedor_id=fd.fornecedor_id
               WHERE d.documento_id=? AND f.fornecedor_id=?""",
            (document_id, supplier_id),
        ).fetchone()
        if receipt is None:
            raise ExportNotReadyError("Fornecedor não está associado a este recebimento.")

        pending_review = conn.execute(
            """SELECT COUNT(*) FROM dados_interpretados di
               JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               WHERE ex.documento_id=?
                 AND di.status_interpretacao IN ('interpretado','ambiguo','pendente_validacao')""",
            (document_id,),
        ).fetchone()[0]
        pending_supplier = int(receipt["status_cadastro"] != "confirmado")
        pending_tables = conn.execute(
            """SELECT COUNT(*) FROM tabelas_precos WHERE documento_id=? AND fornecedor_id=?
               AND status_validacao NOT IN ('validado','corrigido')""", (document_id, supplier_id),
        ).fetchone()[0]
        pending_product_names = conn.execute(
            """SELECT COUNT(DISTINCT p.produto_id) FROM produtos p
               JOIN produtos_tabela pt USING(produto_id) JOIN tabelas_precos t USING(tabela_id)
               WHERE t.documento_id=? AND t.fornecedor_id=? AND p.status_identificacao<>'confirmado'""",
            (document_id, supplier_id),
        ).fetchone()[0]
        pending_variations = conn.execute(
            """SELECT COUNT(*) FROM variacoes_produto v JOIN produtos_tabela pt USING(produto_tabela_id)
               JOIN tabelas_precos t USING(tabela_id) WHERE t.documento_id=? AND t.fornecedor_id=?
                 AND v.status_validacao NOT IN ('validado','corrigido','rejeitado')""",
            (document_id, supplier_id),
        ).fetchone()[0]
        pending_prices = conn.execute(
            """SELECT COUNT(*) FROM precos p JOIN variacoes_produto v USING(variacao_id)
               JOIN produtos_tabela pt USING(produto_tabela_id) JOIN tabelas_precos t USING(tabela_id)
               WHERE t.documento_id=? AND t.fornecedor_id=?
                 AND v.status_validacao IN ('validado','corrigido')
                 AND p.status_validacao NOT IN ('validado','corrigido','rejeitado')""",
            (document_id, supplier_id),
        ).fetchone()[0]
        pending_conditions = conn.execute(
            """SELECT COUNT(*) FROM condicoes_comerciais cc WHERE cc.documento_id=?
               AND cc.status_validacao NOT IN ('validado','corrigido','rejeitado')
               AND (cc.escopo='documento' OR (cc.escopo='tabela' AND cc.tabela_id IN
                    (SELECT tabela_id FROM tabelas_precos WHERE documento_id=? AND fornecedor_id=?)))""",
            (document_id, document_id, supplier_id),
        ).fetchone()[0]
        pending_associations = conn.execute(
            """SELECT COUNT(*) FROM produtos_tabela pt JOIN tabelas_precos t USING(tabela_id)
               WHERE t.documento_id=? AND t.fornecedor_id=?
                 AND pt.status_validacao NOT IN ('validado','corrigido','rejeitado')""",
            (document_id, supplier_id),
        ).fetchone()[0]
        if not allow_pending and (pending_supplier or pending_review or pending_tables or pending_product_names
                                  or pending_associations or pending_variations or pending_prices or pending_conditions):
            raise ExportNotReadyError(
                "A revisão ainda tem pendências: "
                f"{pending_supplier} fornecedores, {pending_review} campos, {pending_tables} tabelas, "
                f"{pending_product_names} produtos, {pending_associations} associações, "
                f"{pending_variations} variações, {pending_prices} preços e {pending_conditions} condições gerais."
            )

        condition_rows = _conditions(conn, document_id, supplier_id)
        general = [c for c in condition_rows if c["escopo"] in {"documento", "tabela"}]
        metadata, grade_compositions = _general_metadata(general)
        by_price: dict[int, list[dict]] = {}
        by_variation: dict[int, list[dict]] = {}
        for item in condition_rows:
            if item["preco_id"] is not None:
                by_price.setdefault(int(item["preco_id"]), []).append(item)
            if item["variacao_id"] is not None:
                by_variation.setdefault(int(item["variacao_id"]), []).append(item)

        price_map = _prices(conn, document_id, supplier_id, include_pending=allow_pending)
        anomaly_descriptions = [str(row[0]) for row in conn.execute(
            """SELECT al.descricao FROM alertas_extracao al
               LEFT JOIN evidencias_extracao ev ON ev.evidencia_id=al.evidencia_id
               LEFT JOIN paginas_documento pg ON pg.pagina_id=ev.pagina_id
               LEFT JOIN arquivos_documento a ON a.arquivo_id=pg.arquivo_id
               WHERE al.tipo_alerta='preco_atipico' AND a.documento_id=?""",
            (document_id,),
        ).fetchall()]
        rows = conn.execute(
            """SELECT d.codigo_pf,d.documento_id,f.razao_social,f.nome_fantasia,f.status_cadastro,
                      t.numero_tabela_original,t.vigencia_inicio AS tabela_vigencia_inicio,t.tabela_substituida_id,
                      t2.numero_tabela_original AS tabela_substituida,
                      p.codigo_produto_original,p.nome_interpretado,p.status_identificacao,
                      pt.status_validacao AS status_associacao,pt.descricao_interpretada,
                      v.variacao_id,v.identificador_variacao,v.status_validacao AS status_variacao,
                      pr.preco_id,pr.valor,pr.moeda,pr.status_preco,pr.tipo_preco,
                      pr.unidade_comercial_original,pr.quantidade_comercial,
                      pr.vigencia_inicio AS preco_vigencia_inicio,pr.vigencia_fim AS preco_vigencia_fim,
                      pr.status_validacao AS status_validacao_preco,
                      dim.dimensoes_original,
                      op.nome_original,op.descricao_original,op.texto_linha_original,op.coordenadas,
                      a.nome_original AS arquivo_origem,pg.numero_pagina,
                      ev.metodo_extracao,ev.confianca_ocr,ev.texto_original AS texto_pagina
               FROM documentos d
               JOIN fornecedores_documento fd ON fd.documento_id=d.documento_id
               JOIN fornecedores f ON f.fornecedor_id=fd.fornecedor_id
               JOIN tabelas_precos t ON t.documento_id=d.documento_id AND t.fornecedor_id=f.fornecedor_id
               LEFT JOIN tabelas_precos t2 ON t2.tabela_id=t.tabela_substituida_id
               JOIN produtos_tabela pt ON pt.tabela_id=t.tabela_id
               JOIN produtos p ON p.produto_id=pt.produto_id
               JOIN variacoes_produto v ON v.produto_tabela_id=pt.produto_tabela_id
               LEFT JOIN precos pr ON pr.variacao_id=v.variacao_id
                    AND ((?=1 AND pr.status_validacao<>'rejeitado') OR (?=0 AND pr.status_validacao IN ('validado','corrigido')))
               LEFT JOIN ocorrencias_produto_tabela op ON op.ocorrencia_id=COALESCE(pr.ocorrencia_id,
                    (SELECT MIN(op2.ocorrencia_id) FROM ocorrencias_produto_tabela op2 WHERE op2.produto_tabela_id=pt.produto_tabela_id))
               LEFT JOIN paginas_documento pg ON pg.pagina_id=op.pagina_id
               LEFT JOIN arquivos_documento a ON a.arquivo_id=pg.arquivo_id
               LEFT JOIN evidencias_extracao ev ON ev.evidencia_id=(SELECT MAX(ev2.evidencia_id)
                    FROM evidencias_extracao ev2 WHERE ev2.pagina_id=pg.pagina_id)
               LEFT JOIN dimensoes dim ON dim.dimensao_id=COALESCE(
                    (SELECT d2.dimensao_id FROM dimensoes d2
                     WHERE d2.variacao_id=v.variacao_id ORDER BY d2.dimensao_id LIMIT 1),
                    (SELECT d2.dimensao_id FROM dimensoes d2
                     WHERE d2.produto_tabela_id=pt.produto_tabela_id ORDER BY d2.dimensao_id LIMIT 1))
               WHERE d.documento_id=? AND f.fornecedor_id=?
                 AND ((?=1 AND v.status_validacao<>'rejeitado') OR (?=0 AND v.status_validacao IN ('validado','corrigido')))
               ORDER BY p.codigo_produto_original,v.identificador_variacao,pr.vigencia_inicio,pr.preco_id""",
            (int(allow_pending), int(allow_pending), document_id, supplier_id,
             int(allow_pending), int(allow_pending)),
        ).fetchall()
        if not rows:
            raise ExportNotReadyError("Não há variações revisadas para exportar.")

        anomaly_ids: set[int] = set()
        for row in rows:
            if row["preco_id"] is None:
                continue
            code = str(row["codigo_produto_original"] or "")
            variation = str(row["identificador_variacao"] or "")
            value = float(row["valor"]) if row["valor"] is not None else None
            for description in anomaly_descriptions:
                amount_match = re.search(r"(?i)valor\s+(?:R\$\s*)?([\d.]+,\d{2})", description)
                if not amount_match:
                    continue
                amount = _number(amount_match.group(1).replace(".", "").replace(",", "."))
                normalized_description = _fold(description)
                if (code and code.casefold() in normalized_description
                        and variation and _fold(variation) in normalized_description
                        and amount is not None and value is not None and abs(amount - value) < 0.005):
                    anomaly_ids.add(int(row["preco_id"]))

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Dados_Comerciais"
        sheet.append(HEADERS)
        linked_price_ids: list[int] = []
        output_count = 0
        for row in rows:
            price = dict(row) if row["preco_id"] is not None else None
            price_id = int(row["preco_id"]) if row["preco_id"] is not None else None
            linked_conditions = by_price.get(price_id, []) if price_id is not None else []
            status_price, validation_label = _price_labels(price, linked_conditions, anomaly_ids)
            variation_id = int(row["variacao_id"])
            config = _configuration(row["nome_original"] or row["nome_interpretado"],
                                    row["texto_linha_original"], row["codigo_produto_original"])
            product_name = _clean_product_name(row["nome_interpretado"] or row["nome_original"])
            table_metadata = metadata.copy()
            table_metadata["fornecedor"] = row["nome_fantasia"] or row["razao_social"]
            table_metadata["numero_tabela"] = row["numero_tabela_original"]
            table_metadata["vigencia_inicio"] = _as_date(row["tabela_vigencia_inicio"])
            table_metadata["tabela_substituida"] = row["tabela_substituida"]
            grade = grade_compositions.get(str(row["identificador_variacao"] or "").casefold())
            date_start = _as_date(price.get("preco_vigencia_inicio")) if price is not None else None
            date_end = _as_date(price.get("preco_vigencia_fim")) if price is not None else None
            corrections = [c["texto_original"] for c in linked_conditions
                           if c["tipo_condicao"] in {"correcao_preco_fornecedor", "promocao", "retorno_preco_normal"}]
            extra_conditions = [c for c in condition_rows
                                if (c["escopo"] == "nao_identificado"
                                    or (c["escopo"] == "variacao" and c["variacao_id"] == variation_id))
                                and c["tipo_condicao"] != "composicao_grade"]
            extra_condition_text = [c["texto_original"] for c in extra_conditions
                                    if c["texto_original"] and c["texto_original"] not in corrections]
            if row["preco_id"] is not None:
                linked_price_ids.append(int(row["preco_id"]))
            values = [
                table_metadata["fornecedor"], table_metadata["numero_tabela"], table_metadata["vigencia_inicio"],
                table_metadata["tabela_substituida"], table_metadata["moeda"], table_metadata["unidade_preco"],
                table_metadata["ipi_percentual"], table_metadata["ipi_observacao"], table_metadata["entrega_base"],
                table_metadata["frete_outras_cidades"], table_metadata["prazo_producao"], table_metadata["pagamento"],
                table_metadata["desconto_avista_percentual"], table_metadata["tecido_cliente_regra"],
                table_metadata["medidas_unidade"], table_metadata["ordem_medidas"], table_metadata["tolerancia_medidas_cm"],
                table_metadata["regra_vigencia"], table_metadata["observacao_precos"], row["arquivo_origem"],
                _category(row["texto_pagina"], row["codigo_produto_original"]), row["codigo_produto_original"],
                product_name, config, row["dimensoes_original"], row["identificador_variacao"],
                None if price is None else price.get("valor"), status_price,
                row["descricao_original"], "\n".join(dict.fromkeys(corrections)) or None,
                date_start, date_end, row["numero_pagina"], validation_label,
                row["codigo_pf"], int(row["documento_id"]), variation_id, price_id,
                row["metodo_extracao"], row["confianca_ocr"], row["coordenadas"],
                row["texto_linha_original"], grade,
                "\n".join(dict.fromkeys(extra_condition_text)) or None,
                " | ".join(sorted({c["status_validacao"] for c in extra_conditions})) or None,
            ]
            sheet.append([_safe_cell(value) for value in values])
            output_count += 1

        header_fill = PatternFill("solid", fgColor="17365D")
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        table = Table(displayName="DadosComerciais", ref=sheet.dimensions)
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True,
                                              showColumnStripes=False, showFirstColumn=False,
                                              showLastColumn=False)
        sheet.add_table(table)
        sheet.row_dimensions[1].height = 32
        widths = [28, 16, 16, 18, 12, 16, 16, 42, 20, 24, 30, 34, 22, 48, 16, 34, 18, 40, 40, 30,
                  18, 18, 32, 26, 24, 28, 16, 26, 48, 50, 18, 18, 14, 24, 24, 16, 16, 18, 18, 48, 48, 60, 42, 60, 30]
        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        header_index = {header: index for index, header in enumerate(HEADERS, start=1)}
        for row in sheet.iter_rows(min_row=2):
            sheet.row_dimensions[row[0].row].height = 15
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=cell.column in {
                    header_index["ipi_observacao"], header_index["prazo_producao"],
                    header_index["pagamento"], header_index["tecido_cliente_regra"],
                    header_index["observacao_precos"], header_index["observacoes_produto"],
                    header_index["correcao_aplicada"], header_index["coordenadas_origem"],
                    header_index["composicao_variacao"],
                    header_index["condicoes_adicionais"], header_index["status_condicoes_adicionais"],
                })
            row[header_index["preco"] - 1].number_format = 'R$ #,##0.00'
            for column in ("vigencia_inicio", "vigencia_variacao_inicio", "vigencia_variacao_fim"):
                row[header_index[column] - 1].number_format = "dd/mm/yyyy"
            for column in ("ipi_percentual", "desconto_avista_percentual"):
                row[header_index[column] - 1].number_format = '0.0"%"'
            row[header_index["tolerancia_medidas_cm"] - 1].number_format = "0.0"
            row[header_index["confianca_ocr"] - 1].number_format = "0.0"

        export_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        draft_suffix = "_RASCUNHO" if allow_pending else ""
        filename = f"{receipt['codigo_pf']}_{_safe_name(receipt['nome_fantasia'] or receipt['razao_social'])}{draft_suffix}_{export_stamp}.xlsx"
        target = destination_dir / filename
        fd, temp_name = tempfile.mkstemp(prefix=".priceflow_", suffix=".xlsx", dir=destination_dir)
        os.close(fd)
        try:
            workbook.save(temp_name)
            os.replace(temp_name, target)
        except Exception:
            try:
                Path(temp_name).unlink(missing_ok=True)
            except PermissionError:
                pass
            raise

        if allow_pending:
            return target, output_count

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with database_connection(db_path) as conn:
                conn.execute(
                    """INSERT INTO exportacoes
                       (documento_id,fornecedor_id,nome_arquivo,caminho_arquivo,data_exportacao,quantidade_registros,status_exportacao)
                       VALUES (?,?,?,?,?,?, 'concluida')""",
                    (document_id, supplier_id, target.name, str(target.resolve()), now, output_count),
                )
                export_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                for price_id in sorted(set(linked_price_ids)):
                    conn.execute(
                        "INSERT INTO itens_exportacao (exportacao_id,preco_id,data_inclusao) VALUES (?,?,?)",
                        (export_id, price_id, now),
                    )
        except Exception:
            target.unlink(missing_ok=True)
            raise
    return target, output_count
