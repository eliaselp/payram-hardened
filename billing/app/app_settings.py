"""Configuración editable desde el panel, persistida en la base de datos."""

from __future__ import annotations

from dataclasses import dataclass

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
PAYRAM_API_KEY_KEY = "payram_api_key"
PAYRAM_BASE_URL_KEY = "payram_base_url"
PAYRAM_PUBLIC_URL_KEY = "payram_public_url"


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

    audit_detail = (
        "[redacted]"
        if key in {ADMIN_PASSWORD_HASH_KEY, PAYRAM_API_KEY_KEY}
        else value[:4000]
    )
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


@dataclass(frozen=True)
class PayRamConfig:
    base_url: str
    public_url: str
    api_key: str

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)


def get_payram_config(db: Session, settings: Settings) -> PayRamConfig:
    """Configuración de PayRam: la DB manda sobre el entorno."""
    base_url = get_setting(db, PAYRAM_BASE_URL_KEY, "").strip() or settings.payram_base_url
    public_url = (
        get_setting(db, PAYRAM_PUBLIC_URL_KEY, "").strip()
        or settings.payram_public_url
        or base_url
    )
    api_key = get_setting(db, PAYRAM_API_KEY_KEY, "").strip() or settings.payram_api_key
    return PayRamConfig(
        base_url=base_url.rstrip("/"),
        public_url=public_url.rstrip("/"),
        api_key=api_key,
    )


def get_payram_configured(db: Session, settings: Settings) -> bool:
    return get_payram_config(db, settings).configured


def ensure_default_settings(db: Database, settings: Settings) -> None:
    """Siembra una sola vez valores iniciales en app_settings.

    Reply-To viene de COMPANY_EMAIL; las URLs de PayRam vienen del entorno.
    La API key de PayRam no se siembra: se configura desde el panel.
    """
    defaults = {
        REPLY_TO_KEY: settings.company_email.strip(),
        PAYRAM_BASE_URL_KEY: settings.payram_base_url.strip(),
        PAYRAM_PUBLIC_URL_KEY: (settings.payram_public_url or settings.payram_base_url).strip(),
    }
    with db.session() as session:
        changed = False
        for key, value in defaults.items():
            if not value or session.get(AppSetting, key) is not None:
                continue
            session.add(AppSetting(key=key, value=value))
            session.add(
                AuditLog(
                    actor="system",
                    action=f"setting.{key}.seeded",
                    detail=value[:4000],
                )
            )
            changed = True
        if changed:
            session.commit()
