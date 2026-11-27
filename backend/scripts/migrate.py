"""Tracked SQL Migration Runner for LedgerAE.

Executes numbered SQL files in packages/shared-types/migrations/ in order,
recording applied versions inside `_schema_migrations`.
"""

import asyncio
import os
import sys
from pathlib import Path

import asyncpg

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "packages" / "shared-types" / "migrations"


def _get_migration_database_url() -> str:
    url = os.getenv("MIGRATION_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("MIGRATION_DATABASE_URL or DATABASE_URL must be set to run migrations.")
    if url.startswith("postgresql+asyncpg://"):
        url = url.replace("postgresql+asyncpg://", "postgresql://", 1)
    return url


async def run_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    url = _get_migration_database_url()
    conn = await asyncpg.connect(url)
    applied: list[str] = []
    try:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS _schema_migrations (
                version VARCHAR(255) PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        rows = await conn.fetch("SELECT version FROM _schema_migrations")
        existing = {row["version"] for row in rows}

        sql_files = sorted(migrations_dir.glob("*.sql"))
        for sql_file in sql_files:
            if sql_file.name in existing:
                continue
            sql = sql_file.read_text(encoding="utf-8")
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO _schema_migrations (version) VALUES ($1)",
                    sql_file.name,
                )
            applied.append(sql_file.name)
            print(f"Applied migration: {sql_file.name}")
    finally:
        await conn.close()
    return applied


if __name__ == "__main__":
    try:
        result = asyncio.run(run_migrations())
        if not result:
            print("All migrations already up to date.")
    except Exception as exc:
        print(f"Migration failed: {exc}", file=sys.stderr)
        sys.exit(1)
