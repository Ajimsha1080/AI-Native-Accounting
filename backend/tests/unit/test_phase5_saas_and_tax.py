import hashlib
import hmac
import json
import os
import time
import uuid

import pyotp
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.ai.pii_redaction import redact_pii
from app.db.session import AsyncSessionLocal
from app.domain.einvoicing.pint_ae import generate_pint_ae_ubl_xml
from app.domain.taxation.corporate_tax import compute_uae_corporate_tax
from app.main import app


def test_corporate_tax_and_sbr_and_loss_relief():
    # 1. Taxable income <= AED 375,000 -> 0 tax
    r1 = compute_uae_corporate_tax(revenue_fils=100_000_000, accounting_profit_fils=37_500_000)
    assert r1.tax_payable_fils == 0

    # 2. Taxable income AED 500,000 -> 9% on AED 125,000 = AED 11,250 (1,125,000 fils)
    r2 = compute_uae_corporate_tax(revenue_fils=200_000_000, accounting_profit_fils=50_000_000)
    assert r2.tax_payable_fils == 1_125_000

    # 3. Small Business Relief (revenue <= AED 3M) -> 0 tax
    r3 = compute_uae_corporate_tax(
        revenue_fils=250_000_000,
        accounting_profit_fils=100_000_000,
        elect_small_business_relief=True,
    )
    assert r3.small_business_relief_applied is True
    assert r3.tax_payable_fils == 0

    # 4. 75% loss relief cap: profit 100M fils, prior loss 90M fils -> max 75M utilized, 25M taxable (< 37.5M -> 0 tax)
    r4 = compute_uae_corporate_tax(
        revenue_fils=400_000_000,
        accounting_profit_fils=100_000_000,
        prior_loss_carryforward_fils=90_000_000,
    )
    assert r4.loss_utilized_fils == 75_000_000
    assert r4.loss_carryforward_fils == 15_000_000
    assert r4.taxable_income_fils == 25_000_000
    assert r4.tax_payable_fils == 0


def test_pint_ae_ubl_xml_and_pii_redaction():
    xml = generate_pint_ae_ubl_xml(
        invoice_number="INV-2026-0001",
        issue_date="2026-03-15",
        supplier_name="Emirates Trading LLC",
        supplier_trn="100234567800003",
        customer_name="Gulf Client LLC",
        customer_trn="100999888700003",
        subtotal_fils=10000,
        vat_total_fils=500,
        total_fils=10500,
        lines=[
            {
                "description_en": "Advisory",
                "quantity_milli": 1000,
                "unit_price_fils": 10000,
                "net_amount_fils": 10000,
                "vat_amount_fils": 500,
                "vat_treatment": "SR_5",
            }
        ],
    )
    assert "urn:peppol:pint:billing-1@ae-1" in xml
    assert "<cbc:PayableAmount currencyID=\"AED\">105.00</cbc:PayableAmount>" in xml

    masked = redact_pii(
        "Emirates ID 784-1990-1234567-1 IBAN AE290331234567890123456 email test@company.ae phone +971 50 123 4567"
    )
    assert "784-1990-1234567-1" not in masked
    assert "AE290331234567890123456" not in masked
    assert "test@company.ae" not in masked
    assert "[REDACTED_EMIRATES_ID]" in masked
    assert "[REDACTED_IBAN]" in masked
    assert "[REDACTED_EMAIL]" in masked


@pytest.mark.asyncio
async def test_phase5_signup_invite_2fa_export_ct_and_budget():
    slug = f"saas-{uuid.uuid4().hex[:8]}"
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Signup
        r_up = await client.post(
            "/api/v1/auth/signup",
            json={
                "tenantName": "SaaS Test Co",
                "tenantSlug": slug,
                "legalEntityName": "SaaS Test Co LLC",
                "email": f"owner-{slug}@example.ae",
                "fullName": "Owner User",
                "password": "StrongPassword!2026",
            },
        )
        assert r_up.status_code == 201
        tenant_id = r_up.json()["tenantId"]
        entity_id = r_up.json()["entityId"]
        csrf = client.cookies.get("ledger_csrf")
        assert csrf

        # 2. 2FA Enrol & Confirm
        r_enrol = await client.post("/api/v1/auth/2fa/enrol", headers={"X-CSRF-Token": csrf})
        assert r_enrol.status_code == 200
        uri = r_enrol.json()["otpauthUri"]
        secret = uri.split("secret=")[1].split("&")[0]
        code = pyotp.TOTP(secret).now()
        r_conf = await client.post(
            "/api/v1/auth/2fa/confirm",
            json={"code": code},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_conf.status_code == 200
        assert len(r_conf.json()["recoveryCodes"]) == 8

        # 3. Invite & Accept
        r_inv = await client.post(
            "/api/v1/users/invite",
            json={"email": f"acct-{slug}@example.ae", "role": "ACCOUNTANT"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_inv.status_code == 201
        inv_token = r_inv.json()["inviteToken"]

        r_acc = await client.post(
            "/api/v1/users/accept-invite",
            json={"token": inv_token, "fullName": "Invited Accountant", "password": "StrongPassword!2026"},
        )
        assert r_acc.status_code == 200
        assert r_acc.json()["role"] == "ACCOUNTANT"

        # 4. Corporate Tax & Export
        r_ct = await client.post(
            "/api/v1/tax/corporate-tax/compute",
            json={
                "legalEntityId": entity_id,
                "taxYear": 2026,
                "revenueFils": 500_000_000,
                "accountingProfitFils": 50_000_000,
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert r_ct.status_code == 200
        assert r_ct.json()["taxPayableFils"] == 1_125_000

        r_exp = await client.get("/api/v1/tenant/export")
        assert r_exp.status_code == 200
        assert len(r_exp.json()["accounts"]) == 8

        # 5. AI Budget Check (default budget 50000 fils)
        r_ai1 = await client.post(
            "/api/v1/ai/budget-check",
            json={"estimatedCostFils": 30000, "model": "gemini-2.5-flash"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_ai1.status_code == 200
        r_ai2 = await client.post(
            "/api/v1/ai/budget-check",
            json={"estimatedCostFils": 30000, "model": "gemini-2.5-flash"},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_ai2.status_code == 429

        # 6. Stripe Checkout returns 501 when unconfigured; webhook verifies HMAC & idempotency
        r_chk = await client.post("/api/v1/billing/checkout", headers={"X-CSRF-Token": csrf})
        assert r_chk.status_code == 501

        os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_test_secret"
        payload = json.dumps({"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "invoice.paid"}).encode("utf-8")
        ts = str(int(time.time()))
        sig = hmac.new(b"whsec_test_secret", f"{ts}.".encode("utf-8") + payload, hashlib.sha256).hexdigest()
        r_wh1 = await client.post(
            "/api/v1/billing/webhook",
            content=payload,
            headers={"stripe-signature": f"t={ts},v1={sig}"},
        )
        assert r_wh1.status_code == 200 and r_wh1.json().get("duplicate") is not True
        r_wh2 = await client.post(
            "/api/v1/billing/webhook",
            content=payload,
            headers={"stripe-signature": f"t={ts},v1={sig}"},
        )
        assert r_wh2.status_code == 200 and r_wh2.json().get("duplicate") is True
