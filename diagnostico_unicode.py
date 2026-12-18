
from pathlib import Path
import unicodedata

from ocr_engine import OCREngine


BASE_DIR = Path(__file__).resolve().parent

IMAGE_PATH = (
    BASE_DIR
    / "outputs"
    / "images"
    / "pagina_5_imagem_1.jpg"
)


def main():
    engine = OCREngine()
    text = engine.extract_text(IMAGE_PATH)

    print("\n=== TEXTO RECONHECIDO PELO OCR ===")
    print(text)

    print("\n=== REPRESENTAÇÃO UNICODE ===")
    print(repr(text))

    print("\n=== CARACTERES NÃO ASCII ===")

    found = False

    for character in sorted(set(text)):
        if ord(character) > 127:
            found = True

            print(
                f"Caractere: {character!r} | "
                f"Unicode: U+{ord(character):04X} | "
                f"Nome: {unicodedata.name(character, 'DESCONHECIDO')}"
            )

    if not found:
        print("Nenhum caractere não ASCII encontrado.")

    print("\n=== VERIFICAÇÃO DE PALAVRAS ===")

    for term in ["Juçara", "Móveis", "Código", "Lançamentos"]:
        print(f"{term}: {term.casefold() in text.casefold()}")

    print("\n=== CODIFICAÇÃO DO TERMINAL ===")
    print("Encoding:", __import__("sys").stdout.encoding)


if __name__ == "__main__":
    main()
