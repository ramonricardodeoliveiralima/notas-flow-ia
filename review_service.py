"""Consulta e grava revisoes humanas usando as tabelas ja existentes."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from database.connection import DEFAULT_DATABASE_PATH, database_connection


ENTITY_TABLE = {
    "fornecedor": ("fornecedores", {"cnpj", "contato_original", "endereco_original", "nome_fantasia"}),
    "tabela": ("tabelas_precos", {"numero_tabela_original", "vigencia_inicio"}),
    "produto": ("produtos", {"codigo_produto_original", "nome_interpretado"}),
    "produto_tabela": ("produtos_tabela", {"descricao_interpretada"}),
    "variacao": ("variacoes_produto", {"identificador_variacao"}),
    "dimensao": ("dimensoes", {"dimensoes_original"}),
    "preco": ("precos", {"valor", "status_preco", "tipo_preco"}),
    "condicao": ("condicoes_comerciais", set()),
}
STATUS_COLUMN = {
    "tabela": "status_validacao",
    "produto_tabela": "status_validacao",
    "variacao": "status_validacao",
    "preco": "status_validacao",
    "condicao": "status_validacao",
}


def pending_interpretations(document_id: int, database_path: str | Path | None = None) -> list[dict]:
    with database_connection(database_path or DEFAULT_DATABASE_PATH) as conn:
        rows = conn.execute(
            """SELECT di.interpretacao_id, di.entidade_destino, di.entidade_destino_id,
                      di.campo_destino, di.valor_original, di.valor_interpretado,
                      di.confianca_interpretacao, di.status_interpretacao,
                      GROUP_CONCAT(DISTINCT ('p.' || pg.numero_pagina || ' / ' || a.nome_original)) AS fontes,
                      GROUP_CONCAT(DISTINCT ev.texto_original) AS evidencias
               FROM dados_interpretados di
               JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               LEFT JOIN interpretacoes_evidencias ie ON ie.interpretacao_id=di.interpretacao_id
               LEFT JOIN evidencias_extracao ev ON ev.evidencia_id=ie.evidencia_id
               LEFT JOIN paginas_documento pg ON pg.pagina_id=ev.pagina_id
               LEFT JOIN arquivos_documento a ON a.arquivo_id=pg.arquivo_id
               WHERE ex.documento_id=?
                 AND di.status_interpretacao IN ('interpretado','ambiguo','pendente_validacao')
               GROUP BY di.interpretacao_id
               ORDER BY CASE di.status_interpretacao WHEN 'ambiguo' THEN 0 ELSE 1 END,
                        di.entidade_destino, di.entidade_destino_id, di.interpretacao_id""",
            (document_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _coerce_field(entity: str, field: str, value: str):
    if entity == "preco" and field == "valor":
        try:
            return float(Decimal(value.replace(".", "").replace(",", ".")))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("Informe o preço como número, por exemplo 1250,00.") from exc
    if not value.strip():
        raise ValueError("O valor corrigido não pode ficar vazio.")
    return value.strip()


def apply_review(
    interpretation_id: int,
    action: str,
    *,
    new_value: str | None = None,
    reviewer: str = "Usuário",
    justification: str | None = None,
    database_path: str | Path | None = None,
) -> None:
    if action not in {"confirmar", "corrigir", "manter_pendente", "rejeitar"}:
        raise ValueError("Ação de revisão inválida.")
    with database_connection(database_path or DEFAULT_DATABASE_PATH) as conn:
        item = conn.execute(
            """SELECT di.*, ex.documento_id FROM dados_interpretados di
               JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               WHERE di.interpretacao_id=?""",
            (interpretation_id,),
        ).fetchone()
        if item is None:
            raise ValueError("Interpretação não encontrada.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            """INSERT INTO revisoes_humanas
               (interpretacao_id, acao, justificativa, responsavel, data_revisao)
               VALUES (?, ?, ?, ?, ?)""",
            (interpretation_id, action, justification, reviewer or "Usuário", now),
        )
        revision_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        if action == "corrigir":
            if new_value is None:
                raise ValueError("Informe o valor corrigido.")
            mapping = ENTITY_TABLE.get(item["entidade_destino"])
            entity_id = item["entidade_destino_id"]
            field = item["campo_destino"]
            if not mapping or not entity_id or field not in mapping[1]:
                raise ValueError("Este campo não permite correção direta pela tela de revisão.")
            table = mapping[0]
            value = _coerce_field(item["entidade_destino"], field, new_value)
            conn.execute(f'UPDATE "{table}" SET "{field}"=? WHERE rowid=?', (value, entity_id))
            conn.execute(
                "INSERT INTO correcoes_humanas (revisao_id, valor_anterior, valor_novo, data_correcao) VALUES (?, ?, ?, ?)",
                (revision_id, item["valor_interpretado"], str(value), now),
            )
            conn.execute("UPDATE dados_interpretados SET valor_interpretado=?, status_interpretacao='confirmado' WHERE interpretacao_id=?",
                         (str(value), interpretation_id))
            state = "corrigido"
        elif action == "confirmar":
            conn.execute("UPDATE dados_interpretados SET status_interpretacao='confirmado' WHERE interpretacao_id=?", (interpretation_id,))
            state = "validado"
        elif action == "rejeitar":
            conn.execute("UPDATE dados_interpretados SET status_interpretacao='rejeitado' WHERE interpretacao_id=?", (interpretation_id,))
            state = "rejeitado"
        else:
            conn.execute("UPDATE dados_interpretados SET status_interpretacao='pendente_validacao' WHERE interpretacao_id=?", (interpretation_id,))
            return

        entity, entity_id = item["entidade_destino"], item["entidade_destino_id"]
        pending_count = conn.execute(
            """SELECT COUNT(*) FROM dados_interpretados
               WHERE entidade_destino=? AND entidade_destino_id=?
                 AND status_interpretacao IN ('interpretado','ambiguo','pendente_validacao')""",
            (entity, entity_id),
        ).fetchone()[0] if entity_id else 0
        rejected_count = conn.execute(
            """SELECT COUNT(*) FROM dados_interpretados
               WHERE entidade_destino=? AND entidade_destino_id=? AND status_interpretacao='rejeitado'""",
            (entity, entity_id),
        ).fetchone()[0] if entity_id else 0
        correction_count = conn.execute(
            """SELECT COUNT(*) FROM revisoes_humanas r
               JOIN dados_interpretados di ON di.interpretacao_id=r.interpretacao_id
               WHERE r.acao='corrigir' AND di.entidade_destino=? AND di.entidade_destino_id=?""",
            (entity, entity_id),
        ).fetchone()[0] if entity_id else 0
        final_state = "rejeitado" if state == "rejeitado" or rejected_count else (
            "pendente" if pending_count else ("corrigido" if correction_count else "validado")
        )

        status_column = STATUS_COLUMN.get(entity)
        if status_column and entity_id:
            table = ENTITY_TABLE[entity][0]
            conn.execute(f'UPDATE "{table}" SET "{status_column}"=? WHERE rowid=?', (final_state, entity_id))
        elif entity == "produto" and entity_id:
            product_state = "nao_identificado" if final_state == "rejeitado" else (
                "pendente" if final_state == "pendente" else "confirmado"
            )
            conn.execute("UPDATE produtos SET status_identificacao=? WHERE produto_id=?", (product_state, entity_id))
        elif entity == "fornecedor" and entity_id:
            supplier_state = "pendente" if final_state == "pendente" else (
                "confirmado" if final_state in {"validado", "corrigido"} else "pendente"
            )
            conn.execute("UPDATE fornecedores SET status_cadastro=? WHERE fornecedor_id=?", (supplier_state, entity_id))
            conn.execute(
                """UPDATE fornecedores_documento SET status_identificacao=?
                   WHERE fornecedor_id=? AND documento_id=(SELECT documento_id FROM execucoes_processamento WHERE execucao_id=?)""",
                (supplier_state, entity_id, item["execucao_id"]),
            )
        elif entity == "dimensao" and entity_id:
            dimension_state = "ilegivel" if final_state == "rejeitado" else (
                "pendente_validacao" if final_state == "pendente" else "informado"
            )
            conn.execute("UPDATE dimensoes SET status_dimensoes=? WHERE dimensao_id=?", (dimension_state, entity_id))

        if entity == "variacao" and entity_id:
            parent = conn.execute(
                "SELECT produto_tabela_id FROM variacoes_produto WHERE variacao_id=?", (entity_id,)
            ).fetchone()
            if parent:
                conn.execute(
                    """UPDATE produtos_tabela SET status_validacao=CASE
                         WHEN EXISTS (SELECT 1 FROM variacoes_produto v2 WHERE v2.produto_tabela_id=?
                                      AND v2.status_validacao IN ('validado','corrigido')) THEN 'validado'
                         ELSE 'rejeitado' END
                       WHERE produto_tabela_id=?
                         AND NOT EXISTS (SELECT 1 FROM variacoes_produto v3 WHERE v3.produto_tabela_id=?
                                         AND v3.status_validacao NOT IN ('validado','corrigido','rejeitado'))
                         AND EXISTS (SELECT 1 FROM produtos p JOIN produtos_tabela pt ON pt.produto_id=p.produto_id
                                     WHERE pt.produto_tabela_id=? AND p.status_identificacao='confirmado')
                         AND EXISTS (SELECT 1 FROM tabelas_precos t JOIN produtos_tabela pt ON pt.tabela_id=t.tabela_id
                                     WHERE pt.produto_tabela_id=? AND t.status_validacao IN ('validado','corrigido'))""",
                    (parent[0], parent[0], parent[0], parent[0], parent[0]),
                )


def reconcile_document_review_states(
    document_id: int,
    database_path: str | Path | None = None,
) -> dict[str, int]:
    """Recalcula estados derivados a partir das decisões humanas já registradas."""
    updated_entities = 0
    updated_associations = 0
    with database_connection(database_path or DEFAULT_DATABASE_PATH) as conn:
        rows = conn.execute(
            """SELECT di.entidade_destino, di.entidade_destino_id,
                      COUNT(DISTINCT CASE WHEN di.status_interpretacao IN
                           ('interpretado','ambiguo','pendente_validacao') THEN di.interpretacao_id END) AS pendentes,
                      COUNT(DISTINCT CASE WHEN di.status_interpretacao='rejeitado'
                           THEN di.interpretacao_id END) AS rejeitados,
                      COUNT(DISTINCT CASE WHEN rh.acao='corrigir'
                           THEN di.interpretacao_id END) AS corrigidos
               FROM dados_interpretados di
               JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               LEFT JOIN revisoes_humanas rh ON rh.interpretacao_id=di.interpretacao_id
               WHERE ex.documento_id=? AND di.entidade_destino_id IS NOT NULL
               GROUP BY di.entidade_destino,di.entidade_destino_id""",
            (document_id,),
        ).fetchall()

        for row in rows:
            entity = str(row["entidade_destino"])
            entity_id = int(row["entidade_destino_id"])
            if row["rejeitados"]:
                state = "rejeitado"
            elif row["pendentes"]:
                state = "pendente"
            elif row["corrigidos"]:
                state = "corrigido"
            else:
                state = "validado"

            if entity in STATUS_COLUMN and entity in ENTITY_TABLE:
                table = ENTITY_TABLE[entity][0]
                column = STATUS_COLUMN[entity]
                conn.execute(f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?', (state, entity_id))
                updated_entities += 1
            elif entity == "produto":
                product_state = "nao_identificado" if state == "rejeitado" else (
                    "pendente" if state == "pendente" else "confirmado"
                )
                conn.execute(
                    "UPDATE produtos SET status_identificacao=? WHERE produto_id=?",
                    (product_state, entity_id),
                )
                updated_entities += 1
            elif entity == "fornecedor":
                supplier_state = "confirmado" if state in {"validado", "corrigido"} else (
                    "incompleto" if state == "rejeitado" else "pendente"
                )
                conn.execute(
                    "UPDATE fornecedores SET status_cadastro=? WHERE fornecedor_id=?",
                    (supplier_state, entity_id),
                )
                conn.execute(
                    "UPDATE fornecedores_documento SET status_identificacao=? WHERE fornecedor_id=? AND documento_id=?",
                    ("confirmado" if supplier_state == "confirmado" else "pendente", entity_id, document_id),
                )
                conn.execute(
                    """UPDATE arquivos_fornecedores SET status_identificacao='confirmado'
                       WHERE fornecedor_id=? AND documento_id=?
                         AND ?='confirmado'""",
                    (entity_id, document_id, supplier_state),
                )
                updated_entities += 1
            elif entity == "dimensao":
                dimension_state = "informado" if state in {"validado", "corrigido"} else (
                    "ilegivel" if state == "rejeitado" else "pendente_validacao"
                )
                conn.execute(
                    "UPDATE dimensoes SET status_dimensoes=? WHERE dimensao_id=?",
                    (dimension_state, entity_id),
                )
                updated_entities += 1

        associations = conn.execute(
            """SELECT pt.produto_tabela_id,p.status_identificacao,t.status_validacao AS tabela_status,
                      COUNT(v.variacao_id) AS total_variacoes,
                      COUNT(CASE WHEN v.status_validacao IN ('nao_validado','pendente') THEN 1 END) AS pendentes,
                      COUNT(CASE WHEN v.status_validacao IN ('validado','corrigido') THEN 1 END) AS aprovadas,
                      COUNT(CASE WHEN v.status_validacao='corrigido' THEN 1 END) AS corrigidas,
                      COUNT(CASE WHEN v.status_validacao='rejeitado' THEN 1 END) AS rejeitadas
               FROM produtos_tabela pt
               JOIN produtos p ON p.produto_id=pt.produto_id
               JOIN tabelas_precos t ON t.tabela_id=pt.tabela_id
               LEFT JOIN variacoes_produto v ON v.produto_tabela_id=pt.produto_tabela_id
               WHERE t.documento_id=?
               GROUP BY pt.produto_tabela_id,p.status_identificacao,t.status_validacao""",
            (document_id,),
        ).fetchall()
        for row in associations:
            if row["status_identificacao"] != "confirmado" or row["tabela_status"] not in {"validado", "corrigido"}:
                state = "pendente"
            elif row["pendentes"]:
                state = "pendente"
            elif row["aprovadas"]:
                state = "corrigido" if row["corrigidas"] else "validado"
            elif row["total_variacoes"] and row["rejeitadas"] == row["total_variacoes"]:
                state = "rejeitado"
            else:
                state = "nao_validado"
            conn.execute(
                "UPDATE produtos_tabela SET status_validacao=? WHERE produto_tabela_id=?",
                (state, int(row["produto_tabela_id"])),
            )
            updated_associations += 1

    return {"entidades": updated_entities, "associacoes": updated_associations}


def open_alerts(document_id: int, database_path: str | Path | None = None) -> list[dict]:
    with database_connection(database_path or DEFAULT_DATABASE_PATH) as conn:
        rows = conn.execute(
            """SELECT al.alerta_id, al.tipo_alerta, al.descricao, al.status_alerta,
                      pg.numero_pagina, a.nome_original
               FROM alertas_extracao al
               LEFT JOIN evidencias_extracao ev ON ev.evidencia_id=al.evidencia_id
               LEFT JOIN paginas_documento pg ON pg.pagina_id=ev.pagina_id
               LEFT JOIN arquivos_documento a ON a.arquivo_id=pg.arquivo_id
               LEFT JOIN interpretacoes_evidencias ie ON ie.evidencia_id=ev.evidencia_id
               LEFT JOIN dados_interpretados di ON di.interpretacao_id=COALESCE(al.interpretacao_id,ie.interpretacao_id)
               LEFT JOIN execucoes_processamento ex ON ex.execucao_id=di.execucao_id
               WHERE al.status_alerta <> 'resolvido'
                 AND (ex.documento_id=? OR ev.execucao_id IN
                      (SELECT execucao_id FROM execucoes_processamento WHERE documento_id=?))
               GROUP BY al.alerta_id ORDER BY al.data_criacao DESC""",
            (document_id, document_id),
        ).fetchall()
    return [dict(row) for row in rows]
