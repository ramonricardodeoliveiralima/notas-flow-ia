"""Conexao e inicializacao do banco SQLite do PriceFlow AI.

Este modulo e independente dos motores de OCR e normalizacao existentes.
Ele nao cria o banco automaticamente ao importar; a inicializacao e explicita.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


DATABASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = DATABASE_DIR.parent
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "data" / "priceflow.db"
DEFAULT_SCHEMA_PATH = DATABASE_DIR / "schema.sql"


class DatabaseInitializationError(RuntimeError):
    """Erro ao criar ou validar a estrutura do banco."""


def get_database_path(database_path: str | Path | None = None) -> Path:
    """Retorna o caminho absoluto do banco, criando apenas a pasta-pai."""
    path = Path(database_path).expanduser() if database_path else DEFAULT_DATABASE_PATH
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def create_connection(
    database_path: str | Path | None = None,
    *,
    timeout: float = 30.0,
) -> sqlite3.Connection:
    """Abre uma conexao SQLite com as configuracoes de integridade habilitadas."""
    if timeout <= 0:
        raise ValueError("timeout deve ser maior que zero")

    path = get_database_path(database_path)
    connection = sqlite3.connect(path, timeout=timeout)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
    return connection


def initialize_database(
    database_path: str | Path | None = None,
    *,
    schema_path: str | Path | None = None,
) -> Path:
    """Aplica o schema inicial de forma transacional e retorna o caminho do banco.

    O script usa CREATE TABLE/INDEX/TRIGGER IF NOT EXISTS e nao apaga dados.
    Para futuras mudancas estruturais, usar novas migracoes versionadas; nao
    editar uma migracao ja aplicada em bancos que contenham dados.
    """
    db_path = get_database_path(database_path)
    sql_path = Path(schema_path).resolve() if schema_path else DEFAULT_SCHEMA_PATH

    if not sql_path.is_file():
        raise DatabaseInitializationError(f"Arquivo de schema nao encontrado: {sql_path}")

    schema_sql = sql_path.read_text(encoding="utf-8")
    if not schema_sql.strip():
        raise DatabaseInitializationError("O arquivo de schema esta vazio")

    connection = create_connection(db_path)
    try:
        connection.executescript(schema_sql)
        foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        if foreign_keys != 1:
            raise DatabaseInitializationError("Chaves estrangeiras nao estao habilitadas")

        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            raise DatabaseInitializationError("O schema nao registrou a versao inicial esperada")

        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise DatabaseInitializationError(
                f"Foram encontradas violacoes de chave estrangeira: {len(violations)}"
            )
    except (sqlite3.Error, OSError) as exc:
        raise DatabaseInitializationError(f"Falha ao inicializar o banco: {exc}") from exc
    finally:
        connection.close()

    return db_path


@contextmanager
def database_connection(
    database_path: str | Path | None = None,
    *,
    timeout: float = 30.0,
) -> Iterator[sqlite3.Connection]:
    """Fornece conexao com commit automatico ou rollback em caso de erro."""
    connection = create_connection(database_path, timeout=timeout)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def list_tables(database_path: str | Path | None = None) -> list[str]:
    """Lista as tabelas de usuario presentes no banco."""
    with database_connection(database_path) as connection:
        rows = connection.execute(
            """SELECT name
               FROM sqlite_master
               WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
               ORDER BY name"""
        ).fetchall()
    return [row["name"] for row in rows]
