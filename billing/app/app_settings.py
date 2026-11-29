"""Configuración editable por usuario, persistida en la base de datos."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AuditLog, UserSetting
from app.payram import PayRamClient

REPLY_TO_KEY = "reply_to_email"
THEME_KEY = "theme"
THEME_LIGHT = "claro"
THEME_DARK = "oscuro"
THEMES = {THEME_LIGHT, THEME_DARK}
PAYRAM_API_KEY_KEY = "payram_api_key"
PAYRAM_BASE_URL_KEY = "payram_base_url"
PAYRAM_PUBLIC_URL_KEY = "payram_public_url"

# Claves legacy de la instalación de un solo administrador. Solo se usan para
# migrar la primera cuenta; el código nuevo no las lee para decisiones.
LEGACY_ADMIN_PASSWORD_HASH_KEY = "admin_password_hash"


def get_user_setting(db: Session, user_id: int, key: str, default: str = "") -> str:
    row = db.get(UserSetting, (user_id, key))
    return row.value if row is not None else default


def set_user_setting(
    db: Session,
    user_id: int,
    key: str,
    value: str,
    *,
    actor: str = "system",
) -> None:
    row = db.get(UserSetting, (user_id, key))
    if row is None:
        row = UserSetting(user_id=user_id, key=key, value=value)
        db.add(row)
    else:
        row.value = value

    audit_detail = "[redacted]" if key == PAYRAM_API_KEY_KEY else value[:4000]
    db.add(
        AuditLog(
            user_id=user_id,
            actor=actor,
            action=f"setting.{key}.updated",
            detail=audit_detail,
        )
    )
    db.commit()


def get_reply_to_email(db: Session, user_id: int) -> str:
    return get_user_setting(db, user_id, REPLY_TO_KEY, "").strip()


def get_theme(db: Session, user_id: int | None) -> str:
    if not user_id:
        return THEME_LIGHT
    value = get_user_setting(db, user_id, THEME_KEY, THEME_LIGHT).strip().lower()
    return value if value in THEMES else THEME_LIGHT


@dataclass(frozen=True)
class PayRamConfig:
    base_url: str
    public_url: str
    api_key: str

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)


def get_payram_config(db: Session, settings: Settings, user_id: int) -> PayRamConfig:
    """Configuración de PayRam aislada por usuario.

    El entorno solo aporta valores iniciales; una vez existe la fila del
    usuario, la base de datos manda y nunca se comparte la API key entre
    cuentas.
    """
    base_url = (
        get_user_setting(db, user_id, PAYRAM_BASE_URL_KEY, "").strip()
        or settings.payram_base_url
    )
    public_url = (
        get_user_setting(db, user_id, PAYRAM_PUBLIC_URL_KEY, "").strip()
        or settings.payram_public_url
        or base_url
    )
    api_key = get_user_setting(db, user_id, PAYRAM_API_KEY_KEY, "").strip()
    return PayRamConfig(
        base_url=base_url.rstrip("/"),
        public_url=public_url.rstrip("/"),
        api_key=api_key,
    )


def get_payram_configured(db: Session, settings: Settings, user_id: int) -> bool:
    return get_payram_config(db, settings, user_id).configured


def build_payram_client(
    db: Session,
    settings: Settings,
    user_id: int,
    *,
    timeout: float | None = None,
) -> PayRamClient:
    config = get_payram_config(db, settings, user_id)
    return PayRamClient(
        config.base_url,
        config.api_key,
        timeout=settings.payram_timeout_seconds if timeout is None else timeout,
        public_url=config.public_url,
    )
