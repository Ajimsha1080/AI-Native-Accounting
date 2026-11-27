"""Shared pytest helpers and fixtures for LedgerAE test suite."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.core.security import create_session_jwt, hash_password
from app.db.session import AsyncSessionLocal


async def create_test_auth_headers(
    tenant_id: str = "00000000-0000-0000-0000-000000000001",
    user_id: str = "00000000-0000-0000-0000-000000000001",
    email: str = "owner-test@alnoor.ae",
    role: str = "OWNER",
    is_active: bool = True,
) -> dict[str, str]:
    """Ensures a test user and active DB session exist, returning Bearer headers."""
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": tenant_id},
            )
            existing_uid = (
                await session.execute(
                    text("SELECT id FROM users WHERE email = :email OR id = :uid LIMIT 1"),
                    {"email": email, "uid": user_id},
                )
            ).scalar_one_or_none()
            effective_uid = str(existing_uid) if existing_uid else user_id

            if not existing_uid:
                await session.execute(
                    text(
                        """
                        INSERT INTO users (id, tenant_id, email, password_hash, full_name_en, role, is_active, is_2fa_enabled)
                        VALUES (:uid, :tid, :email, :pwd_hash, 'Test User', :role, :active, false)
                        """
                    ),
                    {
                        "uid": effective_uid,
                        "tid": tenant_id,
                        "email": email,
                        "pwd_hash": hash_password("TestPass2026!"),
                        "role": role,
                        "active": is_active,
                    },
                )
            else:
                await session.execute(
                    text("UPDATE users SET role = :role, is_active = :active WHERE id = :uid"),
                    {"uid": effective_uid, "role": role, "active": is_active},
                )

            token = create_session_jwt(
                user_id=effective_uid,
                tenant_id=tenant_id,
                email=email,
                role=role,
                typ="session",
            )
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

            await session.execute(
                text(
                    """
                    INSERT INTO sessions (id, tenant_id, user_id, session_token_hash, role, expires_at, issued_at, is_revoked)
                    VALUES (:sid, :tid, :uid, :th, :role, NOW() + INTERVAL '4 hours', NOW(), false)
                    ON CONFLICT (session_token_hash) DO NOTHING
                    """
                ),
                {
                    "sid": str(uuid.uuid4()),
                    "tid": tenant_id,
                    "uid": effective_uid,
                    "th": token_hash,
                    "role": role,
                },
            )

    return {"Authorization": f"Bearer {token}"}
