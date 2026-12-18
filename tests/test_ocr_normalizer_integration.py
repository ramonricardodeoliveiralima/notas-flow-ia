
from pathlib import Path

from ocr_engine import OCREngine
from text_normalizer import TextNormalizer


BASE_DIR = Path(__file__).resolve().parent.parent

IMAGE_PATH = (
    BASE_DIR
    / "outputs"
    / "images"
    / "pagina_5_imagem_1.jpg"
)


def test_ocr_and_text_normalization():
    # 1. Verifica se a imagem existe.
    assert IMAGE_PATH.is_file(), (
        f"Imagem de teste não encontrada: {IMAGE_PATH}"
    )

    # 2. Executa o OCR.
    engine = OCREngine()
    original_text = engine.extract_text(IMAGE_PATH)

    assert original_text.strip(), "O OCR não retornou texto."

    # 3. Normaliza o texto.
    normalized_text = TextNormalizer.normalize(original_text)

    # 4. Verifica se os caracteres acentuados foram preservados
    # no texto original.
    assert "Juçara" in original_text
    assert "Móveis" in original_text
    assert "Código" in original_text
    assert "Lançamentos" in original_text

    # 5. Verifica a comparação sem diferenciar maiúsculas.
    assert TextNormalizer.normalize("JUÇARA") in normalized_text

    # 6. Verifica se os códigos e preços continuam presentes.
    assert "juc-01" in normalized_text
    assert "cal-01" in normalized_text

    assert "5.290,00" in normalized_text
    assert "5.640,00" in normalized_text
    assert "6.180,00" in normalized_text
    assert "7.350,00" in normalized_text
    assert "3.780,00" in normalized_text
    assert "4.250,00" in normalized_text

    # 7. Confirma que a normalização não alterou o texto original.
    assert "JUC-01" in original_text
    assert "CAL-01" in original_text

    # 8. Exibe informações para inspeção.
    print("\n=== TESTE DE INTEGRAÇÃO ===")
    print("Texto original:", len(original_text), "caracteres")
    print("Texto normalizado:", len(normalized_text), "caracteres")
    print("Códigos e preços preservados.")
    print("OCR e normalização executados com sucesso.")


if __name__ == "__main__":
    test_ocr_and_text_normalization()
