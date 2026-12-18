
from pathlib import Path

from ocr_engine import OCREngine


IMAGES = [
    Path("outputs/images/pagina_5_imagem_1.jpg"),
    Path("outputs/preprocessing/03_nitidez.png"),
]


def main():
    engine = OCREngine(config="--psm 3")

    for image_path in IMAGES:
        print("\n" + "=" * 70)
        print(f"IMAGEM: {image_path.name}")
        print("=" * 70)

        words = engine.extract_data(image_path)

        groups = {}

        for word in words:
            key = (
                word["block_num"],
                word["par_num"],
                word["line_num"],
            )

            groups.setdefault(key, []).append(word)

        for key, group_words in sorted(groups.items()):
            group_words.sort(key=lambda item: item["left"])

            text = " ".join(
                word["text"] for word in group_words
            )

            top = min(word["top"] for word in group_words)
            left = min(word["left"] for word in group_words)

            print(
                f"BLOCO={key[0]:02} "
                f"PAR={key[1]:02} "
                f"LINHA={key[2]:02} "
                f"Y={top:4} "
                f"X={left:4} "
                f"| {text}"
            )


if __name__ == "__main__":
    main()
