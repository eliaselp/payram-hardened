"""multi-tenant users and per-user settings

Revision ID: e3a7c1b9d4f2
Revises: b2f4c1d9a7e3
Create Date: 2026-11-29 07:00:00.000000

La migración es idempotente porque el arranque anterior ya pudo haber creado
las tablas/columnas con `create_all`. Así se puede aplicar tanto en una base
nueva como en la instalación existente.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e3a7c1b9d4f2"
down_revision: Union[str, None] = "b2f4c1d9a7e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    tables = _tables()
    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("username", sa.String(length=80), nullable=False),
            sa.Column("email", sa.String(length=320), nullable=True),
            sa.Column("password_hash", sa.Text(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("api_key_hash", sa.String(length=64), nullable=True),
            sa.Column("webhook_token", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("username"),
            sa.UniqueConstraint("email"),
            sa.UniqueConstraint("api_key_hash"),
            sa.UniqueConstraint("webhook_token"),
        )

    tables = _tables()
    if "user_settings" not in tables:
        op.create_table(
            "user_settings",
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("key", sa.String(length=80), nullable=False),
            sa.Column("value", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("user_id", "key"),
        )

    for table in ("invoices", "payment_attempts", "webhook_events", "audit_log"):
        if table not in _tables():
            continue
        if "user_id" not in _columns(table):
            op.add_column(table, sa.Column("user_id", sa.Integer(), nullable=True))
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_{table}_user_id ON {table} (user_id)"
        )


def downgrade() -> None:
    for table in ("invoices", "payment_attempts", "webhook_events", "audit_log"):
        if table not in _tables():
            continue
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_user_id")
        if "user_id" in _columns(table):
            with op.batch_alter_table(table) as batch:
                batch.drop_column("user_id")
    if "user_settings" in _tables():
        op.drop_table("user_settings")
    if "users" in _tables():
        op.drop_table("users")
