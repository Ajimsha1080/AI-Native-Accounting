import hashlib
import hmac
import json
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AuthException
from app.core.security import verify_session_jwt
from app.db.session import AsyncSessionLocal, set_tenant_context

bearer_scheme = HTTPBearer(auto_error=False)


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
            if session.in_transaction():
                await session.commit()
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise
        finally:
            await session.close()


async def get_current_user_claims(
    request: Request, auth_header: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)
) -> dict[str, Any]:
    """
    Extracts and cryptographically verifies user session from cookie or Bearer token,
    and checks server-side session state in PostgreSQL `sessions`.
    Fails closed with HTTP 401 if token is missing, invalid, wrong type, or revoked.
    """
    token: str | None = None
    from_cookie = False

    if auth_header and auth_header.credentials:
        token = auth_header.credentials
    elif "ledger_session" in request.cookies:
        token = request.cookies["ledger_session"]
        from_cookie = True

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please log in.",
        )

    # Enforce CSRF double-submit check on cookie-authenticated state-changing requests
    if from_cookie and request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        csrf_cookie = request.cookies.get("ledger_csrf", "")
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF token missing or invalid.",
            )

    try:
        claims = verify_session_jwt(token, expected_typ="session")
    except AuthException as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=e.message)

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    tenant_id = claims["tenant_id"]

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_id)
            row = (
                await session.execute(
                    text(
                        """
                        SELECT s.is_revoked, s.expires_at, u.is_active, u.role
                        FROM sessions s
                        JOIN users u ON u.id = s.user_id
                        WHERE s.session_token_hash = :th
                        LIMIT 1
                        """
                    ),
                    {"th": token_hash},
                )
            ).fetchone()

            if not row:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session not found or expired.",
                )
            is_revoked, expires_at, is_active, db_role = row
            if is_revoked or not is_active:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session has been revoked or user is inactive.",
                )
            # Check DB expiration
            expired = (
                await session.execute(
                    text("SELECT :exp <= NOW()"),
                    {"exp": expires_at},
                )
            ).scalar()
            if expired:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session has expired.",
                )
            claims["role"] = db_role

    return claims


async def get_optional_user_claims(
    request: Request, auth_header: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)
) -> dict[str, Any] | None:
    """Extracts user claims if present; returns None without raising 401 if unauthenticated."""
    try:
        return await get_current_user_claims(request, auth_header)
    except HTTPException:
        return None


async def get_tenant_db(
    claims: dict[str, Any] = Depends(get_current_user_claims),
) -> AsyncGenerator[AsyncSession, None]:
    """
    Yields an AsyncSession inside a single request-scoped transaction where PostgreSQL
    Row-Level Security (RLS) has been guaranteed via SET LOCAL app.current_tenant_id.
    Commits on success, rolls back on exception.
    """
    tenant_id = claims["tenant_id"]
    async with AsyncSessionLocal() as session:
        try:
            async with session.begin():
                await set_tenant_context(session, tenant_id)
                yield session
        finally:
            await session.close()


async def check_idempotency(
    request: Request,
    db: AsyncSession,
    tenant_id: str,
    body_bytes: bytes,
) -> Response | None:
    """Returns cached response if Idempotency-Key was already processed for this tenant/path."""
    idem_key = request.headers.get("idempotency-key")
    if not idem_key:
        return None
    req_hash = hashlib.sha256(body_bytes).hexdigest()
    existing = (
        await db.execute(
            text(
                """
                SELECT request_hash, response_status, response_body
                FROM idempotency_keys
                WHERE tenant_id = :tid AND method = :m AND path = :p AND idempotency_key = :k
                LIMIT 1
                """
            ),
            {"tid": tenant_id, "m": request.method.upper(), "p": request.url.path, "k": idem_key},
        )
    ).fetchone()
    if not existing:
        return None
    stored_hash, resp_status, resp_body = existing
    if stored_hash != req_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key reused with different request payload.",
        )
    return Response(
        content=json.dumps(resp_body),
        status_code=resp_status,
        media_type="application/json",
    )


async def store_idempotency(
    request: Request,
    db: AsyncSession,
    tenant_id: str,
    body_bytes: bytes,
    response_status: int,
    response_body: Any,
) -> None:
    idem_key = request.headers.get("idempotency-key")
    if not idem_key:
        return
    req_hash = hashlib.sha256(body_bytes).hexdigest()
    await db.execute(
        text(
            """
            INSERT INTO idempotency_keys
                (tenant_id, idempotency_key, method, path, request_hash, response_status, response_body)
            VALUES (:tid, :k, :m, :p, :rh, :rs, CAST(:rb AS JSONB))
            ON CONFLICT (tenant_id, method, path, idempotency_key) DO NOTHING
            """
        ),
        {
            "tid": tenant_id,
            "k": idem_key,
            "m": request.method.upper(),
            "p": request.url.path,
            "rh": req_hash,
            "rs": response_status,
            "rb": json.dumps(response_body, default=str),
        },
    )
