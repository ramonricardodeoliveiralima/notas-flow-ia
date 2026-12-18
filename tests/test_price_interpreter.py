from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from price_interpreter import PriceInterpreter, _parse_money, _tokens


def test_parses_brazilian_values_and_document_statuses():
    assert _parse_money("R$ 1.890,00") == 1890
    assert _parse_money("R$ 2.350") == 2350
    tokens = _tokens("5.290,00 — sob consulta")
    assert [(item["value"], item["status"]) for item in tokens] == [
        (pytest.approx(5290), "informado"),
        (None, "nao_informado"),
        (None, "sob_consulta"),
    ]


def test_interprets_sample_prices_corrections_and_reprocessing(tmp_path: Path, monkeypatch):
    import ocr_engine
    from database.connection import initialize_database
    from pdf_processor import PDFProcessor
    from commercial_interpreter import CommercialInterpreter
    from product_interpreter import ProductInterpreter

    project_root = Path(__file__).resolve().parents[1]
    source_pdf = project_root / "data" / "input" / "exemplo.pdf"
    assert source_pdf.is_file(), "O PDF de exemplo precisa estar em data/input/exemplo.pdf"
    pdf_copy = tmp_path / "exemplo.pdf"
    shutil.copy2(source_pdf, pdf_copy)

    database_path = tmp_path / "priceflow_test.db"
    initialize_database(database_path)

    # No Windows, usa o caminho Tesseract ja configurado pelo projeto.
    # Em ambientes de teste que nao sejam Windows, usa o executavel do PATH.
    if not ocr_engine.TESSERACT_CMD.is_file():
        system_tesseract = shutil.which("tesseract")
        if not system_tesseract:
            pytest.skip("Tesseract nao esta instalado; teste integral requer OCR da pagina 5.")
        monkeypatch.setattr(ocr_engine, "TESSERACT_CMD", Path(system_tesseract))

    receipt = PDFProcessor(database_path).process_files([pdf_copy])
    assert receipt.status == "concluido"
    assert receipt.quantidade_paginas == 5

    CommercialInterpreter(database_path).interpret_receipt(receipt.documento_id)
    products = ProductInterpreter(database_path).interpret_receipt(receipt.documento_id)
    assert products.arquivos_interpretados[0].quantidade_produtos == 24
    assert products.arquivos_interpretados[0].quantidade_variacoes == 104

    interpreter = PriceInterpreter(database_path)
    first_result = interpreter.interpret_receipt(receipt.documento_id).to_dict()
    assert first_result["quantidade_variacoes"] == 104
    assert first_result["quantidade_precos"] == 105
    assert first_result["arquivos_interpretados"][0]["quantidade_correcoes"] == 1

    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row

    # Cada uma das 104 variacoes ativas tem ao menos um registro de preco/status.
    coverage = connection.execute(
        """SELECT COUNT(DISTINCT v.variacao_id)
           FROM variacoes_produto v
           JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
           WHERE pt.tabela_id=1 AND v.status_validacao<>'rejeitado'
             AND EXISTS (SELECT 1 FROM precos pr
                         WHERE pr.variacao_id=v.variacao_id AND pr.status_validacao<>'rejeitado')"""
    ).fetchone()[0]
    assert coverage == 104

    # JAT-02 / Grade 2 preserva exatamente o valor incomum e gera alerta documental.
    jat02 = connection.execute(
        """SELECT pr.valor,pr.status_preco FROM precos pr
           JOIN variacoes_produto v ON v.variacao_id=pr.variacao_id
           JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
           JOIN produtos p ON p.produto_id=pt.produto_id
           WHERE p.codigo_produto_original='JAT-02' AND v.identificador_variacao='Grade 2'
             AND pr.status_validacao<>'rejeitado'"""
    ).fetchone()
    assert jat02["valor"] == 1389
    assert jat02["status_preco"] == "informado"
    alert_count = connection.execute(
        "SELECT COUNT(*) FROM alertas_extracao WHERE tipo_alerta='preco_atipico' AND status_alerta='aberto'"
    ).fetchone()[0]
    assert alert_count == 1

    # CAM-01 / Couro mantem o valor impresso como historico rejeitado e registra a correcao do fornecedor.
    cam_rows = connection.execute(
        """SELECT pr.valor,pr.status_validacao,pr.tipo_preco,pr.texto_original
           FROM precos pr JOIN variacoes_produto v ON v.variacao_id=pr.variacao_id
           JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
           JOIN produtos p ON p.produto_id=pt.produto_id
           WHERE p.codigo_produto_original='CAM-01' AND v.identificador_variacao='Couro'
           ORDER BY pr.valor"""
    ).fetchall()
    assert [(row["valor"], row["status_validacao"]) for row in cam_rows] == [
        (7490, "rejeitado"), (7940, "corrigido")
    ]
    assert "valor impresso" in cam_rows[1]["texto_original"].casefold()

    # ALE-65 / Freijo guarda a promocao e o preco normal futuro separadamente.
    ale_rows = connection.execute(
        """SELECT pr.valor,pr.tipo_preco,pr.vigencia_inicio,pr.vigencia_fim
           FROM precos pr JOIN variacoes_produto v ON v.variacao_id=pr.variacao_id
           JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
           JOIN produtos p ON p.produto_id=pt.produto_id
           WHERE p.codigo_produto_original='ALE-65' AND v.identificador_variacao='Freijó*'
             AND pr.status_validacao<>'rejeitado' ORDER BY pr.valor DESC"""
    ).fetchall()
    assert [(row["valor"], row["tipo_preco"], row["vigencia_inicio"], row["vigencia_fim"]) for row in ale_rows] == [
        (1650, "normal", "2027-02-01", None),
        (1390, "promocional", "2027-01-04", "2027-01-31"),
    ]

    # Ausencia e consulta nao sao convertidas em zero.
    missing = connection.execute(
        """SELECT pr.valor,pr.status_preco FROM precos pr
           JOIN variacoes_produto v ON v.variacao_id=pr.variacao_id
           JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
           JOIN produtos p ON p.produto_id=pt.produto_id
           WHERE p.codigo_produto_original='JUC-01' AND v.identificador_variacao='Grade 4'"""
    ).fetchone()
    assert missing["valor"] is None and missing["status_preco"] == "nao_informado"
    consultation = connection.execute(
        """SELECT pr.valor,pr.status_preco FROM precos pr
           JOIN variacoes_produto v ON v.variacao_id=pr.variacao_id
           JOIN produtos_tabela pt ON pt.produto_tabela_id=v.produto_tabela_id
           JOIN produtos p ON p.produto_id=pt.produto_id
           WHERE p.codigo_produto_original='ARD-160' AND v.identificador_variacao='Laca colorida'"""
    ).fetchone()
    assert consultation["valor"] is None and consultation["status_preco"] == "sob_consulta"

    # Unidade, quantidade e moeda sao obtidas das declaracoes do proprio documento.
    commercial_defaults = connection.execute(
        """SELECT COUNT(*) FROM precos WHERE moeda='BRL'
           AND unidade_comercial_original='unidade' AND quantidade_comercial=1"""
    ).fetchone()[0]
    assert commercial_defaults == 106

    # Evidencias foram relacionadas às interpretacoes dos precos.
    evidence_links = connection.execute(
        """SELECT COUNT(*) FROM dados_interpretados di
           JOIN interpretacoes_evidencias ie ON ie.interpretacao_id=di.interpretacao_id
           WHERE di.entidade_destino='preco' AND di.campo_destino='valor'"""
    ).fetchone()[0]
    assert evidence_links >= 105
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

    total_before = connection.execute("SELECT COUNT(*) FROM precos").fetchone()[0]
    interpretations_before = connection.execute(
        "SELECT COUNT(*) FROM dados_interpretados WHERE entidade_destino='preco'"
    ).fetchone()[0]
    connection.close()

    # Reprocessamento da interpretacao de precos nao cria duplicidades.
    second_result = interpreter.interpret_receipt(receipt.documento_id).to_dict()
    connection = sqlite3.connect(database_path)
    assert connection.execute("SELECT COUNT(*) FROM precos").fetchone()[0] == total_before
    assert connection.execute(
        "SELECT COUNT(*) FROM dados_interpretados WHERE entidade_destino='preco'"
    ).fetchone()[0] == interpretations_before
    assert connection.execute(
        "SELECT COUNT(*) FROM alertas_extracao WHERE tipo_alerta='preco_atipico'"
    ).fetchone()[0] == 1
    connection.close()
    assert second_result["quantidade_precos"] == first_result["quantidade_precos"]
