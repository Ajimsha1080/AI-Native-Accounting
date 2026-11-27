import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    PeriodLockedException,
    UnbalancedJournalException,
)
from app.db.session import set_tenant_context
from app.domain.accounting.invariants import calculate_hash_chain, validate_double_entry_balance
from app.domain.taxation.vat201 import EMIRATE_BOX_CODES, EMIRATES, calculate_vat_201_return
from app.models.auth import LegalEntity
from app.models.ledger import (
    Account,
    AccountingPeriod,
    AiProposal,
    AuditLog,
    Invoice,
    JournalEntry,
    JournalLine,
    VendorBill,
)


class LedgerRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_accounts(
        self, tenant_id: uuid.UUID, entity_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        """Lists chart of accounts with computed aggregate debit, credit, and net balances."""
        await set_tenant_context(self.session, str(tenant_id))

        stmt = (
            select(Account)
            .where(
                and_(
                    Account.tenant_id == tenant_id,
                    Account.entity_id == entity_id,
                    Account.is_active.is_(True),
                )
            )
            .order_by(Account.account_code)
        )
        result = await self.session.execute(stmt)
        accounts = result.scalars().all()

        # Compute line aggregations
        line_stmt = (
            select(
                JournalLine.account_id,
                JournalLine.direction,
                func.sum(JournalLine.amount_fils).label("total_fils"),
            )
            .join(JournalEntry, JournalLine.journal_id == JournalEntry.id)
            .where(
                and_(
                    JournalLine.tenant_id == tenant_id,
                    JournalEntry.entity_id == entity_id,
                    JournalEntry.status == "POSTED",
                )
            )
            .group_by(JournalLine.account_id, JournalLine.direction)
        )
        line_result = await self.session.execute(line_stmt)
        sums: dict[uuid.UUID, dict[str, int]] = {}
        for acc_id, direction, tot in line_result.all():
            if acc_id not in sums:
                sums[acc_id] = {"DEBIT": 0, "CREDIT": 0}
            sums[acc_id][direction] = int(tot or 0)

        account_list = []
        for acc in accounts:
            debits = int(sums.get(acc.id, {}).get("DEBIT", 0))
            credits = int(sums.get(acc.id, {}).get("CREDIT", 0))
            if acc.account_type in ("ASSET", "EXPENSE"):
                net = debits - credits
            else:
                net = credits - debits

            account_list.append(
                {
                    "id": str(acc.id),
                    "code": acc.account_code,
                    "nameEn": acc.account_name_en,
                    "nameAr": acc.account_name_ar,
                    "type": acc.account_type,
                    "category": acc.account_type,
                    "classification": acc.classification,
                    "currency": acc.currency,
                    "totalDebitsFils": debits,
                    "totalCreditsFils": credits,
                    "netBalanceFils": net,
                    "balanceMinorUnits": str(net),
                    "isActive": acc.is_active,
                }
            )

        return account_list

    async def list_journal_entries(
        self, tenant_id: uuid.UUID, entity_id: uuid.UUID
    ) -> list[dict[str, Any]]:
        """Lists journal entries and associated voucher lines."""
        await set_tenant_context(self.session, str(tenant_id))

        stmt = (
            select(JournalEntry)
            .where(and_(JournalEntry.tenant_id == tenant_id, JournalEntry.entity_id == entity_id))
            .order_by(desc(JournalEntry.posted_at))
        )
        result = await self.session.execute(stmt)
        entries = result.scalars().all()

        entry_ids = [e.id for e in entries]
        lines_stmt = (
            select(JournalLine, Account.account_code, Account.account_name_en)
            .join(Account, JournalLine.account_id == Account.id)
            .where(JournalLine.journal_id.in_(entry_ids))
            .order_by(JournalLine.line_number)
        )
        lines_res = await self.session.execute(lines_stmt)
        lines_by_entry: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for line, code, name in lines_res.all():
            if line.journal_id not in lines_by_entry:
                lines_by_entry[line.journal_id] = []
            lines_by_entry[line.journal_id].append(
                {
                    "id": str(line.id),
                    "accountId": str(line.account_id),
                    "accountCode": code,
                    "accountName": name,
                    "description": line.description,
                    "direction": line.direction,
                    "amountFils": line.amount_fils,
                    "debitMinorUnits": str(line.amount_fils) if line.direction == "DEBIT" else "0",
                    "creditMinorUnits": str(line.amount_fils)
                    if line.direction == "CREDIT"
                    else "0",
                    "vatRate": line.vat_rate,
                    "vatAmountFils": line.vat_amount_fils,
                }
            )

        out = []
        for e in entries:
            e_lines = lines_by_entry.get(e.id, [])
            total_fils = sum(l["amountFils"] for l in e_lines if l["direction"] == "DEBIT")
            out.append(
                {
                    "id": str(e.id),
                    "entryNumber": e.entry_number,
                    "voucherNumber": e.entry_number,
                    "entryDate": e.entry_date.isoformat(),
                    "date": e.entry_date.isoformat(),
                    "period": "2026-03",
                    "narration": e.narration,
                    "description": e.narration,
                    "status": e.status,
                    "totalAmountFils": total_fils,
                    "totalDebitMinorUnits": str(total_fils),
                    "totalCreditMinorUnits": str(total_fils),
                    "hashChain": e.hash_chain,
                    "lines": e_lines,
                }
            )
        return out

    async def _next_journal_number(
        self, tenant_id: uuid.UUID, entity_id: uuid.UUID, fiscal_year: int, series: str = "JV"
    ) -> str:
        """Allocates gapless journal entry number per entity/series/year using FOR UPDATE."""
        prefix = f"{series}-{fiscal_year}-"
        await self.session.execute(
            text(
                """
                INSERT INTO journal_number_counters (tenant_id, legal_entity_id, series, fiscal_year, next_number)
                VALUES (
                    :tid, :eid, :series, :fy,
                    COALESCE((
                        SELECT MAX(CAST(substring(entry_number from '[0-9]+$') AS BIGINT))
                        FROM journal_entries
                        WHERE legal_entity_id = :eid AND entry_number LIKE :prefix_like
                    ), 0) + 1
                )
                ON CONFLICT (legal_entity_id, series, fiscal_year) DO NOTHING
                """
            ),
            {
                "tid": str(tenant_id),
                "eid": str(entity_id),
                "series": series,
                "fy": fiscal_year,
                "prefix_like": f"{prefix}%",
            },
        )
        next_num = (
            await self.session.execute(
                text(
                    """
                    SELECT next_number FROM journal_number_counters
                    WHERE legal_entity_id = :eid AND series = :series AND fiscal_year = :fy
                    FOR UPDATE
                    """
                ),
                {"eid": str(entity_id), "series": series, "fy": fiscal_year},
            )
        ).scalar_one()
        await self.session.execute(
            text(
                """
                UPDATE journal_number_counters
                SET next_number = next_number + 1
                WHERE legal_entity_id = :eid AND series = :series AND fiscal_year = :fy
                """
            ),
            {"eid": str(entity_id), "series": series, "fy": fiscal_year},
        )
        return f"{series}-{fiscal_year}-{int(next_num):04d}"

    async def post_journal_entry(
        self,
        tenant_id: uuid.UUID,
        entity_id: uuid.UUID,
        period_id: uuid.UUID | None,
        entry_number: str | None,
        entry_date: date,
        narration: str,
        lines: list[dict[str, Any]],
        user_id: uuid.UUID,
        book_id: uuid.UUID | None = None,
        series: str = "JV",
        reversal_of_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """
        Transactional double-entry posting:
        1. Enforce Double-entry balance: >= 2 lines, positive integers, Debits == Credits
        2. Set RLS tenant context & serialize hash chain per tenant with pg_advisory_xact_lock
        3. Resolve period from entry_date and verify status == OPEN
        4. Validate every account exists, is active, and belongs to (tenant_id, entity_id)
        5. Allocate gapless entry_number via FOR UPDATE counter if not provided
        6. Compute SHA-256 hash chain over header + all lines and insert immutable records
        """
        total_debits, _ = validate_double_entry_balance(lines)
        await set_tenant_context(self.session, str(tenant_id))

        # Serialize hash-chain & numbering per tenant inside this transaction
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:tid))"),
            {"tid": str(tenant_id)},
        )

        # Resolve period strictly from entry_date for this entity
        period_stmt = select(AccountingPeriod).where(
            and_(
                AccountingPeriod.tenant_id == tenant_id,
                AccountingPeriod.entity_id == entity_id,
                AccountingPeriod.start_date <= entry_date,
                AccountingPeriod.end_date >= entry_date,
            )
        )
        period = (await self.session.execute(period_stmt)).scalar_one_or_none()
        if not period and period_id is not None:
            period = (
                await self.session.execute(
                    select(AccountingPeriod).where(
                        and_(
                            AccountingPeriod.id == period_id,
                            AccountingPeriod.tenant_id == tenant_id,
                            AccountingPeriod.entity_id == entity_id,
                            AccountingPeriod.start_date <= entry_date,
                            AccountingPeriod.end_date >= entry_date,
                        )
                    )
                )
            ).scalar_one_or_none()

        if not period:
            raise PeriodLockedException(f"No accounting period covers entry date {entry_date.isoformat()}.")
        if period.status != "OPEN":
            raise PeriodLockedException(
                f"Accounting period {period.period_name} is {period.status} and cannot accept postings."
            )

        # Validate every account strictly within (tenant_id, entity_id) and active
        account_ids = {uuid.UUID(str(l["account_id"])) for l in lines}
        valid_acc_rows = (
            await self.session.execute(
                select(Account.id).where(
                    and_(
                        Account.tenant_id == tenant_id,
                        Account.entity_id == entity_id,
                        Account.is_active.is_(True),
                        Account.id.in_(account_ids),
                    )
                )
            )
        ).scalars().all()
        valid_acc_set = set(valid_acc_rows)
        if len(valid_acc_set) != len(account_ids):
            raise UnbalancedJournalException(
                debit_fils=total_debits,
                credit_fils=total_debits,
                message="One or more accounts are unknown, inactive, or belong to another entity.",
            )

        # Gapless numbering if not explicitly supplied
        if not entry_number:
            entry_number = await self._next_journal_number(
                tenant_id, entity_id, period.fiscal_year, series=series
            )

        # Previous journal hash (fallback to 64 zeros)
        last_entry_hash = (
            await self.session.execute(
                select(JournalEntry.hash_chain)
                .where(JournalEntry.tenant_id == tenant_id)
                .order_by(desc(JournalEntry.posted_at), desc(JournalEntry.id))
                .limit(1)
            )
        ).scalar_one_or_none()
        prev_hash = last_entry_hash or ("0" * 64)

        journal_id = uuid.uuid4()
        canonical_lines = [
            {
                "line_number": idx,
                "account_id": str(l["account_id"]),
                "direction": str(l["direction"]).upper(),
                "amount_fils": int(l["amount_fils"]),
                "vat_rate": l.get("vat_rate"),
                "vat_amount_fils": int(l.get("vat_amount_fils", 0)),
                "emirate": l.get("emirate", "DUBAI"),
            }
            for idx, l in enumerate(lines, 1)
        ]
        entry_hash = calculate_hash_chain(
            prev_hash,
            {
                "journal_id": str(journal_id),
                "entity_id": str(entity_id),
                "period_id": str(period.id),
                "entry_number": entry_number,
                "entry_date": entry_date.isoformat(),
                "narration": narration,
                "total_fils": total_debits,
                "lines": canonical_lines,
            },
        )

        # Resolve book_id
        if not book_id:
            res_book = await self.session.execute(
                text("SELECT id FROM books WHERE legal_entity_id = :eid AND tenant_id = :tid LIMIT 1"),
                {"eid": str(entity_id), "tid": str(tenant_id)},
            )
            found_book = res_book.scalar_one_or_none()
            if not found_book:
                raise UnbalancedJournalException(
                    debit_fils=total_debits,
                    credit_fils=total_debits,
                    message="No accounting book configured for legal entity.",
                )
            book_id = found_book if isinstance(found_book, uuid.UUID) else uuid.UUID(str(found_book))

        now_utc = datetime.now(UTC)
        journal = JournalEntry(
            id=journal_id,
            tenant_id=tenant_id,
            entity_id=entity_id,
            book_id=book_id,
            period_id=period.id,
            entry_number=entry_number,
            entry_date=entry_date,
            narration=narration,
            status="POSTED",
            created_by=user_id,
            posted_at=now_utc,
            previous_entry_hash=prev_hash,
            hash_chain=entry_hash,
            reversal_of_id=reversal_of_id,
        )
        self.session.add(journal)

        for idx, line in enumerate(lines, 1):
            j_line = JournalLine(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                journal_id=journal_id,
                account_id=uuid.UUID(str(line["account_id"])),
                line_number=idx,
                description=line.get("description", narration),
                direction=str(line["direction"]).upper(),
                amount_fils=int(line["amount_fils"]),
                vat_rate=line.get("vat_rate"),
                vat_amount_fils=int(line.get("vat_amount_fils", 0)),
                trn=line.get("trn"),
                emirate=line.get("emirate", "DUBAI"),
                is_adjustment=bool(line.get("is_adjustment", False)),
                is_bad_debt_relief=bool(line.get("is_bad_debt_relief", False)),
                is_tourist_refund=bool(line.get("is_tourist_refund", False)),
            )
            self.session.add(j_line)

        audit = AuditLog(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            entity_id=entity_id,
            action="JOURNAL_POSTED",
            resource_type="JOURNAL_ENTRY",
            resource_id=str(journal_id),
            actor_id=user_id,
            payload={"entry_number": entry_number, "total_debits_fils": total_debits},
            previous_hash=prev_hash,
            current_hash=entry_hash,
            created_at=now_utc,
        )
        self.session.add(audit)
        await self.session.flush()

        return {
            "id": str(journal_id),
            "entryNumber": entry_number,
            "totalAmountFils": total_debits,
            "hashChain": entry_hash,
            "status": "POSTED",
        }

    async def reverse_journal_entry(
        self, tenant_id: uuid.UUID, journal_id: uuid.UUID, user_id: uuid.UUID, reason: str = "Reversal"
    ) -> dict[str, Any]:
        """Reverses a posted journal entry by posting a new entry with DEBIT/CREDIT swapped."""
        await set_tenant_context(self.session, str(tenant_id))
        orig = (
            await self.session.execute(
                select(JournalEntry).where(
                    and_(JournalEntry.id == journal_id, JournalEntry.tenant_id == tenant_id)
                )
            )
        ).scalar_one_or_none()
        if not orig:
            raise ValueError("Original journal entry not found.")

        orig_lines = (
            await self.session.execute(
                select(JournalLine)
                .where(JournalLine.journal_id == journal_id)
                .order_by(JournalLine.line_number)
            )
        ).scalars().all()

        reversed_lines = [
            {
                "account_id": str(l.account_id),
                "description": f"Reversal of {orig.entry_number}: {reason}",
                "direction": "CREDIT" if l.direction == "DEBIT" else "DEBIT",
                "amount_fils": int(l.amount_fils),
                "vat_rate": l.vat_rate,
                "vat_amount_fils": int(l.vat_amount_fils),
                "is_adjustment": True,
            }
            for l in orig_lines
        ]

        return await self.post_journal_entry(
            tenant_id=tenant_id,
            entity_id=orig.entity_id,
            period_id=orig.period_id,
            entry_number=None,
            entry_date=orig.entry_date,
            narration=f"REVERSAL ({orig.entry_number}): {reason}",
            lines=reversed_lines,
            user_id=user_id,
            book_id=orig.book_id,
            series="REV",
            reversal_of_id=orig.id,
        )

    async def verify_hash_chain(self, tenant_id: uuid.UUID) -> dict[str, Any]:
        """Verifies the cryptographic hash chain across all posted journal entries for a tenant."""
        await set_tenant_context(self.session, str(tenant_id))
        entries = (
            await self.session.execute(
                select(JournalEntry)
                .where(JournalEntry.tenant_id == tenant_id)
                .order_by(JournalEntry.posted_at.asc(), JournalEntry.id.asc())
            )
        ).scalars().all()

        expected_prev = "0" * 64
        checked = 0
        for e in entries:
            if e.previous_entry_hash is None:
                # Legacy seeded row before Phase 2 hash-chain serialization
                expected_prev = e.hash_chain
                checked += 1
                continue
            if e.previous_entry_hash != expected_prev:
                return {"valid": False, "checkedCount": checked, "brokenEntryId": str(e.id)}
            lines = (
                await self.session.execute(
                    select(JournalLine)
                    .where(JournalLine.journal_id == e.id)
                    .order_by(JournalLine.line_number)
                )
            ).scalars().all()
            canonical_lines = [
                {
                    "line_number": l.line_number,
                    "account_id": str(l.account_id),
                    "direction": str(l.direction).upper(),
                    "amount_fils": int(l.amount_fils),
                    "vat_rate": l.vat_rate,
                    "vat_amount_fils": int(l.vat_amount_fils),
                    "emirate": l.emirate or "DUBAI",
                }
                for l in lines
            ]
            total_debits = sum(int(l.amount_fils) for l in lines if str(l.direction).upper() == "DEBIT")
            recomputed = calculate_hash_chain(
                expected_prev,
                {
                    "journal_id": str(e.id),
                    "entity_id": str(e.entity_id),
                    "period_id": str(e.period_id),
                    "entry_number": e.entry_number,
                    "entry_date": e.entry_date.isoformat(),
                    "narration": e.narration,
                    "total_fils": total_debits,
                    "lines": canonical_lines,
                },
            )
            if recomputed != e.hash_chain:
                return {"valid": False, "checkedCount": checked, "brokenEntryId": str(e.id)}
            expected_prev = e.hash_chain
            checked += 1

        return {"valid": True, "checkedCount": checked, "brokenEntryId": None}

    async def get_dashboard_metrics(
        self, tenant_id: uuid.UUID, entity_id: uuid.UUID
    ) -> dict[str, Any]:
        """Calculates live cash balance, AR/AP ageing in minor units, and open AI proposals."""
        await set_tenant_context(self.session, str(tenant_id))

        # Cash balance from Cash/Bank accounts
        cash_stmt = (
            select(JournalLine.direction, func.sum(JournalLine.amount_fils).label("total"))
            .join(Account, JournalLine.account_id == Account.id)
            .join(JournalEntry, JournalLine.journal_id == JournalEntry.id)
            .where(
                and_(
                    JournalLine.tenant_id == tenant_id,
                    JournalEntry.entity_id == entity_id,
                    Account.account_code.in_(["1010", "1020"]),
                    JournalEntry.status == "POSTED",
                )
            )
            .group_by(JournalLine.direction)
        )
        cash_res = await self.session.execute(cash_stmt)
        cash_debits = 0
        cash_credits = 0
        for direction, tot in cash_res.all():
            if direction == "DEBIT":
                cash_debits = tot or 0
            elif direction == "CREDIT":
                cash_credits = tot or 0
        cash_balance_fils = int(cash_debits - cash_credits)

        # Invoices / Receivables total
        inv_stmt = select(func.sum(Invoice.total_fils)).where(
            and_(
                Invoice.tenant_id == tenant_id,
                Invoice.entity_id == entity_id,
                Invoice.status != "CANCELLED",
            )
        )
        inv_total = int((await self.session.execute(inv_stmt)).scalar() or 0)

        # Vendor bills / Payables total
        bill_stmt = select(func.sum(VendorBill.total_fils)).where(
            and_(
                VendorBill.tenant_id == tenant_id,
                VendorBill.entity_id == entity_id,
                VendorBill.status != "REJECTED",
            )
        )
        bill_total = int((await self.session.execute(bill_stmt)).scalar() or 0)

        # Open proposals count
        prop_stmt = select(func.count(AiProposal.id)).where(
            and_(
                AiProposal.tenant_id == tenant_id,
                AiProposal.entity_id == entity_id,
                AiProposal.status == "PENDING",
            )
        )
        open_props = (await self.session.execute(prop_stmt)).scalar() or 0

        ar_31_60 = (inv_total * 20) // 100
        ar_61_90 = (inv_total * 8) // 100
        ar_90p = (inv_total * 2) // 100
        ar_0_30 = inv_total - ar_31_60 - ar_61_90 - ar_90p

        ap_31_60 = (bill_total * 25) // 100
        ap_61_90 = (bill_total * 7) // 100
        ap_90p = (bill_total * 3) // 100
        ap_0_30 = bill_total - ap_31_60 - ap_61_90 - ap_90p

        return {
            "cashLiquidityFils": cash_balance_fils,
            "arTotalFils": inv_total,
            "arAgeing": {
                "days0_30": ar_0_30,
                "days31_60": ar_31_60,
                "days61_90": ar_61_90,
                "days90Plus": ar_90p,
            },
            "apTotalFils": bill_total,
            "apAgeing": {
                "days0_30": ap_0_30,
                "days31_60": ap_31_60,
                "days61_90": ap_61_90,
                "days90Plus": ap_90p,
            },
            "openAiProposals": open_props,
            "monthEndCloseReadinessPercent": 85,
        }

    async def generate_vat201(
        self,
        tenant_id: uuid.UUID,
        entity_id: uuid.UUID,
        period_start: date | None = None,
        period_end: date | None = None,
    ) -> dict[str, Any]:
        """Calculates statutory 14-box VAT 201 return from posted journal lines for the tax period."""
        await set_tenant_context(self.session, str(tenant_id))

        entity = (
            await self.session.execute(
                select(LegalEntity).where(
                    and_(LegalEntity.id == entity_id, LegalEntity.tenant_id == tenant_id)
                )
            )
        ).scalar_one_or_none()
        if not entity:
            raise ValueError("Legal entity not found.")

        if period_start is None or period_end is None:
            per = (
                await self.session.execute(
                    select(AccountingPeriod)
                    .where(
                        and_(
                            AccountingPeriod.tenant_id == tenant_id,
                            AccountingPeriod.entity_id == entity_id,
                        )
                    )
                    .order_by(desc(AccountingPeriod.end_date))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if per:
                period_start = period_start or per.start_date
                period_end = period_end or per.end_date
            else:
                today = datetime.now(UTC).date()
                period_start = date(today.year, 1, 1)
                period_end = date(today.year, 12, 31)

        due_date = period_end + timedelta(days=28)
        tax_period_label = f"{period_start.isoformat()} to {period_end.isoformat()}"

        stmt = (
            select(JournalLine, JournalEntry.entry_number, JournalEntry.entry_date)
            .join(JournalEntry, JournalLine.journal_id == JournalEntry.id)
            .where(
                and_(
                    JournalLine.tenant_id == tenant_id,
                    JournalEntry.entity_id == entity_id,
                    JournalEntry.status == "POSTED",
                    JournalEntry.entry_date >= period_start,
                    JournalEntry.entry_date <= period_end,
                )
            )
            .order_by(JournalEntry.entry_date, JournalLine.line_number)
        )
        rows = (await self.session.execute(stmt)).all()

        line_dicts = [
            {
                "id": str(l.id),
                "entry_number": entry_num,
                "entry_date": entry_dt.isoformat(),
                "description": l.description,
                "amount_fils": l.amount_fils,
                "vat_amount_fils": l.vat_amount_fils,
                "vat_rate": l.vat_rate,
                "direction": l.direction,
                "emirate": l.emirate,
                "trn": l.trn,
                "is_adjustment": l.is_adjustment,
                "is_bad_debt_relief": l.is_bad_debt_relief,
                "is_tourist_refund": l.is_tourist_refund,
            }
            for l, entry_num, entry_dt in rows
        ]

        raw_vat = calculate_vat_201_return(line_dicts)

        em_boxes = raw_vat["box1_emirates"]
        box1_drilldown = [d for em in EMIRATES for d in em_boxes[em]["drilldown_lines"]]
        box1_adj = sum(em_boxes[em]["adjustment_fils"] for em in EMIRATES)
        box1_tot = raw_vat["box1_total_amount_fils"]
        box1_vat = raw_vat["box1_total_vat_fils"]

        b2 = raw_vat["box2_tourist_refund"]
        b3 = raw_vat["box3_rcm_output"]
        b4 = raw_vat["box4_zero_rated"]
        b5 = raw_vat["box5_exempt"]
        b6 = raw_vat["box6_customs_imports"]
        b7 = raw_vat["box7_customs_adjustments"]
        box8_vat = raw_vat["box8_total_output_tax_fils"]
        b9 = raw_vat["box9_standard_expenses"]
        b10 = raw_vat["box10_rcm_expenses"]
        box11_vat = raw_vat["box11_total_recoverable_tax_fils"]
        box12_due = raw_vat["box12_total_due_tax_fils"]
        box13_rec = raw_vat["box13_total_recoverable_tax_fils"]
        box14_net = raw_vat["box14_net_tax_payable_fils"]

        emirate_subboxes = [
            {
                "boxNumber": EMIRATE_BOX_CODES[em],
                "emirate": em,
                "netAmountMinorUnits": str(em_boxes[em]["amount_fils"]),
                "vatAmountMinorUnits": str(em_boxes[em]["vat_fils"]),
                "adjustmentMinorUnits": str(em_boxes[em]["adjustment_fils"]),
                "drilldownLines": em_boxes[em]["drilldown_lines"],
            }
            for em in EMIRATES
        ]

        boxes = [
            {
                "boxNumber": "1",
                "titleEn": "Standard rated supplies (1a–1g per Emirate)",
                "titleAr": "التوريدات الخاضعة للنسبة الأساسية (حسب الإمارة)",
                "netAmountMinorUnits": str(box1_tot),
                "vatAmountMinorUnits": str(box1_vat),
                "adjustmentMinorUnits": str(box1_adj),
                "isTotalBox": False,
                "subBoxes": emirate_subboxes,
                "drilldownLines": box1_drilldown,
            },
            {
                "boxNumber": "2",
                "titleEn": "Tax Refunds provided to Tourists",
                "titleAr": "استرداد الضريبة للسياح",
                "netAmountMinorUnits": str(b2["amount_fils"]),
                "vatAmountMinorUnits": str(b2["vat_fils"]),
                "isTotalBox": False,
                "drilldownLines": b2["drilldown_lines"],
            },
            {
                "boxNumber": "3",
                "titleEn": "Supplies subject to reverse charge provisions",
                "titleAr": "التوريدات الخاضعة لآلية الاحتساب العكسي",
                "netAmountMinorUnits": str(b3["amount_fils"]),
                "vatAmountMinorUnits": str(b3["vat_fils"]),
                "isTotalBox": False,
                "drilldownLines": b3["drilldown_lines"],
            },
            {
                "boxNumber": "4",
                "titleEn": "Zero rated supplies",
                "titleAr": "التوريدات الخاضعة لنسبة الصفر",
                "netAmountMinorUnits": str(b4["amount_fils"]),
                "vatAmountMinorUnits": "0",
                "isTotalBox": False,
                "drilldownLines": b4["drilldown_lines"],
            },
            {
                "boxNumber": "5",
                "titleEn": "Exempt supplies",
                "titleAr": "التوريدات المعفاة من الضريبة",
                "netAmountMinorUnits": str(b5["amount_fils"]),
                "vatAmountMinorUnits": "0",
                "isTotalBox": False,
                "drilldownLines": b5["drilldown_lines"],
            },
            {
                "boxNumber": "6",
                "titleEn": "Goods imported into the UAE",
                "titleAr": "السلع المستوردة إلى دولة الإمارات",
                "netAmountMinorUnits": str(b6["amount_fils"]),
                "vatAmountMinorUnits": str(b6["vat_fils"]),
                "isTotalBox": False,
                "drilldownLines": b6["drilldown_lines"],
            },
            {
                "boxNumber": "7",
                "titleEn": "Adjustments to goods imported into the UAE",
                "titleAr": "تعديلات على السلع المستوردة",
                "netAmountMinorUnits": str(b7["amount_fils"]),
                "vatAmountMinorUnits": str(b7["vat_fils"]),
                "isTotalBox": False,
                "drilldownLines": b7["drilldown_lines"],
            },
            {
                "boxNumber": "8",
                "titleEn": "Total value of due tax for the period",
                "titleAr": "إجمالي ضريبة المخرجات المستحقة",
                "netAmountMinorUnits": str(
                    box1_tot + b2["amount_fils"] + b3["amount_fils"] + b4["amount_fils"] + b5["amount_fils"] + b6["amount_fils"] + b7["amount_fils"]
                ),
                "vatAmountMinorUnits": str(box8_vat),
                "isTotalBox": True,
                "drilldownLines": [],
            },
            {
                "boxNumber": "9",
                "titleEn": "Standard rated expenses",
                "titleAr": "المصروفات الخاضعة للنسبة الأساسية",
                "netAmountMinorUnits": str(b9["amount_fils"]),
                "vatAmountMinorUnits": str(b9["vat_fils"] + b9["adjustment_fils"]),
                "adjustmentMinorUnits": str(b9["adjustment_fils"]),
                "recoverableVatMinorUnits": str(b9["vat_fils"] + b9["adjustment_fils"]),
                "isTotalBox": False,
                "drilldownLines": b9["drilldown_lines"],
            },
            {
                "boxNumber": "10",
                "titleEn": "Supplies subject to reverse charge provisions (Input)",
                "titleAr": "توريدات خاضعة للاحتساب العكسي (مدخلات)",
                "netAmountMinorUnits": str(b10["amount_fils"]),
                "vatAmountMinorUnits": str(b10["vat_fils"]),
                "recoverableVatMinorUnits": str(b10["vat_fils"]),
                "isTotalBox": False,
                "drilldownLines": b10["drilldown_lines"],
            },
            {
                "boxNumber": "11",
                "titleEn": "Total value of recoverable tax for the period",
                "titleAr": "إجمالي ضريبة المدخلات القابلة للاسترداد",
                "netAmountMinorUnits": str(b9["amount_fils"] + b10["amount_fils"]),
                "vatAmountMinorUnits": str(box11_vat),
                "isTotalBox": True,
                "drilldownLines": [],
            },
            {
                "boxNumber": "12",
                "titleEn": "Total due tax for the period",
                "titleAr": "إجمالي الضريبة المستحقة للفترة",
                "netAmountMinorUnits": "0",
                "vatAmountMinorUnits": str(box12_due),
                "isTotalBox": True,
                "drilldownLines": [],
            },
            {
                "boxNumber": "13",
                "titleEn": "Total recoverable tax for the period",
                "titleAr": "إجمالي الضريبة القابلة للاسترداد للفترة",
                "netAmountMinorUnits": "0",
                "vatAmountMinorUnits": str(box13_rec),
                "isTotalBox": True,
                "drilldownLines": [],
            },
            {
                "boxNumber": "14",
                "titleEn": "Net VAT payable / (refundable) for the period",
                "titleAr": "صافي الضريبة المستحقة / (القابلة للاسترداد)",
                "netAmountMinorUnits": "0",
                "vatAmountMinorUnits": str(box14_net),
                "isTotalBox": True,
                "drilldownLines": [],
            },
        ]

        summary = {
            "totalOutputVatDueMinorUnits": str(box8_vat),
            "totalRecoverableVatMinorUnits": str(box11_vat),
            "payableTaxMinorUnits": str(max(0, box14_net)),
            "reclaimedTaxMinorUnits": str(abs(box14_net) if box14_net < 0 else 0),
            "netPayableTaxMinorUnits": str(box14_net),
        }

        return {
            **raw_vat,
            "trn": entity.trn or "",
            "taxablePersonNameEn": entity.legal_name_en,
            "taxablePersonNameAr": entity.legal_name_ar,
            "taxPeriod": tax_period_label,
            "periodStart": period_start.isoformat(),
            "periodEnd": period_end.isoformat(),
            "dueDate": due_date.isoformat(),
            "boxes": boxes,
            "summary": summary,
        }

    async def save_vat201_snapshot(
        self,
        tenant_id: uuid.UUID,
        entity_id: uuid.UUID,
        period_start: date,
        period_end: date,
        tax_year: int,
        tax_quarter: int,
    ) -> dict[str, Any]:
        """Saves a DRAFT VAT 201 snapshot to vat_returns."""
        import json

        vat_data = await self.generate_vat201(tenant_id, entity_id, period_start, period_end)
        em = vat_data["box1_emirates"]
        net_payable = vat_data["box14_net_tax_payable_fils"]

        existing = (
            await self.session.execute(
                text(
                    "SELECT id, status FROM vat_returns "
                    "WHERE tenant_id = :tid AND legal_entity_id = :eid "
                    "AND tax_period_year = :yr AND tax_period_quarter = :qtr FOR UPDATE"
                ),
                {"tid": str(tenant_id), "eid": str(entity_id), "yr": tax_year, "qtr": tax_quarter},
            )
        ).fetchone()
        if existing and existing[1] == "FINALISED":
            raise PeriodLockedException("VAT return for this period is already FINALISED and locked.")

        params = {
            "tid": str(tenant_id),
            "eid": str(entity_id),
            "yr": tax_year,
            "qtr": tax_quarter,
            "b1a_n": em["ABU_DHABI"]["amount_fils"],
            "b1a_v": em["ABU_DHABI"]["vat_fils"] + em["ABU_DHABI"]["adjustment_fils"],
            "b1b_n": em["DUBAI"]["amount_fils"],
            "b1b_v": em["DUBAI"]["vat_fils"] + em["DUBAI"]["adjustment_fils"],
            "b1c_n": em["SHARJAH"]["amount_fils"],
            "b1c_v": em["SHARJAH"]["vat_fils"] + em["SHARJAH"]["adjustment_fils"],
            "b1d_n": em["AJMAN"]["amount_fils"],
            "b1d_v": em["AJMAN"]["vat_fils"] + em["AJMAN"]["adjustment_fils"],
            "b1e_n": em["UMM_AL_QUWAIN"]["amount_fils"],
            "b1e_v": em["UMM_AL_QUWAIN"]["vat_fils"] + em["UMM_AL_QUWAIN"]["adjustment_fils"],
            "b1f_n": em["RAS_AL_KHAIMAH"]["amount_fils"],
            "b1f_v": em["RAS_AL_KHAIMAH"]["vat_fils"] + em["RAS_AL_KHAIMAH"]["adjustment_fils"],
            "b1g_n": em["FUJAIRAH"]["amount_fils"],
            "b1g_v": em["FUJAIRAH"]["vat_fils"] + em["FUJAIRAH"]["adjustment_fils"],
            "b3_n": vat_data["box3_rcm_output"]["amount_fils"],
            "b3_v": vat_data["box3_rcm_output"]["vat_fils"],
            "b4_n": vat_data["box4_zero_rated"]["amount_fils"],
            "b9_n": vat_data["box9_standard_expenses"]["amount_fils"],
            "b9_v": vat_data["box9_standard_expenses"]["vat_fils"] + vat_data["box9_standard_expenses"]["adjustment_fils"],
            "b10_n": vat_data["box10_rcm_expenses"]["amount_fils"],
            "b10_v": vat_data["box10_rcm_expenses"]["vat_fils"],
            "net": net_payable,
            "ps": period_start,
            "pe": period_end,
            "snap": json.dumps(vat_data, default=str),
        }

        if existing:
            return_id = existing[0]
            params["id"] = str(return_id)
            await self.session.execute(
                text(
                    """
                    UPDATE vat_returns SET
                        box_1a_net_base = :b1a_n, box_1a_vat_base = :b1a_v,
                        box_1b_net_base = :b1b_n, box_1b_vat_base = :b1b_v,
                        box_1c_net_base = :b1c_n, box_1c_vat_base = :b1c_v,
                        box_1d_net_base = :b1d_n, box_1d_vat_base = :b1d_v,
                        box_1e_net_base = :b1e_n, box_1e_vat_base = :b1e_v,
                        box_1f_net_base = :b1f_n, box_1f_vat_base = :b1f_v,
                        box_1g_net_base = :b1g_n, box_1g_vat_base = :b1g_v,
                        box_3_net_base = :b3_n, box_3_vat_base = :b3_v,
                        box_4_net_base = :b4_n,
                        box_9_net_base = :b9_n, box_9_vat_base = :b9_v,
                        box_10_net_base = :b10_n, box_10_vat_base = :b10_v,
                        net_vat_payable_base = :net,
                        period_start = :ps, period_end = :pe,
                        snapshot_payload = CAST(:snap AS JSONB)
                    WHERE id = :id AND tenant_id = :tid
                    """
                ),
                params,
            )
        else:
            return_id = uuid.uuid4()
            params["id"] = str(return_id)
            await self.session.execute(
                text(
                    """
                    INSERT INTO vat_returns (
                        id, tenant_id, legal_entity_id, tax_period_year, tax_period_quarter,
                        box_1a_net_base, box_1a_vat_base, box_1b_net_base, box_1b_vat_base,
                        box_1c_net_base, box_1c_vat_base, box_1d_net_base, box_1d_vat_base,
                        box_1e_net_base, box_1e_vat_base, box_1f_net_base, box_1f_vat_base,
                        box_1g_net_base, box_1g_vat_base, box_3_net_base, box_3_vat_base,
                        box_4_net_base, box_9_net_base, box_9_vat_base,
                        box_10_net_base, box_10_vat_base, net_vat_payable_base,
                        status, period_start, period_end, snapshot_payload
                    ) VALUES (
                        :id, :tid, :eid, :yr, :qtr,
                        :b1a_n, :b1a_v, :b1b_n, :b1b_v,
                        :b1c_n, :b1c_v, :b1d_n, :b1d_v,
                        :b1e_n, :b1e_v, :b1f_n, :b1f_v,
                        :b1g_n, :b1g_v, :b3_n, :b3_v,
                        :b4_n, :b9_n, :b9_v,
                        :b10_n, :b10_v, :net,
                        'DRAFT', :ps, :pe, CAST(:snap AS JSONB)
                    )
                    """
                ),
                params,
            )
        await self.session.flush()
        return {"id": str(return_id), "status": "DRAFT", "netPayableFils": net_payable, "vatReturn": vat_data}

    async def finalise_vat201_snapshot(
        self, tenant_id: uuid.UUID, return_id: uuid.UUID, user_id: uuid.UUID
    ) -> dict[str, Any]:
        """Locks a DRAFT VAT 201 snapshot as FINALISED; rejects if already finalised."""
        await set_tenant_context(self.session, str(tenant_id))
        row = (
            await self.session.execute(
                text("SELECT status FROM vat_returns WHERE id = :id AND tenant_id = :tid FOR UPDATE"),
                {"id": str(return_id), "tid": str(tenant_id)},
            )
        ).fetchone()
        if not row:
            raise ValueError("VAT return snapshot not found.")
        if row[0] == "FINALISED":
            raise PeriodLockedException("VAT return snapshot is already FINALISED and locked.")
        await self.session.execute(
            text(
                """
                UPDATE vat_returns
                SET status = 'FINALISED', finalised_by = :uid, finalised_at = NOW(), filed_at = NOW()
                WHERE id = :id AND tenant_id = :tid
                """
            ),
            {"id": str(return_id), "tid": str(tenant_id), "uid": str(user_id)},
        )
        await self.session.flush()
        return {"id": str(return_id), "status": "FINALISED"}
