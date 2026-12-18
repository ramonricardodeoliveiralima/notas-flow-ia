"""Orquestra o processamento completo de um recebimento PriceFlow."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from commercial_interpreter import CommercialInterpreter
from condition_interpreter import ConditionInterpreter
from database.connection import DEFAULT_DATABASE_PATH
from pdf_processor import PDFProcessor
from price_interpreter import PriceInterpreter
from product_interpreter import ProductInterpreter


def process_receipt(
    pdf_paths: Iterable[str | Path],
    *,
    database_path: str | Path | None = None,
    allow_duplicates: bool = False,
) -> dict:
    """Processa PDFs e executa os quatro interpretadores em sequência."""
    db_path = Path(database_path or DEFAULT_DATABASE_PATH).resolve()
    pdf_result = PDFProcessor(db_path).process_files(
        pdf_paths, allow_duplicates=allow_duplicates
    )
    document_id = pdf_result.documento_id
    commercial = CommercialInterpreter(db_path).interpret_receipt(document_id)
    products = ProductInterpreter(db_path).interpret_receipt(document_id)
    prices = PriceInterpreter(db_path).interpret_receipt(document_id)
    conditions = ConditionInterpreter(db_path).interpret_receipt(document_id)
    return {
        "pdf": pdf_result.to_dict(),
        "commercial": commercial.to_dict(),
        "products": products.to_dict(),
        "prices": prices.to_dict(),
        "conditions": conditions.to_dict(),
    }
