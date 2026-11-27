import os
import sys
import uuid
from collections.abc import AsyncGenerator

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings

# In tests, use NullPool to avoid asyncpg connections dangling across pytest event loops.
# In production, use high-throughput connection pooling.
if (
    "pytest" in sys.modules
    or os.getenv("PYTEST_CURRENT_TEST")
    or getattr(settings, "ENVIRONMENT", "") == "testing"
):
    engine = create_async_engine(settings.DATABASE_URL, echo=False, poolclass=NullPool)
else:
    engine = create_async_engine(
        settings.DATABASE_URL, echo=False, pool_size=10, max_overflow=20, pool_pre_ping=True
    )


@event.listens_for(engine.sync_engine, "checkout")
def _reset_tenant_context_on_checkout(dbapi_connection, connection_record, connection_proxy):
    """Ensure pooled connections never carry stale tenant context from a prior request."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("SELECT set_config('app.current_tenant_id', '', false)")
    finally:
        cursor.close()


AsyncSessionLocal = async_sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Dependency that yields a standard database session."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


async def set_tenant_context(session: AsyncSession, tenant_id: str) -> None:
    """Executes PostgreSQL transaction-scoped SET LOCAL for Row-Level Security."""
    validated_tid = str(uuid.UUID(str(tenant_id)))
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tenant_id, true)"),
        {"tenant_id": validated_tid},
    )
