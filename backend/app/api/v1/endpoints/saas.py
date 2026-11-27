import hashlib
import hmac
import json
import os
import secrets
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pyotp
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user_claims, get_db_session, get_tenant_db
from app.core.config import settings
from app.core.rbac import Permission, Role, require_permission
from app.core.security import (
    create_session_jwt,
    decrypt_totp_secret,
    encrypt_totp_secret,
    hash_password,
    verify_totp_and_get_step,
)
from app.domain.einvoicing.pint_ae import generate_pint_ae_ubl_xml
from app.domain.taxation.corporate_tax import compute_uae_corporate_tax

router = APIRouter(tags=["SaaS, Billing, E-Invoicing & Corporate Tax"])

_DEFAULT_COA = [
    ("1010", "Cash & Bank", "النقد والبنوك", "ASSET", "DEBIT"),
    ("1100", "Accounts Receivable", "الذمم المدينة", "ASSET", "DEBIT"),
    ("1300", "Input VAT Recoverable", "ضريبة المدخلات القابلة للاسترداد", "ASSET", "DEBIT"),
    ("2000", "Accounts Payable", "الذمم الدائنة", "LIABILITY", "CREDIT"),
    ("2110", "Output VAT Payable", "ضريبة المخرجات المستحقة", "LIABILITY", "CREDIT"),
    ("3000", "Share Capital", "رأس المال", "EQUITY", "CREDIT"),
    ("4000", "Sales Revenue", "إيرادات المبيعات", "REVENUE", "CREDIT"),
    ("5000", "Operating Expenses", "المصروفات التشغيلية", "EXPENSE", "DEBIT"),
]


class SignupRequest(BaseModel):
    tenantName: str = Field(..., min_length=2, max_length=120)
    tenantSlug: str = Field(..., min_length=2, max_length=60, pattern=r"^[a-z0-9-]+$")
    legalEntityName: str = Field(..., min_length=2, max_length=160)
    email: EmailStr
    fullName: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=10, max_length=128)
    vatTrn: str | None = None


class InviteUserRequest(BaseModel):
    email: EmailStr
    role: str = "ACCOUNTANT"


class AcceptInviteRequest(BaseModel):
    token: str
    fullName: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=10, max_length=128)


class Confirm2FaRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=8)


class ComputeCorporateTaxRequest(BaseModel):
    legalEntityId: str
    taxYear: int = Field(..., ge=2023, le=2100)
    revenueFils: int = Field(..., ge=0)
    accountingProfitFils: int
    adjustmentsFils: int = 0
    priorLossCarryforwardFils: int = Field(0, ge=0)
    electSmallBusinessRelief: bool = False
    isQfzpQualifyingIncome: bool = False


class AiBudgetCheckRequest(BaseModel):
    estimatedCostFils: int = Field(..., ge=0)
    model: str = "gemini-2.5-flash"
    tokensIn: int = 0
    tokensOut: int = 0


@router.post("/auth/signup", status_code=status.HTTP_201_CREATED)
async def signup_tenant(
    req: SignupRequest,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
):
    """Self-service UAE tenant provisioning: tenant, legal entity, default COA, period, and OWNER user."""
    existing = (
        await db.execute(text("SELECT id FROM tenants WHERE slug = :slug"), {"slug": req.tenantSlug})
    ).fetchone()
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Organization slug is already taken.")

    tenant_id = uuid.uuid4()
    entity_id = uuid.uuid4()
    user_id = uuid.uuid4()
    pw_hash = hash_password(req.password)
    totp_secret = pyotp.random_base32()
    enc_secret = encrypt_totp_secret(totp_secret)

    await db.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": str(tenant_id)},
    )
    await db.execute(
        text(
            "INSERT INTO tenants (id, name, slug) "
            "VALUES (:id, :name, :slug)"
        ),
        {"id": str(tenant_id), "name": req.tenantName.strip(), "slug": req.tenantSlug},
    )
    await db.execute(
        text(
            "INSERT INTO legal_entities (id, tenant_id, legal_name_en, legal_name_ar, trade_license_number, trn, jurisdiction_type, address_emirate) "
            "VALUES (:id, :tid, :name, :name, :tl, :trn, 'MAINLAND', 'DUBAI')"
        ),
        {
            "id": str(entity_id),
            "tid": str(tenant_id),
            "name": req.legalEntityName.strip(),
            "tl": f"TL-{uuid.uuid4().hex[:8].upper()}",
            "trn": req.vatTrn,
        },
    )
    await db.execute(
        text(
            "INSERT INTO users (id, tenant_id, email, full_name_en, password_hash, role, is_active, totp_secret_encrypted, is_2fa_enabled) "
            "VALUES (:id, :tid, :email, :name, :pw, 'OWNER', true, :totp, false)"
        ),
        {
            "id": str(user_id),
            "tid": str(tenant_id),
            "email": req.email.lower().strip(),
            "name": req.fullName.strip(),
            "pw": pw_hash,
            "totp": enc_secret,
        },
    )
    for code, name_en, name_ar, cat, normal_side in _DEFAULT_COA:
        await db.execute(
            text(
                "INSERT INTO chart_of_accounts (id, tenant_id, legal_entity_id, code, name_en, name_ar, type, sub_type, normal_balance, is_active) "
                "VALUES (:id, :tid, :eid, :code, :ne, :na, :cat, 'OPERATING', :nb, true)"
            ),
            {
                "id": str(uuid.uuid4()),
                "tid": str(tenant_id),
                "eid": str(entity_id),
                "code": code,
                "ne": name_en,
                "na": name_ar,
                "cat": cat,
                "nb": normal_side,
            },
        )
    today = date.today()
    q_num = (today.month - 1) // 3 + 1
    q_start_month = (q_num - 1) * 3 + 1
    p_start = date(today.year, q_start_month, 1)
    p_end = date(today.year, q_start_month + 2, 28)
    await db.execute(
        text(
            "INSERT INTO accounting_periods (id, tenant_id, legal_entity_id, fiscal_year, period_number, start_date, end_date) "
            "VALUES (:id, :tid, :eid, :fy, :pn, :ps, :pe)"
        ),
        {
            "id": str(uuid.uuid4()),
            "tid": str(tenant_id),
            "eid": str(entity_id),
            "fy": today.year,
            "pn": q_num,
            "ps": p_start,
            "pe": p_end,
        },
    )
    await db.execute(
        text(
            "INSERT INTO tenant_subscriptions (tenant_id, plan_tier, status, billing_cycle_start, billing_cycle_end) "
            "VALUES (:tid, 'STARTER', 'TRIALING', :bcs, :bce)"
        ),
        {"tid": str(tenant_id), "bcs": today, "bce": today + timedelta(days=30)},
    )

    session_token = create_session_jwt(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        email=req.email.lower().strip(),
        role="OWNER",
        typ="session",
    )
    jti = str(uuid.uuid4())
    expires_at = datetime.now(UTC) + timedelta(seconds=settings.SESSION_TTL_SECONDS)
    token_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
    await db.execute(
        text(
            "INSERT INTO sessions (id, tenant_id, user_id, session_token_hash, role, expires_at, issued_at) "
            "VALUES (:id, :tid, :uid, :th, 'OWNER', :exp, NOW())"
        ),
        {"id": jti, "tid": str(tenant_id), "uid": str(user_id), "th": token_hash, "exp": expires_at},
    )
    await db.commit()

    is_prod = settings.ENVIRONMENT.lower() == "production"
    csrf_token = secrets.token_urlsafe(32)
    response.set_cookie(
        key="ledger_session", value=session_token, httponly=True, secure=is_prod, samesite="strict", path="/"
    )
    response.set_cookie(
        key="ledger_csrf", value=csrf_token, httponly=False, secure=is_prod, samesite="strict", path="/"
    )
    return {"tenantId": str(tenant_id), "entityId": str(entity_id), "userId": str(user_id)}


@router.post("/users/invite", status_code=status.HTTP_201_CREATED)
async def invite_user(
    req: InviteUserRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.USER_ADMIN)),
    db: AsyncSession = Depends(get_tenant_db),
):
    role_upper = req.role.upper()
    if role_upper not in {r.value for r in Role}:
        raise HTTPException(status_code=422, detail=f"Invalid role '{req.role}'.")
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = datetime.now(UTC) + timedelta(days=7)
    invite_id = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO user_invites (id, tenant_id, email, role, token_hash, invited_by, expires_at) "
            "VALUES (:id, :tid, :email, :role, :th, :by, :exp)"
        ),
        {
            "id": str(invite_id),
            "tid": claims["tenant_id"],
            "email": req.email.lower().strip(),
            "role": role_upper,
            "th": token_hash,
            "by": claims["sub"],
            "exp": expires_at,
        },
    )
    return {"inviteId": str(invite_id), "inviteToken": raw_token, "expiresAt": expires_at.isoformat()}


@router.post("/users/accept-invite")
async def accept_invite(req: AcceptInviteRequest, db: AsyncSession = Depends(get_db_session)):
    token_hash = hashlib.sha256(req.token.encode("utf-8")).hexdigest()
    row = (
        await db.execute(
            text(
                "SELECT id, tenant_id, email, role, expires_at, accepted_at "
                "FROM app.lookup_invite_by_token_hash(:th)"
            ),
            {"th": token_hash},
        )
    ).fetchone()
    if not row or row[5] is not None or row[4] < datetime.now(UTC):
        raise HTTPException(status_code=400, detail="Invalid or expired invite token.")

    invite_id, tenant_id, email, role = row[0], row[1], row[2], row[3]
    await db.execute(text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": str(tenant_id)})
    user_id = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO users (id, tenant_id, email, full_name_en, password_hash, role, is_active, is_2fa_enabled) "
            "VALUES (:id, :tid, :email, :name, :pw, :role, true, false)"
        ),
        {
            "id": str(user_id),
            "tid": str(tenant_id),
            "email": email,
            "name": req.fullName.strip(),
            "pw": hash_password(req.password),
            "role": role,
        },
    )
    await db.execute(text("UPDATE user_invites SET accepted_at = NOW() WHERE id = :id"), {"id": str(invite_id)})
    await db.commit()
    return {"userId": str(user_id), "email": email, "role": role}


@router.post("/auth/2fa/enrol")
async def enrol_2fa(
    claims: dict[str, Any] = Depends(get_current_user_claims),
    db: AsyncSession = Depends(get_tenant_db),
):
    secret = pyotp.random_base32()
    enc = encrypt_totp_secret(secret)
    await db.execute(
        text("UPDATE users SET totp_secret_encrypted = :sec WHERE id = :uid AND tenant_id = :tid"),
        {"sec": enc, "uid": claims["sub"], "tid": claims["tenant_id"]},
    )
    uri = pyotp.TOTP(secret).provisioning_uri(name=claims["sub"], issuer_name="LedgerAE")
    return {"otpauthUri": uri}


@router.post("/auth/2fa/confirm")
async def confirm_2fa(
    req: Confirm2FaRequest,
    claims: dict[str, Any] = Depends(get_current_user_claims),
    db: AsyncSession = Depends(get_tenant_db),
):
    row = (
        await db.execute(
            text("SELECT totp_secret_encrypted, totp_last_used_step FROM users WHERE id = :uid AND tenant_id = :tid"),
            {"uid": claims["sub"], "tid": claims["tenant_id"]},
        )
    ).fetchone()
    if not row or not row[0]:
        raise HTTPException(status_code=400, detail="2FA enrolment has not been started.")
    secret = decrypt_totp_secret(row[0])
    step = verify_totp_and_get_step(secret, req.code, row[1])
    if step is None:
        raise HTTPException(status_code=400, detail="Invalid verification code.")

    codes = [secrets.token_hex(5).upper() for _ in range(8)]
    await db.execute(
        text("UPDATE users SET is_2fa_enabled = true, totp_last_used_step = :step WHERE id = :uid AND tenant_id = :tid"),
        {"step": step, "uid": claims["sub"], "tid": claims["tenant_id"]},
    )
    await db.execute(
        text("DELETE FROM totp_recovery_codes WHERE user_id = :uid AND tenant_id = :tid"),
        {"uid": claims["sub"], "tid": claims["tenant_id"]},
    )
    for code in codes:
        await db.execute(
            text(
                "INSERT INTO totp_recovery_codes (id, tenant_id, user_id, code_hash) "
                "VALUES (:id, :tid, :uid, :ch)"
            ),
            {
                "id": str(uuid.uuid4()),
                "tid": claims["tenant_id"],
                "uid": claims["sub"],
                "ch": hashlib.sha256(code.encode("utf-8")).hexdigest(),
            },
        )
    return {"enabled": True, "recoveryCodes": codes}


@router.post("/billing/checkout")
async def create_billing_checkout(
    claims: dict[str, Any] = Depends(require_permission(Permission.BILLING_ADMIN)),
):
    if not os.getenv("STRIPE_SECRET_KEY"):
        raise HTTPException(status_code=501, detail="Coming soon: Stripe billing is not configured.")
    raise HTTPException(status_code=501, detail="Coming soon: Stripe checkout session")


@router.post("/billing/portal")
async def create_billing_portal(
    claims: dict[str, Any] = Depends(require_permission(Permission.BILLING_ADMIN)),
):
    if not os.getenv("STRIPE_SECRET_KEY"):
        raise HTTPException(status_code=501, detail="Coming soon: Stripe customer portal is not configured.")
    raise HTTPException(status_code=501, detail="Coming soon: Stripe customer portal")


@router.post("/billing/webhook")
async def stripe_webhook(request: Request, db: AsyncSession = Depends(get_db_session)):
    secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(status_code=501, detail="Stripe webhook secret not configured.")
    raw_body = await request.body()
    sig_header = request.headers.get("stripe-signature", "")
    # Verify HMAC-SHA256 t=...,v1=... signature
    parts = dict(p.split("=", 1) for p in sig_header.split(",") if "=" in p)
    ts = parts.get("t", "")
    v1 = parts.get("v1", "")
    expected = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + raw_body, hashlib.sha256).hexdigest()
    if not ts or not v1 or not hmac.compare_digest(expected, v1):
        raise HTTPException(status_code=400, detail="Invalid Stripe signature.")

    event = json.loads(raw_body.decode("utf-8"))
    event_id = event.get("id")
    if not event_id:
        raise HTTPException(status_code=400, detail="Missing event id.")
    already = (
        await db.execute(text("SELECT 1 FROM stripe_webhook_events WHERE event_id = :eid"), {"eid": event_id})
    ).fetchone()
    if already:
        return {"received": True, "duplicate": True}

    await db.execute(
        text("INSERT INTO stripe_webhook_events (event_id, event_type) VALUES (:eid, :et)"),
        {"eid": event_id, "et": event.get("type", "unknown")},
    )
    await db.commit()
    return {"received": True}


@router.get("/tenant/export")
async def export_tenant_data(
    claims: dict[str, Any] = Depends(require_permission(Permission.USER_ADMIN)),
    db: AsyncSession = Depends(get_tenant_db),
):
    """Exports tenant ledger data for offboarding and statutory backup."""
    tid = claims["tenant_id"]
    accounts = (
        await db.execute(
            text("SELECT code, name_en, type FROM chart_of_accounts WHERE tenant_id = :tid"),
            {"tid": tid},
        )
    ).mappings().all()
    journals = (
        await db.execute(
            text("SELECT * FROM journal_entries WHERE tenant_id = :tid"),
            {"tid": tid},
        )
    ).mappings().all()
    invoices = (
        await db.execute(
            text("SELECT * FROM invoices WHERE tenant_id = :tid"),
            {"tid": tid},
        )
    ).mappings().all()
    return {
        "exportedAt": datetime.now(UTC).isoformat(),
        "tenantId": tid,
        "accounts": [dict(a) for a in accounts],
        "journals": [{k: str(v) if isinstance(v, (uuid.UUID, date)) else v for k, v in dict(j).items()} for j in journals],
        "invoices": [{k: str(v) if isinstance(v, (uuid.UUID, date)) else v for k, v in dict(i).items()} for i in invoices],
    }


@router.post("/einvoicing/pint-ae/{invoice_id}/generate")
async def generate_pint_ae_outbox(
    invoice_id: str,
    claims: dict[str, Any] = Depends(require_permission(Permission.VAT_FILE)),
    db: AsyncSession = Depends(get_tenant_db),
):
    inv = (
        await db.execute(
            text(
                "SELECT i.id, i.invoice_number, i.issue_date, i.subtotal_base, i.vat_total_base, i.total_base, "
                "le.legal_name_en, le.trn, c.name_en, c.trn "
                "FROM invoices i "
                "JOIN legal_entities le ON le.id = i.legal_entity_id "
                "JOIN customers c ON c.id = i.customer_id "
                "WHERE i.id = :iid AND i.tenant_id = :tid"
            ),
            {"iid": invoice_id, "tid": claims["tenant_id"]},
        )
    ).fetchone()
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    lines = (
        await db.execute(
            text(
                "SELECT description_en, quantity_milli, unit_price_fils, net_amount_fils, vat_amount_fils, vat_treatment "
                "FROM invoice_lines WHERE invoice_id = :iid AND tenant_id = :tid ORDER BY line_number"
            ),
            {"iid": invoice_id, "tid": claims["tenant_id"]},
        )
    ).mappings().all()
    xml_doc = generate_pint_ae_ubl_xml(
        invoice_number=inv[1],
        issue_date=inv[2].isoformat(),
        supplier_name=inv[6] or "",
        supplier_trn=inv[7] or "",
        customer_name=inv[8] or "",
        customer_trn=inv[9] or "",
        subtotal_fils=int(inv[3]),
        vat_total_fils=int(inv[4]),
        total_fils=int(inv[5]),
        lines=[dict(l) for l in lines],
    )
    outbox_id = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO einvoice_outbox (id, tenant_id, invoice_id, ubl_xml, status) "
            "VALUES (:id, :tid, :iid, :xml, 'QUEUED')"
        ),
        {"id": str(outbox_id), "tid": claims["tenant_id"], "iid": invoice_id, "xml": xml_doc},
    )
    return {"outboxId": str(outbox_id), "status": "QUEUED", "ublXml": xml_doc}


@router.post("/tax/corporate-tax/compute")
async def compute_corporate_tax(
    req: ComputeCorporateTaxRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.VAT_FILE)),
    db: AsyncSession = Depends(get_tenant_db),
):
    res = compute_uae_corporate_tax(
        revenue_fils=req.revenueFils,
        accounting_profit_fils=req.accountingProfitFils,
        adjustments_fils=req.adjustmentsFils,
        prior_loss_carryforward_fils=req.priorLossCarryforwardFils,
        elect_small_business_relief=req.electSmallBusinessRelief,
        is_qfzp_qualifying_income=req.isQfzpQualifyingIncome,
    )
    ct_id = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO ct_returns ("
            "id, tenant_id, legal_entity_id, tax_year, revenue_fils, accounting_profit_fils, adjustments_fils, "
            "taxable_income_fils, small_business_relief, loss_utilized_fils, loss_carryforward_fils, tax_payable_fils, status"
            ") VALUES ("
            ":id, :tid, :eid, :yr, :rev, :prof, :adj, :taxable, :sbr, :lu, :lc, :tax, 'DRAFT')"
        ),
        {
            "id": str(ct_id),
            "tid": claims["tenant_id"],
            "eid": req.legalEntityId,
            "yr": req.taxYear,
            "rev": res.revenue_fils,
            "prof": res.accounting_profit_fils,
            "adj": res.adjustments_fils,
            "taxable": res.taxable_income_fils,
            "sbr": res.small_business_relief_applied,
            "lu": res.loss_utilized_fils,
            "lc": res.loss_carryforward_fils,
            "tax": res.tax_payable_fils,
        },
    )
    return {
        "id": str(ct_id),
        "taxableIncomeFils": res.taxable_income_fils,
        "smallBusinessReliefApplied": res.small_business_relief_applied,
        "lossUtilizedFils": res.loss_utilized_fils,
        "lossCarryforwardFils": res.loss_carryforward_fils,
        "taxPayableFils": res.tax_payable_fils,
    }


@router.post("/ai/budget-check")
async def check_and_record_ai_budget(
    req: AiBudgetCheckRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.AI_USE)),
    db: AsyncSession = Depends(get_tenant_db),
):
    budget_row = (
        await db.execute(
            text("SELECT ai_monthly_budget_fils, ai_data_residency_region FROM tenants WHERE id = :tid"),
            {"tid": claims["tenant_id"]},
        )
    ).fetchone()
    budget_fils = int(budget_row[0]) if budget_row else 50000
    residency = budget_row[1] if budget_row else "uaenorth"

    spent_row = (
        await db.execute(
            text(
                "SELECT COALESCE(SUM(cost_fils), 0) FROM ai_usage_ledger "
                "WHERE tenant_id = :tid AND date_trunc('month', created_at) = date_trunc('month', NOW())"
            ),
            {"tid": claims["tenant_id"]},
        )
    ).fetchone()
    spent_fils = int(spent_row[0]) if spent_row else 0
    if spent_fils + req.estimatedCostFils > budget_fils:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Monthly AI budget limit exceeded for this organization.",
        )

    await db.execute(
        text(
            "INSERT INTO ai_usage_ledger (id, tenant_id, user_id, model, tokens_in, tokens_out, cost_fils) "
            "VALUES (:id, :tid, :uid, :m, :ti, :to, :cf)"
        ),
        {
            "id": str(uuid.uuid4()),
            "tid": claims["tenant_id"],
            "uid": claims["sub"],
            "m": req.model,
            "ti": req.tokensIn,
            "to": req.tokensOut,
            "cf": req.estimatedCostFils,
        },
    )
    return {
        "allowed": True,
        "dataResidencyRegion": residency,
        "monthlyBudgetFils": budget_fils,
        "spentAfterFils": spent_fils + req.estimatedCostFils,
    }
