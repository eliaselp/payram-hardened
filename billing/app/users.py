"""Cuentas de acceso y aislamiento de datos por usuario.

No hay módulo web de gestión de usuarios. Las cuentas se crean desde la CLI
(`python -m app.cli user-create ...`) y cada una administra únicamente sus
facturas, su configuración de PayRam, su Reply-To y su tema.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import UTC, datetime

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from app.app_settings import (
    LEGACY_ADMIN_PASSWORD_HASH_KEY,
    PAYRAM_API_KEY_KEY,
    PAYRAM_BASE_URL_KEY,
    PAYRAM_PUBLIC_URL_KEY,
    REPLY_TO_KEY,
    THEME_KEY,
    THEME_LIGHT,
    set_user_setting,
)
from app.config import Settings
from app.db import Database
from app.models import (
    AppSetting,
    AuditLog,
    Invoice,
    User,
    UserSetting,
    new_webhook_token,
)
from app.security import hash_password

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,80}$")
EMAIL_MAX = 320


class UserError(ValueError):
    """Error de cuenta mostrable en la CLI."""


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def generate_api_key() -> str:
    return secrets.token_urlsafe(32)


def normalize_email(email: str | None) -> str | None:
    value = (email or "").strip().lower()
    if not value:
        return None
    if len(value) > EMAIL_MAX:
        raise UserError("El correo es demasiado largo.")
    try:
        return validate_email(value, check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        raise UserError("El correo no es válido.") from exc


def get_user(db: Session, user_id: int | None) -> User | None:
    if not user_id:
        return None
    user = db.get(User, user_id)
    return user if user and user.is_active else None


def find_user_by_login(db: Session, identifier: str) -> User | None:
    value = (identifier or "").strip().lower()
    if not value:
        return None
    return db.scalar(
        select(User).where(
            User.is_active.is_(True),
            or_(User.username == value, User.email == value),
        )
    )


def default_user(db: Session) -> User | None:
    return db.scalar(
        select(User).where(User.is_active.is_(True)).order_by(User.id).limit(1)
    )


def user_for_api_key(
    db: Session,
    provided: str | None,
) -> User | None:
    if not provided:
        return None
    key_hash = hash_api_key(provided)
    user = db.scalar(
        select(User).where(User.is_active.is_(True), User.api_key_hash == key_hash)
    )
    return user


def seed_user_defaults(
    db: Session,
    user: User,
    settings: Settings,
    *,
    legacy: dict[str, str] | None = None,
    include_payram_key: bool = False,
) -> None:
    """Siembra valores iniciales sin pisar los que ya existan."""
    legacy = legacy or {}
    base_url = (
        legacy.get(PAYRAM_BASE_URL_KEY, "").strip()
        or settings.payram_base_url.strip()
    )
    defaults = {
        REPLY_TO_KEY: legacy.get(REPLY_TO_KEY, "").strip()
        or settings.company_email.strip(),
        THEME_KEY: legacy.get(THEME_KEY, "").strip() or THEME_LIGHT,
        PAYRAM_BASE_URL_KEY: base_url,
        PAYRAM_PUBLIC_URL_KEY: (
            legacy.get(PAYRAM_PUBLIC_URL_KEY, "").strip()
            or settings.payram_public_url.strip()
            or base_url
        ),
    }
    if include_payram_key:
        defaults[PAYRAM_API_KEY_KEY] = (
            legacy.get(PAYRAM_API_KEY_KEY, "").strip()
            or settings.payram_api_key.strip()
        )

    for key, value in defaults.items():
        if not value or db.get(UserSetting, (user.id, key)) is not None:
            continue
        db.add(UserSetting(user_id=user.id, key=key, value=value))
        db.add(
            AuditLog(
                user_id=user.id,
                actor="system",
                action=f"setting.{key}.seeded",
                detail="[redacted]" if key == PAYRAM_API_KEY_KEY else value[:4000],
            )
        )


def _legacy_settings(db: Session) -> dict[str, str]:
    return {row.key: row.value for row in db.scalars(select(AppSetting)).all()}


def create_user(
    db: Session,
    settings: Settings,
    *,
    username: str,
    email: str | None = None,
    password: str,
    api_key: str | None = None,
    payram_base_url: str | None = None,
    payram_public_url: str | None = None,
    payram_api_key: str | None = None,
) -> tuple[User, str | None]:
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username):
        raise UserError(
            "El usuario debe tener entre 3 y 80 caracteres: letras, números, punto, guion o guion bajo."
        )
    email = normalize_email(email)
    if len(password or "") < 12:
        raise UserError("La contraseña debe tener al menos 12 caracteres.")

    conditions = [User.username == username]
    if email:
        conditions.extend(
            [
                User.email == email,
                User.username == email,
                User.email == username,
            ]
        )
    existing = db.scalar(select(User).where(or_(*conditions)))
    if existing:
        raise UserError("Ya existe una cuenta con ese usuario o correo.")

    raw_api_key: str | None = None
    if api_key is None:
        raw_api_key = generate_api_key()
        api_key_hash = hash_api_key(raw_api_key)
    elif api_key:
        raw_api_key = api_key
        api_key_hash = hash_api_key(api_key)
    else:
        api_key_hash = None

    user = User(
        username=username,
        email=email,
        password_hash=hash_password(password),
        api_key_hash=api_key_hash,
        webhook_token=new_webhook_token(),
        is_active=True,
    )
    db.add(user)
    db.flush()
    seed_user_defaults(db, user, settings)
    db.flush()

    if payram_base_url:
        set_user_setting(
            db, user.id, PAYRAM_BASE_URL_KEY, payram_base_url.rstrip("/"), actor="cli"
        )
    if payram_public_url:
        set_user_setting(
            db, user.id, PAYRAM_PUBLIC_URL_KEY, payram_public_url.rstrip("/"), actor="cli"
        )
    if payram_api_key:
        set_user_setting(
            db, user.id, PAYRAM_API_KEY_KEY, payram_api_key, actor="cli"
        )

    db.add(
        AuditLog(
            user_id=user.id,
            actor="cli",
            action="user.created",
            detail=f"username={username}",
        )
    )
    db.commit()
    db.refresh(user)
    return user, raw_api_key


def set_user_password(db: Session, user: User, new_password: str) -> None:
    if len(new_password or "") < 12:
        raise UserError("La contraseña debe tener al menos 12 caracteres.")
    user.password_hash = hash_password(new_password)
    user.updated_at = datetime.now(UTC)
    db.add(
        AuditLog(
            user_id=user.id,
            actor=user.username,
            action="user.password_changed",
            detail="",
        )
    )
    db.commit()


def _backfill_tenant_data(db: Session, default_user_id: int) -> None:
    params = {"uid": default_user_id}
    db.execute(
        text("UPDATE invoices SET user_id = :uid WHERE user_id IS NULL"), params
    )
    db.execute(
        text(
            "UPDATE invoices SET external_id = "
            "'u' || CAST(user_id AS TEXT) || ':' || substr(external_id, 1, 110) "
            "WHERE external_id IS NOT NULL AND external_id <> '' "
            "AND external_id NOT LIKE 'u' || CAST(user_id AS TEXT) || ':%'"
        )
    )
    db.execute(
        text(
            "UPDATE payment_attempts SET user_id = COALESCE("
            "(SELECT user_id FROM invoices WHERE invoices.id = payment_attempts.invoice_id),"
            " :uid) WHERE user_id IS NULL"
        ),
        params,
    )
    db.execute(
        text(
            "UPDATE webhook_events SET user_id = COALESCE("
            "(SELECT user_id FROM invoices WHERE invoices.id = webhook_events.invoice_id),"
            " :uid) WHERE user_id IS NULL"
        ),
        params,
    )
    db.execute(
        text(
            "UPDATE audit_log SET user_id = COALESCE("
            "(SELECT user_id FROM invoices WHERE invoices.id = audit_log.invoice_id),"
            " :uid) WHERE user_id IS NULL"
        ),
        params,
    )
    db.commit()


def ensure_default_user(database: Database, settings: Settings) -> int:
    """Crea/migra la cuenta original y rellena los user_id existentes."""
    with database.session() as db:
        legacy = _legacy_settings(db)
        users = list(db.scalars(select(User).order_by(User.id)))
        if not users:
            password_hash = (
                legacy.get(LEGACY_ADMIN_PASSWORD_HASH_KEY, "").strip()
                or (settings.admin_password_hash or "").strip()
            )
            if not password_hash and settings.admin_password:
                password_hash = hash_password(settings.admin_password)

            username = (settings.admin_username or "admin").strip().lower() or "admin"
            user = User(
                username=username,
                email=None,
                password_hash=password_hash,
                is_active=True,
                api_key_hash=(
                    hash_api_key(settings.billing_api_key)
                    if settings.billing_api_key
                    else None
                ),
                webhook_token=new_webhook_token(),
            )
            db.add(user)
            db.flush()
            seed_user_defaults(
                db, user, settings, legacy=legacy, include_payram_key=True
            )
            db.add(
                AuditLog(
                    user_id=user.id,
                    actor="system",
                    action="user.seeded",
                    detail=f"username={username}",
                )
            )
            db.commit()
            default_user_id = user.id
        else:
            default_user_id = users[0].id
            for user in users:
                seed_user_defaults(
                    db,
                    user,
                    settings,
                    legacy=legacy if user.id == default_user_id else None,
                    include_payram_key=user.id == default_user_id,
                )
            db.commit()

        _backfill_tenant_data(db, default_user_id)
        return default_user_id


def user_invoice_count(db: Session, user_id: int) -> int:
    from sqlalchemy import func

    return int(
        db.scalar(
            select(func.count()).select_from(Invoice).where(Invoice.user_id == user_id)
        )
        or 0
    )


def webhook_url(settings: Settings, user: User) -> str:
    return f"{settings.base_url}/webhooks/payram/{user.webhook_token}"
