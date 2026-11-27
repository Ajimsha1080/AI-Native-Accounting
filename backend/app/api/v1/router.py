from fastapi import APIRouter

from app.api.v1.endpoints import ai, auth, ledger, operations, saas

api_router = APIRouter()

# Authentication & Sessions
api_router.include_router(auth.router)

# Double-Entry Ledger, Chart of Accounts, Journal Entries & VAT 201
api_router.include_router(ledger.router)

# Operations: Invoicing, Vendor Bills, Banking, Reports, Close, Payroll, Audit
api_router.include_router(operations.router)

# AI & Statutory RAG Engine
api_router.include_router(ai.router)

# SaaS Provisioning, Billing, E-Invoicing & Corporate Tax
api_router.include_router(saas.router)
