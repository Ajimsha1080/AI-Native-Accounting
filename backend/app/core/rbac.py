"""Role-Based Access Control (RBAC) & Segregation of Duties for LedgerAE."""

from enum import Enum
from typing import Any

from fastapi import Depends, HTTPException, status


class Role(str, Enum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    FINANCE_DIRECTOR = "FINANCE_DIRECTOR"
    CHIEF_ACCOUNTANT = "CHIEF_ACCOUNTANT"
    ACCOUNTANT = "ACCOUNTANT"
    TAX_MANAGER = "TAX_MANAGER"
    AUDITOR = "AUDITOR"
    VIEWER = "VIEWER"


class Permission(str, Enum):
    LEDGER_READ = "LEDGER_READ"
    LEDGER_POST = "LEDGER_POST"
    INVOICE_APPROVE = "INVOICE_APPROVE"
    BILL_APPROVE = "BILL_APPROVE"
    PERIOD_LOCK = "PERIOD_LOCK"
    VAT_FILE = "VAT_FILE"
    PAYROLL_RUN = "PAYROLL_RUN"
    AI_USE = "AI_USE"
    RAG_MANAGE = "RAG_MANAGE"
    USER_ADMIN = "USER_ADMIN"
    BILLING_ADMIN = "BILLING_ADMIN"


_ROLE_ALIASES: dict[str, Role] = {
    "OWNER": Role.OWNER,
    "ADMIN": Role.ADMIN,
    "FINANCE_DIRECTOR": Role.FINANCE_DIRECTOR,
    "CFO": Role.FINANCE_DIRECTOR,
    "CHIEF_ACCOUNTANT": Role.CHIEF_ACCOUNTANT,
    "FINANCIAL_CONTROLLER": Role.CHIEF_ACCOUNTANT,
    "ACCOUNTANT": Role.ACCOUNTANT,
    "TAX_MANAGER": Role.TAX_MANAGER,
    "TAX_AGENT": Role.TAX_MANAGER,
    "AUDITOR": Role.AUDITOR,
    "VIEWER": Role.VIEWER,
}

_ALL_PERMISSIONS: frozenset[Permission] = frozenset(Permission)

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: _ALL_PERMISSIONS,
    Role.ADMIN: _ALL_PERMISSIONS - {Permission.BILLING_ADMIN},
    Role.FINANCE_DIRECTOR: frozenset({
        Permission.LEDGER_READ,
        Permission.LEDGER_POST,
        Permission.INVOICE_APPROVE,
        Permission.BILL_APPROVE,
        Permission.PERIOD_LOCK,
        Permission.VAT_FILE,
        Permission.PAYROLL_RUN,
        Permission.AI_USE,
        Permission.RAG_MANAGE,
    }),
    Role.CHIEF_ACCOUNTANT: frozenset({
        Permission.LEDGER_READ,
        Permission.LEDGER_POST,
        Permission.INVOICE_APPROVE,
        Permission.BILL_APPROVE,
        Permission.PERIOD_LOCK,
        Permission.VAT_FILE,
        Permission.PAYROLL_RUN,
        Permission.AI_USE,
        Permission.RAG_MANAGE,
    }),
    Role.ACCOUNTANT: frozenset({
        Permission.LEDGER_READ,
        Permission.LEDGER_POST,
        Permission.AI_USE,
    }),
    Role.TAX_MANAGER: frozenset({
        Permission.LEDGER_READ,
        Permission.VAT_FILE,
        Permission.AI_USE,
        Permission.RAG_MANAGE,
    }),
    Role.AUDITOR: frozenset({
        Permission.LEDGER_READ,
    }),
    Role.VIEWER: frozenset({
        Permission.LEDGER_READ,
    }),
}


def normalize_role(raw_role: str | None) -> Role | None:
    if not raw_role:
        return None
    return _ROLE_ALIASES.get(raw_role.strip().upper())


def has_permission(raw_role: str | None, permission: Permission) -> bool:
    role = normalize_role(raw_role)
    if not role:
        return False
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def enforce_segregation_of_duties(
    creator_id: Any, actor_id: Any, resource_name: str = "document"
) -> None:
    """Enforces four-eyes principle: a creator cannot approve their own document."""
    if creator_id is not None and actor_id is not None and str(creator_id) == str(actor_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Segregation of duties violation: creator cannot approve their own {resource_name}.",
        )


def require_permission(permission: Permission):
    """FastAPI dependency enforcing RBAC permission on the authenticated user's role."""
    from app.api.deps import get_current_user_claims

    async def _check_permission(
        claims: dict[str, Any] = Depends(get_current_user_claims),
    ) -> dict[str, Any]:
        role_str = claims.get("role")
        if not has_permission(role_str, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission.value}' required.",
            )
        return claims

    return _check_permission
