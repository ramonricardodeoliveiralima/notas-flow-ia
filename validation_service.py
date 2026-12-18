"""Regras iniciais de qualidade e registro de resultados no schema existente."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from database.connection import DEFAULT_DATABASE_PATH, database_connection


def validate_receipt(document_id: int, database_path: str | Path | None = None) -> dict[str, int]:
    """Registra alertas de confiança/evidência e campos incompletos para revisão."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    counts = {"aprovados": 0, "alertas": 0, "erros": 0}
    expected_empty_evidence_ids: set[int] = set()
    unresolved_empty_evidence_ids: set[int] = set()
    with database_connection(database_path or DEFAULT_DATABASE_PATH) as conn:
        items = conn.execute(
            """SELECT di.interpretacao_id,di.entidade_destino,di.entidade_destino_id,
                      di.campo_destino,di.valor_original,
                      di.valor_interpretado,di.confianca_interpretacao,di.status_interpretacao,
                      ev.evidencia_id,ev.confianca_ocr,ev.metodo_extracao,
                      pr.status_preco
               FROM dados_interpretados di
               JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               LEFT JOIN interpretacoes_evidencias ie ON ie.interpretacao_id=di.interpretacao_id
               LEFT JOIN evidencias_extracao ev ON ev.evidencia_id=ie.evidencia_id
               LEFT JOIN precos pr ON di.entidade_destino='preco' AND pr.preco_id=di.entidade_destino_id
               WHERE ex.documento_id=? ORDER BY di.interpretacao_id""",
            (document_id,),
        ).fetchall()
        for item in items:
            reasons: list[tuple[str, str]] = []
            if item["status_interpretacao"] == "ambiguo":
                reasons.append(("alerta", "Interpretação marcada como ambígua; requer revisão humana."))
            if item["confianca_interpretacao"] is not None and item["confianca_interpretacao"] < 70:
                reasons.append(("alerta", f"Confiança da interpretação abaixo de 70% ({item['confianca_interpretacao']:.1f}%)."))
            if item["confianca_ocr"] is not None and item["confianca_ocr"] < 60:
                reasons.append(("alerta", f"Confiança do OCR abaixo de 60% ({item['confianca_ocr']:.1f}%)."))
            is_empty = item["valor_interpretado"] is None or not str(item["valor_interpretado"]).strip()
            expected_empty_price = (
                item["entidade_destino"] == "preco"
                and item["campo_destino"] in {"valor", "tipo_preco"}
                and item["status_preco"] in {"sob_consulta", "nao_informado", "nao_aplicavel"}
            )
            if is_empty and expected_empty_price:
                if item["evidencia_id"] is not None:
                    expected_empty_evidence_ids.add(int(item["evidencia_id"]))
            elif is_empty:
                reasons.append(("alerta", "Campo interpretado vazio; confira a evidência de origem."))
                if item["evidencia_id"] is not None:
                    unresolved_empty_evidence_ids.add(int(item["evidencia_id"]))
            if not reasons:
                reasons.append(("aprovado", "Campo preenchido sem alerta automático; permanece sujeito à revisão humana."))
            for result, message in reasons:
                exists = conn.execute(
                    """SELECT 1 FROM resultados_validacao
                       WHERE interpretacao_id=? AND tipo_validacao='qualidade_extracao'
                         AND resultado=? AND mensagem IS ? LIMIT 1""",
                    (item["interpretacao_id"], result, message),
                ).fetchone()
                if exists is None:
                    conn.execute(
                        """INSERT INTO resultados_validacao
                           (interpretacao_id,tipo_validacao,resultado,mensagem,data_validacao)
                           VALUES (?,?,?,?,?)""",
                        (item["interpretacao_id"], "qualidade_extracao", result, message, now),
                    )
                counts["aprovados" if result == "aprovado" else "alertas"] += 1
                if result == "alerta" and item["evidencia_id"] is not None:
                    exists = conn.execute(
                        """SELECT 1 FROM alertas_extracao
                           WHERE evidencia_id=? AND tipo_alerta='validacao_automatica'
                             AND descricao=? AND status_alerta<>'resolvido' LIMIT 1""",
                        (item["evidencia_id"], message),
                    ).fetchone()
                    if exists is None:
                        conn.execute(
                            """INSERT INTO alertas_extracao
                               (evidencia_id,tipo_alerta,descricao,status_alerta,data_criacao)
                               VALUES (?, 'validacao_automatica', ?, 'aberto', ?)""",
                            (item["evidencia_id"], message, now),
                        )
        for evidence_id in expected_empty_evidence_ids - unresolved_empty_evidence_ids:
            conn.execute(
                """UPDATE alertas_extracao SET status_alerta='resolvido',data_resolucao=?
                   WHERE evidencia_id=? AND tipo_alerta='validacao_automatica'
                     AND descricao='Campo interpretado vazio; confira a evidência de origem.'
                     AND status_alerta<>'resolvido'""",
                (now, evidence_id),
            )
    return counts
