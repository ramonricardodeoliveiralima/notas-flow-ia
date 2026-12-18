"""Aplicação Streamlit para processar, revisar e exportar tabelas comerciais."""
from __future__ import annotations

import os
import re
import uuid
import hashlib
from pathlib import Path

import pandas as pd
import streamlit as st

from commercial_interpreter import CommercialInterpreter
from condition_interpreter import ConditionInterpreter
from database.connection import DEFAULT_DATABASE_PATH, database_connection, initialize_database
from excel_exporter import ExportNotReadyError, export_receipt
from pdf_processor import DuplicatePDFError
from pipeline import process_receipt
from price_interpreter import PriceInterpreter
from product_interpreter import ProductInterpreter
from review_service import ENTITY_TABLE, apply_review, open_alerts, pending_interpretations, reconcile_document_review_states
from validation_service import validate_receipt


DB_PATH = Path(os.environ.get("PRICEFLOW_DB_PATH", DEFAULT_DATABASE_PATH)).resolve()
PROJECT_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = PROJECT_DIR / "data" / "input" / "recebidos"


def ensure_database() -> None:
    if not DB_PATH.is_file():
        initialize_database(DB_PATH)


def load_receipts() -> list[dict]:
    with database_connection(DB_PATH) as conn:
        rows = conn.execute(
            """SELECT d.documento_id,d.codigo_pf,d.data_recebimento,d.status_processamento,
                      COUNT(DISTINCT a.arquivo_id) AS arquivos,
                      COUNT(DISTINCT p.produto_id) AS produtos,
                      COUNT(DISTINCT v.variacao_id) AS variacoes
               FROM documentos d LEFT JOIN arquivos_documento a ON a.documento_id=d.documento_id
               LEFT JOIN tabelas_precos t ON t.documento_id=d.documento_id
               LEFT JOIN produtos_tabela pt ON pt.tabela_id=t.tabela_id
               LEFT JOIN produtos p ON p.produto_id=pt.produto_id
               LEFT JOIN variacoes_produto v ON v.produto_tabela_id=pt.produto_tabela_id
               GROUP BY d.documento_id ORDER BY d.documento_id DESC"""
        ).fetchall()
    return [dict(row) for row in rows]


def suppliers_for_receipt(document_id: int) -> list[dict]:
    with database_connection(DB_PATH) as conn:
        rows = conn.execute(
            """SELECT f.fornecedor_id,COALESCE(f.nome_fantasia,f.razao_social) AS nome,
                      f.razao_social,f.cnpj
               FROM fornecedores_documento fd JOIN fornecedores f ON f.fornecedor_id=fd.fornecedor_id
               WHERE fd.documento_id=? ORDER BY nome""",
            (document_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def receipt_label(item: dict) -> str:
    return f"{item['codigo_pf']} · {item['status_processamento']} · {item['arquivos']} PDF(s)"


ENTITY_LABELS = {
    "fornecedor": "Fornecedor", "tabela": "Tabela comercial", "produto": "Produto",
    "produto_tabela": "Produto na tabela", "variacao": "Variação", "atributo": "Característica",
    "dimensao": "Medidas", "preco": "Preço", "condicao": "Condição comercial",
}
FIELD_LABELS = {
    "nome_fantasia": "Nome do fornecedor", "razao_social": "Razão social", "cnpj": "CNPJ",
    "numero_tabela_original": "Número da tabela", "vigencia_inicio": "Início da validade",
    "codigo_produto_original": "Código do produto", "nome_interpretado": "Nome do produto",
    "descricao_interpretada": "Descrição do produto", "identificador_variacao": "Variação",
    "dimensoes_original": "Medidas", "valor": "Preço", "moeda": "Moeda",
    "tipo_preco": "Tipo de preço", "status_preco": "Situação do preço",
    "texto_original": "Condição comercial",
}
EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _reset_workflow() -> None:
    for key in ("workflow_stage", "active_document_id", "active_pf_code", "active_export_path"):
        st.session_state.pop(key, None)
    st.session_state["upload_widget_generation"] = st.session_state.get("upload_widget_generation", 0) + 1


def _upload_status(files) -> list[dict]:
    statuses: list[dict] = []
    seen: dict[str, str] = {}
    with database_connection(DB_PATH) as conn:
        for uploaded in files:
            digest = hashlib.sha256(uploaded.getvalue()).hexdigest()
            if digest in seen:
                statuses.append({"name": uploaded.name, "duplicate": True,
                                 "receipt": None, "same_batch": seen[digest]})
                continue
            seen[digest] = uploaded.name
            existing = conn.execute(
                """SELECT d.codigo_pf FROM arquivos_documento a
                   JOIN documentos d ON d.documento_id=a.documento_id
                   WHERE a.hash_sha256=? ORDER BY a.arquivo_id LIMIT 1""",
                (digest,),
            ).fetchone()
            statuses.append({"name": uploaded.name, "duplicate": existing is not None,
                             "receipt": existing["codigo_pf"] if existing else None,
                             "same_batch": None})
    return statuses


def _receipt_summary(document_id: int) -> dict:
    with database_connection(DB_PATH) as conn:
        counts = conn.execute(
            """SELECT COUNT(DISTINCT p.produto_id) AS produtos,
                      COUNT(DISTINCT v.variacao_id) AS variacoes,
                      COUNT(DISTINCT pr.preco_id) AS precos,
                      COUNT(DISTINCT pg.pagina_id) AS paginas
               FROM documentos d
               LEFT JOIN tabelas_precos t ON t.documento_id=d.documento_id
               LEFT JOIN produtos_tabela pt ON pt.tabela_id=t.tabela_id
               LEFT JOIN produtos p ON p.produto_id=pt.produto_id
               LEFT JOIN variacoes_produto v ON v.produto_tabela_id=pt.produto_tabela_id
               LEFT JOIN precos pr ON pr.variacao_id=v.variacao_id
               LEFT JOIN arquivos_documento a ON a.documento_id=d.documento_id
               LEFT JOIN paginas_documento pg ON pg.arquivo_id=a.arquivo_id
               WHERE d.documento_id=?""",
            (document_id,),
        ).fetchone()
        files = conn.execute(
            "SELECT COUNT(*) FROM arquivos_documento WHERE documento_id=?", (document_id,)
        ).fetchone()[0]
        conditions = conn.execute(
            "SELECT COUNT(*) FROM condicoes_comerciais WHERE documento_id=?", (document_id,)
        ).fetchone()[0]
    result = dict(counts)
    result["arquivos"] = int(files)
    result["condicoes"] = int(conditions)
    return result


def _review_flags(document_id: int, items: list[dict]) -> tuple[list[dict], list[dict]]:
    flagged_ids: set[int] = set()
    with database_connection(DB_PATH) as conn:
        rows = conn.execute(
            """SELECT DISTINCT di.interpretacao_id
               FROM dados_interpretados di
               JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               LEFT JOIN resultados_validacao rv ON rv.interpretacao_id=di.interpretacao_id
               LEFT JOIN interpretacoes_evidencias ie ON ie.interpretacao_id=di.interpretacao_id
               LEFT JOIN precos pr ON di.entidade_destino='preco' AND pr.preco_id=di.entidade_destino_id
               LEFT JOIN alertas_extracao al ON al.interpretacao_id=di.interpretacao_id
                    OR (al.evidencia_id=ie.evidencia_id
                        AND al.tipo_alerta NOT IN ('preco_atipico','validacao_automatica'))
               WHERE ex.documento_id=? AND (
                    (rv.resultado IN ('alerta','erro') AND NOT (
                        rv.mensagem LIKE 'Campo interpretado vazio%'
                        AND di.entidade_destino='preco'
                        AND di.campo_destino IN ('valor','tipo_preco')
                        AND pr.status_preco IN ('sob_consulta','nao_informado','nao_aplicavel')))
                    OR al.status_alerta IN ('aberto','em_revisao'))""",
            (document_id,),
        ).fetchall()
        price_alerts = [str(row[0]) for row in conn.execute(
            """SELECT al.descricao FROM alertas_extracao al
               JOIN evidencias_extracao ev ON ev.evidencia_id=al.evidencia_id
               JOIN paginas_documento pg ON pg.pagina_id=ev.pagina_id
               JOIN arquivos_documento a ON a.arquivo_id=pg.arquivo_id
               WHERE a.documento_id=? AND al.tipo_alerta='preco_atipico'
                 AND al.status_alerta IN ('aberto','em_revisao')""",
            (document_id,),
        ).fetchall()]
        expected_empty_prices = {int(row[0]) for row in conn.execute(
            """SELECT di.interpretacao_id FROM dados_interpretados di
               JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               JOIN precos pr ON di.entidade_destino='preco' AND pr.preco_id=di.entidade_destino_id
               WHERE ex.documento_id=? AND di.campo_destino IN ('valor','tipo_preco')
                 AND (di.valor_interpretado IS NULL OR trim(di.valor_interpretado)='')
                 AND pr.status_preco IN ('sob_consulta','nao_informado','nao_aplicavel')""",
            (document_id,),
        ).fetchall()}
    flagged_ids.update(int(row[0]) for row in rows)

    def money_value(value):
        text = str(value or "").strip().replace("R$", "").replace(" ", "")
        if "," in text:
            text = text.replace(".", "").replace(",", ".")
        try:
            return float(text)
        except ValueError:
            return None

    for item in items:
        if item.get("entidade_destino") != "preco":
            continue
        context = str(item.get("registro_contexto") or "").casefold()
        item_value = money_value(item.get("valor_interpretado"))
        for description in price_alerts:
            amount_match = re.search(r"(?i)valor\s+(?:R\$\s*)?([\d.]+,\d{2})", description)
            code_match = re.search(r"(?i)produto\s+([A-Z0-9_-]+)", description)
            variation_match = re.search(r"(?i)varia[cç][aã]o\s+(.+?)\s+do produto", description)
            if not amount_match or not code_match or not variation_match or item_value is None:
                continue
            alert_value = money_value(amount_match.group(1))
            if (alert_value is not None and abs(item_value - alert_value) < 0.005
                    and code_match.group(1).casefold() in context
                    and variation_match.group(1).strip().casefold() in context):
                flagged_ids.add(int(item["interpretacao_id"]))
                item["motivo_revisao"] = "Preço sinalizado como fora do padrão; compare com o valor impresso no PDF."

    needs_review: list[dict] = []
    safe_to_confirm: list[dict] = []
    for item in items:
        confidence = item.get("confianca_interpretacao")
        has_value = (item.get("valor_interpretado") is not None
                     and str(item.get("valor_interpretado")).strip())
        expected_empty = int(item["interpretacao_id"]) in expected_empty_prices
        safe = (item.get("status_interpretacao") == "interpretado" and (has_value or expected_empty)
                and (confidence is None or float(confidence) >= 70)
                and int(item["interpretacao_id"]) not in flagged_ids)
        (safe_to_confirm if safe else needs_review).append(item)
    return needs_review, safe_to_confirm


def _human_item_label(item: dict) -> str:
    entity = ENTITY_LABELS.get(str(item.get("entidade_destino")), "Informação")
    field = FIELD_LABELS.get(str(item.get("campo_destino")), str(item.get("campo_destino", "")).replace("_", " ").capitalize())
    return entity if field.casefold() == entity.casefold() else f"{entity} · {field}"


def _add_review_context(items: list[dict]) -> list[dict]:
    with database_connection(DB_PATH) as conn:
        for item in items:
            entity = str(item.get("entidade_destino"))
            entity_id = item.get("entidade_destino_id")
            if not entity_id:
                continue
            if entity == "produto":
                row = conn.execute(
                    "SELECT codigo_produto_original,nome_interpretado,NULL AS variacao FROM produtos WHERE produto_id=?",
                    (entity_id,),
                ).fetchone()
            elif entity == "produto_tabela":
                row = conn.execute(
                    """SELECT p.codigo_produto_original,p.nome_interpretado,NULL AS variacao
                       FROM produtos_tabela pt JOIN produtos p USING(produto_id)
                       WHERE pt.produto_tabela_id=?""", (entity_id,),
                ).fetchone()
            elif entity in {"variacao", "preco", "dimensao", "atributo"}:
                if entity == "variacao":
                    joins, id_column = "variacoes_produto v JOIN produtos_tabela pt USING(produto_tabela_id)", "v.variacao_id"
                elif entity == "preco":
                    joins, id_column = "precos pr JOIN variacoes_produto v USING(variacao_id) JOIN produtos_tabela pt USING(produto_tabela_id)", "pr.preco_id"
                elif entity == "dimensao":
                    joins = "dimensoes dm LEFT JOIN variacoes_produto v USING(variacao_id) JOIN produtos_tabela pt ON pt.produto_tabela_id=COALESCE(dm.produto_tabela_id,v.produto_tabela_id)"
                    id_column = "dm.dimensao_id"
                else:
                    joins = "atributos_variacao atv JOIN variacoes_produto v USING(variacao_id) JOIN produtos_tabela pt USING(produto_tabela_id)"
                    id_column = "atv.atributo_id"
                price_status = ", pr.status_preco AS status_preco_context" if entity == "preco" else ""
                row = conn.execute(
                    f"""SELECT p.codigo_produto_original,p.nome_interpretado,
                               v.identificador_variacao AS variacao{price_status}
                        FROM {joins} JOIN produtos p USING(produto_id)
                        WHERE {id_column}=?""", (entity_id,),
                ).fetchone()
            else:
                row = None
            if row:
                item["produto_codigo"] = row["codigo_produto_original"]
                item["produto_nome"] = row["nome_interpretado"]
                item["variacao_contexto"] = row["variacao"]
                parts = [str(item.get("produto_codigo") or ""),
                         str(item.get("produto_nome") or ""), str(item.get("variacao_contexto") or "")]
                item["registro_contexto"] = " · ".join(part for part in parts if part)
                if "status_preco_context" in row.keys():
                    item["status_preco_context"] = row["status_preco_context"]
    return items


def _display_item_value(item: dict):
    value = item.get("valor_interpretado")
    if value is not None and str(value).strip():
        return value
    if item.get("entidade_destino") == "preco":
        labels = {
            "sob_consulta": "Sob consulta",
            "nao_informado": "Não informado no PDF",
            "nao_aplicavel": "Não se aplica",
        }
        return labels.get(item.get("status_preco_context"), "Não identificado")
    return "Não identificado"


def _source_label(value: str | None) -> str:
    if not value:
        return "Arquivo ou p\u00e1gina n\u00e3o identificados"
    locations = []
    page_label = "P\u00e1gina"
    for source in str(value).split(" | "):
        match = re.match(r"(?i)^p\.?\s*(\d+)\s*/\s*(.+)$", source.strip())
        if match:
            page, filename = match.groups()
            filename = re.sub(r"(?i)^[0-9a-f]{10}_", "", filename.strip())
            locations.append(f"Arquivo: {filename} | {page_label}: {page}")
        else:
            locations.append(source.strip())
    return " | ".join(locations)


def _item_reason(item: dict) -> str:
    if item.get("motivo_revisao"):
        return str(item["motivo_revisao"])
    confidence = item.get("confianca_interpretacao")
    if item.get("valor_interpretado") is None or not str(item.get("valor_interpretado")).strip():
        return "Informação não identificada"
    if item.get("status_interpretacao") == "ambiguo":
        return "Mais de uma leitura possível"
    if confidence is None or float(confidence) < 70:
        return "Leitura com baixa confiabilidade"
    return "Aviso automático; confira com o PDF"


def _issue_grid(items: list[dict], *, editable: bool, key: str) -> tuple[pd.DataFrame, list[int]]:
    records = []
    ids = []
    for item in items:
        interpretation_id = int(item["interpretacao_id"])
        ids.append(interpretation_id)
        record = {
            "Produto": " · ".join(part for part in
                                  (str(item.get("produto_codigo") or ""), str(item.get("produto_nome") or ""))
                                  if part) or "—",
            "Variação": item.get("variacao_contexto") or "—",
            "Campo": _human_item_label(item),
            "Valor encontrado": _display_item_value(item),
            "Confirmar como está": False,
            "Marcar como incorreto": False,
            "Por que conferir": _item_reason(item),
            "Arquivo / página": _source_label(item.get("fontes")),
        }
        if editable:
            record["Valor corrigido"] = str(item.get("valor_interpretado") or "")
        records.append(record)
    columns = (["Produto", "Variação", "Campo", "Valor encontrado", "Valor corrigido", "Confirmar como está",
                "Marcar como incorreto", "Por que conferir", "Arquivo / página"]
               if editable else
               ["Produto", "Variação", "Campo", "Valor encontrado", "Confirmar como está",
                "Marcar como incorreto", "Por que conferir", "Arquivo / página"])
    frame = pd.DataFrame(records, index=ids, columns=columns)
    cell_styles = pd.DataFrame("", index=frame.index, columns=frame.columns)
    for item in items:
        interpretation_id = int(item["interpretacao_id"])
        if item.get("motivo_revisao"):
            style = "background-color: #fff0b3; color: #8b1e1e; font-weight: bold;"
            styled_columns = ("Campo", "Valor encontrado", "Por que conferir")
        else:
            style = "background-color: #fff8e1; color: #795500;"
            styled_columns = ("Campo", "Por que conferir")
        for column in styled_columns:
            if column in cell_styles.columns:
                cell_styles.loc[interpretation_id, column] = style
    styled_frame = frame.style.apply(lambda _: cell_styles, axis=None)
    disabled = ["Produto", "Variação", "Campo", "Valor encontrado", "Por que conferir", "Arquivo / página"]
    edited = st.data_editor(
        styled_frame, hide_index=True, use_container_width=True, num_rows="fixed", height=270,
        disabled=disabled, key=key,
    )
    return edited, ids


def _show_alerts(alerts: list[dict]) -> None:
    if not alerts:
        return
    alert_labels = {
        "preco_atipico": "Preço fora do padrão",
        "falha_ocr": "Trecho com falha de leitura",
        "validacao_automatica": "Informação que precisa de conferência",
    }
    with st.expander(f"Ver avisos encontrados ({len(alerts)})"):
        for alert in alerts:
            detail = alert_labels.get(str(alert.get("tipo_alerta")), "Aviso na leitura")
            location = []
            if alert.get("nome_original"):
                location.append(str(alert["nome_original"]))
            if alert.get("numero_pagina"):
                location.append(f"página {alert['numero_pagina']}")
            suffix = f" · {' · '.join(location)}" if location else ""
            st.warning(f"{detail}{suffix}: {alert.get('descricao', '')}")


def _save_uploaded_files(files, allow_duplicates: bool) -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for uploaded in files:
        clean_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(uploaded.name).name)
        target = UPLOAD_DIR / f"{uuid.uuid4().hex[:10]}_{clean_name}"
        target.write_bytes(uploaded.getvalue())
        paths.append(target)
    try:
        with st.spinner("Lendo o arquivo e identificando produtos, preços e condições..."):
            result = process_receipt(paths, database_path=DB_PATH, allow_duplicates=allow_duplicates)
            document_id = int(result["pdf"]["documento_id"])
            validate_receipt(document_id, DB_PATH)
        st.session_state["active_document_id"] = document_id
        st.session_state["active_pf_code"] = result["pdf"]["codigo_pf"]
        st.session_state["workflow_stage"] = "review"
        st.rerun()
    except DuplicatePDFError as exc:
        st.warning("Um ou mais arquivos já foram recebidos. Confira antes de processá-los novamente.")
        with st.expander("Arquivos já recebidos"):
            for duplicate in exc.duplicates:
                receipt = f" no recebimento {duplicate.existing_receipt_code}" if duplicate.existing_receipt_code else " nesta seleção"
                st.write(f"{Path(duplicate.incoming_path).name}{receipt}")
    except Exception as exc:
        st.error("Não foi possível concluir a leitura. Confira se o arquivo abre normalmente e tente novamente.")
        with st.expander("Detalhes do problema"):
            st.code(str(exc))


def _render_upload() -> None:
    st.subheader("1. Envie sua tabela")
    st.write("Escolha um ou mais arquivos PDF para começar.")
    generation = st.session_state.get("upload_widget_generation", 0)
    files = st.file_uploader(
        "Arquivos PDF", type=["pdf"], accept_multiple_files=True,
        key=f"pdf_upload_{generation}",
    )
    if not files:
        st.info("Aguardando o envio do arquivo.")
        return
    statuses = _upload_status(files)
    has_duplicates = any(item["duplicate"] for item in statuses)
    for item in statuses:
        if item["duplicate"]:
            if item["receipt"]:
                st.warning(f"{item['name']} já foi recebido em {item['receipt']}.")
            else:
                st.warning(f"{item['name']} aparece mais de uma vez nesta seleção.")
        else:
            st.success(f"{item['name']} está pronto para leitura.")
    allow_duplicates = False
    if has_duplicates:
        allow_duplicates = st.checkbox(
            "Quero processar novamente os arquivos sinalizados como repetidos.",
            key=f"allow_duplicate_upload_{generation}",
        )
    if st.button(
        "Ler arquivo(s)", type="primary",
        disabled=has_duplicates and not allow_duplicates,
        key=f"process_upload_{generation}",
    ):
        _save_uploaded_files(files, allow_duplicates)


def _render_review(document_id: int) -> None:
    validate_receipt(document_id, DB_PATH)
    items = _add_review_context(pending_interpretations(document_id, DB_PATH))
    alerts = open_alerts(document_id, DB_PATH)
    review_items, safe_items = _review_flags(document_id, items)
    st.subheader("2. Confira somente o que precisa de atenção")
    if review_items:
        st.warning(f"{len(review_items)} informações precisam de conferência. Edite o valor, confirme como está ou marque como incorreto.")
    else:
        st.success("Não encontramos divergências automáticas nos dados extraídos.")

    for item in review_items:
        if item.get("entidade_destino") == "preco" and item.get("motivo_revisao"):
            product = item.get("registro_contexto") or item.get("produto_nome") or "Produto sem identifica\u00e7\u00e3o"
            location = _source_label(item.get("fontes"))
            st.error(
                f"\u26a0\ufe0f Pre\u00e7o para conferir: {product}. "
                f"Valor encontrado: {_display_item_value(item)}. {location}. "
                "Compare com o PDF e edite o valor se houver diverg\u00eancia."
            )

    editable_items = [item for item in review_items
                      if (mapping := ENTITY_TABLE.get(str(item["entidade_destino"])))
                      and str(item["campo_destino"]) in mapping[1]]
    confirm_only_items = [item for item in review_items if item not in editable_items]
    grid_results: list[tuple[pd.DataFrame, list[dict], bool]] = []

    if editable_items:
        st.markdown("#### Informações que podem ser corrigidas")
        st.caption("Altere o valor na própria tabela. Se estiver correto, marque a caixa correspondente.")
        edited, ids = _issue_grid(editable_items, editable=True,
                                  key=f"editable_issues_{document_id}_{len(editable_items)}")
        grid_results.append((edited, editable_items, True))
    if confirm_only_items:
        st.markdown("#### Informações que precisam apenas de confirmação")
        edited, ids = _issue_grid(confirm_only_items, editable=False,
                                  key=f"confirm_issues_{document_id}_{len(confirm_only_items)}")
        grid_results.append((edited, confirm_only_items, False))

    if safe_items:
        with st.container(border=True):
            st.markdown(f"#### Sem alerta automático · {len(safe_items)} informações")
            st.write("Esses dados não precisam de correção. Confira a lista e confirme em conjunto.")
            with st.expander("Ver dados sem alerta"):
                st.dataframe(pd.DataFrame([{
                    "Produto": " · ".join(part for part in
                                          (str(item.get("produto_codigo") or ""), str(item.get("produto_nome") or ""))
                                          if part) or "—",
                    "Variação": item.get("variacao_contexto") or "—",
                    "Campo": _human_item_label(item),
                    "Valor encontrado": _display_item_value(item),
                    "Arquivo / página": _source_label(item.get("fontes")),
                } for item in safe_items]), use_container_width=True, hide_index=True)
            confirm_safe = st.checkbox("Confirmo os dados sem alerta", key=f"confirm_safe_checkbox_{document_id}")
    else:
        confirm_safe = True

    if alerts:
        _show_alerts(alerts)
        acknowledge_alerts = st.checkbox("Conferi também os avisos do PDF", key=f"ack_alerts_{document_id}")
    else:
        acknowledge_alerts = True

    decisions: list[tuple[int, str, str | None]] = []
    unresolved = []
    for edited, source_items, editable in grid_results:
        by_id = {int(item["interpretacao_id"]): item for item in source_items}
        for interpretation_id, values in edited.iterrows():
            item = by_id[int(interpretation_id)]
            corrected_value = str(values.get("Valor corrigido") or "").strip() if editable else ""
            original_value = str(item.get("valor_interpretado") or "").strip()
            is_confirmed = bool(values.get("Confirmar como está", False))
            is_rejected = bool(values.get("Marcar como incorreto", False))
            changed = editable and corrected_value != original_value
            if is_confirmed and is_rejected:
                unresolved.append(f"{_human_item_label(item)}: escolha uma opção.")
            elif changed and (is_confirmed or is_rejected):
                unresolved.append(f"{_human_item_label(item)}: salve a correção ou escolha uma confirmação.")
            elif changed and corrected_value:
                decisions.append((int(interpretation_id), "corrigir", corrected_value))
            elif changed:
                unresolved.append(f"{_human_item_label(item)}: o valor corrigido não pode ficar vazio.")
            elif is_confirmed:
                decisions.append((int(interpretation_id), "confirmar", None))
            elif is_rejected:
                decisions.append((int(interpretation_id), "rejeitar", None))
            else:
                unresolved.append(_human_item_label(item))

    if unresolved:
        st.caption(f"Ainda faltam decisões para {len(unresolved)} informações da tabela.")
    if alerts and not acknowledge_alerts:
        st.caption("Confira os avisos e marque a confirmação para continuar.")

    ready_to_continue = not unresolved and confirm_safe and acknowledge_alerts
    button_label = "Salvar correções e continuar" if review_items else "Confirmar leitura e continuar"
    if st.button(button_label, type="primary", disabled=not ready_to_continue,
                 key=f"save_review_{document_id}_{len(items)}"):
        try:
            for interpretation_id, action, corrected_value in decisions:
                apply_review(interpretation_id, action, new_value=corrected_value,
                             reviewer="Revisor Notas Flow", database_path=DB_PATH)
            for item in safe_items:
                apply_review(int(item["interpretacao_id"]), "confirmar",
                             reviewer="Revisor Notas Flow", database_path=DB_PATH)
            st.session_state["workflow_stage"] = "export"
            st.rerun()
        except Exception as exc:
            st.error("Não foi possível salvar todas as conferências. Confira as informações e tente novamente.")
            with st.expander("Detalhes do problema"):
                st.code(str(exc))


def _render_export(document_id: int) -> None:
    suppliers = suppliers_for_receipt(document_id)
    if not suppliers:
        st.error("Não conseguimos identificar um fornecedor para esta tabela. A equipe precisa revisar esse dado.")
        return
    if len(suppliers) == 1:
        supplier = suppliers[0]
        st.write(f"Fornecedor: **{supplier['nome']}**")
    else:
        supplier = st.selectbox("Escolha o fornecedor", suppliers,
                                format_func=lambda item: item["nome"], key=f"export_supplier_{document_id}")
    st.write("Sua tabela está pronta para ser criada em Excel.")
    if st.button("Gerar planilha XLSX", type="primary", key=f"generate_xlsx_{document_id}"):
        try:
            reconcile_document_review_states(document_id, DB_PATH)
            path, count = export_receipt(document_id, int(supplier["fornecedor_id"]), database_path=DB_PATH)
            st.session_state["active_export_path"] = str(path)
            st.session_state["active_export_count"] = int(count)
            st.session_state["workflow_stage"] = "done"
            st.rerun()
        except ExportNotReadyError as exc:
            st.warning("Ainda há informações que precisam de confirmação antes de gerar a planilha.")
            with st.expander("Ver o que falta"):
                st.write(str(exc))
            st.session_state["workflow_stage"] = "review"
        except Exception as exc:
            st.error("Não foi possível gerar a planilha. Tente novamente.")
            with st.expander("Detalhes do problema"):
                st.code(str(exc))


def _render_history() -> None:
    with st.expander("Recebimentos anteriores"):
        receipts = load_receipts()
        if receipts:
            st.dataframe(receipts, use_container_width=True, hide_index=True)
        else:
            st.info("Ainda não há recebimentos salvos.")
        with database_connection(DB_PATH) as conn:
            exports = [dict(row) for row in conn.execute(
                """SELECT e.exportacao_id,d.codigo_pf,f.razao_social,e.nome_arquivo,
                          e.data_exportacao,e.quantidade_registros,e.status_exportacao
                   FROM exportacoes e JOIN documentos d ON d.documento_id=e.documento_id
                   JOIN fornecedores f ON f.fornecedor_id=e.fornecedor_id
                   ORDER BY e.exportacao_id DESC"""
            ).fetchall()]
        if exports:
            st.write("Planilhas criadas")
            st.dataframe(exports, use_container_width=True, hide_index=True)


def main() -> None:
    st.set_page_config(page_title="Notas Flow | A IA para converter as suas Notas", page_icon="📊", layout="wide")
    ensure_database()
    st.title("Notas Flow")
    st.caption("A IA para converter as suas Notas")
    stage = st.session_state.get("workflow_stage", "upload")
    if stage != "upload":
        header_left, header_right = st.columns([5, 1])
        with header_right:
            if st.button("Novo arquivo", key="start_new_receipt"):
                _reset_workflow()
                st.rerun()

    stage_names = {"upload": 1, "review": 2, "export": 3, "done": 3}
    stage_number = stage_names.get(stage, 1)
    progress = st.progress((stage_number - 1) / 2)
    st.caption(f"Etapa {stage_number} de 3 · Enviar arquivo → Conferir leitura → Baixar planilha")

    if stage == "upload":
        _render_upload()
    else:
        document_id = int(st.session_state.get("active_document_id", 0))
        if not document_id:
            _reset_workflow()
            st.rerun()
        st.success(f"Arquivo recebido com o código {st.session_state.get('active_pf_code', '')}.")
        summary = _receipt_summary(document_id)
        columns = st.columns(5)
        for column, label, key in zip(columns,
                                      ("Arquivos", "Páginas lidas", "Produtos", "Variações", "Preços"),
                                      ("arquivos", "paginas", "produtos", "variacoes", "precos")):
            column.metric(label, summary.get(key, 0))
        if stage == "review":
            _render_review(document_id)
        elif stage == "export":
            _render_export(document_id)
        elif stage == "done":
            export_path = Path(st.session_state.get("active_export_path", ""))
            count = st.session_state.get("active_export_count", 0)
            st.success(f"Concluído. Sua planilha contém {count} linhas comerciais.")
            if export_path.is_file():
                st.download_button("Baixar planilha XLSX", export_path.read_bytes(),
                                   file_name=export_path.name, mime=EXCEL_MIME,
                                   type="primary", key="download_final_xlsx")

    _render_history()


if __name__ == "__main__":
    main()
