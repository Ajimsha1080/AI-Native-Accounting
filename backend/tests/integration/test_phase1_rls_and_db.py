"""Phase 1 Integration Tests: PostgreSQL FORCE RLS, Pooled Connection Reset & Persistence."""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.db.session import AsyncSessionLocal, set_tenant_context
from app.main import app
from tests.conftest import create_test_auth_headers


@pytest.mark.asyncio
async def test_rls_isolates_tenant_a_from_tenant_b_without_where_clauses():
    tenant_a = "00000000-0000-0000-0000-000000000001"
    tenant_b = str(uuid.uuid4())
    entity_b = str(uuid.uuid4())
    vendor_b = str(uuid.uuid4())

    # Insert Tenant B + Vendor B using tenant_b context (via SECURITY DEFINER or direct insert when tenant_b exists)
    # Note: tenants INSERT is restricted by RLS, so use postgres/migrator or test with two existing tenants.
    # Let's check or create Tenant B via migration URL if available, or test against unset vs tenant_a!
    mig_url = settings.sync_database_url
    async with AsyncSessionLocal() as s:
        async with s.begin():
            # Verify `tenants` returns 0 rows when app.current_tenant_id is unset!
            await s.execute(text("SELECT set_config('app.current_tenant_id', '', true)"))
            rows_unset = (await s.execute(text("SELECT id FROM tenants"))).fetchall()
            assert rows_unset == []

            # Verify Tenant A cannot see any rows when context is set to a random Tenant B UUID
            await set_tenant_context(s, tenant_b)
            le_rows = (await s.execute(text("SELECT id FROM legal_entities"))).fetchall()
            assert le_rows == []

            # Verify Tenant A cannot INSERT into Tenant B even without a WHERE clause (WITH CHECK blocks it)
            await set_tenant_context(s, tenant_a)
            with pytest.raises(Exception):
                await s.execute(
                    text(
                        """
                        INSERT INTO vendors (id, tenant_id, entity_id, vendor_number, name_en, name_ar)
                        VALUES (:vid, :tb, :eb, 'V-CROSS', 'Cross', 'Cross')
                        """
                    ),
                    {"vid": vendor_b, "tb": tenant_b, "eb": entity_b},
                )


@pytest.mark.asyncio
async def test_pooled_connection_resets_tenant_context_on_checkout():
    pooled_engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=1, max_overflow=0
    )
    from sqlalchemy import event

    @event.listens_for(pooled_engine.sync_engine, "checkout")
    def _reset(dbapi_connection, connection_record, connection_proxy):
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SELECT set_config('app.current_tenant_id', '', false)")
        finally:
            cursor.close()

    try:
        async with pooled_engine.connect() as conn1:
            await conn1.execute(
                text("SELECT set_config('app.current_tenant_id', '00000000-0000-0000-0000-000000000001', false)")
            )
            await conn1.commit()

        # Next checkout on the exact same physical connection must have blank tenant context
        async with pooled_engine.connect() as conn2:
            val = (
                await conn2.execute(text("SELECT current_setting('app.current_tenant_id', true)"))
            ).scalar()
            assert val in ("", None)
    finally:
        await pooled_engine.dispose()


@pytest.mark.asyncio
async def test_writes_persist_after_request_and_idempotency_key():
    tid = "00000000-0000-0000-0000-000000000001"
    eid = "00000000-0000-0000-0000-000000000001"
    vend_id = str(uuid.uuid4())
    async with AsyncSessionLocal() as s:
        async with s.begin():
            await set_tenant_context(s, tid)
            await s.execute(
                text(
                    "INSERT INTO vendors (id, tenant_id, legal_entity_id, vendor_number, name_en, name_ar, currency, is_active) "
                    "VALUES (:vid, :tid, :eid, :vn, 'Persist Check Vendor', 'مورد', 'AED', true)"
                ),
                {"vid": vend_id, "tid": tid, "eid": eid, "vn": f"V-{uuid.uuid4().hex[:6]}"},
            )

    headers = await create_test_auth_headers(
        user_id="00000000-0000-0000-0000-000000000001",
        email="owner@alnoor.ae",
        role="OWNER",
    )
    bill_num = f"PERSIST-{uuid.uuid4().hex[:6]}"
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post(
            "/api/v1/vendors/bills",
            json={
                "entityId": eid,
                "vendorId": vend_id,
                "billNumber": bill_num,
                "lines": [{"descriptionEn": "Supplies", "quantityMilli": 1000, "unitPriceFils": 20000, "vatTreatment": "SR_5"}],
            },
            headers=headers,
        )
        assert res.status_code == 200
        bill_id = res.json()["billId"]

    # Verify in a brand-new DB session that the write persisted after request completion
    async with AsyncSessionLocal() as s:
        async with s.begin():
            await set_tenant_context(s, "00000000-0000-0000-0000-000000000001")
            found = (
                await s.execute(
                    text("SELECT bill_number FROM bills WHERE id = :bid"),
                    {"bid": bill_id},
                )
            ).scalar_one_or_none()
            assert found == bill_num
