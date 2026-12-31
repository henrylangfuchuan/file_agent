from __future__ import annotations

import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.config import ROOT_DIR, load_settings


ADVISORY_LOCK_KEY = "agent_kb_v2_migrations"


def upgrade_database(database_url: str) -> None:
    """Run Alembic migrations while serializing competing app processes."""
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as lock_connection:
            lock_connection.execute(
                text("SELECT pg_advisory_lock(hashtext(:key))"),
                {"key": ADVISORY_LOCK_KEY},
            )
            # The version table also lives in kb, so keep the whole migration
            # footprint out of an existing database's public schema.
            lock_connection.execute(text("CREATE SCHEMA IF NOT EXISTS kb"))
            lock_connection.commit()
            try:
                alembic_config = Config(str(ROOT_DIR / "alembic.ini"))
                alembic_config.set_main_option(
                    "script_location", str(ROOT_DIR / "migrations")
                )
                alembic_config.attributes["database_url"] = database_url
                command.upgrade(alembic_config, "head")
            finally:
                lock_connection.execute(
                    text("SELECT pg_advisory_unlock(hashtext(:key))"),
                    {"key": ADVISORY_LOCK_KEY},
                )
                lock_connection.commit()
    finally:
        engine.dispose()


def main() -> int:
    settings = load_settings()
    upgrade_database(settings.database_url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
