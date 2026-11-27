import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from tests.conftest import create_test_auth_headers


@pytest.mark.asyncio
async def test_health_check_endpoints():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/health")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "healthy"
        assert "FastAPI" in data["runtime"]

        res_v1 = await client.get("/api/v1/health")
        assert res_v1.status_code == 200


@pytest.mark.asyncio
async def test_unauthorized_access_fails_closed():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Attempt accessing protected ledger route without credentials
        res = await client.get("/api/v1/ledger/accounts")
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_unbalanced_journal_posting_rejected():
    transport = ASGITransport(app=app)
    headers = await create_test_auth_headers(
        user_id="00000000-0000-0000-0000-000000000001",
        tenant_id="00000000-0000-0000-0000-000000000001",
        email="cfo@alnoor.ae",
        role="OWNER",
    )

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        payload = {
            "entity_id": "00000000-0000-0000-0000-000000000001",
            "period_id": "00000000-0000-0000-0000-000000000003",
            "entry_number": "JV-TEST-ERR",
            "entry_date": "2026-03-15",
            "narration": "Unbalanced Test",
            "lines": [
                {
                    "account_id": "00000000-0000-0000-0000-000000000010",
                    "description": "Debit",
                    "direction": "DEBIT",
                    "amount_fils": 100000,
                },
                {
                    "account_id": "00000000-0000-0000-0000-000000000020",
                    "description": "Credit",
                    "direction": "CREDIT",
                    "amount_fils": 99999,  # Unbalanced
                },
            ],
        }
        res = await client.post("/api/v1/ledger/journals", json=payload, headers=headers)
        assert res.status_code == 422
        err = res.json()
        assert err["detail"]["code"] == "UNBALANCED_JOURNAL"


@pytest.mark.asyncio
async def test_payroll_wps_and_ops_endpoints():
    transport = ASGITransport(app=app)
    headers = await create_test_auth_headers(
        user_id="00000000-0000-0000-0000-000000000001",
        tenant_id="00000000-0000-0000-0000-000000000001",
        email="cfo@alnoor.ae",
        role="OWNER",
    )

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Unbuilt enterprise modules must honestly return HTTP 501 Not Implemented (no fake data)
        for method, path, body in [
            ("GET", "/api/v1/payroll/wps", None),
            ("POST", "/api/v1/payroll/wps", {"action": "DISPATCH", "salaryMonth": "2026-03"}),
            ("GET", "/api/v1/ops/console", None),
            ("GET", "/api/v1/assets/fixed", None),
            ("GET", "/api/v1/ifrs/revenue-leases", None),
            ("POST", "/api/v1/einvoicing/queue", {"messageId": "msg-001", "action": "RETRY"}),
        ]:
            res = await client.request(method, path, json=body, headers=headers)
            assert res.status_code == 501, f"{method} {path} returned {res.status_code}"
