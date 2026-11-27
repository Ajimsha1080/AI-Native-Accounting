import hashlib
import os
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user_claims, get_db_session, get_tenant_db
from app.core.config import settings
from app.core.exceptions import AuthException
from app.core.security import (
    create_2fa_challenge_jwt,
    create_session_jwt,
    decrypt_totp_secret,
    verify_password,
    verify_session_jwt,
    verify_totp_and_get_step,
)
from app.models.auth import SessionRecord, User
from app.schemas.auth import (
    LoginRequest,
    LoginResponse,
    UserDto,
    Verify2FaRequest,
    Verify2FaResponse,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])

MAX_FAILED_LOGIN_ATTEMPTS = 5
LOCKOUT_MINUTES = 15


async def _check_rate_limit(db: AsyncSession, identifier: str) -> None:
    row = (
        await db.execute(
            text(
                """
                SELECT failed_attempts, locked_until, (locked_until IS NOT NULL AND locked_until > NOW()) AS is_locked
                FROM auth_rate_limits
                WHERE identifier = :ident
                LIMIT 1
                """
            ),
            {"ident": identifier},
        )
    ).fetchone()
    if row and row[2]:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Account temporarily locked due to too many failed login attempts. Try again later.",
        )


async def _record_failed_attempt(db: AsyncSession, identifier: str) -> None:
    await db.execute(
        text(
            """
            INSERT INTO auth_rate_limits (identifier, failed_attempts, locked_until, last_attempt_at)
            VALUES (:ident, 1, NULL, NOW())
            ON CONFLICT (identifier) DO UPDATE SET
                failed_attempts = CASE
                    WHEN auth_rate_limits.locked_until IS NOT NULL AND auth_rate_limits.locked_until <= NOW()
                        THEN 1
                    ELSE auth_rate_limits.failed_attempts + 1
                END,
                locked_until = CASE
                    WHEN (CASE
                        WHEN auth_rate_limits.locked_until IS NOT NULL AND auth_rate_limits.locked_until <= NOW()
                            THEN 1
                        ELSE auth_rate_limits.failed_attempts + 1
                    END) >= :max_attempts
                        THEN NOW() + make_interval(mins => :lock_mins)
                    ELSE NULL
                END,
                last_attempt_at = NOW()
            """
        ),
        {"ident": identifier, "max_attempts": MAX_FAILED_LOGIN_ATTEMPTS, "lock_mins": LOCKOUT_MINUTES},
    )
    await db.commit()


async def _clear_rate_limit(db: AsyncSession, identifier: str) -> None:
    await db.execute(
        text("DELETE FROM auth_rate_limits WHERE identifier = :ident"),
        {"ident": identifier},
    )


def _set_session_cookies(response: Response, session_token: str) -> None:
    csrf_token = os.urandom(24).hex()
    secure_flag = settings.is_production
    response.set_cookie(
        key="ledger_session",
        value=session_token,
        httponly=True,
        secure=secure_flag,
        samesite="strict",
        max_age=settings.SESSION_TTL_SECONDS,
        path="/",
    )
    response.set_cookie(
        key="ledger_csrf",
        value=csrf_token,
        httponly=False,
        secure=secure_flag,
        samesite="strict",
        max_age=settings.SESSION_TTL_SECONDS,
        path="/",
    )


@router.post("/login", response_model=LoginResponse)
async def login(req: LoginRequest, response: Response, db: AsyncSession = Depends(get_db_session)):
    clean_email = (req.email or "").strip().lower()
    clean_slug = (req.tenantSlug or req.orgSlug or "").strip().lower()
    rate_limit_key = f"{clean_slug}:{clean_email}"

    await _check_rate_limit(db, rate_limit_key)

    # Resolve exact tenant by slug via SECURITY DEFINER helper (never loops over all tenants)
    target_tenant_uuid = (
        await db.execute(
            text("SELECT app.resolve_tenant_id_by_slug(:slug)"),
            {"slug": clean_slug},
        )
    ).scalar_one_or_none()

    if not target_tenant_uuid:
        await _record_failed_attempt(db, rate_limit_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid company ID, email, or password.",
        )

    target_tenant_id = str(target_tenant_uuid)
    await db.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": target_tenant_id},
    )

    stmt = select(User).where(func.lower(User.email) == clean_email)
    user = (await db.execute(stmt)).scalar_one_or_none()

    if not user or not user.is_active:
        await _record_failed_attempt(db, rate_limit_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid company ID, email, or password.",
        )

    # Exact password check only (no trimmed or case-flipped variants)
    if not verify_password(req.password, user.password_hash):
        await _record_failed_attempt(db, rate_limit_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid company ID, email, or password.",
        )

    await _clear_rate_limit(db, rate_limit_key)

    if not user.is_2fa_enabled:
        session_token = create_session_jwt(
            user_id=str(user.id),
            tenant_id=str(user.tenant_id),
            email=user.email,
            role=user.role,
            typ="session",
        )
        token_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
        session_rec = SessionRecord(
            id=uuid.uuid4(),
            user_id=user.id,
            tenant_id=user.tenant_id,
            session_token_hash=token_hash,
            role=user.role,
            expires_at=datetime.now(UTC) + timedelta(seconds=settings.SESSION_TTL_SECONDS),
            issued_at=datetime.now(UTC),
        )
        db.add(session_rec)
        await db.commit()

        _set_session_cookies(response, session_token)
        return LoginResponse(
            success=True,
            requires2FA=False,
            tempToken=session_token,
            message="Login successful.",
        )

    # Issue short-lived 2FA challenge JWT (typ='2fa_challenge')
    temp_token = create_2fa_challenge_jwt(
        user_id=str(user.id),
        tenant_id=str(user.tenant_id),
        email=user.email,
        role=user.role,
        expires_delta_seconds=300,
    )
    await db.commit()

    return LoginResponse(
        success=True,
        requires2FA=True,
        tempToken=temp_token,
        message="Please verify your 2FA OTP code.",
    )


@router.post("/verify-2fa", response_model=Verify2FaResponse)
async def verify_2fa(
    req: Verify2FaRequest, response: Response, db: AsyncSession = Depends(get_db_session)
):
    try:
        claims = verify_session_jwt(req.tempToken, expected_typ="2fa_challenge")
    except AuthException as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=e.message)

    tenant_id = claims["tenant_id"]
    await db.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": tenant_id},
    )

    user_id = uuid.UUID(claims["sub"])
    stmt = select(User).where(User.id == user_id)
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive.")

    # Never skip TOTP check; block replay of already-used TOTP steps
    if not user.totp_secret_encrypted:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="2FA TOTP is not enrolled for this user.",
        )

    secret = decrypt_totp_secret(user.totp_secret_encrypted)
    matched_step = verify_totp_and_get_step(
        secret, req.code, last_used_step=user.totp_last_used_step, window=1
    )
    if matched_step is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or already-used 2FA code.",
        )

    user.totp_last_used_step = matched_step

    session_token = create_session_jwt(
        user_id=str(user.id),
        tenant_id=str(user.tenant_id),
        email=user.email,
        role=user.role,
        typ="session",
    )

    token_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
    session_rec = SessionRecord(
        id=uuid.uuid4(),
        user_id=user.id,
        tenant_id=user.tenant_id,
        session_token_hash=token_hash,
        role=user.role,
        expires_at=datetime.now(UTC) + timedelta(seconds=settings.SESSION_TTL_SECONDS),
        issued_at=datetime.now(UTC),
    )
    db.add(session_rec)
    await db.commit()

    _set_session_cookies(response, session_token)

    return Verify2FaResponse(
        success=True,
        user=UserDto(
            id=str(user.id),
            email=user.email,
            fullName=user.full_name_en,
            role=user.role,
            tenantId=str(user.tenant_id),
        ),
        token=session_token,
    )


@router.post("/logout")
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_db_session)):
    token = request.cookies.get("ledger_session")
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()

    if token:
        try:
            claims = verify_session_jwt(token, expected_typ="session")
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": claims["tenant_id"]},
            )
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            await db.execute(
                text(
                    "UPDATE sessions SET is_revoked = true, revoked_at = NOW(), revoked_reason = 'USER_LOGOUT' "
                    "WHERE session_token_hash = :th"
                ),
                {"th": token_hash},
            )
            await db.commit()
        except AuthException:
            pass

    response.delete_cookie(key="ledger_session", path="/")
    response.delete_cookie(key="ledger_csrf", path="/")
    return {"success": True, "message": "Logged out successfully."}


@router.get("/me")
async def get_me(
    claims: dict = Depends(get_current_user_claims),
    db: AsyncSession = Depends(get_tenant_db),
):
    """Returns the authenticated user, active tenant, and legal entities from PostgreSQL."""
    tid = claims["tenant_id"]
    uid = claims["sub"]
    user_row = (
        await db.execute(
            text("SELECT id, email, full_name_en, role FROM users WHERE id = :uid AND tenant_id = :tid"),
            {"uid": uid, "tid": tid},
        )
    ).fetchone()
    tenant_row = (
        await db.execute(
            text("SELECT id, name, slug FROM tenants WHERE id = :tid"),
            {"tid": tid},
        )
    ).fetchone()
    entity_rows = (
        await db.execute(
            text(
                "SELECT id, legal_name_en, legal_name_ar, trn, jurisdiction_type "
                "FROM legal_entities WHERE tenant_id = :tid ORDER BY legal_name_en"
            ),
            {"tid": tid},
        )
    ).fetchall()
    period_row = (
        await db.execute(
            text(
                "SELECT fiscal_year, period_number, is_hard_locked, is_soft_locked FROM accounting_periods "
                "WHERE tenant_id = :tid ORDER BY start_date DESC LIMIT 1"
            ),
            {"tid": tid},
        )
    ).fetchone()
    period_name = f"{period_row[0]}-Q{period_row[1]}" if period_row else ""
    period_status = (
        "LOCKED" if (period_row and period_row[2]) else "SOFT_LOCKED" if (period_row and period_row[3]) else "OPEN"
    )
    return {
        "user": {
            "id": str(user_row[0]) if user_row else uid,
            "email": user_row[1] if user_row else "",
            "fullName": user_row[2] if user_row else "",
            "role": user_row[3] if user_row else claims.get("role", "VIEWER"),
        },
        "tenant": {
            "id": str(tenant_row[0]) if tenant_row else tid,
            "name": tenant_row[1] if tenant_row else "",
            "slug": tenant_row[2] if tenant_row else "",
        },
        "entities": [
            {
                "id": str(r[0]),
                "tenantId": tid,
                "name": r[1],
                "nameAr": r[2] or r[1],
                "trn": r[3] or "",
                "jurisdiction": r[4] or "MAINLAND",
                "isVatRegistered": bool(r[3]),
            }
            for r in entity_rows
        ],
        "currentPeriod": {
            "name": period_name,
            "status": period_status,
        },
    }
