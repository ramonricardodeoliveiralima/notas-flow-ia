from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from database.connection import initialize_database
from product_interpreter import ProductInterpreter

PAGE_1 = """Oficina Modelo Móveis
TABELA DE PREÇOS Nº 27
Vigência a partir de 04/01/2027
Substitui a tabela nº 26
Condições gerais
1. Preços em reais (R$), por unidade, sem IPI.
CNPJ 00.000.000/0001-00
"""
PAGE_2 = """Oficina Modelo Móveis
Tabela de preços nº 27 · vigência a partir de 04/01/2027
Estofados
Código
Produto
Configuração
Medidas (cm)
Grade 1
Grade 2
Grade 3
Grade 4
Couro
JAT-01
Sofá Jatobá
Molas ensacadas; pés em madeira
2 lugares
180 × 95 × 80
9.870,00
10.540,00
11.620,00
12.380,00
15.900,00
JAT-02
3 lugares
220 × 95 × 80
12.950,00
1.389,00
15.210,00
16.240,00
20.850,00
JAT-03
3 lugares com chaise
280 × 160 × 80
17.480,00
18.750,00
20.530,00
21.920,00
28.140,00
CAM-01
Poltrona Cambará
Encosto alto; base giratória
Única
78 × 82 × 95
4.290,00
4.580,00
5.040,00
—
7.490,00
ING-01
Poltrona Ingá
Estrutura em madeira aparente
Com braços
75 × 80 × 78
3.690,00
3.940,00
4.340,00
4.630,00
5.950,00
ING-02
Sem braços
62 × 80 × 78
3.150,00
3.360,00
3.700,00
3.950,00
5.080,00
ARO-01
Chaise Aroeira
Única
165 × 70 × 85
6.120,00
6.540,00
7.200,00
7.690,00
9.880,00
IPE-01
Sofá Ipê
Modular; módulos vendidos à parte
Módulo de canto
100 × 100 × 75
5.980,00
6.390,00
7.040,00
7.510,00
sob consulta
IPE-02
Módulo central
90 × 100 × 75
4.870,00
5.200,00
5.730,00
6.110,00
7.860,00
"""
PAGE_3 = """Oficina Modelo Móveis
Estofados (continuação)
Código Produto Configuração Medidas (cm) Grade 1 Grade 2 Grade 3 Grade 4 Couro
IPE-03
Módulo chaise
90 × 160 × 75
6.640,00
7.090,00
7.810,00
8.340,00
10.720,00
IPE-04
Pufe do módulo
90 × 90 × 42
2.380,00
2.540,00
2.800,00
2.990,00
3.840,00
PER-01
Sofá Peroba
Braços largos; almofadas soltas
2 lugares
170 × 90 × 82
8.640,00
9.230,00
10.170,00
10.860,00
13.960,00
PER-02
3 lugares
210 × 90 × 82
10.980,00
11.730,00
12.920,00
13.800,00
17.730,00
SEI-01
Pufe Seixo
Redondo Ø 50
50 × 50 × 42
1.240,00
1.320,00
1.460,00
1.560,00
2.010,00
SEI-02
Redondo Ø 70
70 × 70 × 42
1.690,00
1.800,00
1.990,00
2.120,00
2.730,00
"""
PAGE_4 = """Oficina Modelo Móveis
Mesas, cadeiras e aparadores
Mesa de jantar Basalto
Tampo em madeira maciça; base em aço com pintura epóxi preta.
BAS-180 · 180 × 90 × 76 cm
Freijó . . . . . . R$ 6.850,00
Nogueira . . . . R$ 7.320,00
Laca off-white . . . R$ 6.240,00
BAS-220 · 220 × 100 × 76 cm
Freijó . . . . R$ 8.190,00
Nogueira . . . R$ 8.760,00
Laca off-white . . . R$ 7.450,00
Cadeira Sálvia
Estrutura em madeira maciça; assento estofado.
SAL-01 · 48 × 55 × 82 cm
Freijó, tecido Grade 1 . . . R$ 1.890,00
Freijó, tecido Grade 2 . . . R$ 2.040,00
Freijó, couro . . . R$ 2.380,00
Nogueira, tecido Grade 1 . . . R$ 1.990,00
Nogueira, tecido Grade 2 . . . R$ 2.140,00
Nogueira, couro . . . R$ 2.480,00
Mesa lateral Quartzo
Tampo em pedra natural; base em aço.
QUA-45 · Ø 45 × 55 cm
Mármore branco . . . R$ 2.480,00
Mármore Marquina . . . R$ 2.690,00
Travertino . . . R$ 2.350
Banqueta Alecrim
Assento em madeira maciça; apoio para os pés em aço.
ALE-65 · Assento a 65 cm (balcão)
Freijó* . . . R$ 1.650,00
R$ 1.390,00
Preto fosco . . . R$ 1.480,00
ALE-75 · Assento a 75 cm (bar)
Freijó . . . R$ 1.720,00
Preto fosco . . . R$ 1.560,00
Aparador Ardósia
Duas portas de correr; puxador cavado.
ARD-160 · 160 × 45 × 80 cm
Freijó . . . R$ 5.980,00
Nogueira . . . R$ 6.420,00
Laca colorida . . . sob consulta
Correções desta edição
Poltrona Cambará (CAM-01), couro: R$ 7.940,00.
"""
PAGE_5_OCR = """Oficina Modelo Móveis Tabela de preços nº 27 - vigência a partir de 04/01/2027
Lançamentos 2027
Itens incluídos depois do fechamento da tabela. Preços em R$ por unidade, sem IPI
Medidas Grade 1 Grade 2 Grade 3 Grade 4 Couro
Código Produto (cm)
JUC-01 Poltrona Juçara 80 x 85 x 90 5.290,00 5.640,00 6.180,00 — 7.350,00
Medidas (cm) Acabamento Preço
Código Produto
CAL-01 Mesa de centro Calcário 100 x 60 x 35 Freijó 3.780,00
Travertino 4.250,00
"""


@pytest.fixture()
def populated_database(tmp_path: Path) -> tuple[Path, int]:
    path = tmp_path / "products.db"
    initialize_database(path)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        """INSERT INTO documentos (codigo_pf, data_recebimento, status_processamento, status_documento, data_criacao)
           VALUES ('PF-20261218-000010', '2026-12-18T08:00:00-03:00', 'concluido', 'ativo', '2026-12-18T08:00:00-03:00')"""
    )
    document_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    connection.execute(
        """INSERT INTO execucoes_processamento (documento_id, numero_execucao, versao_motor, status_execucao, data_inicio, data_fim)
           VALUES (?, 1, 'test', 'concluida', '2026-12-18T08:00:00-03:00', '2026-12-18T08:01:00-03:00')""",
        (document_id,),
    )
    execution_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    pages = [PAGE_1, PAGE_2, PAGE_3, PAGE_4, PAGE_5_OCR]
    connection.execute(
        """INSERT INTO arquivos_documento (documento_id, nome_original, caminho_arquivo, hash_sha256, quantidade_paginas, status_processamento, status_arquivo, data_recebimento)
           VALUES (?, 'exemplo.pdf', '/tmp/exemplo.pdf', ?, 5, 'extraido', 'ativo', '2026-12-18T08:00:00-03:00')""",
        (document_id, "a" * 64),
    )
    file_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    for page_number, text in enumerate(pages, 1):
        connection.execute(
            "INSERT INTO paginas_documento (arquivo_id, numero_pagina, tipo_conteudo, status_extracao) VALUES (?, ?, 'texto', 'extraido')",
            (file_id, page_number),
        )
        page_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            """INSERT INTO evidencias_extracao (pagina_id, execucao_id, texto_original, coordenadas, confianca_ocr, metodo_extracao, data_extracao)
               VALUES (?, ?, ?, NULL, ?, ?, '2026-12-18T08:00:00-03:00')""",
            (page_id, execution_id, text, 93.4 if page_number == 5 else None, "ocr" if page_number == 5 else "texto_nativo"),
        )
    connection.commit()
    connection.close()
    return path, int(document_id)


def test_extracts_products_and_variations_from_sample_layouts(populated_database):
    path, document_id = populated_database
    result = ProductInterpreter(path).interpret_receipt(document_id)
    assert result.status == "produtos_interpretados"
    assert result.arquivos_interpretados[0].quantidade_produtos == 24
    assert result.arquivos_interpretados[0].quantidade_variacoes == 104
    assert result.arquivos_interpretados[0].quantidade_ocorrencias == 24


def test_inherits_product_family_name_without_falsifying_original_occurrence(populated_database):
    path, document_id = populated_database
    ProductInterpreter(path).interpret_receipt(document_id)
    connection = sqlite3.connect(path)
    product = connection.execute("SELECT nome_interpretado FROM produtos WHERE codigo_produto_original = 'JAT-02'").fetchone()
    occurrence = connection.execute("SELECT nome_original FROM ocorrencias_produto_tabela WHERE codigo_original = 'JAT-02'").fetchone()
    connection.close()
    assert product[0] == "Sofá Jatobá"
    assert occurrence[0] is None


def test_separates_grade_and_finish_variations_on_same_ocr_page(populated_database):
    path, document_id = populated_database
    ProductInterpreter(path).interpret_receipt(document_id)
    connection = sqlite3.connect(path)
    cal_variations = [row[0] for row in connection.execute(
        """SELECT v.identificador_variacao FROM variacoes_produto v
           JOIN produtos_tabela pt ON pt.produto_tabela_id = v.produto_tabela_id
           JOIN produtos p ON p.produto_id = pt.produto_id
           WHERE p.codigo_produto_original = 'CAL-01' ORDER BY v.variacao_id"""
    )]
    ju_variations = [row[0] for row in connection.execute(
        """SELECT v.identificador_variacao FROM variacoes_produto v
           JOIN produtos_tabela pt ON pt.produto_tabela_id = v.produto_tabela_id
           JOIN produtos p ON p.produto_id = pt.produto_id
           WHERE p.codigo_produto_original = 'JUC-01' ORDER BY v.variacao_id"""
    )]
    connection.close()
    assert cal_variations == ["Freijó", "Travertino"]
    assert ju_variations == ["Grade 1", "Grade 2", "Grade 3", "Grade 4", "Couro"]


def test_preserves_dimensions_and_infers_only_header_unit(populated_database):
    path, document_id = populated_database
    ProductInterpreter(path).interpret_receipt(document_id)
    connection = sqlite3.connect(path)
    dims = connection.execute(
        """SELECT d.dimensoes_original, d.largura, d.profundidade, d.altura, d.unidade_original
           FROM dimensoes d JOIN produtos_tabela pt ON pt.produto_tabela_id = d.produto_tabela_id
           JOIN produtos p ON p.produto_id = pt.produto_id WHERE p.codigo_produto_original = 'BAS-180'"""
    ).fetchone()
    diam = connection.execute(
        """SELECT d.dimensoes_original, d.diametro, d.altura, d.unidade_original
           FROM dimensoes d JOIN produtos_tabela pt ON pt.produto_tabela_id = d.produto_tabela_id
           JOIN produtos p ON p.produto_id = pt.produto_id WHERE p.codigo_produto_original = 'QUA-45'"""
    ).fetchone()
    seat = connection.execute(
        """SELECT d.altura_assento, d.unidade_original FROM dimensoes d
           JOIN produtos_tabela pt ON pt.produto_tabela_id = d.produto_tabela_id
           JOIN produtos p ON p.produto_id = pt.produto_id WHERE p.codigo_produto_original = 'ALE-65'"""
    ).fetchone()
    connection.close()
    assert dims == ("180 × 90 × 76 cm", 180.0, 90.0, 76.0, "cm")
    assert diam == ("Ø 45 × 55 cm", 45.0, 55.0, "cm")
    assert seat == (65.0, "cm")


def test_reprocessing_is_idempotent(populated_database):
    path, document_id = populated_database
    interpreter = ProductInterpreter(path)
    interpreter.interpret_receipt(document_id)
    interpreter.interpret_receipt(document_id)
    connection = sqlite3.connect(path)
    counts = tuple(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in (
        "produtos", "produtos_tabela", "ocorrencias_produto_tabela", "variacoes_produto", "atributos_variacao", "dimensoes"
    ))
    connection.close()
    assert counts == (24, 24, 24, 104, 104, 24)


def test_maps_each_file_to_its_own_table_for_same_supplier(tmp_path: Path):
    path = tmp_path / "multi_file.db"
    initialize_database(path)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        """INSERT INTO documentos (codigo_pf, data_recebimento, status_processamento, status_documento, data_criacao)
           VALUES ('PF-20261218-000011', '2026-12-18T08:00:00-03:00', 'concluido', 'ativo', '2026-12-18T08:00:00-03:00')"""
    )
    document_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    connection.execute(
        """INSERT INTO execucoes_processamento (documento_id, numero_execucao, versao_motor, status_execucao, data_inicio, data_fim)
           VALUES (?, 1, 'test', 'concluida', '2026-12-18T08:00:00-03:00', '2026-12-18T08:01:00-03:00')""",
        (document_id,),
    )
    execution_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    file_pages = [
        ["Oficina Modelo Móveis Tabela de preços nº 27\n", "AAA-01\nMesa Alfa\n100 × 60 × 40 cm\nFreijó . . . R$ 1.000,00\n"],
        ["Oficina Modelo Móveis Tabela de preços nº 28\n", "BBB-01\nCadeira Beta\n80 × 50 × 90 cm\nNogueira . . . R$ 2.000,00\n"],
    ]
    for index, pages in enumerate(file_pages, start=1):
        connection.execute(
            """INSERT INTO arquivos_documento (documento_id, nome_original, caminho_arquivo, hash_sha256, quantidade_paginas, status_processamento, status_arquivo, data_recebimento)
               VALUES (?, ?, ?, ?, 2, 'extraido', 'ativo', '2026-12-18T08:00:00-03:00')""",
            (document_id, f"fornecedor_{index}.pdf", f"/tmp/fornecedor_{index}.pdf", str(index) * 64),
        )
        file_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        for number, text in enumerate(pages, start=1):
            connection.execute(
                "INSERT INTO paginas_documento (arquivo_id, numero_pagina, tipo_conteudo, status_extracao) VALUES (?, ?, 'texto', 'extraido')",
                (file_id, number),
            )
            page_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
            connection.execute(
                """INSERT INTO evidencias_extracao (pagina_id, execucao_id, texto_original, coordenadas, confianca_ocr, metodo_extracao, data_extracao)
                   VALUES (?, ?, ?, NULL, NULL, 'texto_nativo', '2026-12-18T08:00:00-03:00')""",
                (page_id, execution_id, text),
            )
    connection.commit()
    connection.close()

    result = ProductInterpreter(path).interpret_receipt(int(document_id))
    assert len(result.arquivos_interpretados) == 2
    connection = sqlite3.connect(path)
    assigned = connection.execute(
        """SELECT p.codigo_produto_original, t.numero_tabela_original
           FROM produtos p
           JOIN produtos_tabela pt ON pt.produto_id = p.produto_id
           JOIN tabelas_precos t ON t.tabela_id = pt.tabela_id
           ORDER BY p.codigo_produto_original"""
    ).fetchall()
    connection.close()
    assert assigned == [("AAA-01", "27"), ("BBB-01", "28")]


PAGE_4_NATIVE_BLOCKS = [
    {"text": "Mesa de jantar Basalto\nTampo em madeira maciça; base em aço com pintura epóxi\npreta.", "bbox": [46.0, 110.23, 258.52, 146.39]},
    {"text": "BAS-180  ·  180 × 90 × 76 cm", "bbox": [46.0, 150.90, 159.87, 162.61]},
    {"text": "Freijó . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 6.850,00\nNogueira . . . . . . . . . . . . . . . . . . . . . . . . . . . . . R$ 7.320,00\nLaca off-white . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 6.240,00", "bbox": [52.0, 165.32, 279.0, 203.69]},
    {"text": "BAS-220  ·  220 × 100 × 76 cm", "bbox": [46.0, 207.90, 164.60, 219.61]},
    {"text": "Freijó . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 8.190,00\nNogueira . . . . . . . . . . . . . . . . . . . . . . . . . . . R$ 8.760,00\nLaca off-white . . . . . . . . . . . . . . . . . . . . . . .\nR$ 7.450,00", "bbox": [52.0, 222.32, 279.0, 260.69]},
    {"text": "Cadeira Sálvia\nEstrutura em madeira maciça; assento estofado.", "bbox": [46.0, 290.23, 218.07, 316.39]},
    {"text": "SAL-01  ·  48 × 55 × 82 cm", "bbox": [46.0, 320.90, 149.48, 332.61]},
    {"text": "Freijó, tecido Grade 1 . . . . . . . . . . . . . . . . . . . .\nR$ 1.890,00\nFreijó, tecido Grade 2 . . . . . . . . . . . . . . . . . . . .\nR$ 2.040,00\nFreijó, couro . . . . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 2.380,00\nNogueira, tecido Grade 1 . . . . . . . . . . . . . . . R$ 1.990,00\nNogueira, tecido Grade 2 . . . . . . . . . . . . . . . R$ 2.140,00\nNogueira, couro . . . . . . . . . . . . . . . . . . . . . . .\nR$ 2.480,00", "bbox": [52.0, 335.32, 279.0, 412.69]},
    {"text": "Mesa lateral Quartzo\nTampo em pedra natural; base em aço.", "bbox": [316.0, 110.23, 456.06, 136.39]},
    {"text": "QUA-45  ·  Ø 45 × 55 cm", "bbox": [316.0, 140.90, 411.20, 152.61]},
    {"text": "Mármore branco . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 2.480,00\nMármore Marquina . . . . . . . . . . . . . . . . . . . . . .\nR$ 2.690,00\nTravertino . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 2.350", "bbox": [322.0, 155.32, 549.0, 193.69]},
    {"text": "Banqueta Alecrim\nAssento em madeira maciça; apoio para os pés em aço.", "bbox": [316.0, 225.23, 515.64, 251.39]},
    {"text": "ALE-65  ·  Assento a 65 cm (balcão)", "bbox": [316.0, 255.90, 459.13, 267.61]},
    {"text": "Freijó* . . . . . . . . . . . . . . . . . . . . . . . . . R$ 1.650,00\nR$ 1.390,00\nPreto fosco . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . R$ 1.480,00", "bbox": [322.0, 270.32, 549.0, 295.69]},
    {"text": "ALE-75  ·  Assento a 75 cm (bar)", "bbox": [316.0, 299.90, 445.43, 311.61]},
    {"text": "Freijó . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 1.720,00\nPreto fosco . . . . . . . . . . . . . . . . . . . . . . . . . . R$ 1.560,00", "bbox": [322.0, 314.32, 549.0, 339.69]},
    {"text": "* Promoção válida para pedidos até 31/01/2027.", "bbox": [316.0, 346.97, 476.51, 357.13]},
    {"text": "Aparador Ardósia\nDuas portas de correr; puxador cavado.", "bbox": [316.0, 383.23, 456.95, 409.39]},
    {"text": "ARD-160  ·  160 × 45 × 80 cm", "bbox": [316.0, 413.90, 430.34, 425.61]},
    {"text": "Freijó . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . . .\nR$ 5.980,00\nNogueira . . . . . . . . . . . . . . . . . . . . . . . . . . . . . R$ 6.420,00\nLaca colorida . . . . . . . . . . . . . . . . . . . . . . . .\nsob consulta", "bbox": [322.0, 428.32, 549.0, 466.69]},
    {"text": "Correções desta edição (valem sobre os valores impressos)", "bbox": [48.0, 505.30, 333.67, 519.07]},
    {"text": "• Poltrona Cambará (CAM-01), couro: R$ 7.940,00. O valor impresso na página 2 está errado.", "bbox": [48.0, 524.86, 401.98, 536.54]},
    {"text": "• Mesa lateral Quartzo em Travertino (QUA-45) sai de linha em 31/03/2027. Pedidos aceitos até essa data.", "bbox": [48.0, 539.86, 450.65, 551.54]},
    {"text": "• Banqueta Alecrim 65 cm em Freijó (ALE-65): depois de 31/01/2027, volta a valer R$ 1.650,00.", "bbox": [48.0, 554.86, 408.15, 566.54]},
]


def _attach_page4_native_coordinates(connection: sqlite3.Connection) -> None:
    coordinates = json.dumps(
        {"coordinate_system": "pdf_points", "page_size": [595.0, 842.0], "blocks": PAGE_4_NATIVE_BLOCKS},
        ensure_ascii=False,
    )
    connection.execute(
        "UPDATE evidencias_extracao SET coordenadas = ? WHERE evidencia_id = 4",
        (coordinates,),
    )


def test_native_multicolumn_page_is_reconstructed_by_coordinates(populated_database):
    path, document_id = populated_database
    connection = sqlite3.connect(path)
    _attach_page4_native_coordinates(connection)
    connection.commit()
    connection.close()

    result = ProductInterpreter(path).interpret_receipt(document_id)
    assert result.arquivos_interpretados[0].quantidade_produtos == 24
    assert result.arquivos_interpretados[0].quantidade_variacoes == 104

    connection = sqlite3.connect(path)
    rows = connection.execute(
        """SELECT p.codigo_produto_original, p.nome_interpretado, v.identificador_variacao
           FROM produtos p
           JOIN produtos_tabela pt ON pt.produto_id = p.produto_id
           JOIN variacoes_produto v ON v.produto_tabela_id = pt.produto_tabela_id
           WHERE p.codigo_produto_original IN ('BAS-180', 'BAS-220', 'QUA-45', 'ALE-65', 'ALE-75', 'ARD-160')
             AND v.status_validacao <> 'rejeitado'
           ORDER BY p.codigo_produto_original, v.variacao_id"""
    ).fetchall()
    correction_occurrences = connection.execute(
        "SELECT COUNT(*) FROM ocorrencias_produto_tabela WHERE pagina_id = 4 AND codigo_original = 'CAM-01'"
    ).fetchone()[0]
    connection.close()

    grouped = {}
    for code, name, variation in rows:
        grouped.setdefault(code, {"name": name, "variations": []})["variations"].append(variation)

    assert grouped["BAS-180"]["name"] == "Mesa de jantar Basalto"
    assert grouped["BAS-180"]["variations"] == ["Freijó", "Nogueira", "Laca off-white"]
    assert grouped["BAS-220"]["name"] == "Mesa de jantar Basalto"
    assert grouped["QUA-45"]["name"] == "Mesa lateral Quartzo"
    assert grouped["QUA-45"]["variations"] == ["Mármore branco", "Mármore Marquina", "Travertino"]
    assert grouped["ALE-65"]["name"] == "Banqueta Alecrim"
    assert grouped["ALE-65"]["variations"] == ["Freijó*", "Preto fosco"]
    assert grouped["ALE-75"]["name"] == "Banqueta Alecrim"
    assert grouped["ALE-75"]["variations"] == ["Freijó", "Preto fosco"]
    assert grouped["ARD-160"]["name"] == "Aparador Ardósia"
    assert grouped["ARD-160"]["variations"] == ["Freijó", "Nogueira", "Laca colorida"]
    assert correction_occurrences == 0


def test_reprocessing_repairs_unreviewed_names_and_rejects_stale_variations(populated_database):
    path, document_id = populated_database
    interpreter = ProductInterpreter(path)
    interpreter.interpret_receipt(document_id)

    connection = sqlite3.connect(path)
    # Simula os registros incorretos que já foram gerados pela leitura linear intercalada.
    connection.execute(
        "UPDATE produtos SET nome_interpretado = 'preta.' WHERE codigo_produto_original = 'BAS-180'"
    )
    bas_product_table = connection.execute(
        """SELECT pt.produto_tabela_id FROM produtos_tabela pt
           JOIN produtos p ON p.produto_id = pt.produto_id
           WHERE p.codigo_produto_original = 'BAS-180'"""
    ).fetchone()[0]
    connection.execute(
        "INSERT INTO variacoes_produto (produto_tabela_id, identificador_variacao, status_validacao) VALUES (?, 'Mármore branco', 'nao_validado')",
        (bas_product_table,),
    )
    _attach_page4_native_coordinates(connection)
    connection.commit()
    connection.close()

    result = interpreter.interpret_receipt(document_id)
    assert result.arquivos_interpretados[0].quantidade_variacoes == 104

    connection = sqlite3.connect(path)
    name = connection.execute(
        "SELECT nome_interpretado FROM produtos WHERE codigo_produto_original = 'BAS-180'"
    ).fetchone()[0]
    stale_status = connection.execute(
        """SELECT v.status_validacao FROM variacoes_produto v
           JOIN produtos_tabela pt ON pt.produto_tabela_id = v.produto_tabela_id
           JOIN produtos p ON p.produto_id = pt.produto_id
           WHERE p.codigo_produto_original = 'BAS-180' AND v.identificador_variacao = 'Mármore branco'"""
    ).fetchone()[0]
    occurrence_count = connection.execute(
        "SELECT COUNT(*) FROM ocorrencias_produto_tabela WHERE codigo_original = 'BAS-180'"
    ).fetchone()[0]
    connection.close()

    assert name == "Mesa de jantar Basalto"
    assert stale_status == "rejeitado"
    assert occurrence_count == 1
