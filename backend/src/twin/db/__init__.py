"""Database access. The connection string comes from DATABASE_URL."""

import os

from sqlalchemy import Engine, create_engine

DEFAULT_URL = "postgresql+psycopg://twin:twin@localhost:5434/twin"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


def engine(url: str | None = None) -> Engine:
    return create_engine(url or database_url(), pool_pre_ping=True)
