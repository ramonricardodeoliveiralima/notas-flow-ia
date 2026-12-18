from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from condition_interpreter import ConditionInterpreter, _general_condition, _numbered_conditions


def test_extracts_seven_numbered_general_conditions():
    sample = """Condições gerais
1.
Preços em reais (R$), por unidade, sem IPI. O IPI de 5% é destacado na nota fiscal.
2.
Preços para entrega na cidade do Rio de Janeiro. Para outras cidades, o frete é cotado à parte.
3.
Prazo de produção: 45 dias úteis após a confirmação do pedido e o pagamento do sinal.
4.
Pagamento: 30% de sinal e o restante na entrega. Desconto de 3% para pagamento à vista.
5.
Tecido do cliente (COM): usar o preço da Grade 1 e somar 8%. O cliente envia 10% a mais de tecido.
6.
Medidas em centímetros (largura × profundidade × altura), com variação de até 2 cm.
7.
Preços sujeitos a alteração sem aviso. Vale a tabela vigente na data do pedido.
Grades de tecido
Grade 1
Linho misto e algodão"""
    conditions = _numbered_conditions(sample)
    assert len(conditions) == 7
    assert "IPI de 5%" in conditions[0]
    assert "Rio de Janeiro" in conditions[1]
    assert "45 dias úteis" in conditions[2]
    assert "Desconto de 3%" in conditions[3]
    assert "somar 8%" in conditions[4]
    assert "variação de até 2 cm" in conditions[5]
    assert "tabela vigente" in conditions[6]


def test_extracts_inline_numbered_conditions_without_absorbing_following_sections():
    sample = """Condições gerais
1. Preços em reais por unidade, sem IPI.
2. Entrega no Rio de Janeiro; frete à parte.
3. Prazo de produção: 45 dias úteis.
4. Pagamento: 30% de sinal.
5. Tecido do cliente: acréscimo de 8%.
6. Medidas em centímetros.
7. Preços sujeitos a alteração sem aviso.
Grades de tecido
Grade 1            Linho misto e algodão"""
    conditions = _numbered_conditions(sample)
    assert len(conditions) == 7
    assert conditions[6] == "Preços sujeitos a alteração sem aviso."
    assert "Grades de tecido" not in conditions[6]


def test_parses_structured_fields_without_applying_calculations():
    parsed = _general_condition(
        "Tecido do cliente (COM): usar o preço da Grade 1 e somar 8%. O cliente envia 10% a mais de tecido.",
        evidence_id=1,
        table_id=1,
    )
    assert parsed.tipo_condicao == "material_fornecido_pelo_cliente"
    assert parsed.escopo == "tabela"
    assert parsed.interpretacao["acrescimo_percentual_sobre_grade_1"] == "8"
    assert parsed.interpretacao["material_adicional_percentual"] == "10"
    assert "preco_calculado" not in parsed.interpretacao


def test_interprets_and_persists_sample_conditions_idempotently(tmp_path: Path, monkeypatch):
    import ocr_engine
    from database.connection import initialize_database
    from pdf_processor import PDFProcessor
    from commercial_interpreter import CommercialInterpreter
    from product_interpreter import ProductInterpreter
    from price_interpreter import PriceInterpreter

    project_root = Path(__file__).resolve().parents[1]
    source_pdf = project_root / "data" / "input" / "exemplo.pdf"
    assert source_pdf.is_file()
    pdf_copy = tmp_path / "exemplo.pdf"
    shutil.copy2(source_pdf, pdf_copy)
    database_path = tmp_path / "conditions_test.db"
    initialize_database(database_path)

    if not ocr_engine.TESSERACT_CMD.is_file():
        tesseract = shutil.which("tesseract")
        if not tesseract:
            pytest.skip("Tesseract não está instalado; teste integral requer OCR da página 5.")
        monkeypatch.setattr(ocr_engine, "TESSERACT_CMD", Path(tesseract))

    receipt = PDFProcessor(database_path).process_files([pdf_copy])
    CommercialInterpreter(database_path).interpret_receipt(receipt.documento_id)
    product_result = ProductInterpreter(database_path).interpret_receipt(receipt.documento_id)
    assert product_result.arquivos_interpretados[0].quantidade_produtos == 24
    assert product_result.arquivos_interpretados[0].quantidade_variacoes == 104
    PriceInterpreter(database_path).interpret_receipt(receipt.documento_id)

    interpreter = ConditionInterpreter(database_path)
    first = interpreter.interpret_receipt(receipt.documento_id)
    assert first.quantidade_novas == 17

    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT tipo_condicao, escopo, texto_original, interpretacao, variacao_id, preco_id, vigencia_inicio, vigencia_fim FROM condicoes_comerciais WHERE documento_id=?",
        (receipt.documento_id,),
    ).fetchall()
    types = [row["tipo_condicao"] for row in rows]
    assert types.count("preco_impostos_moeda") == 1
    assert types.count("entrega_frete") == 1
    assert types.count("prazo_producao") == 1
    assert types.count("pagamento_desconto") == 1
    assert types.count("material_fornecido_pelo_cliente") == 1
    assert types.count("padrao_medidas") == 1
    assert types.count("validade_precos") == 1
    assert types.count("composicao_grade") == 5
    validity_row = next(row for row in rows if row["tipo_condicao"] == "validade_precos")
    assert "Grades de tecido" not in validity_row["texto_original"]
    assert "saida_de_linha" in types
    assert "promocao" in types
    assert "retorno_preco_normal" in types
    assert "correcao_preco_fornecedor" in types
    assert "item_nao_incluso" in types

    by_type = {row["tipo_condicao"]: row for row in rows if row["tipo_condicao"] in {
        "saida_de_linha", "promocao", "retorno_preco_normal", "correcao_preco_fornecedor"
    }}
    assert by_type["saida_de_linha"]["escopo"] == "variacao"
    assert by_type["saida_de_linha"]["variacao_id"] is not None
    assert by_type["saida_de_linha"]["preco_id"] is None
    assert by_type["saida_de_linha"]["vigencia_fim"] == "2027-03-31"
    exclusion = next(row for row in rows if row["tipo_condicao"] == "item_nao_incluso")
    assert exclusion["texto_original"] == "Almofadas decorativas não inclusas."
    assert "Pedidos com tecido" not in exclusion["texto_original"]
    assert by_type["promocao"]["escopo"] == "preco"
    assert by_type["promocao"]["vigencia_fim"] == "2027-01-31"
    assert by_type["retorno_preco_normal"]["vigencia_inicio"] == "2027-02-01"
    assert by_type["correcao_preco_fornecedor"]["escopo"] == "preco"

    # Toda condição fica ligada à evidência e à execução de origem.
    linked = connection.execute(
        """SELECT COUNT(*) FROM condicoes_comerciais c
           JOIN dados_interpretados d ON d.entidade_destino='condicao' AND d.entidade_destino_id=c.condicao_id
           JOIN interpretacoes_evidencias ie ON ie.interpretacao_id=d.interpretacao_id
           WHERE c.documento_id=?""", (receipt.documento_id,)
    ).fetchone()[0]
    assert linked == len(rows)
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    count_before = connection.execute("SELECT COUNT(*) FROM condicoes_comerciais WHERE documento_id=?", (receipt.documento_id,)).fetchone()[0]
    connection.close()

    # Simula a classificação anterior incorreta da saída de linha como preço.
    # A nova execução deve reconciliar o registro existente sem duplicá-lo.
    connection = sqlite3.connect(database_path)
    connection.execute(
        """UPDATE condicoes_comerciais SET escopo='preco', variacao_id=NULL,
                  preco_id=(SELECT preco_id FROM precos WHERE variacao_id=? ORDER BY preco_id LIMIT 1)
           WHERE documento_id=? AND tipo_condicao='saida_de_linha'""",
        (by_type["saida_de_linha"]["variacao_id"], receipt.documento_id),
    )
    connection.execute(
        """UPDATE condicoes_comerciais
           SET texto_original = texto_original || ' Pedidos com tecido do cliente (COM): ver as condições na página 1.'
           WHERE documento_id=? AND tipo_condicao='item_nao_incluso'""",
        (receipt.documento_id,),
    )
    connection.commit()
    connection.close()

    second = interpreter.interpret_receipt(receipt.documento_id)
    connection = sqlite3.connect(database_path)
    count_after = connection.execute("SELECT COUNT(*) FROM condicoes_comerciais WHERE documento_id=?", (receipt.documento_id,)).fetchone()[0]
    corrected_scope = connection.execute(
        "SELECT escopo, variacao_id, preco_id FROM condicoes_comerciais WHERE documento_id=? AND tipo_condicao='saida_de_linha'",
        (receipt.documento_id,),
    ).fetchone()
    corrected_exclusion = connection.execute(
        "SELECT texto_original FROM condicoes_comerciais WHERE documento_id=? AND tipo_condicao='item_nao_incluso'",
        (receipt.documento_id,),
    ).fetchone()
    connection.close()
    assert second.quantidade_novas == 0
    assert count_after == count_before
    assert corrected_scope[0] == "variacao"
    assert corrected_scope[1] is not None
    assert corrected_scope[2] is None
    assert corrected_exclusion[0] == "Almofadas decorativas não inclusas."
