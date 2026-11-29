"""Motor de base de datos y sesiones.

La app usa SQLite por defecto (suficiente para una instancia única de
facturación) y permite PostgreSQL cambiando DATABASE_URL.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

from fastapi import Request
from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


class Database:
    def __init__(self, database_url: str) -> None:
        self.url = make_url(database_url)
        if self.url.get_backend_name() == "sqlite":
            database = self.url.database
            if database and database != ":memory:":
                Path(database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

        connect_args = {"check_same_thread": False} if self.url.get_backend_name() == "sqlite" else {}
        self.engine: Engine = create_engine(
            database_url,
            pool_pre_ping=True,
            connect_args=connect_args,
            future=True,
        )
        if self.url.get_backend_name() == "sqlite":
            self._configure_sqlite(self.engine)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            expire_on_commit=False,
            class_=Session,
        )

    @staticmethod
    def _configure_sqlite(engine: Engine) -> None:
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

    def create_all(self) -> None:
        # Importa los modelos para registrar las tablas en Base.metadata.
        from app import models  # noqa: F401

        Base.metadata.create_all(self.engine)
        self.migrate_schema()

    def migrate_schema(self) -> None:
        """Migración idempotente para bases SQLite/PostgreSQL existentes.

        `create_all` crea tablas nuevas, pero no agrega columnas a tablas que
        ya existen. Estas migraciones son las mínimas para el aislamiento por
        usuario y se pueden ejecutar en cada arranque.
        """
        inspector = inspect(self.engine)
        existing_tables = set(inspector.get_table_names())
        if not existing_tables:
            return

        columns_by_table = {
            "invoices": "user_id",
            "payment_attempts": "user_id",
            "webhook_events": "user_id",
            "audit_log": "user_id",
        }
        with self.engine.begin() as connection:
            for table, column in columns_by_table.items():
                if table not in existing_tables:
                    continue
                columns = {col["name"] for col in inspector.get_columns(table)}
                if column not in columns:
                    connection.execute(
                        text(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER")
                    )

            for table, column in columns_by_table.items():
                if table not in existing_tables:
                    continue
                connection.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS ix_{table}_{column} "
                        f"ON {table} ({column})"
                    )
                )

    def session(self) -> Session:
        return self.session_factory()

    def dispose(self) -> None:
        self.engine.dispose()


def get_db(request: Request) -> Generator[Session, None, None]:
    db = request.app.state.db.session()
    try:
        yield db
    finally:
        db.close()
