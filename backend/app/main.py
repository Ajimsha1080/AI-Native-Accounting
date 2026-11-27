import logging

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.core.config import settings
from app.core.exceptions import (
    AuthException,
    CrossTenantAccessException,
    PeriodLockedException,
    UnbalancedJournalException,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='{"timestamp":"%(asctime)s","level":"%(levelname)s","name":"%(name)s","message":"%(message)s"}',
)
logger = logging.getLogger("ledger_ae.api")

app = FastAPI(
    title="LedgerAE API",
    description="Enterprise-Grade AI-Native Double-Entry Accounting Platform for UAE Mid-Market Groups",
    version="1.0.0",
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
)

# CORS Configuration loaded strictly from environment
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "Idempotency-Key"],
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cache-Control"] = "no-store"
    if settings.is_production:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


# Centralized Exception Handlers
@app.exception_handler(UnbalancedJournalException)
async def unbalanced_journal_handler(request: Request, exc: UnbalancedJournalException):
    return JSONResponse(
        status_code=422,
        content={
            "success": False,
            "code": exc.code,
            "message": exc.message,
            "details": exc.details,
        },
    )


@app.exception_handler(PeriodLockedException)
async def period_locked_handler(request: Request, exc: PeriodLockedException):
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"success": False, "code": exc.code, "message": exc.message},
    )


@app.exception_handler(CrossTenantAccessException)
async def cross_tenant_handler(request: Request, exc: CrossTenantAccessException):
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"success": False, "code": exc.code, "message": exc.message},
    )


@app.exception_handler(AuthException)
async def auth_exception_handler(request: Request, exc: AuthException):
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"success": False, "code": exc.code, "message": exc.message},
    )


@app.get("/health")
@app.get("/api/health")
@app.get("/api/v1/health")
async def health_check():
    return {
        "status": "healthy",
        "service": "ledger-ae-backend",
        "environment": settings.ENVIRONMENT,
        "runtime": "Python 3.11/FastAPI",
    }


@app.get("/ready")
@app.get("/api/ready")
async def readiness_check():
    from sqlalchemy import text
    from app.db.session import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "ready", "database": "ok"}
    except Exception:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "not_ready", "database": "unavailable"},
        )


# Mount v1 API router
app.include_router(api_router, prefix="/api/v1")

# Mount compatibility /api router directly
app.include_router(api_router, prefix="/api")
