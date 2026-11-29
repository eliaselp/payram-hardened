from __future__ import annotations

import hashlib
import json
import re

import httpx
import respx
from sqlalchemy import select

from app.app_settings import get_reply_to_email
from app.models import Invoice, User
from tests.helpers import (
    add_attempt,
    create_invoice_record,
    create_tenant,
    default_user_id,
    login,
    login_as,
    post_webhook,
    webhook_payload,
)


def _logout(client) -> None:
    client.cookies.clear()


def test_each_user_sees_only_own_invoices_and_settings(app, client):
    tenant_id, _ = create_tenant(
        app,
        username="tenant-one",
        email="tenant-one@example.com",
        password="tenant-secret-123",
    )
    with app.state.db.session() as db:
        admin_invoice = create_invoice_record(db, total_cents=1000)
        tenant_invoice = create_invoice_record(
            db, user_id=tenant_id, total_cents=2000
        )
        admin_number = admin_invoice.number
        tenant_number = tenant_invoice.number
        tenant_invoice_id = tenant_invoice.id
        admin_reply_to = get_reply_to_email(db, default_user_id(db))

    login(client)
    dashboard = client.get("/admin")
    assert dashboard.status_code == 200
    assert admin_number in dashboard.text
    assert tenant_number not in dashboard.text
    assert client.get(f"/admin/invoices/{tenant_invoice_id}").status_code == 404
    assert client.get(f"/admin/invoices/{tenant_invoice_id}/pdf").status_code == 404

    _logout(client)
    login_as(client, "tenant-one", "tenant-secret-123")
    dashboard = client.get("/admin")
    assert dashboard.status_code == 200
    assert tenant_number in dashboard.text
    assert admin_number not in dashboard.text
    assert client.get(f"/admin/invoices/{tenant_invoice_id}").status_code == 200

    page = client.get("/admin/settings")
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert match
    response = client.post(
        "/admin/settings/reply-to",
        data={
            "csrf_token": match.group(1),
            "reply_to_email": "tenant-one-support@example.com",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    with app.state.db.session() as db:
        assert get_reply_to_email(db, tenant_id) == "tenant-one-support@example.com"
        assert get_reply_to_email(db, default_user_id(db)) == admin_reply_to


def test_api_keys_and_external_ids_are_scoped(app, client):
    create_tenant(
        app,
        username="tenant-api",
        email="tenant-api@example.com",
        api_key="tenant-api-key",
        payram_api_key="tenant-payram-key",
    )

    def payment_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        invoice_id = body["invoiceID"]
        return httpx.Response(
            200,
            json={
                "reference_id": f"ref-{invoice_id}",
                "url": f"https://payram.test/payments?reference_id=ref-{invoice_id}",
            },
        )

    payload = {
        "customer_name": "Cliente compartido",
        "customer_email": "shared@example.com",
        "items": [{"description": "Servicio", "quantity": 1, "unit_price": 10}],
        "external_id": "ext-shared",
        "send_email": False,
    }

    with respx.mock(assert_all_called=False) as mock:
        mock.post("https://payram.test/api/v1/payment").mock(
            side_effect=payment_handler
        )
        admin_response = client.post(
            "/api/v1/invoices",
            headers={"X-API-Key": "test-api-key"},
            json=payload,
        )
        tenant_response = client.post(
            "/api/v1/invoices",
            headers={"X-API-Key": "tenant-api-key"},
            json=payload,
        )

    assert admin_response.status_code == 201, admin_response.text
    assert tenant_response.status_code == 201, tenant_response.text
    assert admin_response.json()["external_id"] == "ext-shared"
    assert tenant_response.json()["external_id"] == "ext-shared"

    admin_number = admin_response.json()["number"]
    tenant_number = tenant_response.json()["number"]
    assert admin_number != tenant_number

    assert (
        client.get(
            f"/api/v1/invoices/{tenant_number}",
            headers={"X-API-Key": "test-api-key"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/invoices/{admin_number}",
            headers={"X-API-Key": "tenant-api-key"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/invoices/{tenant_number}",
            headers={"X-API-Key": "tenant-api-key"},
        ).status_code
        == 200
    )



def test_scoped_webhook_uses_only_tenant_payram_key(app, client):
    tenant_id, webhook_token = create_tenant(
        app,
        username="tenant-webhook",
        email="tenant-webhook@example.com",
        payram_api_key="tenant-payram-key",
    )
    with app.state.db.session() as db:
        tenant_invoice = create_invoice_record(
            db, user_id=tenant_id, total_cents=5000
        )
        add_attempt(db, tenant_invoice, reference="ref-tenant-hook")
        payload = webhook_payload(tenant_invoice, "ref-tenant-hook")
        tenant_invoice_id = tenant_invoice.id

    response = post_webhook(
        client,
        payload,
        key="tenant-payram-key",
        path=f"/webhooks/payram/{webhook_token}",
    )
    assert response.status_code == 200, response.text
    with app.state.db.session() as db:
        assert db.get(Invoice, tenant_invoice_id).status == "paid"

    # La firma del usuario administrador no sirve en el webhook del tenant.
    with app.state.db.session() as db:
        other = create_invoice_record(db, user_id=tenant_id, total_cents=1000)
        add_attempt(db, other, reference="ref-tenant-hook-2")
        other_payload = webhook_payload(other, "ref-tenant-hook-2")
        other_id = other.id

    invalid = post_webhook(
        client,
        other_payload,
        key="test-payram-key",
        path=f"/webhooks/payram/{webhook_token}",
    )
    assert invalid.status_code == 401
    with app.state.db.session() as db:
        assert db.get(Invoice, other_id).status == "open"

    # La URL legacy resuelve la referencia y verifica con la key del tenant.
    legacy = post_webhook(client, other_payload, key="tenant-payram-key")
    assert legacy.status_code == 200, legacy.text
    with app.state.db.session() as db:
        assert db.get(Invoice, other_id).status == "paid"


def test_payram_availability_is_per_user(app, client):
    create_tenant(
        app,
        username="tenant-no-payram",
        email="tenant-no-payram@example.com",
        payram_api_key="",
    )
    login_as(client, "tenant-no-payram", "tenant-secret-123")
    blocked = client.get("/admin/invoices/new", follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"] == "/admin/settings"

    _logout(client)
    login(client)
    assert client.get("/admin/invoices/new").status_code == 200


def test_password_and_secret_hashes_are_not_shared(app, client):
    create_tenant(
        app,
        username="tenant-secret",
        email="tenant-secret@example.com",
        password="tenant-secret-123",
        api_key="tenant-secret-api-key",
    )
    with app.state.db.session() as db:
        admin = db.get(User, default_user_id(db))
        tenant = db.scalar(
            select(User).where(User.username == "tenant-secret")
        )
        assert admin is not None and tenant is not None
        assert admin.password_hash != tenant.password_hash
        assert admin.api_key_hash != tenant.api_key_hash
        assert tenant.api_key_hash == hashlib.sha256(b"tenant-secret-api-key").hexdigest()
        assert tenant.api_key_hash != hashlib.sha256(b"test-api-key").hexdigest()
