
from pathlib import Path
from pypdf import PdfReader


BASE_DIR = Path(__file__).resolve().parent
PDF_PATH = BASE_DIR / "data" / "input" / "exemplo.pdf"
OUTPUT_DIR = BASE_DIR / "outputs" / "images"


def find_images(resources, visited=None):
    if visited is None:
        visited = set()

    if resources is None:
        return

    resources = resources.get_object()
    xobjects = resources.get("/XObject")

    if xobjects is None:
        return

    xobjects = xobjects.get_object()

    for name, reference in xobjects.items():
        obj = reference.get_object()

        if id(obj) in visited:
            continue

        visited.add(id(obj))

        subtype = obj.get("/Subtype")

        if subtype == "/Image":
            yield name, obj

        elif subtype == "/Form":
            nested = obj.get("/Resources")
            yield from find_images(nested, visited)


def main():
    if not PDF_PATH.exists():
        print("ERRO: PDF não encontrado.")
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    reader = PdfReader(str(PDF_PATH))
    page = reader.pages[4]

    images = list(find_images(page.get("/Resources")))

    if not images:
        print("Nenhuma imagem encontrada na página 5.")
        return

    for number, (name, image) in enumerate(images, start=1):
        data = image.get_data()

        if data.startswith(b"\xff\xd8\xff"):
            extension = ".jpg"
            status = "JPEG identificado"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            extension = ".png"
            status = "PNG identificado"
        else:
            extension = ".bin"
            status = "Formato não identificado"

        output = OUTPUT_DIR / f"pagina_5_imagem_{number}{extension}"
        output.write_bytes(data)

        print(f"\nImagem: {name}")
        print(f"Formato: {status}")
        print(f"Tamanho: {len(data)} bytes")
        print(f"Arquivo: {output}")
        print(f"Assinatura: {data[:12].hex()}")

    print("\nEXTRAÇÃO FINALIZADA")


if __name__ == "__main__":
    main()
