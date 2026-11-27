"""Development/staging user seed script (reads credentials strictly from environment)."""

import asyncio
import os
import sys
import uuid

from sqlalchemy import text

from app.core.config import settings
from app.core.security import hash_password
from app.db.session import AsyncSessionLocal


async def seed() -> None:
    if settings.is_production:
        raise RuntimeError("Refusing to run seed_users.py in production.")

    owner_email = os.getenv("SEED_OWNER_EMAIL")
    owner_password = os.getenv("SEED_OWNER_PASSWORD")
    admin_email = os.getenv("SEED_ADMIN_EMAIL")
    admin_password = os.getenv("SEED_ADMIN_PASSWORD")
    tenant_id = os.getenv("SEED_TENANT_ID", "00000000-0000-0000-0000-000000000001")
    tenant_slug = os.getenv("SEED_TENANT_SLUG", "al-noor-group")

    users_to_seed = []
    if owner_email and owner_password:
        users_to_seed.append((owner_email, owner_password, "Group Owner", "مالك المجموعة", "OWNER"))
    if admin_email and admin_password:
        users_to_seed.append((admin_email, admin_password, "System Administrator", "مدير النظام", "ADMIN"))

    if not users_to_seed:
        raise RuntimeError(
            "Provide SEED_OWNER_EMAIL & SEED_OWNER_PASSWORD (and/or SEED_ADMIN_*) via environment variables."
        )

    async with AsyncSessionLocal() as db:
        async with db.begin():
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": tenant_id},
            )
            await db.execute(
                text("UPDATE tenants SET slug = :slug WHERE id = :tid"),
                {"slug": tenant_slug, "tid": tenant_id},
            )
            for email, pwd, name_en, name_ar, role in users_to_seed:
                uid = str(uuid.uuid4())
                pwd_hash = hash_password(pwd)
                await db.execute(
                    text(
                        """
                        INSERT INTO users (id, tenant_id, email, password_hash, full_name_en, full_name_ar, role, is_active, is_2fa_enabled)
                        VALUES (:id, :tenant_id, :email, :password_hash, :full_name_en, :full_name_ar, :role, true, false)
                        ON CONFLICT (email) DO UPDATE SET
                            password_hash = EXCLUDED.password_hash,
                            tenant_id = EXCLUDED.tenant_id,
                            full_name_en = EXCLUDED.full_name_en,
                            role = EXCLUDED.role,
                            is_active = true
                        """
                    ),
                    {
                        "id": uid,
                        "tenant_id": tenant_id,
                        "email": email,
                        "password_hash": pwd_hash,
                        "full_name_en": name_en,
                        "full_name_ar": name_ar,
                        "role": role,
                    },
                )
                print(f"Upserted user: {email} ({role})")


if __name__ == "__main__":
    try:
        asyncio.run(seed())
    except Exception as exc:
        print(f"Seed failed: {exc}", file=sys.stderr)
        sys.exit(1)
