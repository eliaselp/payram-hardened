"""Endpoints de salud y metadatos."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import func, select, text

from app.app_settings import PAYRAM_API_KEY_KEY
from app.models import User, UserSetting

logger = logging.getLogger(__name__)

router = APIRouter()

APP_VERSION = "1.0.0"


@router.get("/healthz")
def healthz(request: Request):
    db_ok = True
    try:
        with request.app.state.db.session() as session:
            session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        db_ok = False

    payram_status = "not_configured"
    try:
        with request.app.state.db.session() as session:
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
        if configured_users:
            payram_status = "configured"
    except Exception:  # noqa: BLE001
        payram_status = "unknown"

    payload = {
        "status": "ok" if db_ok else "error",
        "version": APP_VERSION,
        "database": "ok" if db_ok else "error",
        "payram": payram_status,
    }
    return JSONResponse(
        payload,
        status_code=200 if db_ok else 503,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /\n"
