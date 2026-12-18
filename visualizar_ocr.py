
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ocr_engine import OCREngine


IMAGE_PATH = Path("outputs/preprocessing/03_nitidez.png")
OUTPUT_DIR = Path("outputs/diagnostics")
OUTPUT_PATH = OUTPUT_DIR / "ocr_visualizacao.png"


def main():
    if not IMAGE_PATH.is_file():
        raise FileNotFoundError(
            f"Imagem não encontrada: {IMAGE_PATH}"
        )

    engine = OCREngine(config="--psm 3")
    words = engine.extract_data(IMAGE_PATH)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    with Image.open(IMAGE_PATH) as original:
        image = original.convert("RGB")
        draw = ImageDraw.Draw(image)

        try:
            font = ImageFont.truetype("arial.ttf", 13)
        except OSError:
            font = ImageFont.load_default()

        for word in words:
            left = word["left"]
            top = word["top"]
            right = left + word["width"]
            bottom = top + word["height"]

            confidence = word["confidence"]

            if confidence >= 85:
                outline = "green"
            elif confidence >= 60:
                outline = "orange"
            else:
                outline = "red"

            draw.rectangle(
                (left, top, right, bottom),
                outline=outline,
                width=2,
            )

            draw.text(
                (left, max(0, top - 15)),
                word["text"],
                fill=outline,
                font=font,
            )

        image.save(OUTPUT_PATH)

    print("VISUALIZAÇÃO GERADA")
    print(f"PALAVRAS: {len(words)}")
    print(f"ARQUIVO: {OUTPUT_PATH.resolve()}")


if __name__ == "__main__":
    main()
