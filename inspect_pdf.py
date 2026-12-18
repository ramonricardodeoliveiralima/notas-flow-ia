
from pathlib import Path
from pypdf import PdfReader


BASE_DIR = Path(__file__).resolve().parent
PDF_PATH = BASE_DIR / "data" / "input" / "exemplo.pdf"


def resolve(obj):
    return obj.get_object() if hasattr(obj, "get_object") else obj


def inspect_resources(resources, page_number, visited=None):
    if visited is None:
        visited = set()

    resources = resolve(resources)
    if not resources:
        return

    xobjects = resolve(resources.get("/XObject", {}))

    for name, reference in xobjects.items():
        obj = resolve(reference)
        identity = id(obj)

        if identity in visited:
            continue

        visited.add(identity)

        subtype = obj.get("/Subtype")

        if subtype == "/Image":
            raw_data = getattr(obj, "_data", None)

            print(f"\nImagem encontrada na página {page_number}")
            print(f"Objeto: {name}")
            print(f"Largura: {obj.get('/Width')}")
            print(f"Altura: {obj.get('/Height')}")
            print(f"Bits por componente: {obj.get('/BitsPerComponent')}")
            print(f"Espaço de cor: {obj.get('/ColorSpace')}")
            print(f"Filtro: {obj.get('/Filter')}")
            print(f"Máscara: {'Sim' if obj.get('/SMask') else 'Não'}")
            print(
                f"Tamanho do fluxo original: "
                f"{len(raw_data) if raw_data else 'Indisponível'} bytes"
            )

            try:
                decoded = obj.get_data()
                print(f"Tamanho após decodificação: {len(decoded)} bytes")
                print("Decodificação: OK")
            except Exception as error:
                print(f"Decodificação não disponível: {error}")

        elif subtype == "/Form":
            nested_resources = obj.get("/Resources")
            if nested_resources:
                inspect_resources(
                    nested_resources,
                    page_number,
                    visited
                )


def main():
    if not PDF_PATH.exists():
        print(f"PDF não encontrado: {PDF_PATH}")
        return

    reader = PdfReader(str(PDF_PATH))

    print("=" * 55)
    print("PRICEFLOW AI - DIAGNÓSTICO DE IMAGENS")
    print("=" * 55)

    for page_number, page in enumerate(reader.pages, start=1):
        print(f"\n--- PÁGINA {page_number} ---")

        resources = page.get("/Resources")
        inspect_resources(resources, page_number)

    print("\nDIAGNÓSTICO FINALIZADO")


if __name__ == "__main__":
    main()
