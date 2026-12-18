from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from commercial_interpreter import (
    CommercialInterpretationError,
    CommercialInterpreter,
    parse_supplier_table_metadata,
)
from database.connection import initialize_database


PAGE_1 = """Oficina Modelo Móveis
Móveis em madeira maciça e estofados sob encomenda
TABELA DE PREÇOS Nº 27
Vigência a partir de 04/01/2027
Substitui a tabela nº 26
Atendimento ao lojista
comercial@oficinamodelo.example · (00) 0000-0000
Rua Exemplo, 100 · Distrito Industrial · Cidade Exemplo
CNPJ 00.000.000/0001-00
"""
PAGE_5 = """Oficina Modelo Móveis Tabela de preços nº 27 - vigência a partir de 04/01/2027
Lançamentos 2027
Poltrona Juçara JUC-01
"""


@pytest.fixture()
def database(tmp_path: Path) -> Path:
    db_path = tmp_path / "priceflow_test.db"
    initialize_database(db_path)
    return db_path


def _seed_receipt(db_path: Path, files: list[list[str]]) -> int:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            """INSERT INTO documentos
               (codigo_pf, data_recebimento, status_processamento, status_documento, data_criacao)
               VALUES ('PF-20261218-000001', '2026-12-18T08:00:00-03:00', 'concluido', 'ativo',
                       '2026-12-18T08:00:00-03:00')"""
        )
        document_id = int(connection.execute("SELECT last_insert_rowid()").fetchone()[0])
        connection.execute(
            """INSERT INTO execucoes_processamento
               (documento_id, numero_execucao, versao_motor, status_execucao, data_inicio, data_fim)
               VALUES (?, 1, 'pdf_processor-test', 'concluida', '2026-12-18T08:00:00-03:00',
                       '2026-12-18T08:01:00-03:00')""",
            (document_id,),
        )
        execution_id = int(connection.execute("SELECT last_insert_rowid()").fetchone()[0])
        for file_index, page_texts in enumerate(files, start=1):
            connection.execute(
                """INSERT INTO arquivos_documento
                   (documento_id, nome_original, caminho_arquivo, hash_sha256, quantidade_paginas,
                    status_processamento, status_arquivo, data_recebimento)
                   VALUES (?, ?, ?, ?, ?, 'extraido', 'ativo', '2026-12-18T08:00:00-03:00')""",
                (document_id, f"fornecedor_{file_index}.pdf", f"/tmp/fornecedor_{file_index}.pdf",
                 f"{file_index:064x}", len(page_texts)),
            )
            file_id = int(connection.execute("SELECT last_insert_rowid()").fetchone()[0])
            for page_number, text in enumerate(page_texts, start=1):
                connection.execute(
                    """INSERT INTO paginas_documento (arquivo_id, numero_pagina, tipo_conteudo, status_extracao)
                       VALUES (?, ?, 'texto', 'extraido')""",
                    (file_id, page_number),
                )
                page_id = int(connection.execute("SELECT last_insert_rowid()").fetchone()[0])
                connection.execute(
                    """INSERT INTO evidencias_extracao
                       (pagina_id, execucao_id, texto_original, coordenadas, confianca_ocr,
                        metodo_extracao, data_extracao)
                       VALUES (?, ?, ?, NULL, NULL, 'texto_nativo', '2026-12-18T08:00:00-03:00')""",
                    (page_id, execution_id, text),
                )
        connection.commit()
        return document_id
    finally:
        connection.close()


def test_parses_supplier_table_and_original_date():
    pages = [
        {"evidencia_id": 1, "texto_original": PAGE_1, "arquivo_id": 1, "numero_pagina": 1},
        {"evidencia_id": 2, "texto_original": PAGE_5, "arquivo_id": 1, "numero_pagina": 5},
    ]

    metadata = parse_supplier_table_metadata(pages)

    assert metadata.supplier_name == "Oficina Modelo Móveis"
    assert metadata.table_number == "27"
    assert metadata.validity_start_original == "04/01/2027"
    assert metadata.validity_start_iso == "2027-01-04"
    assert metadata.supersedes_table_number == "26"
    assert metadata.cnpj_original == "00.000.000/0001-00"
    assert metadata.contact_original is not None
    assert "comercial@oficinamodelo.example" in metadata.contact_original


def test_persists_supplier_table_and_evidence_links(database: Path):
    document_id = _seed_receipt(database, [[PAGE_1, PAGE_5]])

    result = CommercialInterpreter(database).interpret_receipt(document_id)

    assert result.status == "metadados_interpretados"
    assert len(result.arquivos_interpretados) == 1
    item = result.arquivos_interpretados[0]
    assert item.fornecedor == "Oficina Modelo Móveis"
    assert item.numero_tabela == "27"
    assert item.vigencia_inicio == "2027-01-04"

    connection = sqlite3.connect(database)
    try:
        assert connection.execute("SELECT COUNT(*) FROM fornecedores").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM tabelas_precos").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM arquivos_fornecedores").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM dados_interpretados").fetchone()[0] >= 4
        assert connection.execute("SELECT COUNT(*) FROM interpretacoes_evidencias").fetchone()[0] >= 4
        table = connection.execute(
            "SELECT numero_tabela_original, vigencia_inicio_original, vigencia_inicio, tabela_substituida_id "
            "FROM tabelas_precos"
        ).fetchone()
        assert table == ("27", "04/01/2027", "2027-01-04", None)
    finally:
        connection.close()


def test_interpretation_is_idempotent_for_same_receipt(database: Path):
    document_id = _seed_receipt(database, [[PAGE_1, PAGE_5]])
    interpreter = CommercialInterpreter(database)

    first = interpreter.interpret_receipt(document_id)
    second = interpreter.interpret_receipt(document_id)

    assert first.arquivos_interpretados[0].fornecedor_id == second.arquivos_interpretados[0].fornecedor_id
    assert first.arquivos_interpretados[0].tabela_id == second.arquivos_interpretados[0].tabela_id
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("SELECT COUNT(*) FROM fornecedores").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM tabelas_precos").fetchone()[0] == 1
    finally:
        connection.close()


def test_groups_two_files_from_same_supplier_and_separates_other_supplier(database: Path):
    second_supplier = "Casa Exemplo\nTabela de preços nº 8\nVigência a partir de 10/02/2027\n"
    document_id = _seed_receipt(database, [[PAGE_1], [PAGE_1], [second_supplier]])

    result = CommercialInterpreter(database).interpret_receipt(document_id)

    assert len(result.arquivos_interpretados) == 3
    assert result.arquivos_interpretados[0].fornecedor_id == result.arquivos_interpretados[1].fornecedor_id
    assert result.arquivos_interpretados[2].fornecedor_id != result.arquivos_interpretados[0].fornecedor_id
    assert result.arquivos_interpretados[0].tabela_id == result.arquivos_interpretados[1].tabela_id
    assert result.arquivos_interpretados[2].tabela_id != result.arquivos_interpretados[0].tabela_id


def test_rejects_conflicting_table_numbers_in_same_pdf():
    pages = [
        {"evidencia_id": 1, "texto_original": "Oficina Modelo\nTabela de preços nº 27\n", "arquivo_id": 1, "numero_pagina": 1},
        {"evidencia_id": 2, "texto_original": "Tabela de preços nº 28\n", "arquivo_id": 1, "numero_pagina": 2},
    ]
    with pytest.raises(CommercialInterpretationError, match="mais de um numero de tabela"):
        parse_supplier_table_metadata(pages)


def test_uses_supplier_name_from_table_header_not_first_commercial_condition():
    # Simula a ordem real de leitura observada no PDF: a primeira linha pode ser
    # uma condição comercial numerada, enquanto o cabeçalho aparece depois.
    pages = [
        {
            "evidencia_id": 10,
            "texto_original": (
                "1. Preços em reais (R$), por unidade, sem IPI. O IPI de 5% é destacado na nota fiscal.\n"
                "Condições gerais\n"
            ),
            "arquivo_id": 1,
            "numero_pagina": 1,
        },
        {
            "evidencia_id": 11,
            "texto_original": (
                "Oficina Modelo Móveis Tabela de preços nº 27 · vigência a partir de 04/01/2027\n"
            ),
            "arquivo_id": 1,
            "numero_pagina": 2,
        },
    ]

    metadata = parse_supplier_table_metadata(pages)

    assert metadata.supplier_name == "Oficina Modelo Móveis"
    assert metadata.supplier_evidence_id == 11
    assert metadata.table_number == "27"


def test_does_not_guess_supplier_from_numbered_commercial_condition():
    pages = [
        {
            "evidencia_id": 20,
            "texto_original": (
                "1. Preços em reais (R$), por unidade, sem IPI.\n"
                "Condições gerais\n"
                "Prazo de produção: 45 dias úteis.\n"
            ),
            "arquivo_id": 1,
            "numero_pagina": 1,
        }
    ]

    with pytest.raises(CommercialInterpretationError, match="nome do fornecedor"):
        parse_supplier_table_metadata(pages)


def test_reprocessing_repairs_wrong_unreviewed_supplier_name_without_losing_history(database: Path):
    bad_condition = "1. Preços em reais (R$), por unidade, sem IPI. O IPI de 5% é destacado na nota fiscal.\n"
    header = "Oficina Modelo Móveis Tabela de preços nº 27 · vigência a partir de 04/01/2027\n"
    cnpj = "00.000.000/0001-00"
    document_id = _seed_receipt(database, [[bad_condition, header]])

    connection = sqlite3.connect(database)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        execution_id = connection.execute(
            "SELECT execucao_id FROM execucoes_processamento WHERE documento_id = ?",
            (document_id,),
        ).fetchone()[0]
        file_id = connection.execute(
            "SELECT arquivo_id FROM arquivos_documento WHERE documento_id = ?",
            (document_id,),
        ).fetchone()[0]
        connection.execute(
            """INSERT INTO fornecedores
               (nome_fantasia, cnpj, status_cadastro, data_criacao)
               VALUES (?, ?, 'pendente', '2026-12-18T08:00:00-03:00')""",
            (bad_condition.strip(), cnpj),
        )
        supplier_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO fornecedores_documento (documento_id, fornecedor_id, status_identificacao) VALUES (?, ?, 'pendente')",
            (document_id, supplier_id),
        )
        connection.execute(
            """INSERT INTO arquivos_fornecedores
               (arquivo_id, documento_id, fornecedor_id, status_identificacao)
               VALUES (?, ?, ?, 'pendente')""",
            (file_id, document_id, supplier_id),
        )
        connection.execute(
            """INSERT INTO dados_interpretados
               (entidade_destino, entidade_destino_id, campo_destino, valor_original,
                valor_interpretado, status_interpretacao, execucao_id)
               VALUES ('fornecedor', ?, 'nome_fantasia', ?, ?, 'interpretado', ?)""",
            (supplier_id, bad_condition.strip(), bad_condition.strip(), execution_id),
        )
        old_interpretation_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.commit()
    finally:
        connection.close()

    result = CommercialInterpreter(database).interpret_receipt(document_id)

    assert result.arquivos_interpretados[0].fornecedor == "Oficina Modelo Móveis"
    assert result.arquivos_interpretados[0].fornecedor_id == supplier_id

    connection = sqlite3.connect(database)
    try:
        supplier = connection.execute(
            "SELECT nome_fantasia FROM fornecedores WHERE fornecedor_id = ?",
            (supplier_id,),
        ).fetchone()
        assert supplier == ("Oficina Modelo Móveis",)
        assert connection.execute("SELECT COUNT(*) FROM fornecedores").fetchone()[0] == 1
        old_status = connection.execute(
            "SELECT status_interpretacao FROM dados_interpretados WHERE interpretacao_id = ?",
            (old_interpretation_id,),
        ).fetchone()
        assert old_status == ("rejeitado",)
        assert connection.execute(
            """SELECT COUNT(*) FROM dados_interpretados
               WHERE entidade_destino = 'fornecedor' AND entidade_destino_id = ?
                 AND campo_destino = 'nome_fantasia' AND valor_interpretado = 'Oficina Modelo Móveis'""",
            (supplier_id,),
        ).fetchone()[0] == 1
    finally:
        connection.close()
