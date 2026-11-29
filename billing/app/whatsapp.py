"""Enlaces manuales de WhatsApp con el mensaje de la factura preparado."""

from __future__ import annotations

import re
from urllib.parse import quote

from app.config import Settings
from app.invoices import public_invoice_url
from app.models import Invoice


def normalize_phone(phone: str | None, default_country_code: str = "") -> str:
    if not phone:
        return ""
    raw = phone.strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""
    if raw.startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    country = re.sub(r"\D", "", default_country_code)
    if country and not digits.startswith(country):
        return country + digits
    return digits


def message_text(invoice: Invoice, settings: Settings) -> str:
    url = public_invoice_url(invoice, settings)
    amount = f"USD {invoice.total_cents / 100:,.2f}"
    lines = [
        f"Hola {invoice.customer_name}, te comparto la factura {invoice.number} "
        f"de {settings.company_name}.",
        f"Total: {amount}",
    ]
    if invoice.description:
        lines.append(f"Concepto: {invoice.description}")
    if invoice.due_date:
        lines.append(f"Vence: {invoice.due_date.strftime('%d/%m/%Y')}")
    lines.append(f"Ver y pagar: {url}")
    if settings.payment_methods_note:
        lines.append("")
        lines.append(settings.payment_methods_note)
    return "\n".join(lines)


def click_to_chat_url(invoice: Invoice, settings: Settings) -> str:
    """Abre WhatsApp con el mensaje listo; el operador pulsa enviar.

    Si la factura tiene teléfono, abre el chat de ese cliente. Si no, abre el
    selector de contactos de WhatsApp con el texto ya preparado.
    """
    phone = normalize_phone(invoice.customer_phone, settings.default_country_code)
    text = quote(message_text(invoice, settings), safe="")
    if phone:
        return f"https://wa.me/{phone}?text={text}"
    return f"https://wa.me/?text={text}"
