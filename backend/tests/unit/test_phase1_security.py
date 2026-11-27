"""Phase 1 Security Test Suite: Auth Bypass, JWT typ, 2FA Replay, Secrets, RBAC, CSRF & SoD."""

import base64
import json
import os
import time
import uuid

import jwt
import pyotp
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import text

from app.core.config import Settings, settings
from app.core.rbac import Permission, Role, has_permission
from app.core.security import (
    create_2fa_challenge_jwt,
    create_session_jwt,
    decrypt_totp_secret,
    encrypt_totp_secret,
    hash_password,
    verify_session_jwt,
    verify_totp_and_get_step,
)
from app.db.session import AsyncSessionLocal
from app.main import app
from tests.conftest import create_test_auth_headers


def test_production_config_refuses_weak_or_placeholder_secrets():
    valid_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings(
            NODE_ENV="production",
            DATABASE_URL="postgresql+asyncpg://ledger_app:strong_real_pw@db:5432/ledger",
            JWT_SECRET="01234567890123456789012345678901",
            TOTP_ENCRYPTION_KEY=valid_b64,
        )

    with pytest.raises(ValidationError, match="TOTP_ENCRYPTION_KEY"):
        Settings(
            NODE_ENV="production",
            DATABASE_URL="postgresql+asyncpg://ledger_app:strong_real_pw@db:5432/ledger",
            JWT_SECRET="x9K!mP2#vQ8$nL5@wR7&zB3^cT6*yF4%",
            TOTP_ENCRYPTION_KEY="not-base64-32-bytes",
        )

    with pytest.raises(ValidationError, match="DATABASE_URL"):
        Settings(
            NODE_ENV="production",
            DATABASE_URL="postgresql+asyncpg://ledger_app:LedgerSecure_2026!@db:5432/ledger",
            JWT_SECRET="x9K!mP2#vQ8$nL5@wR7&zB3^cT6*yF4%",
            TOTP_ENCRYPTION_KEY=valid_b64,
        )


def test_totp_key_rotation_and_replay_blocking():
    old_key = base64.b64encode(os.urandom(32)).decode("ascii")
    old_prev = settings.TOTP_PREVIOUS_KEYS_JSON
    settings.TOTP_PREVIOUS_KEYS_JSON = json.dumps({"v0": old_key})
    try:
        secret = pyotp.random_base32()
        ct_v0 = encrypt_totp_secret(secret, key_id="v0")
        assert ct_v0.startswith("v0:")
        assert decrypt_totp_secret(ct_v0) == secret

        ct_v1 = encrypt_totp_secret(secret)
        assert ct_v1.startswith(f"{settings.TOTP_KEY_ID}:")
        assert decrypt_totp_secret(ct_v1) == secret
    finally:
        settings.TOTP_PREVIOUS_KEYS_JSON = old_prev

    totp = pyotp.TOTP(pyotp.random_base32())
    code = totp.now()
    step = verify_totp_and_get_step(totp.secret, code, last_used_step=None)
    assert step is not None
    # Replay of same step must be blocked
    assert verify_totp_and_get_step(totp.secret, code, last_used_step=step) is None


def test_jwt_rejects_legacy_2_part_wrong_secret_and_wrong_typ():
    # 2-part legacy token rejected
    with pytest.raises(Exception):
        verify_session_jwt("eyJzdWIiOiIxIn0.fakesig")

    # Wrong secret rejected
    bad_tok = jwt.encode(
        {
            "jti": "1",
            "typ": "session",
            "sub": "u1",
            "tenant_id": "t1",
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
        },
        "wrong-secret-key-at-least-32-bytes-long",
        algorithm="HS256",
    )
    with pytest.raises(Exception):
        verify_session_jwt(bad_tok)

    # Challenge token rejected when session expected
    challenge = create_2fa_challenge_jwt("u1", "t1", "a@b.com", "OWNER")
    with pytest.raises(Exception):
        verify_session_jwt(challenge, expected_typ="session")


@pytest.mark.asyncio
async def test_header_only_and_challenge_token_and_wrong_secret_get_401():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Header-only auth bypass removed -> 401
        res_hdr = await client.get(
            "/api/v1/ledger/accounts",
            headers={
                "x-tenant-id": "00000000-0000-0000-0000-000000000001",
                "x-user-id": "00000000-0000-0000-0000-000000000001",
            },
        )
        assert res_hdr.status_code == 401

        # 2. 2FA challenge token on API -> 401
        challenge = create_2fa_challenge_jwt(
            "00000000-0000-0000-0000-000000000001",
            "00000000-0000-0000-0000-000000000001",
            "owner@alnoor.ae",
            "OWNER",
        )
        res_chal = await client.get(
            "/api/v1/ledger/accounts",
            headers={"Authorization": f"Bearer {challenge}"},
        )
        assert res_chal.status_code == 401

        # 3. Token signed with wrong secret -> 401
        forged = jwt.encode(
            {
                "jti": "forged",
                "typ": "session",
                "sub": "00000000-0000-0000-0000-000000000001",
                "tenant_id": "00000000-0000-0000-0000-000000000001",
                "iat": int(time.time()),
                "exp": int(time.time()) + 300,
            },
            "wrong_secret_32_characters_minimum_here!",
            algorithm="HS256",
        )
        res_forged = await client.get(
            "/api/v1/ledger/accounts",
            headers={"Authorization": f"Bearer {forged}"},
        )
        assert res_forged.status_code == 401

        # 4. Session token on /auth/verify-2fa -> 401 (requires typ='2fa_challenge')
        sess_tok = create_session_jwt(
            "00000000-0000-0000-0000-000000000001",
            "00000000-0000-0000-0000-000000000001",
            "owner@alnoor.ae",
            "OWNER",
        )
        res_v2fa = await client.post(
            "/api/v1/auth/verify-2fa",
            json={"tempToken": sess_tok, "code": "123456"},
        )
        assert res_v2fa.status_code == 401


@pytest.mark.asyncio
async def test_viewer_gets_403_on_every_write_endpoint():
    headers = await create_test_auth_headers(
        user_id="00000000-0000-0000-0000-000000000099",
        email="viewer-test@alnoor.ae",
        role="VIEWER",
    )
    assert has_permission(Role.VIEWER.value, Permission.LEDGER_READ) is True
    assert has_permission(Role.VIEWER.value, Permission.LEDGER_POST) is False

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Read allowed
        r_read = await client.get("/api/v1/ledger/accounts", headers=headers)
        assert r_read.status_code == 200

        # Every write rejected with 403
        write_calls = [
            ("POST", "/api/v1/ledger/journals", {"narration": "x", "lines": []}),
            ("POST", "/api/v1/invoicing", {"subtotalFils": 100, "vatTotalFils": 5, "totalFils": 105}),
            ("POST", "/api/v1/vendors/bills", {"subtotalFils": 100, "vatTotalFils": 5, "totalFils": 105}),
            ("POST", "/api/v1/banking/reconciliation", {"action": "MATCH"}),
            ("POST", "/api/v1/close", {"action": "COMPLETE_STEP", "step": 1}),
            ("POST", "/api/v1/payroll/wps", {"action": "DISPATCH", "salaryMonth": "2026-03"}),
            ("POST", "/api/v1/ai/proposals", {"proposalId": "p1", "action": "APPROVE"}),
            ("POST", "/api/v1/ai/rag/search", {"query": "UAE VAT rate"}),
            ("POST", "/api/v1/einvoicing/queue", {"messageId": "m1", "action": "RETRY"}),
            ("POST", "/api/v1/assets/fixed", {"action": "POST_DEPRECIATION", "period": "2026-03"}),
            ("POST", "/api/v1/ops/console", {"action": "TOGGLE_SANDBOX"}),
            ("POST", "/api/v1/customers/payments", {"amountFils": 100}),
            ("POST", "/api/v1/onboarding/import", {"sourceSystem": "ZOHO", "importType": "COA", "filename": "a.csv", "payload": {}}),
        ]
        for method, path, body in write_calls:
            resp = await client.request(method, path, json=body, headers=headers)
            assert resp.status_code == 403, f"Expected 403 for VIEWER on {method} {path}, got {resp.status_code}"


@pytest.mark.asyncio
async def test_login_exact_password_rate_limit_and_csrf():
    tid = "00000000-0000-0000-0000-000000000001"
    uid = str(uuid.uuid4())
    email = f"sec-login-{uuid.uuid4().hex[:8]}@alnoor.ae"
    exact_pwd = "ExactCasePass2026!"

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid}
            )
            slug = (
                await session.execute(text("SELECT slug FROM tenants WHERE id = :tid"), {"tid": tid})
            ).scalar_one()
            await session.execute(
                text(
                    """
                    INSERT INTO users (id, tenant_id, email, password_hash, full_name_en, role, is_active, is_2fa_enabled)
                    VALUES (:uid, :tid, :email, :pwd_hash, 'Sec User', 'ACCOUNTANT', true, false)
                    """
                ),
                {"uid": uid, "tid": tid, "email": email, "pwd_hash": hash_password(exact_pwd)},
            )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Trimmed or case-flipped passwords must fail
        r_trim = await client.post(
            "/api/v1/auth/login",
            json={"tenantSlug": slug, "email": email, "password": f" {exact_pwd} "},
        )
        assert r_trim.status_code == 401

        r_flip = await client.post(
            "/api/v1/auth/login",
            json={"tenantSlug": slug, "email": email, "password": "exactCasePass2026!"},
        )
        assert r_flip.status_code == 401

        # Exact password succeeds and sets HttpOnly + CSRF cookies
        r_ok = await client.post(
            "/api/v1/auth/login",
            json={"tenantSlug": slug, "email": email, "password": exact_pwd},
        )
        assert r_ok.status_code == 200
        assert "ledger_session" in r_ok.cookies
        assert "ledger_csrf" in r_ok.cookies

        # Cookie-authenticated POST without X-CSRF-Token -> 403
        r_no_csrf = await client.post(
            "/api/v1/ai/rag/search",
            json={"query": "VAT rate"},
            cookies={"ledger_session": r_ok.cookies["ledger_session"], "ledger_csrf": r_ok.cookies["ledger_csrf"]},
        )
        assert r_no_csrf.status_code == 403

        # Cookie-authenticated POST with matching X-CSRF-Token -> 200
        r_with_csrf = await client.post(
            "/api/v1/ai/rag/search",
            json={"query": "UAE VAT standard rate"},
            cookies={"ledger_session": r_ok.cookies["ledger_session"], "ledger_csrf": r_ok.cookies["ledger_csrf"]},
            headers={"X-CSRF-Token": r_ok.cookies["ledger_csrf"]},
        )
        assert r_with_csrf.status_code == 200

        # 5 consecutive bad attempts trigger 429 lockout
        for _ in range(5):
            await client.post(
                "/api/v1/auth/login",
                json={"tenantSlug": slug, "email": email, "password": "WrongPassword999!"},
            )
        r_locked = await client.post(
            "/api/v1/auth/login",
            json={"tenantSlug": slug, "email": email, "password": exact_pwd},
        )
        assert r_locked.status_code == 429

    # Cleanup
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid}
            )
            await session.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
            await session.execute(
                text("DELETE FROM auth_rate_limits WHERE identifier = :ident"),
                {"ident": f"{slug}:{email}"},
            )


@pytest.mark.asyncio
async def test_segregation_of_duties_creator_cannot_approve_own_bill():
    tid = "00000000-0000-0000-0000-000000000001"
    eid = "00000000-0000-0000-0000-000000000001"
    uid = "00000000-0000-0000-0000-000000000077"
    vend_id = str(uuid.uuid4())
    async with AsyncSessionLocal() as s:
        async with s.begin():
            await s.execute(text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid})
            await s.execute(
                text(
                    "INSERT INTO vendors (id, tenant_id, legal_entity_id, vendor_number, name_en, name_ar, currency, is_active) "
                    "VALUES (:vid, :tid, :eid, :vn, 'SoD Vendor', 'مورد', 'AED', true)"
                ),
                {"vid": vend_id, "tid": tid, "eid": eid, "vn": f"V-{uuid.uuid4().hex[:6]}"},
            )

    headers = await create_test_auth_headers(
        user_id=uid,
        email="owner-sod@alnoor.ae",
        role="OWNER",
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res_create = await client.post(
            "/api/v1/vendors/bills",
            json={
                "entityId": eid,
                "vendorId": vend_id,
                "billNumber": f"SOD-{uuid.uuid4().hex[:6]}",
                "lines": [{"descriptionEn": "Supplies", "quantityMilli": 1000, "unitPriceFils": 10000, "vatTreatment": "SR_5"}],
            },
            headers=headers,
        )
        assert res_create.status_code == 200
        bill_id = res_create.json()["billId"]

        # Same creator trying to approve their own bill must get 403
        res_approve = await client.post(
            "/api/v1/vendors/bills",
            json={"action": "APPROVE", "billId": bill_id},
            headers=headers,
        )
        assert res_approve.status_code == 403
        assert "Segregation of duties" in res_approve.json()["detail"]
