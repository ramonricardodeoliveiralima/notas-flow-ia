
from ocr_engine import OCREngine

image_path = "outputs/images/pagina_5_imagem_1.jpg"

configurations = {
    "PSM 3": "--psm 3",
    "PSM 4": "--psm 4",
    "PSM 6": "--psm 6",
    "PSM 11": "--psm 11",
}

for name, config in configurations.items():
    print(f"\n{'=' * 50}")
    print(f"CONFIGURAÇÃO: {name}")
    print("=" * 50)

    engine = OCREngine(config=config)

    text = engine.extract_text(image_path)

    for line in text.splitlines():
        if line.strip():
            print(line)
