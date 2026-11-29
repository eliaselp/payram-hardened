"""CLI de operación: hash de contraseña, reconciliación y backups."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app.app_settings import (
    PAYRAM_API_KEY_KEY,
    build_payram_client,
    get_payram_configured,
)
from app.config import Settings
from app.db import Database
from app.invoices import reconcile_invoice
from app.models import Invoice, User, UserSetting
from app.payram import PayRamError
from app.security import hash_password
from app.users import (
    UserError,
    create_user,
    ensure_default_user,
    find_user_by_login,
    set_user_password,
    user_invoice_count,
    webhook_url,
)


def cmd_hash_password(args: argparse.Namespace) -> int:
    if args.stdin:
        password = sys.stdin.read().strip()
    elif args.password:
        password = args.password
    else:
        password = getpass.getpass("Contraseña: ")
        confirm = getpass.getpass("Repite la contraseña: ")
        if password != confirm:
            print("Las contraseñas no coinciden.", file=sys.stderr)
            return 1
    if len(password) < 10:
        print("Usa al menos 10 caracteres.", file=sys.stderr)
        return 1
    print(hash_password(password))
    return 0


def _runtime() -> tuple[Settings, Database]:
    settings = Settings()
    db = Database(settings.database_url)
    db.create_all()
    ensure_default_user(db, settings)
    return settings, db


def cmd_reconcile(_args: argparse.Namespace) -> int:
    settings, db = _runtime()
    logging.basicConfig(level=settings.log_level.upper(), format="%(levelname)s %(message)s")
    session = db.session()
    try:
        invoices = list(
            session.scalars(
                select(Invoice).where(
                    Invoice.status.in_(["open", "partially_paid"]),
                    Invoice.payram_reference_id.is_not(None),
                )
            ).all()
        )
        clients: dict[int, object] = {}
        updated = 0
        errors = 0
        for invoice in invoices:
            if invoice.user_id not in clients:
                if not get_payram_configured(session, settings, invoice.user_id):
                    errors += 1
                    print(
                        f"{invoice.number}: ERROR usuario sin PayRam configurado",
                        file=sys.stderr,
                    )
                    continue
                clients[invoice.user_id] = build_payram_client(
                    session, settings, invoice.user_id
                )
            try:
                if reconcile_invoice(
                    session, invoice, clients[invoice.user_id], actor="cron"
                ):
                    updated += 1
                print(f"{invoice.number}: {invoice.status}")
            except PayRamError as exc:
                errors += 1
                print(f"{invoice.number}: ERROR {exc}", file=sys.stderr)
        print(
            f"Reconciliadas {len(invoices)} facturas; {updated} pasaron a pagada; {errors} errores."
        )
        return 0 if errors == 0 else 1
    finally:
        session.close()
        db.dispose()


def cmd_backup_sqlite(args: argparse.Namespace) -> int:
    settings = Settings()
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        print("DATABASE_URL no es SQLite.", file=sys.stderr)
        return 2
    source = Path(url.database)
    destination = Path(args.destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        print(f"No existe la base: {source}", file=sys.stderr)
        return 1
    with sqlite3.connect(str(source)) as src, sqlite3.connect(str(destination)) as dst:
        src.backup(dst)
    print(str(destination))
    return 0


def cmd_stats(_args: argparse.Namespace) -> int:
    _settings, db = _runtime()
    session = db.session()
    try:
        rows = session.execute(
            select(Invoice.status, func.count(), func.coalesce(func.sum(Invoice.total_cents), 0))
            .group_by(Invoice.status)
        ).all()
        print(json.dumps(
            [
                {"status": row[0], "count": int(row[1]), "total_cents": int(row[2])}
                for row in rows
            ],
            indent=2,
        ))
        return 0
    finally:
        session.close()
        db.dispose()


def cmd_check(_args: argparse.Namespace) -> int:
    settings, db = _runtime()
    for warning in settings.validation_warnings():
        print(f"WARN: {warning}")
    with db.session() as session:
        total_users = int(session.scalar(select(func.count()).select_from(User)) or 0)
        configured_users = int(
            session.scalar(
                select(func.count())
                .select_from(UserSetting)
                .join(User, User.id == UserSetting.user_id)
                .where(
                    User.is_active.is_(True),
                    UserSetting.key == PAYRAM_API_KEY_KEY,
                    UserSetting.value != "",
                )
            )
            or 0
        )
    db.dispose()
    print(f"PAYRAM_BASE_URL={settings.payram_base_url}")
    print(f"USERS={total_users}")
    print(f"PAYRAM_CONFIGURED_USERS={configured_users}")
    print(f"DATABASE_URL={settings.database_url}")
    return 0


def _password_from_args(args: argparse.Namespace, *, confirm: bool = True) -> str:
    if args.stdin:
        password = sys.stdin.read().strip()
    elif args.password:
        password = args.password
    else:
        password = getpass.getpass("Contraseña: ")
        if confirm:
            repeated = getpass.getpass("Repite la contraseña: ")
            if password != repeated:
                raise UserError("Las contraseñas no coinciden.")
    if len(password) < 12:
        raise UserError("Usa al menos 12 caracteres.")
    return password


def cmd_user_create(args: argparse.Namespace) -> int:
    settings, db = _runtime()
    try:
        password = _password_from_args(args)
        session = db.session()
        try:
            user, raw_api_key = create_user(
                session,
                settings,
                username=args.username,
                email=args.email,
                password=password,
                api_key=args.api_key,
                payram_base_url=args.payram_base_url,
                payram_public_url=args.payram_public_url,
                payram_api_key=args.payram_api_key,
            )
            print(f"USER_ID={user.id}")
            print(f"USERNAME={user.username}")
            print(f"EMAIL={user.email or ''}")
            print(f"WEBHOOK_URL={webhook_url(settings, user)}")
            if raw_api_key:
                print(f"API_KEY={raw_api_key}")
            print("Guarda la API key ahora; no se vuelve a mostrar.")
            return 0
        finally:
            session.close()
    except UserError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        db.dispose()


def cmd_user_list(_args: argparse.Namespace) -> int:
    _settings, db = _runtime()
    session = db.session()
    try:
        users = list(session.scalars(select(User).order_by(User.id)))
        if not users:
            print("No hay usuarios.")
            return 0
        for user in users:
            configured = (
                session.scalar(
                    select(UserSetting.value).where(
                        UserSetting.user_id == user.id,
                        UserSetting.key == PAYRAM_API_KEY_KEY,
                        UserSetting.value != "",
                    )
                )
                is not None
            )
            print(
                f"{user.id}\t{user.username}\t{user.email or '-'}\t"
                f"active={str(user.is_active).lower()}\t"
                f"invoices={user_invoice_count(session, user.id)}\t"
                f"payram={'yes' if configured else 'no'}"
            )
        return 0
    finally:
        session.close()
        db.dispose()


def cmd_user_password(args: argparse.Namespace) -> int:
    _settings, db = _runtime()
    session = db.session()
    try:
        user = find_user_by_login(session, args.username)
        if not user:
            print("Usuario no encontrado.", file=sys.stderr)
            return 1
        password = _password_from_args(args)
        set_user_password(session, user, password)
        print(f"Contraseña actualizada para {user.username}.")
        return 0
    except UserError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        session.close()
        db.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("hash-password", help="Genera ADMIN_PASSWORD_HASH")
    p.add_argument("password", nargs="?")
    p.add_argument("--stdin", action="store_true", help="Lee la contraseña por stdin")
    p.set_defaults(func=cmd_hash_password)

    p = sub.add_parser("reconcile", help="Sincroniza facturas abiertas con PayRam")
    p.set_defaults(func=cmd_reconcile)

    p = sub.add_parser("backup-sqlite", help="Copia consistente de la base SQLite")
    p.add_argument("destination")
    p.set_defaults(func=cmd_backup_sqlite)

    p = sub.add_parser("stats", help="Resumen por estado")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("check", help="Muestra advertencias de configuración")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("user-create", help="Crea una cuenta aislada")
    p.add_argument("--username", required=True)
    p.add_argument("--email")
    p.add_argument("--password")
    p.add_argument("--stdin", action="store_true", help="Lee la contraseña por stdin")
    p.add_argument("--api-key", help="API key fija; si se omite se genera una")
    p.add_argument("--payram-base-url")
    p.add_argument("--payram-public-url")
    p.add_argument("--payram-api-key")
    p.set_defaults(func=cmd_user_create)

    p = sub.add_parser("user-list", help="Lista cuentas sin mostrar secretos")
    p.set_defaults(func=cmd_user_list)

    p = sub.add_parser("user-password", help="Cambia la contraseña de una cuenta")
    p.add_argument("--username", required=True)
    p.add_argument("--password")
    p.add_argument("--stdin", action="store_true", help="Lee la contraseña por stdin")
    p.set_defaults(func=cmd_user_password)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
