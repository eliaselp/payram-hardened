"""API JSON para integrar la facturación con otros sistemas."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.app_settings import (
    build_payram_client,
    get_payram_configured,
    get_reply_to_email,
)
from app.config import Settings
from app.db import get_db
from app.invoices import (
    InvoiceError,
    create_invoice,
    ensure_payment_link,
    external_id_key,
    external_id_value,
    pdf_url,
    public_invoice_url,
    reconcile_invoice,
)
from app.mailer import EmailError, send_invoice_email
from app.models import Invoice, User
from app.payram import PayRamError
from app.pdf import build_invoice_pdf
from app.users import user_for_api_key
from app.web import local_today

router = APIRouter(prefix="/api/v1")


class InvoiceItemIn(BaseModel):
    description: str = Field(min_length=1, max_length=500)
    quantity: Decimal = Field(default=Decimal(1), gt=0, le=1_000_000)
    unit_price: Decimal = Field(ge=0, le=1_000_000)


class InvoiceIn(BaseModel):
    customer_name: str = Field(min_length=1, max_length=200)
    customer_email: EmailStr
    customer_phone: str | None = Field(default=None, max_length=40)
    description: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=4000)
    items: list[InvoiceItemIn] = Field(min_length=1, max_length=50)
    tax_rate: Decimal = Field(default=Decimal(0), ge=0, le=100)
    issue_date: date | None = None
    due_date: date | None = None
    external_id: str | None = Field(default=None, max_length=120)
    send_email: bool = False


def require_api_user(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    db: Session = Depends(get_db),
) -> User:
    settings: Settings = request.app.state.settings
    if not settings.billing_api_key and not x_api_key:
        raise HTTPException(
            status_code=503,
            detail="La API está deshabilitada (no hay API keys configuradas).",
        )
    user = user_for_api_key(db, x_api_key)
    if not user:
        raise HTTPException(status_code=401, detail="API key inválida.")
    return user


def _usd(cents: int) -> str:
    return f"{Decimal(cents) / Decimal(100):.2f}"


def invoice_to_dict(invoice: Invoice, settings: Settings) -> dict:
    return {
        "number": invoice.number,
        "external_id": external_id_value(invoice),
        "status": invoice.status,
        "customer": {
            "name": invoice.customer_name,
            "email": invoice.customer_email,
            "phone": invoice.customer_phone,
        },
        "currency": invoice.currency,
        "subtotal_usd": _usd(invoice.subtotal_cents),
        "tax_rate_percent": f"{invoice.tax_rate_bps / 100:.2f}",
        "tax_usd": _usd(invoice.tax_cents),
        "total_usd": _usd(invoice.total_cents),
        "paid_usd": _usd(invoice.paid_amount_cents),
        "issue_date": invoice.issue_date.isoformat(),
        "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
        "created_at": invoice.created_at.isoformat() if invoice.created_at else None,
        "paid_at": invoice.paid_at.isoformat() if invoice.paid_at else None,
        "payment": {
            "reference_id": invoice.payram_reference_id,
            "checkout_url": invoice.payram_url,
            "state": invoice.last_payment_state,
        },
        "urls": {
            "public": public_invoice_url(invoice, settings),
            "pdf": pdf_url(invoice, settings),
        },
        "items": [
            {
                "description": item.description,
                "quantity": str(item.quantity),
                "unit_price_usd": _usd(item.unit_price_cents),
                "line_total_usd": _usd(item.line_total_cents),
            }
            for item in invoice.items
        ],
    }


@router.get("/health")
def api_health():
    return {"ok": True}


@router.post("/invoices", status_code=201)
def api_create_invoice(
    payload: InvoiceIn,
    request: Request,
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    settings: Settings = request.app.state.settings
    if not get_payram_configured(db, settings, user.id):
        raise HTTPException(
            status_code=503,
            detail="PayRam no está configurado. Configúralo en Configuración.",
        )
    if payload.external_id:
        existing = db.scalar(
            select(Invoice).where(
                Invoice.user_id == user.id,
                Invoice.external_id == external_id_key(user.id, payload.external_id),
            )
        )
        if existing:
            return invoice_to_dict(existing, settings)

    items = [
        {
            "description": item.description,
            "quantity": item.quantity,
            "unit_price_cents": int(
                (item.unit_price * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            ),
        }
        for item in payload.items
    ]
    try:
        invoice = create_invoice(
            db,
            user_id=user.id,
            customer_name=payload.customer_name,
            customer_email=str(payload.customer_email),
            customer_phone=payload.customer_phone,
            description=payload.description,
            notes=payload.notes,
            items=items,
            tax_rate_bps=int(
                (payload.tax_rate * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            ),
            issue_date=payload.issue_date or local_today(settings),
            due_date=payload.due_date,
            external_id=payload.external_id,
            prefix=settings.invoice_prefix,
            actor="api",
        )
    except InvoiceError as exc:
        if payload.external_id:
            existing = db.scalar(
                select(Invoice).where(
                    Invoice.user_id == user.id,
                    Invoice.external_id == external_id_key(user.id, payload.external_id),
                )
            )
            if existing:
                return invoice_to_dict(existing, settings)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    link_error = None
    try:
        ensure_payment_link(
            db,
            invoice,
            settings,
            build_payram_client(db, settings, user.id),
            actor="api",
        )
    except InvoiceError as exc:
        link_error = str(exc)

    email_sent = False
    email_error = None
    if payload.send_email and settings.smtp_configured:
        try:
            pdf_bytes = build_invoice_pdf(invoice, settings)
            send_invoice_email(
                invoice,
                settings,
                pdf_bytes,
                reply_to=get_reply_to_email(db, user.id),
            )
            from app.invoices import mark_email_sent

            mark_email_sent(db, invoice, actor=f"api:{user.username}")
            email_sent = True
        except (EmailError, OSError) as exc:
            email_error = str(exc)
    elif payload.send_email:
        email_error = "SMTP no configurado"

    result = invoice_to_dict(invoice, settings)
    result["email_sent"] = email_sent
    result["email_error"] = email_error
    result["payment_link_error"] = link_error
    return result


@router.get("/invoices/{number}")
def api_get_invoice(
    number: str,
    request: Request,
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    invoice = db.scalar(
        select(Invoice).where(
            Invoice.user_id == user.id,
            Invoice.number == number.upper(),
        )
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Factura no encontrada.")
    return invoice_to_dict(invoice, request.app.state.settings)


@router.post("/invoices/{number}/link")
def api_create_link(
    number: str,
    request: Request,
    force_new: bool = Query(default=False),
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    invoice = db.scalar(
        select(Invoice).where(
            Invoice.user_id == user.id,
            Invoice.number == number.upper(),
        )
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Factura no encontrada.")
    try:
        attempt = ensure_payment_link(
            db,
            invoice,
            request.app.state.settings,
            build_payram_client(db, request.app.state.settings, user.id),
            force_new=force_new,
            actor=f"api:{user.username}",
        )
    except InvoiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "number": invoice.number,
        "reference_id": attempt.reference_id,
        "checkout_url": attempt.url,
        "expires_at": attempt.expires_at.isoformat() if attempt.expires_at else None,
    }


@router.post("/invoices/{number}/refresh")
def api_refresh_invoice(
    number: str,
    request: Request,
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    invoice = db.scalar(
        select(Invoice).where(
            Invoice.user_id == user.id,
            Invoice.number == number.upper(),
        )
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Factura no encontrada.")
    try:
        reconcile_invoice(
            db,
            invoice,
            build_payram_client(db, request.app.state.settings, user.id),
            actor=f"api:{user.username}",
        )
    except PayRamError as exc:
        raise HTTPException(status_code=502, detail=f"PayRam: {exc}") from exc
    return invoice_to_dict(invoice, request.app.state.settings)


@router.get("/invoices/{number}/pdf")
def api_invoice_pdf(
    number: str,
    request: Request,
    user: User = Depends(require_api_user),
    db: Session = Depends(get_db),
):
    invoice = db.scalar(
        select(Invoice).where(
            Invoice.user_id == user.id,
            Invoice.number == number.upper(),
        )
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Factura no encontrada.")
    pdf_bytes = build_invoice_pdf(invoice, request.app.state.settings)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{invoice.number}.pdf"'},
    )
