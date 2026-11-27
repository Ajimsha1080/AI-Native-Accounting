"""Phase 2 Accounting Tests: Journal Posting, Multi-Line Invoices/Bills, GL Integration & Golden VAT 201."""

import uuid
from datetime import date

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.domain.taxation.vat201 import calculate_vat_201_return
from app.domain.taxation.vat_calc import calculate_line_vat_fils, compute_document_lines_and_totals
from app.db.session import AsyncSessionLocal
from app.main import app
from tests.conftest import create_test_auth_headers


def test_half_even_vat_calculation_and_treatments():
    # Half-even rounding: 10 * 5% = 0.5 -> rounds to nearest even (0); 30 * 5% = 1.5 -> rounds to 2
    assert calculate_line_vat_fils(10, "SR_5") == 0
    assert calculate_line_vat_fils(30, "SR_5") == 2
    assert calculate_line_vat_fils(10000, "SR_5") == 500
    assert calculate_line_vat_fils(10000, "ZR") == 0
    assert calculate_line_vat_fils(10000, "EX") == 0
    assert calculate_line_vat_fils(10000, "OOS") == 0
    assert calculate_line_vat_fils(10000, "RCM") == 500

    lines, sub, pay_vat, rcm_vat, tot = compute_document_lines_and_totals(
        [
            {"description_en": "Taxable", "quantity_milli": 2000, "unit_price_fils": 5000, "vat_treatment": "SR_5", "emirate": "DUBAI"},
            {"description_en": "Export", "quantity_milli": 1000, "unit_price_fils": 3000, "vat_treatment": "ZR", "emirate": "DUBAI"},
            {"description_en": "Cloud RCM", "quantity_milli": 1000, "unit_price_fils": 4000, "vat_treatment": "RCM", "emirate": "ABU_DHABI"},
        ]
    )
    assert sub == 17000
    assert pay_vat == 500
    assert rcm_vat == 200
    # RCM VAT is self-assessed, not added to payable total
    assert tot == 17500


def test_golden_vat_201_dataset():
    """Golden test with known multi-emirate, RCM, tourist refund, adjustment, and bad-debt relief lines."""
    lines = [
        # 1a Abu Dhabi: 100,000 + 5,000 VAT
        {"id": "l1", "direction": "CREDIT", "amount_fils": 100000, "vat_amount_fils": 5000, "vat_rate": "SR_5", "emirate": "ABU_DHABI"},
        # 1b Dubai: 200,000 + 10,000 VAT
        {"id": "l2", "direction": "CREDIT", "amount_fils": 200000, "vat_amount_fils": 10000, "vat_rate": "SR_5", "emirate": "DUBAI"},
        # 1b Dubai Credit Note adjustment: -20,000 net, -1,000 VAT
        {"id": "l3", "direction": "DEBIT", "amount_fils": 20000, "vat_amount_fils": 1000, "vat_rate": "SR_5", "emirate": "DUBAI", "is_adjustment": True},
        # 1c Sharjah Bad Debt Relief: -500 VAT
        {"id": "l4", "direction": "DEBIT", "amount_fils": 10000, "vat_amount_fils": 500, "vat_rate": "SR_5", "emirate": "SHARJAH", "is_bad_debt_relief": True},
        # Box 2 Tourist Refund: -2,000 net, -100 VAT
        {"id": "l5", "direction": "DEBIT", "amount_fils": 2000, "vat_amount_fils": 100, "vat_rate": "TOURIST_REFUND", "is_tourist_refund": True},
        # Box 3 & Box 10 RCM: 40,000 net, 2,000 VAT
        {"id": "l6", "direction": "CREDIT", "amount_fils": 40000, "vat_amount_fils": 2000, "vat_rate": "RCM"},
        {"id": "l7", "direction": "DEBIT", "amount_fils": 40000, "vat_amount_fils": 2000, "vat_rate": "RCM"},
        # Box 4 Zero-rated: 50,000
        {"id": "l8", "direction": "CREDIT", "amount_fils": 50000, "vat_amount_fils": 0, "vat_rate": "ZR"},
        # Box 5 Exempt: 30,000
        {"id": "l9", "direction": "CREDIT", "amount_fils": 30000, "vat_amount_fils": 0, "vat_rate": "EX"},
        # Box 6 Imports: 60,000 net, 3,000 VAT
        {"id": "l10", "direction": "DEBIT", "amount_fils": 60000, "vat_amount_fils": 3000, "vat_rate": "IMPORT"},
        # Box 7 Import adjustment: +500 VAT
        {"id": "l11", "direction": "DEBIT", "amount_fils": 10000, "vat_amount_fils": 500, "vat_rate": "IMPORT_ADJ", "is_adjustment": True},
        # Box 9 Standard expenses: 80,000 net, 4,000 VAT
        {"id": "l12", "direction": "DEBIT", "amount_fils": 80000, "vat_amount_fils": 4000, "vat_rate": "INPUT_SR"},
    ]

    res = calculate_vat_201_return(lines)
    assert res["box1_emirates"]["ABU_DHABI"]["vat_fils"] == 5000
    assert res["box1_emirates"]["DUBAI"]["vat_fils"] == 10000
    assert res["box1_emirates"]["DUBAI"]["adjustment_fils"] == -1000
    assert res["box1_emirates"]["SHARJAH"]["adjustment_fils"] == -500
    assert res["box1_total_vat_fils"] == 13500  # 5000 + 10000 - 1000 - 500
    assert res["box2_tourist_refund"]["vat_fils"] == -100
    assert res["box3_rcm_output"]["vat_fils"] == 2000
    assert res["box4_zero_rated"]["amount_fils"] == 50000
    assert res["box5_exempt"]["amount_fils"] == 30000
    assert res["box6_customs_imports"]["vat_fils"] == 3000
    assert res["box7_customs_adjustments"]["vat_fils"] == 500
    # Box 8 = 13500 - 100 + 2000 + 3000 + 500 = 18900
    assert res["box8_total_output_tax_fils"] == 18900
    # Box 11 = 4000 + 2000 = 6000
    assert res["box11_total_recoverable_tax_fils"] == 6000
    assert res["box12_total_due_tax_fils"] == 18900
    assert res["box13_total_recoverable_tax_fils"] == 6000
    assert res["box14_net_tax_payable_fils"] == 12900
    assert res["requires_advisor_verification"] is True
    assert res["verification_notice"] == "VERIFY WITH UAE TAX ADVISOR"


async def _ensure_test_accounts_and_period(tid: str, eid: str) -> dict[str, str]:
    """Ensures standard accounts (1200, 2000, 2100, 2101, 4000, 5000) and an OPEN 2026 period exist."""
    codes = {
        "1200": ("Accounts Receivable", "ASSET", "DEBIT"),
        "2000": ("Accounts Payable", "LIABILITY", "CREDIT"),
        "2100": ("Output VAT 5%", "LIABILITY", "CREDIT"),
        "2101": ("Input VAT Recoverable", "ASSET", "DEBIT"),
        "4000": ("Operating Revenue", "REVENUE", "CREDIT"),
        "5000": ("Operating Expenses", "EXPENSE", "DEBIT"),
    }
    acc_ids: dict[str, str] = {}
    async with AsyncSessionLocal() as s:
        async with s.begin():
            await s.execute(text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid})
            # Ensure book exists
            book_id = (
                await s.execute(
                    text("SELECT id FROM books WHERE legal_entity_id = :eid LIMIT 1"), {"eid": eid}
                )
            ).scalar_one_or_none()
            if not book_id:
                await s.execute(
                    text(
                        "INSERT INTO books (id, tenant_id, legal_entity_id, book_code, currency, is_primary) "
                        "VALUES (:bid, :tid, :eid, 'STATUTORY_IFRS', 'AED', true) ON CONFLICT DO NOTHING"
                    ),
                    {"bid": str(uuid.uuid4()), "tid": tid, "eid": eid},
                )
            # Ensure period covering 2026-01-01 .. 2026-12-31 is OPEN
            per_id = (
                await s.execute(
                    text(
                        "SELECT id FROM accounting_periods WHERE legal_entity_id = :eid "
                        "AND start_date <= '2026-03-15' AND end_date >= '2026-03-15' LIMIT 1"
                    ),
                    {"eid": eid},
                )
            ).scalar_one_or_none()
            if not per_id:
                await s.execute(
                    text(
                        "INSERT INTO accounting_periods (id, tenant_id, legal_entity_id, fiscal_year, period_number, start_date, end_date, is_soft_locked, is_hard_locked) "
                        "VALUES (:pid, :tid, :eid, 2026, 1, '2026-01-01', '2026-12-31', false, false)"
                    ),
                    {"pid": str(uuid.uuid4()), "tid": tid, "eid": eid},
                )
            else:
                await s.execute(
                    text("UPDATE accounting_periods SET is_soft_locked = false, is_hard_locked = false WHERE id = :pid"),
                    {"pid": str(per_id)},
                )
            for code, (name, typ, norm) in codes.items():
                aid = (
                    await s.execute(
                        text("SELECT id FROM chart_of_accounts WHERE legal_entity_id = :eid AND code = :c LIMIT 1"),
                        {"eid": eid, "c": code},
                    )
                ).scalar_one_or_none()
                if not aid:
                    aid = uuid.uuid4()
                    await s.execute(
                        text(
                            "INSERT INTO chart_of_accounts (id, tenant_id, legal_entity_id, code, name_en, name_ar, type, sub_type, normal_balance, is_active) "
                            "VALUES (:id, :tid, :eid, :c, :ne, :ne, :t, 'OPERATING', :nb, true)"
                        ),
                        {"id": str(aid), "tid": tid, "eid": eid, "c": code, "ne": name, "t": typ, "nb": norm},
                    )
                acc_ids[code] = str(aid)
    return acc_ids


@pytest.mark.asyncio
async def test_journal_posting_strict_accounts_gapless_numbering_reversal_and_hash_verify():
    tid = "00000000-0000-0000-0000-000000000001"
    eid = "00000000-0000-0000-0000-000000000001"
    await _ensure_test_accounts_and_period(tid, eid)
    headers = await create_test_auth_headers(tenant_id=tid, role="OWNER")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Unknown account code rejected (no silent fallback)
        r_bad_acc = await client.post(
            "/api/v1/ledger/journals",
            json={
                "entity_id": eid,
                "journal": {
                    "date": "2026-03-15",
                    "description": "Bad account",
                    "lines": [
                        {"accountCode": "9999-NONEXISTENT", "debitMinorUnits": 5000, "creditMinorUnits": 0},
                        {"accountCode": "4000", "debitMinorUnits": 0, "creditMinorUnits": 5000},
                    ],
                },
            },
            headers=headers,
        )
        assert r_bad_acc.status_code == 422

        # 2. Date with no open period rejected
        r_bad_date = await client.post(
            "/api/v1/ledger/journals",
            json={
                "entity_id": eid,
                "journal": {
                    "date": "2099-05-01",
                    "description": "Out of period",
                    "lines": [
                        {"accountCode": "1200", "debitMinorUnits": 5000, "creditMinorUnits": 0},
                        {"accountCode": "4000", "debitMinorUnits": 0, "creditMinorUnits": 5000},
                    ],
                },
            },
            headers=headers,
        )
        assert r_bad_date.status_code == 409

        # 3. Valid post -> gapless number + hash chain
        r_ok = await client.post(
            "/api/v1/ledger/journals",
            json={
                "entity_id": eid,
                "journal": {
                    "date": "2026-03-15",
                    "description": "Phase 2 valid entry",
                    "lines": [
                        {"accountCode": "1200", "debitMinorUnits": 10000, "creditMinorUnits": 0},
                        {"accountCode": "4000", "debitMinorUnits": 0, "creditMinorUnits": 10000},
                    ],
                },
            },
            headers=headers,
        )
        assert r_ok.status_code == 200
        j_id = r_ok.json()["voucherId"]
        assert r_ok.json()["entryNumber"].startswith("JV-2026-")

        # 4. Reversal creates new REV- entry
        r_rev = await client.post(f"/api/v1/ledger/journals/{j_id}/reverse?reason=Correction", headers=headers)
        assert r_rev.status_code == 200
        assert r_rev.json()["entryNumber"].startswith("REV-2026-")

        # 5. Hash chain verification passes
        r_ver = await client.get("/api/v1/ledger/journals/verify-chain", headers=headers)
        assert r_ver.status_code == 200
        assert r_ver.json()["valid"] is True


@pytest.mark.asyncio
async def test_invoice_workflow_and_vat_snapshot_locking():
    tid = "00000000-0000-0000-0000-000000000001"
    eid = "00000000-0000-0000-0000-000000000001"
    await _ensure_test_accounts_and_period(tid, eid)

    cust_id = str(uuid.uuid4())
    async with AsyncSessionLocal() as s:
        async with s.begin():
            await s.execute(text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid})
            await s.execute(
                text(
                    "INSERT INTO customers (id, tenant_id, legal_entity_id, customer_number, name_en, name_ar, trn, currency, is_active) "
                    "VALUES (:cid, :tid, :eid, :cn, 'Emirates Client LLC', 'عميل الإمارات', '100234567800003', 'AED', true)"
                ),
                {"cid": cust_id, "tid": tid, "eid": eid, "cn": f"C-{uuid.uuid4().hex[:6]}"},
            )

    creator_headers = await create_test_auth_headers(
        tenant_id=tid, user_id="00000000-0000-0000-0000-000000000011", email="acct-p2@alnoor.ae", role="ACCOUNTANT"
    )
    approver_headers = await create_test_auth_headers(
        tenant_id=tid, user_id="00000000-0000-0000-0000-000000000012", email="fd-p2@alnoor.ae", role="FINANCE_DIRECTOR"
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Client total mismatch rejected (422)
        r_bad_tot = await client.post(
            "/api/v1/invoicing",
            json={
                "entityId": eid,
                "customerId": cust_id,
                "issueDate": "2026-03-15",
                "lines": [{"descriptionEn": "Consulting", "quantityMilli": 1000, "unitPriceFils": 10000, "vatTreatment": "SR_5"}],
                "totalFils": 99999,
            },
            headers=creator_headers,
        )
        assert r_bad_tot.status_code == 422

        # 2. Create DRAFT invoice (einvoiceStatus == NOT_SUBMITTED)
        r_create = await client.post(
            "/api/v1/invoicing",
            json={
                "entityId": eid,
                "customerId": cust_id,
                "issueDate": "2026-03-15",
                "lines": [{"descriptionEn": "Consulting", "quantityMilli": 1000, "unitPriceFils": 10000, "vatTreatment": "SR_5", "emirate": "DUBAI"}],
            },
            headers=creator_headers,
        )
        assert r_create.status_code == 200
        inv_id = r_create.json()["invoiceId"]
        assert r_create.json()["status"] == "DRAFT"
        assert r_create.json()["einvoiceStatus"] == "NOT_SUBMITTED"
        assert r_create.json()["vatTotalFils"] == 500

        # 3. Submit -> Approve (by different user) -> Post to GL
        r_sub = await client.post("/api/v1/invoicing", json={"action": "SUBMIT", "invoiceId": inv_id}, headers=creator_headers)
        assert r_sub.status_code == 200 and r_sub.json()["status"] == "SUBMITTED"

        r_app = await client.post(
            "/api/v1/invoicing",
            json={"action": "APPROVAL", "decision": "APPROVE", "invoiceId": inv_id},
            headers=approver_headers,
        )
        assert r_app.status_code == 200 and r_app.json()["status"] == "APPROVED"

        r_post = await client.post("/api/v1/invoicing", json={"action": "POST", "invoiceId": inv_id}, headers=approver_headers)
        assert r_post.status_code == 200
        assert r_post.json()["status"] == "POSTED"
        assert r_post.json()["journalEntryId"] is not None

        # 4. Save VAT 201 snapshot and finalise (locked once finalised)
        async with AsyncSessionLocal() as s:
            async with s.begin():
                await s.execute(text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tid})
                await s.execute(
                    text("DELETE FROM vat_returns WHERE tenant_id = :tid AND legal_entity_id = :eid AND tax_period_year = 2026 AND tax_period_quarter = 1"),
                    {"tid": tid, "eid": eid},
                )
        r_snap = await client.post(
            f"/api/v1/tax/vat201/snapshot?entity_id={eid}&period_start=2026-01-01&period_end=2026-03-31&tax_year=2026&tax_quarter=1",
            headers=approver_headers,
        )
        assert r_snap.status_code == 200
        ret_id = r_snap.json()["id"]
        assert r_snap.json()["status"] == "DRAFT"

        r_fin = await client.post(f"/api/v1/tax/vat201/{ret_id}/finalise", headers=approver_headers)
        assert r_fin.status_code == 200 and r_fin.json()["status"] == "FINALISED"

        r_fin2 = await client.post(f"/api/v1/tax/vat201/{ret_id}/finalise", headers=approver_headers)
        assert r_fin2.status_code == 409
