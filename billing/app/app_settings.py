"""Configuración editable desde el panel, persistida en la base de datos."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import Settings
from app.db import Database
from app.models import AppSetting, AuditLog

REPLY_TO_KEY = "reply_to_email"
ADMIN_PASSWORD_HASH_KEY = "admin_password_hash"
THEME_KEY = "theme"
THEME_LIGHT = "claro"
THEME_DARK = "oscuro"
THEMES = {THEME_LIGHT, THEME_DARK}


def get_setting(db: Session, key: str, default: str = "") -> str:
    row = db.get(AppSetting, key)
    return row.value if row is not None else default


def set_setting(
    db: Session,
    key: str,
    value: str,
    *,
    actor: str = "system",
) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key, value=value)
        db.add(row)
    else:
        row.value = value

    audit_detail = "[redacted]" if key == ADMIN_PASSWORD_HASH_KEY else value[:4000]
    db.add(
        AuditLog(
            actor=actor,
            action=f"setting.{key}.updated",
            detail=audit_detail,
        )
    )
    db.commit()


def get_reply_to_email(db: Session) -> str:
    return get_setting(db, REPLY_TO_KEY, "").strip()


def get_admin_password_hash(db: Session, settings: Settings) -> str:
    """El hash guardado desde el panel manda sobre ADMIN_PASSWORD_HASH."""
    return get_setting(db, ADMIN_PASSWORD_HASH_KEY, "").strip() or settings.admin_password_hash or ""


def get_theme(db: Session) -> str:
    value = get_setting(db, THEME_KEY, THEME_LIGHT).strip().lower()
    return value if value in THEMES else THEME_LIGHT


def ensure_default_settings(db: Database, settings: Settings) -> None:
    """Siembra una sola vez el Reply-To desde COMPANY_EMAIL.

    A partir de ese momento la fuente de verdad es la tabla app_settings.
    No se vuelve a leer COMPANY_EMAIL para el header Reply-To.
    """
    with db.session() as session:
        if session.get(AppSetting, REPLY_TO_KEY) is not None:
            return
        fallback = settings.company_email.strip()
        if not fallback:
            return
        session.add(AppSetting(key=REPLY_TO_KEY, value=fallback))
        session.add(
            AuditLog(
                actor="system",
                action="setting.reply_to_email.seeded",
                detail=fallback[:4000],
            )
        )
        session.commit()
