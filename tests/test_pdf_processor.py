from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import fitz
from PIL import Image
import pytest

from database.connection import database_connection, initialize_database
from pdf_processor import DuplicatePDFError, PDFProcessor


class FakeOCREngine:
    def __init__(self, words=None, error=None):
        self.words = words or [
            {"text": "Poltrona", "confidence": 96.0, "left": 100, "top": 100, "width": 100, "height": 30,
             "page_num": 1, "block_num": 1, "par_num": 1, "line_num": 1, "word_num": 1},
            {"text": "Juçara", "confidence": 94.0, "left": 210, "top": 100, "width": 90, "height": 30,
             "page_num": 1, "block_num": 1, "par_num": 1, "line_num": 1, "word_num": 2},
        ]
        self.error = error
        self.calls = []

    def extract_data(self, image_path):
        self.calls.append(Path(image_path))
        if self.error:
            raise self.error
        assert Path(image_path).is_file()
        return self.words


def _make_native_pdf(path: Path, text: str = "Fornecedor Teste\nTabela de preços 15\nProduto ABC-01") -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((60, 70), text, fontsize=12)
    doc.save(path)
    doc.close()
    return path


def _make_image_pdf(path: Path) -> Path:
    image_path = path.with_suffix(".png")
    Image.new("RGB", (500, 700), "white").save(image_path)
    doc = fitz.open()
    page = doc.new_page()
    page.insert_image(page.rect, filename=str(image_path))
    doc.save(path)
    doc.close()
    image_path.unlink()
    return path


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    path = tmp_path / "priceflow.db"
    initialize_database(path)
    return path


def test_processes_native_pdf_and_persists_page_evidence(database_path: Path, tmp_path: Path) -> None:
    pdf_path = _make_native_pdf(tmp_path / "native.pdf")
    processor = PDFProcessor(database_path=database_path)

    result = processor.process_files(
        [pdf_path],
        received_at=datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc),
    )

    assert result.codigo_pf == "PF-20261218-000001"
    assert result.status == "concluido"
    assert result.arquivos[0].paginas_texto_nativo == 1
    assert result.arquivos[0].paginas_ocr == 0
    with database_connection(database_path) as connection:
        page = connection.execute(
            """SELECT pg.numero_pagina, pg.status_extracao, ev.metodo_extracao,
                      ev.texto_original, ev.coordenadas
               FROM paginas_documento pg
               JOIN evidencias_extracao ev ON ev.pagina_id = pg.pagina_id
               WHERE pg.arquivo_id = ?""",
            (result.arquivos[0].arquivo_id,),
        ).fetchone()
    assert page["numero_pagina"] == 1
    assert page["status_extracao"] == "extraido"
    assert page["metodo_extracao"] == "texto_nativo"
    assert "Fornecedor Teste" in page["texto_original"]
    assert '"coordinate_system": "pdf_points"' in page["coordenadas"]


def test_uses_ocr_for_image_only_page_and_saves_confidence(database_path: Path, tmp_path: Path) -> None:
    pdf_path = _make_image_pdf(tmp_path / "scanned.pdf")
    fake_ocr = FakeOCREngine()
    result = PDFProcessor(database_path=database_path, ocr_engine=fake_ocr).process_files([pdf_path])

    assert result.status == "concluido"
    assert result.arquivos[0].paginas_ocr == 1
    assert len(fake_ocr.calls) == 1
    with database_connection(database_path) as connection:
        evidence = connection.execute(
            "SELECT metodo_extracao, texto_original, confianca_ocr FROM evidencias_extracao"
        ).fetchone()
    assert evidence["metodo_extracao"] == "ocr"
    assert evidence["texto_original"] == "Poltrona Juçara"
    assert evidence["confianca_ocr"] == pytest.approx(95.0)


def test_sample_pdf_uses_native_text_and_ocr_fallback(database_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    sample_pdf = project_root / "data" / "input" / "exemplo.pdf"
    if not sample_pdf.is_file():
        pytest.skip("PDF de exemplo nao esta disponivel nesta copia do projeto")

    fake_ocr = FakeOCREngine()
    result = PDFProcessor(database_path=database_path, ocr_engine=fake_ocr).process_files([sample_pdf])

    assert result.arquivos[0].quantidade_paginas == 5
    assert result.arquivos[0].paginas_texto_nativo == 4
    assert result.arquivos[0].paginas_ocr == 1
    assert result.arquivos[0].paginas_com_falha == 0
    assert result.status == "concluido"
    with database_connection(database_path) as connection:
        methods = [row[0] for row in connection.execute(
            "SELECT metodo_extracao FROM evidencias_extracao ORDER BY evidencia_id"
        ).fetchall()]
    assert methods == ["texto_nativo"] * 4 + ["ocr"]


def test_multiple_pdfs_share_one_receipt(database_path: Path, tmp_path: Path) -> None:
    first = _make_native_pdf(tmp_path / "first.pdf", "Fornecedor A\nTabela A")
    second = _make_native_pdf(tmp_path / "second.pdf", "Fornecedor B\nTabela B")
    result = PDFProcessor(database_path=database_path).process_files([first, second])

    assert result.quantidade_arquivos == 2
    assert result.codigo_pf.count("PF-") == 1
    assert all(item.status == "extraido" for item in result.arquivos)
    with database_connection(database_path) as connection:
        receipt_count = connection.execute("SELECT COUNT(*) FROM documentos").fetchone()[0]
        file_receipts = connection.execute(
            "SELECT COUNT(DISTINCT documento_id) FROM arquivos_documento"
        ).fetchone()[0]
    assert receipt_count == 1
    assert file_receipts == 1


def test_duplicate_is_reported_without_creating_new_receipt(database_path: Path, tmp_path: Path) -> None:
    pdf_path = _make_native_pdf(tmp_path / "repeat.pdf")
    processor = PDFProcessor(database_path=database_path)
    first = processor.process_files([pdf_path])

    with pytest.raises(DuplicatePDFError) as error:
        processor.process_files([pdf_path])

    assert error.value.duplicates[0].existing_receipt_code == first.codigo_pf
    with database_connection(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM documentos").fetchone()[0] == 1


def test_duplicate_can_be_processed_after_explicit_confirmation(database_path: Path, tmp_path: Path) -> None:
    pdf_path = _make_native_pdf(tmp_path / "repeat_confirmed.pdf")
    processor = PDFProcessor(database_path=database_path)
    first = processor.process_files([pdf_path])
    second = processor.process_files([pdf_path], allow_duplicates=True)

    assert second.codigo_pf != first.codigo_pf
    with database_connection(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM documentos").fetchone()[0] == 2


def test_ocr_failure_is_saved_as_pending_alert(database_path: Path, tmp_path: Path) -> None:
    pdf_path = _make_image_pdf(tmp_path / "ocr_failure.pdf")
    fake_ocr = FakeOCREngine(error=RuntimeError("Tesseract indisponivel"))
    result = PDFProcessor(database_path=database_path, ocr_engine=fake_ocr).process_files([pdf_path])

    assert result.status == "erro"
    assert result.arquivos[0].status == "falha_leitura"
    with database_connection(database_path) as connection:
        alert = connection.execute(
            "SELECT tipo_alerta, descricao, status_alerta FROM alertas_extracao"
        ).fetchone()
        evidence = connection.execute(
            "SELECT texto_original, metodo_extracao FROM evidencias_extracao"
        ).fetchone()
    assert alert["tipo_alerta"] == "falha_ocr"
    assert "Tesseract indisponivel" in alert["descricao"]
    assert alert["status_alerta"] == "aberto"
    assert evidence["texto_original"] == ""
    assert evidence["metodo_extracao"] == "ocr"
