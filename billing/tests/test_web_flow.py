from __future__ import annotations

import re

import httpx
import respx
from sqlalchemy import select

from app.app_settings import get_payram_config, get_reply_to_email, get_theme
from app.models import Invoice, PaymentAttempt, User, UserSetting
from app.security import verify_password
from app.whatsapp import click_to_chat_url, message_text
from tests.helpers import add_attempt, create_invoice_record, default_user_id, login


def test_public_invoice_and_pay_redirect(app, client):
    db = app.state.db.session()
    try:
        invoice = create_invoice_record(db, total_cents=5000)
        add_attempt(db, invoice, reference="ref-public-1")
        token = invoice.public_token
        number = invoice.number
    finally:
        db.close()

    page = client.get(f"/i/{token}")
    assert page.status_code == 200
    assert number in page.text
    assert "Pagar ahora" in page.text
    assert page.headers["x-robots-tag"].startswith("noindex")

    pay = client.get(f"/i/{token}/pay", follow_redirects=False)
    assert pay.status_code == 302
    assert pay.headers["location"].startswith("https://payram.test/payments?")

    pdf = client.get(f"/i/{token}/pdf")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")

    status = client.get(f"/i/{token}/status")
    assert status.status_code == 200
    assert status.json()["status"] == "open"
    assert status.json()["remaining_cents"] == 5000


def test_paid_invoice_cannot_redirect_to_checkout(app, client):
    db = app.state.db.session()
    try:
        invoice = create_invoice_record(db, total_cents=5000)
        add_attempt(db, invoice, reference="ref-public-2")
        invoice.status = "paid"
        invoice.paid_amount_cents = 5000
        db.add(invoice)
        db.commit()
        token = invoice.public_token
    finally:
        db.close()

    pay = client.get(f"/i/{token}/pay", follow_redirects=False)
    assert pay.status_code == 302
    assert pay.headers["location"] == f"/i/{token}"


def test_admin_login_dashboard_and_create_invoice(app, client):
    login(client)
    dashboard = client.get("/admin")
    assert dashboard.status_code == 200
    assert "Facturas" in dashboard.text

    settings_page = client.get("/admin/settings")
    assert settings_page.status_code == 200
    assert "PayRam" in settings_page.text

    page = client.get("/admin/invoices/new")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match
    csrf = match.group(1)

    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://payram.test/api/v1/payment").mock(
            return_value=httpx.Response(
                200,
                json={
                    "host": "https://payram.test",
                    "reference_id": "ref-admin-1",
                    "url": "https://payram.test/payments?reference_id=ref-admin-1",
                },
            )
        )
        response = client.post(
            "/admin/invoices",
            data={
                "csrf_token": csrf,
                "customer_name": "Cliente Admin",
                "customer_email": "admin-client@example.com",
                "customer_phone": "+15550123",
                "description": "Servicio admin",
                "issue_date": "2026-10-19",
                "due_date": "2026-11-03",
                "tax_rate": "16",
                "item_description_0": "Consultoría",
                "item_quantity_0": "2",
                "item_price_0": "50.00",
                "item_description_1": "",
                "item_quantity_1": "1",
                "item_price_1": "",
                "item_description_2": "",
                "item_quantity_2": "1",
                "item_price_2": "",
                "notes": "Gracias",
            },
            follow_redirects=False,
        )
    assert response.status_code == 303, response.text[:1000]
    assert response.headers["location"].startswith("/admin/invoices/")

    db = app.state.db.session()
    try:
        invoice = db.scalar(
            select(Invoice).where(Invoice.customer_email == "admin-client@example.com")
        )
        assert invoice is not None
        assert invoice.total_cents == 11600
        assert invoice.status == "open"
        attempt = db.scalar(
            select(PaymentAttempt).where(PaymentAttempt.invoice_id == invoice.id)
        )
        assert attempt is not None
        assert attempt.reference_id == "ref-admin-1"
        invoice_id = invoice.id
    finally:
        db.close()

    detail = client.get(f"/admin/invoices/{invoice_id}")
    assert detail.status_code == 200
    assert "ref-admin-1" in detail.text

    pdf = client.get(f"/admin/invoices/{invoice_id}/pdf")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")

    logout = client.post(
        "/logout",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert logout.status_code == 303
    assert client.get("/admin", follow_redirects=False).status_code == 303


def test_admin_can_update_reply_to_in_database(app, client):
    login(client)
    page = client.get("/admin/settings")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match

    response = client.post(
        "/admin/settings/reply-to",
        data={
            "csrf_token": match.group(1),
            "reply_to_email": "support@example.com",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    with app.state.db.session() as db:
        assert get_reply_to_email(db, default_user_id(db)) == "support@example.com"

    page = client.get("/admin/settings")
    assert "support@example.com" in page.text

    response = client.post(
        "/admin/settings/reply-to",
        data={
            "csrf_token": match.group(1),
            "reply_to_email": "not-an-email",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    with app.state.db.session() as db:
        assert get_reply_to_email(db, default_user_id(db)) == "support@example.com"


def test_admin_can_change_password(app, client):
    login(client)
    page = client.get("/admin/settings")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match

    new_password = "nueva-clave-segura-123"
    response = client.post(
        "/admin/settings/password",
        data={
            "csrf_token": match.group(1),
            "current_password": "admin-secret-123",
            "new_password": new_password,
            "confirm_password": new_password,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"

    with app.state.db.session() as db:
        user = db.get(User, default_user_id(db))
        assert user is not None
        assert verify_password(new_password, user.password_hash)

    login(client, password=new_password)
    assert client.get("/admin").status_code == 200


def test_whatsapp_link_is_manual_and_contains_invoice_details(app):
    db = app.state.db.session()
    try:
        invoice = create_invoice_record(db, total_cents=10000)
        invoice.customer_phone = "+15550100"
        db.add(invoice)
        db.commit()
        db.refresh(invoice)
        text = message_text(invoice, app.state.settings)
        url = click_to_chat_url(invoice, app.state.settings)
    finally:
        db.close()

    assert url.startswith("https://wa.me/15550100?text=")
    assert invoice.number in text
    assert "USD 100.00" in text
    assert f"/i/{invoice.public_token}" in text
    assert "Ver y pagar" in text


def test_invoice_form_starts_with_one_line_and_tax_preview(app, client):
    login(client)
    page = client.get("/admin/invoices/new")
    assert page.status_code == 200
    assert len(re.findall(r'name="item_description_[0-9]+"', page.text)) == 1
    assert 'id="invoice-calc"' in page.text
    assert "se suma al total" in page.text


def test_admin_can_change_theme(app, client):
    login(client)
    page = client.get("/admin/settings")
    assert 'data-theme="claro"' in page.text
    assert 'id="mobile-sidebar"' in page.text
    assert "data-sidebar-toggle" in page.text
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match

    response = client.post(
        "/admin/settings/theme",
        data={"csrf_token": match.group(1), "theme": "oscuro"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    with app.state.db.session() as db:
        assert get_theme(db, default_user_id(db)) == "oscuro"

    page = client.get("/admin/settings")
    assert 'data-theme="oscuro"' in page.text


def test_payram_must_be_configured_before_new_invoice(app, client):
    with app.state.db.session() as db:
        uid = default_user_id(db)
        row = db.get(UserSetting, (uid, "payram_api_key"))
        assert row is not None
        row.value = ""
        db.commit()
    login(client)

    blocked = client.get("/admin/invoices/new", follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"] == "/admin/settings"

    page = client.get("/admin/settings")
    assert 'name="payram_base_url"' in page.text
    assert 'name="payram_api_key"' in page.text
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match
    response = client.post(
        "/admin/settings/payram",
        data={
            "csrf_token": match.group(1),
            "payram_base_url": "http://caddy:8080",
            "payram_public_url": "https://payram.test",
            "payram_api_key": "db-payram-key",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    with app.state.db.session() as db:
        cfg = get_payram_config(db, app.state.settings, default_user_id(db))
        assert cfg.base_url == "http://caddy:8080"
        assert cfg.public_url == "https://payram.test"
        assert cfg.api_key == "db-payram-key"

    enabled = client.get("/admin/invoices/new")
    assert enabled.status_code == 200


def test_api_create_invoice_and_idempotency(app, client):
    payload = {
        "customer_name": "Cliente API",
        "customer_email": "api-client@example.com",
        "customer_phone": "+15550000",
        "description": "Integración",
        "items": [
            {"description": "Servicio API", "quantity": 1, "unit_price": 99.50}
        ],
        "tax_rate": 0,
        "external_id": "ext-001",
        "send_email": False,
    }
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post("https://payram.test/api/v1/payment").mock(
            return_value=httpx.Response(
                200,
                json={
                    "host": "https://payram.test",
                    "reference_id": "ref-api-1",
                    "url": "https://payram.test/payments?reference_id=ref-api-1",
                },
            )
        )
        response = client.post(
            "/api/v1/invoices",
            headers={"X-API-Key": "test-api-key"},
            json=payload,
        )
        assert response.status_code == 201, response.text
        data = response.json()
        assert data["total_usd"] == "99.50"
        assert data["payment"]["reference_id"] == "ref-api-1"
        assert data["payment"]["checkout_url"].startswith("https://payram.test/payments?")
        assert data["urls"]["public"].startswith("http://testserver/i/")

        again = client.post(
            "/api/v1/invoices",
            headers={"X-API-Key": "test-api-key"},
            json=payload,
        )
        assert again.status_code == 201
        assert again.json()["number"] == data["number"]
        assert route.call_count == 1

    unauthorized = client.post("/api/v1/invoices", json=payload)
    assert unauthorized.status_code == 401

    fetched = client.get(
        f"/api/v1/invoices/{data['number']}",
        headers={"X-API-Key": "test-api-key"},
    )
    assert fetched.status_code == 200
    assert fetched.json()["number"] == data["number"]


def test_public_payment_error_is_generic(app, client):
    from tests.helpers import create_invoice_record

    with app.state.db.session() as db:
        uid = default_user_id(db)
        row = db.get(UserSetting, (uid, "payram_api_key"))
        assert row is not None
        row.value = ""
        db.commit()
    db = app.state.db.session()
    try:
        invoice = create_invoice_record(db, total_cents=1000)
        token = invoice.public_token
    finally:
        db.close()

    response = client.get(f"/i/{token}/pay")
    assert response.status_code == 502
    assert "No se pudo iniciar el pago" in response.text
    assert "PAYRAM_API_KEY" not in response.text
    assert "payram.test" not in response.text
    assert "No se pudo conectar" not in response.text
