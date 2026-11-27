import logging
import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import check_idempotency, get_tenant_db, store_idempotency
from app.core.exceptions import PeriodLockedException, UnbalancedJournalException
from app.core.rbac import Permission, require_permission
from app.models.auth import LegalEntity
from app.models.ledger import Account
from app.repositories.ledger_repository import LedgerRepository
from app.schemas.ledger import PostJournalRequest, PostJournalResponse

logger = logging.getLogger("ledger_ae.ledger")
router = APIRouter(tags=["Ledger & Tax"])


@router.get("/dashboard/metrics")
async def get_dashboard_metrics(
    entity_id: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    tenant_uuid = uuid.UUID(claims["tenant_id"])

    # Resolve entity
    if not entity_id or entity_id == "group":
        stmt = select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
        res = await db.execute(stmt)
        ent = res.scalar_one_or_none()
        entity_uuid = ent or uuid.UUID("00000000-0000-0000-0000-000000000001")
    else:
        entity_uuid = uuid.UUID(entity_id)

    metrics = await repo.get_dashboard_metrics(tenant_uuid, entity_uuid)

    # Real VAT position for current period
    vat_net_fils = 0
    vat_output_fils = 0
    vat_input_fils = 0
    vat_due_date = None
    try:
        vat201 = await repo.generate_vat201(tenant_uuid, entity_uuid)
        vat_net_fils = int(vat201.get("box14_net_tax_payable_fils", 0))
        vat_output_fils = int(vat201.get("box12_total_due_fils", 0))
        vat_input_fils = int(vat201.get("box13_total_recoverable_fils", 0))
        vat_due_date = vat201.get("dueDate")
    except ValueError:
        pass

    # Real active accounting period
    period_row = (
        await db.execute(
            text(
                "SELECT fiscal_year, period_number, is_hard_locked, is_soft_locked FROM accounting_periods "
                "WHERE tenant_id = :tid ORDER BY start_date DESC LIMIT 1"
            ),
            {"tid": str(tenant_uuid)},
        )
    ).fetchone()
    period_name = f"{period_row[0]}-Q{period_row[1]}" if period_row else None
    period_status = (
        "LOCKED" if (period_row and period_row[2]) else "SOFT_LOCKED" if (period_row and period_row[3]) else "OPEN"
    )

    return {
        "entityId": str(entity_uuid),
        "period": period_name,
        "cash": {
            "totalMinorUnits": str(metrics.get("cashLiquidityFils", 0)),
            "currency": "AED",
            "bankAccounts": [],
        },
        "arAgeing": {
            "totalMinorUnits": str(metrics.get("arTotalFils", 0)),
            "current_0_30": str(metrics.get("arAgeing", {}).get("days0_30", 0)),
            "past_31_60": str(metrics.get("arAgeing", {}).get("days31_60", 0)),
            "past_61_90": str(metrics.get("arAgeing", {}).get("days61_90", 0)),
            "over_90": str(metrics.get("arAgeing", {}).get("days90Plus", 0)),
        },
        "apAgeing": {
            "totalMinorUnits": str(metrics.get("apTotalFils", 0)),
            "current_0_30": str(metrics.get("apAgeing", {}).get("days0_30", 0)),
            "past_31_60": str(metrics.get("apAgeing", {}).get("days31_60", 0)),
            "past_61_90": str(metrics.get("apAgeing", {}).get("days61_90", 0)),
            "over_90": str(metrics.get("apAgeing", {}).get("days90Plus", 0)),
        },
        "vatLiability": {
            "netPayableMinorUnits": str(vat_net_fils),
            "outputVatMinorUnits": str(vat_output_fils),
            "inputVatRecoverableMinorUnits": str(vat_input_fils),
            "dueDate": vat_due_date,
            "formBoxStatus": "DRAFT",
        },
        "closeStatus": {
            "period": period_name,
            "status": period_status,
        },
        "aiProposals": [],
    }


@router.get("/ledger/accounts")
async def get_accounts(
    entity_id: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    tenant_uuid = uuid.UUID(claims["tenant_id"])

    if not entity_id or entity_id == "group":
        stmt = select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
        res = await db.execute(stmt)
        ent = res.scalar_one_or_none()
        entity_uuid = ent or uuid.UUID("00000000-0000-0000-0000-000000000001")
    else:
        entity_uuid = uuid.UUID(entity_id)

    accounts = await repo.list_accounts(tenant_uuid, entity_uuid)
    return {"accounts": accounts}


@router.get("/ledger/journals")
async def get_journals(
    entity_id: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    tenant_uuid = uuid.UUID(claims["tenant_id"])

    if not entity_id or entity_id == "group":
        stmt = select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
        res = await db.execute(stmt)
        ent = res.scalar_one_or_none()
        entity_uuid = ent or uuid.UUID("00000000-0000-0000-0000-000000000001")
    else:
        entity_uuid = uuid.UUID(entity_id)

    journals = await repo.list_journal_entries(tenant_uuid, entity_uuid)
    return {"journals": journals}


@router.post("/ledger/journals", response_model=PostJournalResponse)
async def post_journal(
    request: Request,
    req: PostJournalRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
    db: AsyncSession = Depends(get_tenant_db),
):
    body_bytes = await request.body()
    cached = await check_idempotency(request, db, claims["tenant_id"], body_bytes)
    if cached is not None:
        return cached

    repo = LedgerRepository(db)
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    sub_raw = claims.get("sub") or claims.get("userId") or claims.get("user_id") or "00000000-0000-0000-0000-000000000001"
    user_uuid = uuid.UUID(sub_raw)

    if req.action == "VALIDATE":
        raw_lines = (
            (req.journal or {}).get("lines", [])
            if req.journal
            else [l.model_dump() for l in req.lines]
        )
        total_d = sum(
            int(
                l.get("debitMinorUnits")
                or (
                    l.get("amount_fils", 0) if str(l.get("direction", "")).upper() == "DEBIT" else 0
                )
                or 0
            )
            for l in raw_lines
        )
        total_c = sum(
            int(
                l.get("creditMinorUnits")
                or (
                    l.get("amount_fils", 0)
                    if str(l.get("direction", "")).upper() == "CREDIT"
                    else 0
                )
                or 0
            )
            for l in raw_lines
        )
        is_bal = total_d > 0 and total_d == total_c
        return PostJournalResponse(
            success=is_bal,
            isBalanced=is_bal,
            varianceFils=total_d - total_c,
            totalAmountFils=total_d,
            status="VALIDATED" if is_bal else "UNBALANCED",
            journal={"voucherNumber": "JV-PREVIEW", "status": "VALIDATED"},
        )

    if req.action == "DRAFT":
        now_str = datetime.now(UTC).strftime("%H%M%S")
        return PostJournalResponse(
            success=True,
            status="DRAFT",
            journal={"voucherNumber": f"DFT-{now_str}", "status": "DRAFT"},
        )

    # Resolve entity strictly within tenant
    if req.entity_id:
        entity_uuid = uuid.UUID(req.entity_id)
    else:
        stmt_ent = select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
        ent = (await db.execute(stmt_ent)).scalar_one_or_none()
        if not ent:
            raise HTTPException(status_code=422, detail="No legal entity found for tenant.")
        entity_uuid = ent

    period_uuid = uuid.UUID(req.period_id) if req.period_id else None

    # Resolve entry metadata (entry_number=None triggers gapless counter in repo)
    entry_number = req.entry_number or None
    raw_date = (req.journal or {}).get("date") or req.entry_date
    try:
        entry_dt = date.fromisoformat(raw_date) if raw_date else datetime.now(UTC).date()
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid entry_date format. Use YYYY-MM-DD.")

    narration = req.narration or (req.journal or {}).get("description") or "Manual Journal Entry"

    # Resolve lines strictly by accountCode or account_id within (tenant_uuid, entity_uuid)
    if req.journal and "lines" in req.journal:
        stmt_accs = select(Account).where(
            Account.tenant_id == tenant_uuid,
            Account.entity_id == entity_uuid,
            Account.is_active.is_(True),
        )
        all_accs = (await db.execute(stmt_accs)).scalars().all()
        code_to_acc = {a.account_code: a for a in all_accs}

        processed_lines = []
        for idx, l in enumerate(req.journal["lines"], start=1):
            d_amt = int(l.get("debitMinorUnits") or 0)
            c_amt = int(l.get("creditMinorUnits") or 0)
            if (d_amt > 0 and c_amt > 0) or (d_amt <= 0 and c_amt <= 0):
                raise HTTPException(
                    status_code=422,
                    detail=f"Line {idx} must have strictly positive debit OR credit.",
                )
            direction = "DEBIT" if d_amt > 0 else "CREDIT"
            amt = d_amt if d_amt > 0 else c_amt

            acc_code = l.get("accountCode") or ""
            target_acc = code_to_acc.get(acc_code)
            if not target_acc:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown or inactive account code '{acc_code}' for this entity.",
                )

            processed_lines.append(
                {
                    "account_id": str(target_acc.id),
                    "description": l.get("description") or narration,
                    "direction": direction,
                    "amount_fils": amt,
                    "vat_rate": l.get("vatRate"),
                    "vat_amount_fils": int(l.get("vatAmountFils") or 0),
                    "trn": l.get("trn"),
                    "emirate": l.get("emirate") or "DUBAI",
                }
            )
    else:
        processed_lines = [l.model_dump() for l in req.lines]

    try:
        result = await repo.post_journal_entry(
            tenant_id=tenant_uuid,
            entity_id=entity_uuid,
            period_id=period_uuid,
            entry_number=entry_number,
            entry_date=entry_dt,
            narration=narration,
            lines=processed_lines,
            user_id=user_uuid,
        )
        resp_payload = {
            "success": True,
            "voucherId": result["id"],
            "entryNumber": result["entryNumber"],
            "totalAmountFils": result["totalAmountFils"],
            "hashChain": result["hashChain"],
            "status": "POSTED",
            "journal": {
                "id": result["id"],
                "voucherNumber": result["entryNumber"],
                "entryNumber": result["entryNumber"],
                "date": entry_dt.isoformat(),
                "description": narration,
                "status": "POSTED",
                "totalDebitMinorUnits": str(result["totalAmountFils"]),
                "totalCreditMinorUnits": str(result["totalAmountFils"]),
            },
        }
        await store_idempotency(request, db, claims["tenant_id"], body_bytes, 200, resp_payload)
        return PostJournalResponse(**resp_payload)
    except UnbalancedJournalException as e:
        raise HTTPException(
            status_code=422, detail={"code": e.code, "message": e.message, "details": e.details}
        )
    except PeriodLockedException as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"code": e.code, "message": e.message}
        )
    except Exception:
        logger.exception("Journal posting failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "POSTING_FAILED", "message": "Journal posting failed."},
        )


@router.post("/ledger/journals/{journal_id}/reverse")
async def reverse_journal(
    journal_id: str,
    reason: str = Query("Reversal"),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    try:
        res = await repo.reverse_journal_entry(
            tenant_id=uuid.UUID(claims["tenant_id"]),
            journal_id=uuid.UUID(journal_id),
            user_id=uuid.UUID(claims["sub"]),
            reason=reason,
        )
        return {"success": True, **res}
    except PeriodLockedException as e:
        raise HTTPException(status_code=409, detail={"code": e.code, "message": e.message})
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/ledger/journals/verify-chain")
async def verify_journal_hash_chain(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    return await repo.verify_hash_chain(uuid.UUID(claims["tenant_id"]))


@router.get("/tax/vat201")
async def get_vat_201_return(
    entity_id: str | None = Query(None),
    period_start: str | None = Query(None),
    period_end: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    tenant_uuid = uuid.UUID(claims["tenant_id"])

    if not entity_id or entity_id == "group":
        stmt = select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
        ent = (await db.execute(stmt)).scalar_one_or_none()
        if not ent:
            raise HTTPException(status_code=404, detail="No legal entity configured.")
        entity_uuid = ent
    else:
        entity_uuid = uuid.UUID(entity_id)

    ps = date.fromisoformat(period_start) if period_start else None
    pe = date.fromisoformat(period_end) if period_end else None
    return await repo.generate_vat201(tenant_uuid, entity_uuid, period_start=ps, period_end=pe)


@router.post("/tax/vat201/snapshot")
async def create_vat201_snapshot(
    entity_id: str | None = Query(None),
    period_start: str = Query(...),
    period_end: str = Query(...),
    tax_year: int = Query(2026),
    tax_quarter: int = Query(1),
    claims: dict[str, Any] = Depends(require_permission(Permission.VAT_FILE)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    if not entity_id:
        ent = (
            await db.execute(select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1))
        ).scalar_one_or_none()
        if not ent:
            raise HTTPException(status_code=404, detail="No legal entity configured.")
        entity_uuid = ent
    else:
        entity_uuid = uuid.UUID(entity_id)
    return await repo.save_vat201_snapshot(
        tenant_uuid,
        entity_uuid,
        date.fromisoformat(period_start),
        date.fromisoformat(period_end),
        tax_year,
        tax_quarter,
    )


@router.post("/tax/vat201/{return_id}/finalise")
async def finalise_vat201_snapshot(
    return_id: str,
    claims: dict[str, Any] = Depends(require_permission(Permission.VAT_FILE)),
    db: AsyncSession = Depends(get_tenant_db),
):
    repo = LedgerRepository(db)
    try:
        return await repo.finalise_vat201_snapshot(
            uuid.UUID(claims["tenant_id"]),
            uuid.UUID(return_id),
            uuid.UUID(claims["sub"]),
        )
    except PeriodLockedException as e:
        raise HTTPException(status_code=409, detail=e.message)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
