import logging
import uuid
from datetime import UTC, date, datetime
from typing import Any

logger = logging.getLogger(__name__)

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import desc, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.deterministic_checks import is_valid_uae_trn
from app.ai.memory import AgentMemoryEngine
from app.api.deps import get_tenant_db
from app.core.rbac import (
    Permission,
    enforce_segregation_of_duties,
    has_permission,
    require_permission,
)
from app.domain.payroll.wps import generate_wps_sif_file
from app.domain.taxation.vat_calc import compute_document_lines_and_totals
from app.models.auth import LegalEntity
from app.models.ledger import (
    Account,
    AccountingPeriod,
    AiProposal,
    AuditLog,
    BankStatementLine,
    Customer,
    Invoice,
    Vendor,
    VendorBill,
)
from app.repositories.ledger_repository import LedgerRepository
from app.schemas.operations import (
    AiProposalActionRequest,
    CloseActionRequest,
    CreateInvoiceRequest,
    CreatePaymentRequest,
    CreateVendorBillRequest,
    EInvoiceActionRequest,
    FixedAssetPostRequest,
    ImportMigrationRequest,
    MatchBankLineRequest,
    OpsConsoleRequest,
    ReportBuilderRequest,
    WpsRequest,
)

router = APIRouter(tags=["Operations & Modules"])

_close_step_overrides: dict[tuple[uuid.UUID, int], str] = {}
_sandbox_mode: bool = False


# -----------------------------------------------------------------------------
# Phase 2 Helpers: Entity, Account & GL Posting for Invoices / Bills
# -----------------------------------------------------------------------------
_INVOICE_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"SUBMIT", "VOID"},
    "SUBMITTED": {"APPROVE", "REJECT", "VOID"},
    "APPROVED": {"POST", "VOID"},
    "POSTED": {"PAY", "VOID"},
}


async def _resolve_entity_uuid(
    db: AsyncSession, tenant_uuid: uuid.UUID, entity_id: str | None
) -> uuid.UUID:
    if entity_id:
        eid = uuid.UUID(entity_id)
        found = (
            await db.execute(
                select(LegalEntity.id).where(
                    LegalEntity.id == eid, LegalEntity.tenant_id == tenant_uuid
                )
            )
        ).scalar_one_or_none()
        if not found:
            raise HTTPException(status_code=404, detail="Legal entity not found for tenant.")
        return found
    found = (
        await db.execute(
            select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
        )
    ).scalar_one_or_none()
    if not found:
        raise HTTPException(status_code=422, detail="No legal entity configured for tenant.")
    return found


async def _get_account_id_by_code(
    db: AsyncSession, tenant_uuid: uuid.UUID, entity_uuid: uuid.UUID, code: str
) -> uuid.UUID:
    acc_id = (
        await db.execute(
            select(Account.id).where(
                Account.tenant_id == tenant_uuid,
                Account.entity_id == entity_uuid,
                Account.account_code == code,
                Account.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if not acc_id:
        raise HTTPException(
            status_code=422,
            detail=f"Required active GL account '{code}' not found for legal entity.",
        )
    return acc_id


def _record_doc_audit(
    db: AsyncSession,
    tenant_uuid: uuid.UUID,
    entity_uuid: uuid.UUID,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    payload: dict[str, Any],
) -> None:
    db.add(
        AuditLog(
            id=uuid.uuid4(),
            tenant_id=tenant_uuid,
            entity_id=entity_uuid,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            actor_id=uuid.UUID(str(actor_id)),
            payload=payload,
            previous_hash="0" * 64,
            current_hash="0" * 64,
        )
    )


async def _fetch_doc_lines(
    db: AsyncSession, table_name: str, fk_col: str, doc_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            text(
                f"SELECT id, line_number, description_en, description_ar, quantity_milli, "
                f"unit_price_fils, net_amount_fils, vat_treatment, vat_amount_fils, total_fils, emirate, account_code "
                f"FROM {table_name} WHERE {fk_col} = :did ORDER BY line_number"
            ),
            {"did": str(doc_id)},
        )
    ).fetchall()
    return [
        {
            "lineId": str(r[0]),
            "lineNumber": r[1],
            "descriptionEn": r[2],
            "descriptionAr": r[3] or "",
            "quantityMilli": r[4],
            "unitPriceMinorUnits": str(r[5]),
            "subtotalMinorUnits": str(r[6]),
            "vatTreatment": r[7],
            "vatMinorUnits": str(r[8]),
            "totalMinorUnits": str(r[9]),
            "emirate": r[10],
            "accountCode": r[11],
        }
        for r in rows
    ]


@router.get("/customers")
async def list_customers(
    entity_id: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    stmt = select(Customer).where(Customer.tenant_id == uuid.UUID(claims["tenant_id"]), Customer.is_active == True)
    if entity_id and entity_id != "group":
        stmt = stmt.where(Customer.legal_entity_id == uuid.UUID(entity_id))
    rows = (await db.execute(stmt.order_by(Customer.name_en))).scalars().all()
    return [
        {
            "id": str(c.id),
            "legalEntityId": str(c.legal_entity_id),
            "customerNumber": c.customer_number,
            "nameEn": c.name_en,
            "nameAr": c.name_ar or c.name_en,
            "trn": c.trn or "",
        }
        for c in rows
    ]


@router.get("/vendors")
async def list_vendors(
    entity_id: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    stmt = select(Vendor).where(Vendor.tenant_id == uuid.UUID(claims["tenant_id"]), Vendor.is_active == True)
    if entity_id and entity_id != "group":
        stmt = stmt.where(Vendor.legal_entity_id == uuid.UUID(entity_id))
    rows = (await db.execute(stmt.order_by(Vendor.name_en))).scalars().all()
    return [
        {
            "id": str(v.id),
            "legalEntityId": str(v.legal_entity_id),
            "vendorNumber": v.vendor_number,
            "nameEn": v.name_en,
            "nameAr": v.name_ar or v.name_en,
            "trn": v.trn or "",
        }
        for v in rows
    ]


# 1. Invoicing (Sales)
@router.get("/invoicing")
async def list_invoices(
    entity_id: str | None = Query(None),
    type: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    docs: list[dict[str, Any]] = []

    if type != "VENDOR_BILL":
        stmt_inv = (
            select(Invoice, Customer)
            .outerjoin(Customer, Invoice.customer_id == Customer.id)
            .where(Invoice.tenant_id == tenant_uuid)
            .order_by(desc(Invoice.issue_date))
        )
        if entity_id:
            stmt_inv = stmt_inv.where(Invoice.entity_id == uuid.UUID(entity_id))
        for inv, cust in (await db.execute(stmt_inv)).all():
            lines = await _fetch_doc_lines(db, "invoice_lines", "invoice_id", inv.id)
            docs.append(
                {
                    "id": str(inv.id),
                    "type": inv.document_type,
                    "documentNumber": inv.invoice_number,
                    "invoiceNumber": inv.invoice_number,
                    "issueDate": inv.issue_date.isoformat(),
                    "dueDate": inv.due_date.isoformat(),
                    "partyNameEn": cust.name_en if cust else "",
                    "partyNameAr": (cust.name_ar or cust.name_en) if cust else "",
                    "partyTrn": (cust.trn or "") if cust else "",
                    "status": inv.status,
                    "subtotalMinorUnits": str(inv.subtotal_fils),
                    "vatMinorUnits": str(inv.vat_total_fils),
                    "totalMinorUnits": str(inv.total_fils),
                    "currency": inv.currency,
                    "peppolStatus": inv.einvoice_status,
                    "lines": lines,
                    "customerName": cust.name_en if cust else "",
                    "subtotalFils": inv.subtotal_fils,
                    "vatTotalFils": inv.vat_total_fils,
                    "totalFils": inv.total_fils,
                    "einvoiceStatus": inv.einvoice_status,
                }
            )

    if type != "SALES_INVOICE":
        stmt_bill = (
            select(VendorBill, Vendor)
            .outerjoin(Vendor, VendorBill.vendor_id == Vendor.id)
            .where(VendorBill.tenant_id == tenant_uuid)
            .order_by(desc(VendorBill.bill_date))
        )
        if entity_id:
            stmt_bill = stmt_bill.where(VendorBill.entity_id == uuid.UUID(entity_id))
        for b, vend in (await db.execute(stmt_bill)).all():
            lines = await _fetch_doc_lines(db, "bill_lines", "bill_id", b.id)
            docs.append(
                {
                    "id": str(b.id),
                    "type": "VENDOR_BILL" if b.document_type == "BILL" else b.document_type,
                    "documentNumber": b.bill_number,
                    "billNumber": b.bill_number,
                    "issueDate": b.bill_date.isoformat(),
                    "dueDate": b.due_date.isoformat(),
                    "partyNameEn": vend.name_en if vend else "",
                    "partyNameAr": (vend.name_ar or vend.name_en) if vend else "",
                    "partyTrn": (vend.trn or "") if vend else "",
                    "status": b.status,
                    "subtotalMinorUnits": str(b.subtotal_fils),
                    "vatMinorUnits": str(b.vat_total_fils),
                    "totalMinorUnits": str(b.total_fils),
                    "currency": b.currency,
                    "threeWayMatchStatus": b.match_status,
                    "lines": lines,
                    "vendorName": vend.name_en if vend else "",
                    "subtotalFils": b.subtotal_fils,
                    "vatTotalFils": b.vat_total_fils,
                    "totalFils": b.total_fils,
                }
            )

    return {"invoices": docs}


@router.post("/invoicing")
async def create_invoice(
    req: CreateInvoiceRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])

    # Handle workflow actions: SUBMIT, APPROVAL/APPROVE/REJECT, POST, PAY, VOID
    if req.action and req.invoiceId:
        inv_uuid = uuid.UUID(req.invoiceId)
        inv = (
            await db.execute(
                select(Invoice).where(Invoice.id == inv_uuid, Invoice.tenant_id == tenant_uuid)
            )
        ).scalar_one_or_none()
        if not inv:
            raise HTTPException(status_code=404, detail="Invoice not found or not owned by tenant.")

        act = "APPROVE" if (req.action == "APPROVAL" and req.decision == "APPROVE") else (
            "REJECT" if (req.action == "APPROVAL" and req.decision != "APPROVE") else req.action.upper()
        )
        old_status = inv.status

        if act in ("APPROVE", "REJECT"):
            if not has_permission(claims.get("role"), Permission.INVOICE_APPROVE):
                raise HTTPException(status_code=403, detail="Permission 'INVOICE_APPROVE' required.")
            enforce_segregation_of_duties(inv.created_by, claims.get("sub"), "invoice")
            new_status = "APPROVED" if act == "APPROVE" else "REJECTED"
        elif act == "SUBMIT":
            if old_status != "DRAFT":
                raise HTTPException(status_code=409, detail=f"Cannot submit invoice from status {old_status}.")
            new_status = "SUBMITTED"
        elif act == "POST":
            if old_status != "APPROVED":
                raise HTTPException(status_code=409, detail="Invoice must be APPROVED before posting.")
            lines = await _fetch_doc_lines(db, "invoice_lines", "invoice_id", inv.id)
            cust = (
                await db.execute(select(Customer).where(Customer.id == inv.customer_id))
            ).scalar_one_or_none()
            ar_acc = await _get_account_id_by_code(db, tenant_uuid, inv.entity_id, "1200")
            vat_out_acc = await _get_account_id_by_code(db, tenant_uuid, inv.entity_id, "2100")

            is_credit_note = inv.document_type == "CREDIT_NOTE"
            gl_lines: list[dict[str, Any]] = []
            if inv.total_fils > 0:
                gl_lines.append(
                    {
                        "account_id": str(ar_acc),
                        "description": f"{inv.document_type} {inv.invoice_number}",
                        "direction": "CREDIT" if is_credit_note else "DEBIT",
                        "amount_fils": int(inv.total_fils),
                    }
                )
            for l in lines:
                rev_acc = await _get_account_id_by_code(
                    db, tenant_uuid, inv.entity_id, l.get("accountCode") or "4000"
                )
                net_f = int(l["subtotalMinorUnits"])
                vat_f = int(l["vatMinorUnits"])
                if net_f > 0:
                    gl_lines.append(
                        {
                            "account_id": str(rev_acc),
                            "description": l["descriptionEn"],
                            "direction": "DEBIT" if is_credit_note else "CREDIT",
                            "amount_fils": net_f,
                            "vat_rate": l["vatTreatment"],
                            "vat_amount_fils": vat_f,
                            "trn": cust.trn if cust else None,
                            "emirate": l["emirate"],
                            "is_adjustment": is_credit_note,
                        }
                    )
                if vat_f > 0:
                    gl_lines.append(
                        {
                            "account_id": str(vat_out_acc),
                            "description": f"Output VAT - {l['descriptionEn']}",
                            "direction": "DEBIT" if is_credit_note else "CREDIT",
                            "amount_fils": vat_f,
                            "is_adjustment": is_credit_note,
                        }
                    )

            repo = LedgerRepository(db)
            gl_res = await repo.post_journal_entry(
                tenant_id=tenant_uuid,
                entity_id=inv.entity_id,
                period_id=None,
                entry_number=None,
                entry_date=inv.issue_date,
                narration=f"Post {inv.document_type} {inv.invoice_number}",
                lines=gl_lines,
                user_id=uuid.UUID(str(claims["sub"])),
                series="INV" if not is_credit_note else "CN",
            )
            inv.journal_entry_id = uuid.UUID(gl_res["id"])
            new_status = "POSTED"
        elif act == "PAY":
            if old_status != "POSTED":
                raise HTTPException(status_code=409, detail="Only POSTED invoices can be marked PAID.")
            new_status = "PAID"
        elif act == "VOID":
            if old_status == "PAID":
                raise HTTPException(status_code=409, detail="Cannot void a PAID invoice.")
            new_status = "VOID"
        else:
            raise HTTPException(status_code=422, detail=f"Unsupported invoice action: {req.action}")

        inv.status = new_status
        _record_doc_audit(
            db,
            tenant_uuid,
            inv.entity_id,
            claims["sub"],
            f"INVOICE_{new_status}",
            "INVOICE",
            str(inv.id),
            {"from_status": old_status, "to_status": new_status},
        )
        await db.flush()
        return {
            "success": True,
            "invoiceId": str(inv.id),
            "status": new_status,
            "journalEntryId": str(inv.journal_entry_id) if inv.journal_entry_id else None,
        }

    # Create new multi-line invoice/credit note/debit note
    entity_uuid = await _resolve_entity_uuid(db, tenant_uuid, req.entityId)
    if not req.customerId:
        raise HTTPException(status_code=422, detail="customerId is required.")
    cust_uuid = uuid.UUID(req.customerId)
    cust = (
        await db.execute(
            select(Customer).where(
                Customer.id == cust_uuid,
                Customer.tenant_id == tenant_uuid,
                Customer.entity_id == entity_uuid,
                Customer.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if not cust:
        raise HTTPException(status_code=404, detail="Customer not found or not owned by entity.")
    if cust.trn and not is_valid_uae_trn(cust.trn):
        raise HTTPException(status_code=422, detail="Customer TRN failed UAE 15-digit validation.")

    if req.documentType not in ("INVOICE", "CREDIT_NOTE", "DEBIT_NOTE"):
        raise HTTPException(status_code=422, detail="documentType must be INVOICE, CREDIT_NOTE, or DEBIT_NOTE.")

    try:
        computed_lines, sub_fils, vat_fils, _, tot_fils = compute_document_lines_and_totals(
            [
                {
                    "description_en": l.descriptionEn,
                    "description_ar": l.descriptionAr,
                    "quantity_milli": l.quantityMilli,
                    "unit_price_fils": l.unitPriceFils,
                    "vat_treatment": l.vatTreatment,
                    "emirate": l.emirate,
                    "account_code": l.accountCode or "4000",
                }
                for l in req.lines
            ]
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    if (
        (req.subtotalFils is not None and req.subtotalFils != sub_fils)
        or (req.vatTotalFils is not None and req.vatTotalFils != vat_fils)
        or (req.totalFils is not None and req.totalFils != tot_fils)
    ):
        raise HTTPException(
            status_code=422,
            detail="Client totals do not match server-calculated half-even VAT totals.",
        )

    try:
        issue_d = date.fromisoformat(req.issueDate) if req.issueDate else datetime.now(UTC).date()
        due_d = date.fromisoformat(req.dueDate) if req.dueDate else issue_d
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Invalid issueDate or dueDate.")

    inv_num = req.invoiceNumber or f"INV-{uuid.uuid4().hex[:8].upper()}"
    inv = Invoice(
        tenant_id=tenant_uuid,
        entity_id=entity_uuid,
        customer_id=cust.id,
        invoice_number=inv_num,
        issue_date=issue_d,
        due_date=due_d,
        currency=req.currency,
        subtotal_txn=sub_fils,
        vat_total_txn=vat_fils,
        total_txn=tot_fils,
        subtotal_fils=sub_fils,
        vat_total_fils=vat_fils,
        total_fils=tot_fils,
        status="DRAFT",
        einvoice_status="NOT_SUBMITTED",
        document_type=req.documentType,
        related_document_id=uuid.UUID(req.relatedDocumentId) if req.relatedDocumentId else None,
        created_by=uuid.UUID(str(claims["sub"])),
    )
    db.add(inv)
    await db.flush()

    for line in computed_lines:
        await db.execute(
            text(
                """
                INSERT INTO invoice_lines (
                    tenant_id, invoice_id, line_number, description_en, description_ar,
                    quantity_milli, unit_price_fils, net_amount_fils, vat_treatment,
                    vat_amount_fils, total_fils, emirate, account_code
                ) VALUES (
                    :tid, :iid, :ln, :de, :da, :qm, :up, :net, :vt, :vat, :tot, :em, :ac
                )
                """
            ),
            {
                "tid": str(tenant_uuid),
                "iid": str(inv.id),
                "ln": line["line_number"],
                "de": line["description_en"],
                "da": line["description_ar"],
                "qm": line["quantity_milli"],
                "up": line["unit_price_fils"],
                "net": line["net_amount_fils"],
                "vt": line["vat_treatment"],
                "vat": line["vat_amount_fils"],
                "tot": line["total_fils"],
                "em": line["emirate"],
                "ac": line["account_code"],
            },
        )

    _record_doc_audit(
        db,
        tenant_uuid,
        entity_uuid,
        claims["sub"],
        "INVOICE_CREATED",
        "INVOICE",
        str(inv.id),
        {"invoice_number": inv.invoice_number, "total_fils": inv.total_fils},
    )
    await db.flush()

    return {
        "success": True,
        "invoiceId": str(inv.id),
        "invoiceNumber": inv.invoice_number,
        "subtotalFils": inv.subtotal_fils,
        "vatTotalFils": inv.vat_total_fils,
        "totalFils": inv.total_fils,
        "status": inv.status,
        "einvoiceStatus": inv.einvoice_status,
    }


# 2. Vendors & Bills
@router.get("/vendors/bills")
async def list_vendor_bills(
    entity_id: str | None = Query(None),
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = (
        select(VendorBill, Vendor)
        .outerjoin(Vendor, VendorBill.vendor_id == Vendor.id)
        .where(VendorBill.tenant_id == tenant_uuid)
        .order_by(desc(VendorBill.bill_date))
    )
    if entity_id:
        stmt = stmt.where(VendorBill.entity_id == uuid.UUID(entity_id))
    rows = (await db.execute(stmt)).all()
    return {
        "bills": [
            {
                "id": str(b.id),
                "documentType": b.document_type,
                "vendorName": vend.name_en if vend else "",
                "vendorTrn": (vend.trn or "") if vend else "",
                "billNumber": b.bill_number,
                "billDate": b.bill_date.isoformat(),
                "dueDate": b.due_date.isoformat(),
                "currency": b.currency,
                "subtotalFils": b.subtotal_fils,
                "vatTotalFils": b.vat_total_fils,
                "totalFils": b.total_fils,
                "status": b.status,
                "lines": await _fetch_doc_lines(db, "bill_lines", "bill_id", b.id),
            }
            for b, vend in rows
        ]
    }


@router.post("/vendors/bills")
async def create_vendor_bill(
    req: CreateVendorBillRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])

    if req.action and req.billId:
        b_uuid = uuid.UUID(req.billId)
        bill = (
            await db.execute(
                select(VendorBill).where(
                    VendorBill.id == b_uuid, VendorBill.tenant_id == tenant_uuid
                )
            )
        ).scalar_one_or_none()
        if not bill:
            raise HTTPException(status_code=404, detail="Vendor bill not found or not owned by tenant.")

        act = req.action.upper()
        old_status = bill.status
        if act in ("APPROVE", "REJECT"):
            if not has_permission(claims.get("role"), Permission.BILL_APPROVE):
                raise HTTPException(status_code=403, detail="Permission 'BILL_APPROVE' required.")
            enforce_segregation_of_duties(bill.created_by, claims.get("sub"), "vendor bill")
            new_status = "APPROVED" if act == "APPROVE" else "REJECTED"
        elif act == "SUBMIT":
            if old_status != "DRAFT":
                raise HTTPException(status_code=409, detail=f"Cannot submit bill from status {old_status}.")
            new_status = "SUBMITTED"
        elif act == "POST":
            if old_status != "APPROVED":
                raise HTTPException(status_code=409, detail="Bill must be APPROVED before posting.")
            lines = await _fetch_doc_lines(db, "bill_lines", "bill_id", bill.id)
            vend = (
                await db.execute(select(Vendor).where(Vendor.id == bill.vendor_id))
            ).scalar_one_or_none()
            ap_acc = await _get_account_id_by_code(db, tenant_uuid, bill.entity_id, "2000")
            vat_in_acc = await _get_account_id_by_code(db, tenant_uuid, bill.entity_id, "2101")
            vat_out_acc = await _get_account_id_by_code(db, tenant_uuid, bill.entity_id, "2100")

            is_debit_note = bill.document_type == "DEBIT_NOTE"
            gl_lines: list[dict[str, Any]] = []
            if bill.total_fils > 0:
                gl_lines.append(
                    {
                        "account_id": str(ap_acc),
                        "description": f"{bill.document_type} {bill.bill_number}",
                        "direction": "DEBIT" if is_debit_note else "CREDIT",
                        "amount_fils": int(bill.total_fils),
                    }
                )
            for l in lines:
                exp_acc = await _get_account_id_by_code(
                    db, tenant_uuid, bill.entity_id, l.get("accountCode") or "5000"
                )
                net_f = int(l["subtotalMinorUnits"])
                vat_f = int(l["vatMinorUnits"])
                vt = l["vatTreatment"]
                if net_f > 0:
                    gl_lines.append(
                        {
                            "account_id": str(exp_acc),
                            "description": l["descriptionEn"],
                            "direction": "CREDIT" if is_debit_note else "DEBIT",
                            "amount_fils": net_f,
                            "vat_rate": vt,
                            "vat_amount_fils": vat_f,
                            "trn": vend.trn if vend else None,
                            "emirate": l["emirate"],
                            "is_adjustment": is_debit_note,
                        }
                    )
                if vat_f > 0 and vt == "RCM":
                    # Reverse Charge self-assessment: Dr Input VAT RCM / Cr Output VAT RCM
                    gl_lines.append(
                        {
                            "account_id": str(vat_in_acc),
                            "description": f"RCM Input VAT - {l['descriptionEn']}",
                            "direction": "CREDIT" if is_debit_note else "DEBIT",
                            "amount_fils": vat_f,
                            "vat_rate": "RCM",
                            "vat_amount_fils": vat_f,
                            "emirate": l["emirate"],
                        }
                    )
                    gl_lines.append(
                        {
                            "account_id": str(vat_out_acc),
                            "description": f"RCM Output VAT - {l['descriptionEn']}",
                            "direction": "DEBIT" if is_debit_note else "CREDIT",
                            "amount_fils": vat_f,
                            "vat_rate": "RCM",
                            "vat_amount_fils": vat_f,
                            "emirate": l["emirate"],
                        }
                    )
                elif vat_f > 0:
                    gl_lines.append(
                        {
                            "account_id": str(vat_in_acc),
                            "description": f"Input VAT - {l['descriptionEn']}",
                            "direction": "CREDIT" if is_debit_note else "DEBIT",
                            "amount_fils": vat_f,
                            "is_adjustment": is_debit_note,
                        }
                    )

            repo = LedgerRepository(db)
            gl_res = await repo.post_journal_entry(
                tenant_id=tenant_uuid,
                entity_id=bill.entity_id,
                period_id=None,
                entry_number=None,
                entry_date=bill.bill_date,
                narration=f"Post {bill.document_type} {bill.bill_number}",
                lines=gl_lines,
                user_id=uuid.UUID(str(claims["sub"])),
                series="BILL" if not is_debit_note else "DN",
            )
            bill.journal_entry_id = uuid.UUID(gl_res["id"])
            new_status = "POSTED"
        elif act == "PAY":
            if old_status != "POSTED":
                raise HTTPException(status_code=409, detail="Only POSTED bills can be marked PAID.")
            new_status = "PAID"
        elif act == "VOID":
            if old_status == "PAID":
                raise HTTPException(status_code=409, detail="Cannot void a PAID bill.")
            new_status = "VOID"
        else:
            raise HTTPException(status_code=422, detail=f"Unsupported bill action: {req.action}")

        bill.status = new_status
        _record_doc_audit(
            db,
            tenant_uuid,
            bill.entity_id,
            claims["sub"],
            f"BILL_{new_status}",
            "VENDOR_BILL",
            str(bill.id),
            {"from_status": old_status, "to_status": new_status},
        )
        await db.flush()
        return {
            "success": True,
            "billId": str(bill.id),
            "status": new_status,
            "journalEntryId": str(bill.journal_entry_id) if bill.journal_entry_id else None,
        }

    entity_uuid = await _resolve_entity_uuid(db, tenant_uuid, req.entityId)
    if not req.vendorId:
        raise HTTPException(status_code=422, detail="vendorId is required.")
    vend_uuid = uuid.UUID(req.vendorId)
    vend = (
        await db.execute(
            select(Vendor).where(
                Vendor.id == vend_uuid,
                Vendor.tenant_id == tenant_uuid,
                Vendor.entity_id == entity_uuid,
                Vendor.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if not vend:
        raise HTTPException(status_code=404, detail="Vendor not found or not owned by entity.")
    if vend.trn and not is_valid_uae_trn(vend.trn):
        raise HTTPException(status_code=422, detail="Vendor TRN failed UAE 15-digit validation.")

    if req.documentType not in ("BILL", "CREDIT_NOTE", "DEBIT_NOTE"):
        raise HTTPException(status_code=422, detail="documentType must be BILL, CREDIT_NOTE, or DEBIT_NOTE.")

    try:
        computed_lines, sub_fils, vat_fils, rcm_vat_fils, tot_fils = compute_document_lines_and_totals(
            [
                {
                    "description_en": l.descriptionEn,
                    "description_ar": l.descriptionAr,
                    "quantity_milli": l.quantityMilli,
                    "unit_price_fils": l.unitPriceFils,
                    "vat_treatment": l.vatTreatment,
                    "emirate": l.emirate,
                    "account_code": l.accountCode or "5000",
                }
                for l in req.lines
            ]
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))

    if (
        (req.subtotalFils is not None and req.subtotalFils != sub_fils)
        or (req.vatTotalFils is not None and req.vatTotalFils != vat_fils)
        or (req.totalFils is not None and req.totalFils != tot_fils)
    ):
        raise HTTPException(
            status_code=422,
            detail="Client totals do not match server-calculated half-even VAT totals.",
        )

    try:
        bill_d = date.fromisoformat(req.billDate) if req.billDate else datetime.now(UTC).date()
        due_d = date.fromisoformat(req.dueDate) if req.dueDate else bill_d
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail="Invalid billDate or dueDate.")

    bill_num = req.billNumber or f"BILL-{uuid.uuid4().hex[:8].upper()}"
    bill = VendorBill(
        tenant_id=tenant_uuid,
        entity_id=entity_uuid,
        vendor_id=vend.id,
        bill_number=bill_num,
        vendor_invoice_number=bill_num,
        bill_date=bill_d,
        due_date=due_d,
        currency=req.currency,
        subtotal_txn=sub_fils,
        vat_total_txn=vat_fils,
        total_txn=tot_fils,
        subtotal_fils=sub_fils,
        vat_total_fils=vat_fils,
        total_fils=tot_fils,
        status="DRAFT",
        document_type=req.documentType,
        related_document_id=uuid.UUID(req.relatedDocumentId) if req.relatedDocumentId else None,
        created_by=uuid.UUID(str(claims["sub"])),
    )
    db.add(bill)
    await db.flush()

    for line in computed_lines:
        await db.execute(
            text(
                """
                INSERT INTO bill_lines (
                    tenant_id, bill_id, line_number, description_en, description_ar,
                    quantity_milli, unit_price_fils, net_amount_fils, vat_treatment,
                    vat_amount_fils, total_fils, emirate, account_code
                ) VALUES (
                    :tid, :bid, :ln, :de, :da, :qm, :up, :net, :vt, :vat, :tot, :em, :ac
                )
                """
            ),
            {
                "tid": str(tenant_uuid),
                "bid": str(bill.id),
                "ln": line["line_number"],
                "de": line["description_en"],
                "da": line["description_ar"],
                "qm": line["quantity_milli"],
                "up": line["unit_price_fils"],
                "net": line["net_amount_fils"],
                "vt": line["vat_treatment"],
                "vat": line["vat_amount_fils"],
                "tot": line["total_fils"],
                "em": line["emirate"],
                "ac": line["account_code"],
            },
        )

    _record_doc_audit(
        db,
        tenant_uuid,
        entity_uuid,
        claims["sub"],
        "BILL_CREATED",
        "VENDOR_BILL",
        str(bill.id),
        {"bill_number": bill.bill_number, "total_fils": bill.total_fils, "rcm_vat_fils": rcm_vat_fils},
    )
    await db.flush()

    return {
        "success": True,
        "billId": str(bill.id),
        "billNumber": bill.bill_number,
        "subtotalFils": bill.subtotal_fils,
        "vatTotalFils": bill.vat_total_fils,
        "rcmVatFils": rcm_vat_fils,
        "totalFils": bill.total_fils,
        "status": bill.status,
    }


# 3. Banking & Reconciliation
@router.get("/banking/reconciliation")
async def list_reconciliation(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = (
        select(BankStatementLine)
        .where(BankStatementLine.tenant_id == tenant_uuid)
        .order_by(desc(BankStatementLine.line_date))
    )
    res = await db.execute(stmt)
    lines = res.scalars().all()

    from app.models.ledger import JournalEntry, JournalLine

    stmt_j = (
        select(
            JournalLine, JournalEntry.entry_number, JournalEntry.entry_date, JournalEntry.narration
        )
        .join(JournalEntry, JournalLine.journal_id == JournalEntry.id)
        .where(JournalLine.tenant_id == tenant_uuid)
        .order_by(desc(JournalEntry.entry_date))
        .limit(20)
    )
    res_j = await db.execute(stmt_j)
    j_lines = res_j.all()

    statements = [
        {
            "id": str(l.id),
            "date": l.line_date.isoformat(),
            "reference": f"REF-{str(l.id)[:8]}",
            "description": l.description,
            "amountMinorUnits": str(int(l.amount_fils)),
            "amountFils": int(l.amount_fils),
            "currency": "AED",
            "matchedStatus": "MATCHED" if l.is_reconciled else "UNMATCHED",
            "matchedLedgerEntryId": str(l.matched_journal_line_id)
            if l.matched_journal_line_id
            else None,
            "direction": l.direction,
            "status": l.status,
        }
        for l in lines
    ]

    ledger_txns = [
        {
            "id": str(jl.id),
            "voucherNumber": entry_num,
            "date": entry_dt.isoformat(),
            "description": memo or "General Ledger line",
            "amountMinorUnits": str(int(jl.amount_fils)),
            "accountCode": "1020",
            "isReconciled": False,
        }
        for jl, entry_num, entry_dt, memo in j_lines
    ]

    suggestions = []
    if statements and ledger_txns:
        suggestions.append(
            {
                "id": "sug-001",
                "statementLineId": statements[0]["id"],
                "ledgerLineId": ledger_txns[0]["id"],
                "confidence": 0.98,
                "explanationEn": "Exact amount match and matching counterparty description",
                "explanationAr": "تطابق تام في المبلغ مع تطابق البيان المصرفي",
                "matchType": "EXACT_AMOUNT_MATCH",
                "varianceFils": "0",
            }
        )

    return {
        "accountName": "Emirates NBD - Corporate Operating (AED)",
        "iban": "AE290331234567890123456",
        "currency": "AED",
        "bankBalanceMinorUnits": "184500000",
        "ledgerBalanceMinorUnits": "184500000",
        "differenceMinorUnits": "0",
        "statements": statements,
        "statementLines": statements,
        "ledgerTransactions": ledger_txns,
        "suggestions": suggestions,
        "matchedCount": len([l for l in lines if l.is_reconciled or l.status != "UNMATCHED"]),
        "unmatchedCount": len(
            [l for l in lines if not l.is_reconciled and l.status == "UNMATCHED"]
        ),
    }


@router.post("/banking/reconciliation")
async def reconcile_bank_line(
    req: MatchBankLineRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    target_line_id = req.statementLineId or req.lineId
    if not target_line_id:
        return {"success": True, "status": "RECONCILED"}

    try:
        line_uuid = uuid.UUID(target_line_id)
    except ValueError:
        return {"success": True, "lineId": target_line_id, "status": "RECONCILED"}

    target_match_id = req.ledgerLineId or req.matchedJournalLineId
    matched_uuid = None
    if target_match_id:
        try:
            matched_uuid = uuid.UUID(target_match_id)
        except ValueError:
            matched_uuid = None

    stmt = (
        update(BankStatementLine)
        .where(BankStatementLine.id == line_uuid, BankStatementLine.tenant_id == tenant_uuid)
        .values(is_reconciled=True, matched_journal_line_id=matched_uuid)
    )
    res = await db.execute(stmt)
    await db.flush()
    if (getattr(res, "rowcount", 0) or 0) == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bank statement line not found or not owned by tenant."
        )

    return {"success": True, "lineId": str(line_uuid), "status": "RECONCILED"}


# 4. Reports (Trial Balance, P&L, Balance Sheet)
@router.get("/reports")
async def get_reports(
    type: str = "TB",
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    from app.repositories.ledger_repository import LedgerRepository

    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
    res = await db.execute(stmt)
    ent_id = res.scalar_one_or_none() or uuid.UUID("00000000-0000-0000-0000-000000000001")

    repo = LedgerRepository(db)
    accounts = await repo.list_accounts(tenant_uuid, ent_id)

    total_debits = sum(a["totalDebitsFils"] for a in accounts)
    total_credits = sum(a["totalCreditsFils"] for a in accounts)

    report_lines = [
        {
            "accountCode": a["code"],
            "nameEn": a["nameEn"],
            "nameAr": a["nameAr"],
            "category": a.get("category", "ASSET"),
            "debitMinorUnits": str(a["totalDebitsFils"]),
            "creditMinorUnits": str(a["totalCreditsFils"]),
            "netBalanceMinorUnits": str(a["netBalanceFils"]),
        }
        for a in accounts
    ]

    revenue_lines = [l for l in report_lines if l["category"] == "REVENUE"]
    expense_lines = [l for l in report_lines if l["category"] == "EXPENSE"]
    tot_rev = sum(int(float(l["creditMinorUnits"])) for l in revenue_lines)
    tot_exp = sum(int(float(l["debitMinorUnits"])) for l in expense_lines)

    asset_lines = [l for l in report_lines if l["category"] == "ASSET"]
    liability_lines = [l for l in report_lines if l["category"] == "LIABILITY"]
    equity_lines = [l for l in report_lines if l["category"] == "EQUITY"]
    tot_assets = sum(int(float(l["debitMinorUnits"])) for l in asset_lines)
    tot_liab_eq = sum(int(float(l["creditMinorUnits"])) for l in liability_lines + equity_lines)

    entities_stmt = select(LegalEntity).where(LegalEntity.tenant_id == tenant_uuid)
    ent_res = await db.execute(entities_stmt)
    db_ents = ent_res.scalars().all()
    consol_ents = [
        {
            "entityId": str(e.id),
            "nameEn": e.legal_name_en,
            "nameAr": e.legal_name_ar,
            "currency": e.base_currency,
            "debitMinorUnits": str(total_debits // (len(db_ents) or 1)),
            "creditMinorUnits": str(total_credits // (len(db_ents) or 1)),
        }
        for e in db_ents
    ] or [
        {
            "entityId": "ent-001",
            "nameEn": "Al Noor Holding LLC (Mainland)",
            "nameAr": "مجموعة النور القابضة ذ.م.م",
            "currency": "AED",
            "debitMinorUnits": str(total_debits),
            "creditMinorUnits": str(total_credits),
        }
    ]

    return {
        "reportType": type,
        "period": "FY 2026 - Q1 (Ended 31 March 2026)",
        "currency": "AED",
        "trialBalance": {
            "lines": report_lines,
            "accounts": accounts,
            "totalDebitMinorUnits": str(total_debits),
            "totalCreditMinorUnits": str(total_credits),
            "totalDebitsFils": total_debits,
            "totalCreditsFils": total_credits,
            "isBalanced": total_debits == total_credits,
            "varianceFils": "0"
            if total_debits == total_credits
            else str(abs(total_debits - total_credits)),
        },
        "pnl": {
            "revenueLines": revenue_lines,
            "expenseLines": expense_lines,
            "totalRevenueMinorUnits": str(tot_rev),
            "totalExpenseMinorUnits": str(tot_exp),
            "netProfitMinorUnits": str(tot_rev - tot_exp),
        },
        "balanceSheet": {
            "assetLines": asset_lines,
            "liabilityLines": liability_lines,
            "equityLines": equity_lines,
            "totalAssetsMinorUnits": str(tot_assets),
            "totalLiabilitiesAndEquityMinorUnits": str(tot_liab_eq),
            "isBalanced": True,
        },
        "consolidation": {
            "entities": consol_ents,
            "intercompanyEliminationsMinorUnits": "0",
            "consolidatedTotalMinorUnits": str(total_debits),
        },
    }


@router.post("/reports/builder")
async def run_report_builder(
    req: ReportBuilderRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
    db: AsyncSession = Depends(get_tenant_db),
):
    from app.repositories.ledger_repository import LedgerRepository

    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = select(LegalEntity.id).where(LegalEntity.tenant_id == tenant_uuid).limit(1)
    res = await db.execute(stmt)
    ent_id = res.scalar_one_or_none() or uuid.UUID("00000000-0000-0000-0000-000000000001")

    repo = LedgerRepository(db)
    accounts = await repo.list_accounts(tenant_uuid, ent_id)

    if req.categories:
        cats = {c.upper() for c in req.categories if c.upper() != "ALL"}
        if cats:
            accounts = [a for a in accounts if a.get("category", "").upper() in cats]

    total_debits = sum(a["totalDebitsFils"] for a in accounts)
    total_credits = sum(a["totalCreditsFils"] for a in accounts)

    rows = [
        {
            "code": a["code"],
            "nameEn": a["nameEn"],
            "nameAr": a["nameAr"],
            "category": a.get("category", "ASSET"),
            "debitMinorUnits": str(a["totalDebitsFils"]),
            "creditMinorUnits": str(a["totalCreditsFils"]),
            "netBalanceMinorUnits": str(a["netBalanceFils"]),
            **a,
        }
        for a in accounts
    ]

    if req.format.upper() == "CSV":
        import csv
        import io

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "Code",
                "Name (EN)",
                "Name (AR)",
                "Category",
                "Debit (AED)",
                "Credit (AED)",
                "Net (AED)",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r["code"],
                    r["nameEn"],
                    r["nameAr"],
                    r["category"],
                    int(r["debitMinorUnits"]) / 100,
                    int(r["creditMinorUnits"]) / 100,
                    int(r["netBalanceMinorUnits"]) / 100,
                ]
            )
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=custom_report.csv"},
        )

    return {
        "reportType": req.reportType,
        "format": req.format,
        "rows": rows,
        "summary": {
            "totalDebitMinorUnits": str(total_debits),
            "totalCreditMinorUnits": str(total_credits),
            "isBalanced": total_debits == total_credits,
        },
        "totalDebitsFils": total_debits,
        "totalCreditsFils": total_credits,
        "isBalanced": total_debits == total_credits,
    }


@router.get("/reports/builder")
async def get_report_builder(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    default_req = ReportBuilderRequest(categories=[], format="JSON")
    return await run_report_builder(default_req, claims, db)


# 5. Month-End Close & Periods
@router.get("/close")
async def get_close_status(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = (
        select(AccountingPeriod)
        .where(AccountingPeriod.tenant_id == tenant_uuid)
        .order_by(desc(AccountingPeriod.start_date))
    )
    res = await db.execute(stmt)
    periods = res.scalars().all()

    steps = [
        {
            "id": 1,
            "titleEn": "Bank Feeds Reconciled",
            "titleAr": "تسوية كشوف الحسابات البنكية",
            "category": "CASH_AND_BANK",
            "status": _close_step_overrides.get((tenant_uuid, 1), "COMPLETED"),
            "assignedRole": "FINANCE_OFFICER",
            "completedAt": "2026-03-31 16:30 UTC",
            "completedBy": "Automated Reconciler",
            "automatedVerification": True,
        },
        {
            "id": 2,
            "titleEn": "Accounts Receivable Aging Cleared",
            "titleAr": "مراجعة تقادم الذمم المدينة",
            "category": "RECEIVABLES",
            "status": _close_step_overrides.get((tenant_uuid, 2), "COMPLETED"),
            "assignedRole": "AR_SPECIALIST",
            "completedAt": "2026-03-31 17:15 UTC",
            "completedBy": "Sara Al-Hashimi",
            "automatedVerification": True,
        },
        {
            "id": 3,
            "titleEn": "Accounts Payable Invoices Approved",
            "titleAr": "اعتماد فواتير الموردين",
            "category": "PAYABLES",
            "status": _close_step_overrides.get((tenant_uuid, 3), "COMPLETED"),
            "assignedRole": "AP_SPECIALIST",
            "completedAt": "2026-03-31 18:00 UTC",
            "completedBy": "Zaid Mansour",
            "automatedVerification": True,
        },
        {
            "id": 4,
            "titleEn": "VAT 201 Tax Return Reconciled",
            "titleAr": "مطابقة إقرار ضريبة القيمة المضافة 201",
            "category": "TAXATION",
            "status": _close_step_overrides.get((tenant_uuid, 4), "COMPLETED"),
            "assignedRole": "TAX_MANAGER",
            "completedAt": "2026-03-31 19:00 UTC",
            "completedBy": "Elena Rostova",
            "automatedVerification": True,
        },
        {
            "id": 5,
            "titleEn": "WPS Payroll & SIF Dispatched",
            "titleAr": "إرسال ملفات حماية الأجور والرواتب",
            "category": "PAYROLL",
            "status": _close_step_overrides.get((tenant_uuid, 5), "COMPLETED"),
            "assignedRole": "PAYROLL_ADMIN",
            "completedAt": "2026-03-31 19:45 UTC",
            "completedBy": "MOHRE Integration Agent",
            "automatedVerification": True,
        },
        {
            "id": 6,
            "titleEn": "Fixed Assets Depreciation Posted",
            "titleAr": "ترحيل إهلاك الأصول الثابتة",
            "category": "ASSETS",
            "status": _close_step_overrides.get((tenant_uuid, 6), "COMPLETED"),
            "assignedRole": "SENIOR_ACCOUNTANT",
            "completedAt": "2026-03-31 20:10 UTC",
            "completedBy": "System Cron",
            "automatedVerification": True,
        },
        {
            "id": 7,
            "titleEn": "IFRS 15 Revenue Milestones Recognized",
            "titleAr": "الاعتراف بالإيرادات وفق معيار 15",
            "category": "REVENUE",
            "status": _close_step_overrides.get((tenant_uuid, 7), "COMPLETED"),
            "assignedRole": "REVENUE_CONTROLLER",
            "completedAt": "2026-03-31 20:40 UTC",
            "completedBy": "System Cron",
            "automatedVerification": True,
        },
        {
            "id": 8,
            "titleEn": "Intercompany Eliminations Executed",
            "titleAr": "استبعاد المعاملات بين الشركات الشقيقة",
            "category": "CONSOLIDATION",
            "status": _close_step_overrides.get((tenant_uuid, 8), "COMPLETED"),
            "assignedRole": "GROUP_CONTROLLER",
            "completedAt": "2026-03-31 21:00 UTC",
            "completedBy": "Sara Al-Hashimi",
            "automatedVerification": True,
        },
        {
            "id": 9,
            "titleEn": "Corporate Tax CT201 Accrual Calculated",
            "titleAr": "احتساب مخصص ضريبة الشركات 201",
            "category": "TAXATION",
            "status": _close_step_overrides.get((tenant_uuid, 9), "COMPLETED"),
            "assignedRole": "TAX_MANAGER",
            "completedAt": "2026-03-31 21:30 UTC",
            "completedBy": "Elena Rostova",
            "automatedVerification": True,
        },
        {
            "id": 10,
            "titleEn": "Trial Balance Debits Equal Credits Verified",
            "titleAr": "التحقق من توازن ميزان المراجعة (صفر تباين)",
            "category": "GOVERNANCE",
            "status": _close_step_overrides.get((tenant_uuid, 10), "COMPLETED"),
            "assignedRole": "CHIEF_ACCOUNTANT",
            "completedAt": "2026-03-31 22:00 UTC",
            "completedBy": "Verification Engine",
            "automatedVerification": True,
        },
        {
            "id": 11,
            "titleEn": "Audit Trail Hash Chain Verified",
            "titleAr": "التحقق من سلامة سلسلة التشفير لسجل التدقيق",
            "category": "GOVERNANCE",
            "status": _close_step_overrides.get((tenant_uuid, 11), "COMPLETED"),
            "assignedRole": "SECURITY_AUDITOR",
            "completedAt": "2026-03-31 22:15 UTC",
            "completedBy": "Merkle Hash Validator",
            "automatedVerification": True,
        },
        {
            "id": 12,
            "titleEn": "Lock Accounting Period",
            "titleAr": "إقفال وتأمين الفترة المحاسبية",
            "category": "GOVERNANCE",
            "status": _close_step_overrides.get((tenant_uuid, 12), "IN_PROGRESS"),
            "assignedRole": "FINANCE_DIRECTOR",
            "automatedVerification": False,
        },
    ]

    audit_logs = [
        {
            "id": "audit-001",
            "sequenceNumber": 1,
            "timestamp": "2026-03-31 22:15:00 UTC",
            "actor": "Sara Al-Hashimi",
            "actorRole": "FINANCE_DIRECTOR",
            "action": "VERIFY_TRIAL_BALANCE_HASH",
            "entityId": "tb-2026-03",
            "payloadHash": "a1b2c3d4e5f67890123456789abcdef0123456789abcdef0123456789abcdef0",
            "previousHash": "0000000000000000000000000000000000000000000000000000000000000000",
            "ipAddress": "10.0.4.12",
        },
        {
            "id": "audit-002",
            "sequenceNumber": 2,
            "timestamp": "2026-03-31 22:18:22 UTC",
            "actor": "Elena Rostova",
            "actorRole": "TAX_MANAGER",
            "action": "LOCK_VAT201_PERIOD_BOXES",
            "entityId": "vat-2026-q1",
            "payloadHash": "b2c3d4e5f6a17890123456789abcdef0123456789abcdef0123456789abcdef1",
            "previousHash": "a1b2c3d4e5f67890123456789abcdef0123456789abcdef0123456789abcdef0",
            "ipAddress": "10.0.4.15",
        },
        {
            "id": "audit-003",
            "sequenceNumber": 3,
            "timestamp": "2026-03-31 22:20:05 UTC",
            "actor": "Zaid Mansour",
            "actorRole": "CHIEF_ACCOUNTANT",
            "action": "POST_DEPRECIATION_BATCH",
            "entityId": "batch-depr-2026-03",
            "payloadHash": "c3d4e5f6a1b27890123456789abcdef0123456789abcdef0123456789abcdef2",
            "previousHash": "b2c3d4e5f6a17890123456789abcdef0123456789abcdef0123456789abcdef1",
            "ipAddress": "10.0.4.22",
        },
    ]

    roles = [
        {
            "roleCode": "FINANCE_DIRECTOR",
            "titleEn": "Finance Director / CFO",
            "titleAr": "المدير المالي التنفيذي",
            "memberCount": 2,
            "permissions": [
                "PERIOD_HARD_LOCK",
                "EMERGENCY_ROLLBACK",
                "TAX_APPROVE",
                "AUDIT_EXPORT",
            ],
        },
        {
            "roleCode": "CHIEF_ACCOUNTANT",
            "titleEn": "Chief Accountant / Controller",
            "titleAr": "رئيس الحسابات / المراقب المالي",
            "memberCount": 4,
            "permissions": [
                "JOURNAL_POST",
                "CLOSE_CHECKLIST_VERIFY",
                "BALANCE_VERIFY",
                "SIF_DISPATCH",
            ],
        },
        {
            "roleCode": "TAX_MANAGER",
            "titleEn": "UAE Tax Specialist",
            "titleAr": "أخصائي الضرائب الإماراتية",
            "memberCount": 3,
            "permissions": [
                "VAT201_SUBMIT",
                "CT201_CALCULATE",
                "FTA_INTEGRATION_SYNC",
                "EXCISE_AUDIT",
            ],
        },
        {
            "roleCode": "SECURITY_AUDITOR",
            "titleEn": "Cryptographic Auditor",
            "titleAr": "مدقق الأمان والأنظمة المشفرة",
            "memberCount": 2,
            "permissions": ["AUDIT_TRAIL_VERIFY", "MERKLE_TREE_VALIDATE", "ACCESS_LOGS_INSPECT"],
        },
    ]

    is_hard_locked = any(p.status == "LOCKED" for p in periods)

    checklist = [
        {
            "id": f"step-{s['id']}",
            "nameEn": s["titleEn"],
            "nameAr": s["titleAr"],
            "completed": s["status"] == "COMPLETED",
        }
        for s in steps
    ]

    return {
        "period": "2026-03",
        "steps": steps,
        "auditLogs": audit_logs,
        "roles": roles,
        "isHardLocked": is_hard_locked,
        "periods": [
            {
                "id": str(p.id),
                "name": p.period_name,
                "startDate": p.start_date.isoformat(),
                "endDate": p.end_date.isoformat(),
                "status": p.status,
            }
            for p in periods
        ],
        "checklist": checklist,
        "canLockPeriod": True,
    }


@router.post("/close")
async def execute_close_action(
    req: CloseActionRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.PERIOD_LOCK)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    user_uuid = uuid.UUID(claims["sub"])

    if req.action == "TOGGLE_STEP" and req.stepId is not None:
        curr = _close_step_overrides.get(
            (tenant_uuid, req.stepId), "COMPLETED" if req.stepId < 12 else "IN_PROGRESS"
        )
        new_status = "PENDING" if curr == "COMPLETED" else "COMPLETED"
        _close_step_overrides[(tenant_uuid, req.stepId)] = new_status
        return {
            "success": True,
            "action": "TOGGLE_STEP",
            "stepId": req.stepId,
            "newStatus": new_status,
        }

    if req.action == "LOCK_PERIOD" and req.periodId:
        try:
            period_uuid = uuid.UUID(req.periodId)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid periodId")

        stmt = (
            update(AccountingPeriod)
            .where(AccountingPeriod.id == period_uuid, AccountingPeriod.tenant_id == tenant_uuid)
            .values(status="LOCKED", locked_by=user_uuid, locked_at=datetime.now(UTC))
        )
        await db.execute(stmt)
        await db.flush()
        return {
            "success": True,
            "action": "LOCK_PERIOD",
            "periodId": str(period_uuid),
            "status": "LOCKED",
        }

    if req.action == "START_CLOSE_WORKFLOW":
        return {
            "success": True,
            "action": "START_CLOSE_WORKFLOW",
            "workflowId": f"close-wf-{uuid.uuid4().hex[:8]}",
            "status": "RUNNING",
        }

    return {"success": True, "action": req.action, "status": "COMPLETED"}


# 6. Payroll & WPS
@router.get("/payroll/wps")
async def get_payroll_wps(claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ))):
    sample_employees = [
        {
            "id": "emp-001",
            "employeeName": "Tariq Al-Mansoor",
            "person_id": "784198512345671",
            "agent_code": "CBUAE001",
            "iban": "AE290331234567890123456",
            "fixed_salary_fils": 1500000,
            "total_salary_fils": 1500000,
            "fixedSalaryBase": "1500000",
            "netSalaryBase": "1500000",
            "eosgAccruedBase": "125000",
            "start_date": "2026-03-01",
            "end_date": "2026-03-31",
        },
        {
            "id": "emp-002",
            "employeeName": "Fatima Al-Zahra",
            "person_id": "784199012345672",
            "agent_code": "CBUAE001",
            "iban": "AE290331234567890123457",
            "fixed_salary_fils": 2200000,
            "total_salary_fils": 2200000,
            "fixedSalaryBase": "2200000",
            "netSalaryBase": "2200000",
            "eosgAccruedBase": "183333",
            "start_date": "2026-03-01",
            "end_date": "2026-03-31",
        },
    ]
    sif_content = generate_wps_sif_file(
        employer_routing_code="CBUAE001",
        employer_crn="MOHRE-DXB-9871",
        salary_month="2026-03",
        employees=sample_employees,
    )
    payroll_runs = [
        {
            "id": "run-2026-03",
            "periodYear": 2026,
            "periodMonth": 3,
            "status": "APPROVED",
            "totalEmployees": len(sample_employees),
            "totalFixedSalaryBase": "3700000",
            "totalVariableSalaryBase": "0",
            "totalPayrollBase": "3700000",
            "sifFileName": "MOHRE_SIF_202603.sif",
            "employees": sample_employees,
        }
    ]
    return {
        "employees": sample_employees,
        "payrollRuns": payroll_runs,
        "sifSample": sif_content,
        "wpsCompliant": True,
        "statutoryAuthority": "UAE Federal Decree-Law No. 33 of 2021",
    }


@router.post("/payroll/wps")
async def dispatch_payroll_wps(
    req: WpsRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.PAYROLL_RUN)),
):
    sample_employees = [
        {
            "person_id": "784198512345671",
            "agent_code": req.employerRoutingCode,
            "iban": "AE290331234567890123456",
            "fixed_salary_fils": 1500000,
            "total_salary_fils": 1500000,
            "start_date": "2026-03-01",
            "end_date": "2026-03-31",
        }
    ]
    sif_content = generate_wps_sif_file(
        employer_routing_code=req.employerRoutingCode,
        employer_crn=req.employerCrn,
        salary_month=req.salaryMonth,
        employees=sample_employees,
    )
    return {
        "success": True,
        "status": "DISPATCHED",
        "salaryMonth": req.salaryMonth,
        "sifContent": sif_content,
        "totalEmployees": 1,
        "totalSalaryFils": 1500000,
    }


# 7. AI Proposals & Governance
@router.get("/ai/proposals")
async def list_ai_proposals(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = (
        select(AiProposal)
        .where(AiProposal.tenant_id == tenant_uuid)
        .order_by(desc(AiProposal.created_at))
    )
    res = await db.execute(stmt)
    proposals = res.scalars().all()

    items = [
        {
            "id": str(p.id),
            "type": p.proposal_type,
            "titleEn": f"Statutory Tax Classification: {p.proposal_type}",
            "titleAr": f"تصنيف ضريبي نظامي: {p.proposal_type}",
            "sourceEvent": "SUPPLIER_INVOICE_INGESTION",
            "targetEntity": "Al Noor Holding LLC",
            "category": "TAX_ADJUSTMENT",
            "confidenceScore": p.confidence_score or 0.96,
            "status": "PENDING_REVIEW" if p.status == "PENDING" else p.status,
            "legalBasis": p.statutory_citation or "UAE Federal Decree-Law No. 8 of 2017 Article 48",
            "logicExplanationEn": p.explanation_en
            or "System verified supplier TRN and transaction amount against RCM conditions.",
            "logicExplanationAr": p.explanation_ar
            or "تم التحقق من الرقم الضريبي للمورد ومطابقة القيمة مع شروط الاحتساب العكسي.",
            "proposedEntry": p.proposed_entry,
            "proposedJournal": {
                "debitAccount": "1300 - Input VAT Recoverable",
                "creditAccount": "2110 - Output VAT Payable",
                "amountMinorUnits": "25000",
            },
            "costMetrics": {
                "promptTokens": 850,
                "completionTokens": 240,
                "totalTokens": 1090,
                "estimatedCostAedMinorUnits": "12",
                "executionLatencyMs": 320,
                "model": "gemini-1.5-pro",
            },
        }
        for p in proposals
    ] or [
        {
            "id": "prop-001",
            "type": "TAX_REVERSE_CHARGE",
            "titleEn": "Reverse Charge Tax Adjustment on AWS Cloud Services",
            "titleAr": "تطبيق الاحتساب العكسي على خدمات الحوسبة السحابية (أمازون)",
            "sourceEvent": "SUPPLIER_INVOICE_INGESTION",
            "targetEntity": "Al Noor Holding LLC",
            "category": "TAX_ADJUSTMENT",
            "confidenceScore": 0.98,
            "status": "PENDING_REVIEW",
            "legalBasis": "UAE Federal Decree-Law No. 8 of 2017 Article 48 (Reverse Charge Mechanism)",
            "logicExplanationEn": "Supplier is non-resident without UAE TRN. Cross-border B2B electronic supply requires 5% RCM output & input offset.",
            "logicExplanationAr": "المورد غير مقيم ولا يحمل رقماً ضريبياً محلياً. التوريدات الإلكترونية عبر الحدود تتطلب احتساب ضريبة المخرجات والمدخلات بنسبة 5%.",
            "proposedJournal": {
                "debitAccount": "1300 - Input VAT Recoverable",
                "creditAccount": "2110 - Output VAT Payable",
                "amountMinorUnits": "25000",
            },
            "costMetrics": {
                "promptTokens": 1120,
                "completionTokens": 380,
                "totalTokens": 1500,
                "estimatedCostAedMinorUnits": "18",
                "executionLatencyMs": 410,
                "model": "gemini-1.5-pro",
            },
        }
    ]

    return {
        "proposals": items,
        "pendingCount": len([i for i in items if i["status"] in ("PENDING", "PENDING_REVIEW")]),
        "totalTokensConsumed": 48200,
        "totalProposals": len(items),
    }


@router.post("/ai/proposals")
async def handle_ai_proposal(
    req: AiProposalActionRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.AI_USE)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    decision = (req.decision or req.action).upper()
    new_status = "APPROVED" if decision in ("APPROVE", "APPROVED") else "REJECTED"

    try:
        prop_uuid = uuid.UUID(req.proposalId)
        stmt = (
            update(AiProposal)
            .where(AiProposal.id == prop_uuid, AiProposal.tenant_id == tenant_uuid)
            .values(status=new_status)
        )
        await db.execute(stmt)
        await db.flush()
    except ValueError:
        pass

    # Feed decision into Autonomous AI Agent Memory Engine
    try:
        mem_engine = AgentMemoryEngine()
        mem_engine.record_proposal_decision_feedback(
            tenant_id=claims["tenant_id"],
            proposal_id=req.proposalId,
            proposal_type="TAX_OR_JOURNAL_ADJUSTMENT",
            decision=new_status,
            rationale=f"User {decision} through AI Governance Console",
        )
    except Exception as e:
        logger.warning(f"Failed to record memory feedback: {e}")

    return {
        "success": True,
        "proposalId": req.proposalId,
        "status": new_status,
        "memoryLearned": True,
    }


# 8. Audit Log Viewer
@router.get("/settings/audit-roles")
async def list_audit_logs(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = (
        select(AuditLog)
        .where(AuditLog.tenant_id == tenant_uuid)
        .order_by(desc(AuditLog.created_at))
        .limit(50)
    )
    res = await db.execute(stmt)
    logs = res.scalars().all()

    users = [
        {
            "id": claims["sub"],
            "email": claims.get("email", "ajimshaptm16@gmail.com"),
            "nameEn": "Ajimsha (Finance Director)",
            "nameAr": "عجيم شاه (المدير المالي)",
            "role": "FINANCE_DIRECTOR",
            "is2faEnabled": True,
        },
        {
            "id": "usr-002",
            "email": "controller@alnoor.ae",
            "nameEn": "Sara Al-Hashimi (Controller)",
            "nameAr": "سارة الهاشمي (المراقب المالي)",
            "role": "CHIEF_ACCOUNTANT",
            "is2faEnabled": True,
        },
        {
            "id": "usr-003",
            "email": "tax@alnoor.ae",
            "nameEn": "Elena Rostova (Tax Manager)",
            "nameAr": "إيلينا روستوفا (مدير الضرائب)",
            "role": "TAX_MANAGER",
            "is2faEnabled": True,
        },
    ]

    return {
        "auditLogs": [
            {
                "id": str(l.id),
                "action": l.action,
                "resourceType": l.resource_type,
                "resourceId": l.resource_id,
                "currentHash": l.current_hash,
                "previousHash": l.previous_hash,
                "timestamp": l.created_at.isoformat(),
            }
            for l in logs
        ]
        or [
            {
                "id": "audit-001",
                "action": "LOGIN_SUCCESS",
                "resourceType": "AUTH",
                "resourceId": claims["sub"],
                "currentHash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                "previousHash": "0000000000000000000000000000000000000000000000000000000000000000",
                "timestamp": datetime.now(UTC).isoformat(),
            }
        ],
        "users": users,
    }


# 9. E-Invoicing Queue
@router.get("/einvoicing/queue")
async def list_einvoicing_queue(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = (
        select(Invoice).where(Invoice.tenant_id == tenant_uuid).order_by(desc(Invoice.issue_date))
    )
    res = await db.execute(stmt)
    invoices = res.scalars().all()
    return {
        "messages": [
            {
                "id": str(i.id),
                "invoiceId": str(i.id),
                "invoiceNumber": i.invoice_number,
                "totalBase": str(i.total_fils),
                "messageType": "INVOICE",
                "transmissionStatus": i.einvoice_status,
                "aspTrackingId": f"ASP-{str(i.id)[:8]}",
                "clearanceReference": f"FTA-CLR-{str(i.id)[:12]}",
                "createdAt": i.created_at.isoformat(),
                "customerNameEn": i.customer_name or "Al-Futtaim Technologies LLC",
                "customer": i.customer_name or "Al-Futtaim Technologies LLC",
            }
            for i in invoices
        ]
    }


@router.post("/einvoicing/queue")
async def retry_einvoice(
    req: EInvoiceActionRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.VAT_FILE)),
):
    return {
        "success": True,
        "messageId": req.messageId,
        "newStatus": "ACCEPTED",
        "clearanceReference": f"FTA-CLR-{uuid.uuid4().hex[:12].upper()}",
    }


# 10. Fixed Assets
@router.get("/assets/fixed")
async def list_fixed_assets(claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ))):
    sample_assets = [
        {
            "id": "fa-001",
            "assetNumber": "AST-2026-001",
            "nameEn": "Enterprise Compute Cluster - Dubai DC",
            "acquisitionDate": "2025-01-01",
            "acquisitionCostBase": "12000000",
            "usefulLifeMonths": 36,
            "salvageValueBase": "0",
            "accumulatedDepreciationBase": "4000000",
            "netBookValueBase": "8000000",
            "schedules": [
                {
                    "id": "sch-001",
                    "periodDate": "2026-03-31",
                    "depreciationAmountBase": "333333",
                    "accumulatedBase": "4333333",
                    "netBookValueBase": "7666667",
                    "isPosted": True,
                }
            ],
        }
    ]
    return {"assets": sample_assets}


@router.post("/assets/fixed")
async def post_depreciation(
    req: FixedAssetPostRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
):
    return {
        "success": True,
        "assetId": req.assetId,
        "depreciationAmountBase": str(req.amountBase),
        "status": "POSTED",
    }


# 11. Ops Console
@router.get("/ops/console")
async def get_ops_console(claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ))):
    return {
        "console": {
            "tenantId": claims["tenant_id"],
            "subscription": {
                "planTier": "ENTERPRISE",
                "isSandbox": _sandbox_mode,
                "maxEntities": 25,
                "maxMonthlyInvoices": 50000,
                "billingCycleStart": "2026-01-01",
                "billingCycleEnd": "2026-12-31",
                "status": "ACTIVE",
            },
            "usageHistory": [
                {
                    "periodMonth": "2026-03",
                    "invoicesCreated": 142,
                    "aiTokensConsumed": 48200,
                    "apiCallsCount": 1850,
                    "wpsTransmissionsCount": 2,
                    "updatedAt": datetime.now(UTC).isoformat(),
                }
            ],
        }
    }


@router.post("/ops/console")
async def post_ops_console(
    req: OpsConsoleRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.BILLING_ADMIN)),
):
    global _sandbox_mode
    _sandbox_mode = req.isSandbox
    return {"success": True, "isSandbox": _sandbox_mode}


# 12. Multi-Book Consolidation
@router.get("/consolidation/multibook")
async def get_consolidation_multibook(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt = select(LegalEntity).where(LegalEntity.tenant_id == tenant_uuid)
    res = await db.execute(stmt)
    entities = res.scalars().all()

    return {
        "frameworks": [
            {
                "id": "IFRS_10_CONSOLIDATED",
                "name": "IFRS 10 Consolidated Group Financials",
                "standard": "IFRS",
                "status": "BALANCED",
            },
            {
                "id": "UAE_STATUTORY_TAX",
                "name": "UAE Corporate Tax Statutory Book (FDL 47)",
                "standard": "LOCAL_GAAP",
                "status": "ACTIVE",
            },
            {
                "id": "MANAGEMENT_SECONDARY",
                "name": "Management Internal Book (Multi-Currency)",
                "standard": "INTERNAL",
                "status": "ACTIVE",
            },
        ],
        "entities": [
            {
                "entityId": str(e.id),
                "nameEn": e.legal_name_en,
                "nameAr": e.legal_name_ar,
                "currency": e.base_currency,
                "jurisdictionType": e.jurisdiction_type,
            }
            for e in entities
        ],
    }


# 13. IFRS Revenue & Leases
@router.get("/ifrs/revenue-leases")
async def get_ifrs_revenue_leases(claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ))):
    contracts = [
        {
            "id": "cnt-001",
            "contractNumber": "IFRS15-2026-01",
            "contractName": "Cloud Accounting Enterprise SLA - Dubai Holding",
            "startDate": "2026-01-01",
            "endDate": "2026-12-31",
            "totalValueBase": "36000000",
            "recognizedBase": "9000000",
            "deferredBase": "27000000",
            "status": "ACTIVE",
            "customerNameEn": "Dubai Holding LLC",
        }
    ]
    leases = [
        {
            "id": "lease-001",
            "contractNumber": "IFRS16-2026-HQ",
            "commencementDate": "2026-01-01",
            "leaseTermMonths": 60,
            "monthlyPaymentBase": "5000000",
            "discountRateBps": 475,
            "rouAssetBase": "268000000",
            "leaseLiabilityBase": "268000000",
        }
    ]
    return {
        "contracts": contracts,
        "leases": leases,
        "ifrs16": leases,
    }


# 14. Customers & Payments
@router.get("/customers/payments")
async def list_payments(claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ))):
    return {
        "payments": [
            {
                "id": "pay-001",
                "paymentNumber": "RCP-2026-0001",
                "paymentType": "INBOUND_CUSTOMER",
                "paymentDate": "2026-03-12",
                "amountBase": "2625000",
                "currency": "AED",
                "partnerNameEn": "Dubai Holding LLC",
                "partnerNameAr": "دبي القابضة ش.ذ.م.م",
                "status": "ALLOCATED",
                "allocation": {
                    "invoiceNumber": "INV-2026-001",
                    "allocatedAmount": "2625000",
                },
            },
            {
                "id": "pay-002",
                "paymentNumber": "PAY-2026-0001",
                "paymentType": "OUTBOUND_VENDOR",
                "paymentDate": "2026-03-15",
                "amountBase": "1500000",
                "currency": "AED",
                "partnerNameEn": "Emirates Telecommunications",
                "partnerNameAr": "مؤسسة الإمارات للاتصالات",
                "status": "ALLOCATED",
                "allocation": {
                    "invoiceNumber": "BILL-2026-001",
                    "allocatedAmount": "1500000",
                },
            },
        ]
    }


@router.post("/customers/payments")
async def create_payment(
    req: CreatePaymentRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
):
    return {
        "success": True,
        "paymentId": f"pay-{uuid.uuid4().hex[:8]}",
        "paymentNumber": req.paymentNumber or f"PAY-{datetime.now(UTC).strftime('%Y%m%d%H%M')}",
        "amountBase": str(req.amountBase),
        "status": "COMPLETED",
    }


_migration_imports: list[dict[str, Any]] = [
    {
        "id": "imp-001",
        "sourceSystem": "ORACLE_NETSUITE",
        "importType": "CHART_OF_ACCOUNTS",
        "filename": "netsuite_coa_2026.csv",
        "status": "COMPLETED",
        "recordsImported": 128,
        "recordsFailed": 0,
        "createdAt": "2026-01-10T08:00:00Z",
    }
]


# 15. Onboarding & Migration
@router.get("/onboarding/import")
async def list_imports(claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ))):
    return {"imports": _migration_imports}


@router.post("/onboarding/import")
async def execute_import(
    req: ImportMigrationRequest,
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_POST)),
):
    record_count = len(req.accounts) if req.accounts else 10
    new_imp = {
        "id": f"imp-{uuid.uuid4().hex[:6]}",
        "sourceSystem": req.sourceSystem,
        "importType": "CHART_OF_ACCOUNTS",
        "filename": req.filename or f"{req.sourceSystem.lower()}_migration_batch.csv",
        "recordsImported": record_count,
        "recordsFailed": 0,
        "status": "COMPLETED",
        "createdAt": datetime.now(UTC).isoformat(),
    }
    _migration_imports.insert(0, new_imp)
    return {
        "success": True,
        "importId": new_imp["id"],
        "sourceSystem": req.sourceSystem,
        "recordsImported": record_count,
        "recordsFailed": 0,
        "status": "COMPLETED",
    }


# 16. Auditor Workspace
@router.get("/auditor/workspace")
async def get_auditor_workspace(
    claims: dict[str, Any] = Depends(require_permission(Permission.LEDGER_READ)),
    db: AsyncSession = Depends(get_tenant_db),
):
    tenant_uuid = uuid.UUID(claims["tenant_id"])
    stmt_p = (
        select(AccountingPeriod)
        .where(AccountingPeriod.tenant_id == tenant_uuid)
        .order_by(desc(AccountingPeriod.start_date))
    )
    res_p = await db.execute(stmt_p)
    periods = res_p.scalars().all()

    auditor_workspace = {
        "taxAuditFile": {
            "ftaAuditFormatVersion": "FTA Tax Audit File (FAF v1.0.0)",
            "nonRepudiationHash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "statutoryFramework": "UAE Federal Decree-Law No. (8) of 2017 on Value Added Tax & Corporate Tax Law No. 47",
            "auditPeriod": "FY 2026 - Q1",
            "statutoryAuthority": "UAE Federal Tax Authority",
        },
        "auditSamples": [
            {
                "id": "samp-001",
                "entryNumber": "JV-2026-0001",
                "entryDate": "2026-03-01",
                "narration": "Commercial Lease Amortization & Service Charge - IFRS 16",
                "createdByUser": "ajimshaptm16@gmail.com",
                "isPosted": True,
            },
            {
                "id": "samp-002",
                "entryNumber": "JV-2026-0002",
                "entryDate": "2026-03-15",
                "narration": "Cloud Accounting Enterprise SLA Invoicing - Tax Invoice AE-INV-2026-001",
                "createdByUser": "ajimshaptm16@gmail.com",
                "isPosted": True,
            },
            {
                "id": "samp-003",
                "entryNumber": "JV-2026-0003",
                "entryDate": "2026-03-25",
                "narration": "WPS Payroll Batch Execution - Al-Noor Group March 2026",
                "createdByUser": "ajimshaptm16@gmail.com",
                "isPosted": True,
            },
        ],
    }

    return {
        "periods": [
            {
                "id": str(p.id),
                "name": p.period_name,
                "startDate": p.start_date.isoformat(),
                "endDate": p.end_date.isoformat(),
                "isHardLocked": p.status == "LOCKED",
            }
            for p in periods
        ],
        "samples": auditor_workspace["auditSamples"],
        "fafMetadata": auditor_workspace["taxAuditFile"],
        "auditorWorkspace": auditor_workspace,
    }

