from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from database.connection import (
    DatabaseInitializationError,
    create_connection,
    initialize_database,
    list_tables,
)


EXPECTED_TABLES = {
    "schema_migrations",
    "documentos",
    "arquivos_documento",
    "paginas_documento",
    "fornecedores",
    "fornecedores_documento",
    "arquivos_fornecedores",
    "execucoes_processamento",
    "tabelas_precos",
    "produtos",
    "produtos_tabela",
    "ocorrencias_produto_tabela",
    "variacoes_produto",
    "atributos_variacao",
    "dimensoes",
    "precos",
    "condicoes_comerciais",
    "evidencias_extracao",
    "dados_interpretados",
    "interpretacoes_evidencias",
    "revisoes_humanas",
    "correcoes_humanas",
    "resultados_validacao",
    "alertas_extracao",
    "exportacoes",
    "itens_exportacao",
}


@pytest.fixture

def database_path(tmp_path: Path) -> Path:
    path = tmp_path / "priceflow.db"
    initialize_database(path)
    return path


def _insert_base(connection: sqlite3.Connection) -> tuple[int, int, int]:
    connection.execute(
        "INSERT INTO documentos (codigo_pf, data_recebimento, data_criacao) VALUES (?, ?, ?)",
        ("PF-20261218-000001", "2026-12-18T10:00:00-03:00", "2026-12-18T10:00:00-03:00"),
    )
    documento_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]

    connection.execute(
        "INSERT INTO fornecedores (razao_social, status_cadastro, data_criacao) VALUES (?, ?, ?)",
        ("Fornecedor A", "confirmado", "2026-12-18T10:00:00-03:00"),
    )
    fornecedor_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]

    connection.execute(
        "INSERT INTO fornecedores_documento (documento_id, fornecedor_id, status_identificacao) VALUES (?, ?, ?)",
        (documento_id, fornecedor_id, "confirmado"),
    )
    return documento_id, fornecedor_id, connection.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_initializes_complete_schema_and_foreign_keys(database_path: Path) -> None:
    assert EXPECTED_TABLES.issubset(set(list_tables(database_path)))
    with create_connection(database_path) as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_initialization_is_idempotent(database_path: Path) -> None:
    initialize_database(database_path)
    initialize_database(database_path)
    assert EXPECTED_TABLES.issubset(set(list_tables(database_path)))


def test_pf_code_must_be_unique(database_path: Path) -> None:
    with create_connection(database_path) as connection:
        connection.execute(
            "INSERT INTO documentos (codigo_pf, data_recebimento, data_criacao) VALUES (?, ?, ?)",
            ("PF-UNICO", "2026-12-18T10:00:00", "2026-12-18T10:00:00"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO documentos (codigo_pf, data_recebimento, data_criacao) VALUES (?, ?, ?)",
                ("PF-UNICO", "2026-12-18T11:00:00", "2026-12-18T11:00:00"),
            )


def test_product_code_unique_per_supplier_but_not_globally(database_path: Path) -> None:
    with create_connection(database_path) as connection:
        _, supplier_a, _ = _insert_base(connection)
        connection.execute(
            "INSERT INTO fornecedores (razao_social, status_cadastro, data_criacao) VALUES (?, ?, ?)",
            ("Fornecedor B", "confirmado", "2026-12-18T10:00:00"),
        )
        supplier_b = connection.execute("SELECT last_insert_rowid()").fetchone()[0]

        connection.execute(
            "INSERT INTO produtos (fornecedor_id, codigo_produto_original, status_identificacao) VALUES (?, ?, ?)",
            (supplier_a, "SAL-01", "confirmado"),
        )
        connection.execute(
            "INSERT INTO produtos (fornecedor_id, codigo_produto_original, status_identificacao) VALUES (?, ?, ?)",
            (supplier_b, "SAL-01", "confirmado"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO produtos (fornecedor_id, codigo_produto_original, status_identificacao) VALUES (?, ?, ?)",
                (supplier_a, "SAL-01", "confirmado"),
            )


def test_products_without_commercial_code_can_exist(database_path: Path) -> None:
    with create_connection(database_path) as connection:
        _, supplier_id, _ = _insert_base(connection)
        for _ in range(2):
            connection.execute(
                "INSERT INTO produtos (fornecedor_id, codigo_produto_original, status_identificacao) VALUES (?, NULL, ?)",
                (supplier_id, "pendente"),
            )
        count = connection.execute(
            "SELECT COUNT(*) FROM produtos WHERE fornecedor_id = ? AND codigo_produto_original IS NULL",
            (supplier_id,),
        ).fetchone()[0]
        assert count == 2


def test_dimensions_require_exactly_one_owner(database_path: Path) -> None:
    with create_connection(database_path) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO dimensoes (status_dimensoes) VALUES ('nao_informado')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO dimensoes (produto_tabela_id, variacao_id, status_dimensoes) VALUES (1, 1, 'informado')"
            )


def test_repeated_observations_and_different_prices_are_not_overwritten(database_path: Path) -> None:
    with create_connection(database_path) as connection:
        documento_id, fornecedor_id, _ = _insert_base(connection)
        connection.execute(
            "INSERT INTO tabelas_precos (fornecedor_id, documento_id, status_validacao) VALUES (?, ?, 'nao_validado')",
            (fornecedor_id, documento_id),
        )
        tabela_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO produtos (fornecedor_id, codigo_produto_original, status_identificacao) VALUES (?, 'SAL-01', 'confirmado')",
            (fornecedor_id,),
        )
        produto_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO produtos_tabela (produto_id, tabela_id, status_validacao) VALUES (?, ?, 'validado')",
            (produto_id, tabela_id),
        )
        produto_tabela_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO variacoes_produto (produto_tabela_id, status_validacao) VALUES (?, 'validado')",
            (produto_tabela_id,),
        )
        variacao_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO precos (variacao_id, valor, moeda, status_preco, status_validacao) VALUES (?, 1890.00, 'BRL', 'informado', 'validado')",
            (variacao_id,),
        )
        connection.execute(
            "INSERT INTO precos (variacao_id, valor, moeda, status_preco, status_validacao) VALUES (?, 2040.00, 'BRL', 'informado', 'validado')",
            (variacao_id,),
        )
        count = connection.execute(
            "SELECT COUNT(*) FROM precos WHERE variacao_id = ?", (variacao_id,)
        ).fetchone()[0]
        assert count == 2


def test_export_rejects_pending_price_and_accepts_validated_price(database_path: Path) -> None:
    with create_connection(database_path) as connection:
        documento_id, fornecedor_id, _ = _insert_base(connection)
        connection.execute(
            "INSERT INTO tabelas_precos (fornecedor_id, documento_id, status_validacao) VALUES (?, ?, 'validado')",
            (fornecedor_id, documento_id),
        )
        tabela_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO produtos (fornecedor_id, codigo_produto_original, status_identificacao) VALUES (?, 'P-01', 'confirmado')",
            (fornecedor_id,),
        )
        produto_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO produtos_tabela (produto_id, tabela_id, status_validacao) VALUES (?, ?, 'validado')",
            (produto_id, tabela_id),
        )
        produto_tabela_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO variacoes_produto (produto_tabela_id, status_validacao) VALUES (?, 'validado')",
            (produto_tabela_id,),
        )
        variacao_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO exportacoes (documento_id, fornecedor_id, nome_arquivo, caminho_arquivo, data_exportacao) VALUES (?, ?, 'fornecedor.xlsx', 'out/fornecedor.xlsx', '2026-12-18T10:00:00')",
            (documento_id, fornecedor_id),
        )
        exportacao_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO precos (variacao_id, valor, status_preco, status_validacao) VALUES (?, 10, 'informado', 'pendente')",
            (variacao_id,),
        )
        pending_price_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="Somente precos validados"):
            connection.execute(
                "INSERT INTO itens_exportacao (exportacao_id, preco_id, data_inclusao) VALUES (?, ?, ?)",
                (exportacao_id, pending_price_id, "2026-12-18T10:00:00"),
            )

        connection.execute(
            "INSERT INTO precos (variacao_id, valor, status_preco, status_validacao) VALUES (?, 20, 'informado', 'validado')",
            (variacao_id,),
        )
        valid_price_id = connection.execute("SELECT last_insert_rowid()").fetchone()[0]
        connection.execute(
            "INSERT INTO itens_exportacao (exportacao_id, preco_id, data_inclusao) VALUES (?, ?, ?)",
            (exportacao_id, valid_price_id, "2026-12-18T10:00:00"),
        )
        assert connection.execute("SELECT COUNT(*) FROM itens_exportacao").fetchone()[0] == 1


def test_schema_file_must_exist(tmp_path: Path) -> None:
    with pytest.raises(DatabaseInitializationError, match="schema nao encontrado"):
        initialize_database(tmp_path / "db.sqlite", schema_path=tmp_path / "missing.sql")
