import base64
import json

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_WEAK_SECRET_VALUES = {
    "01234567890123456789012345678901",
    "changeme",
    "secret",
    "password",
    "ledger_app_secure_pass",
    "LedgerSecure_2026!",
    "LedgerMinioSecret_2026!",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env.local", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    ENVIRONMENT: str = Field(default="development", alias="NODE_ENV")
    PORT: int = Field(default=8080)
    HOST: str = Field(default="127.0.0.1")

    # PostgreSQL Database (required, no default credentials)
    DATABASE_URL: str = Field(...)
    TEST_DATABASE_URL: str | None = None

    # Security & Cryptography (OWASP ASVS L2) - required, no defaults
    JWT_SECRET: str = Field(...)
    TOTP_ENCRYPTION_KEY: str = Field(...)
    TOTP_KEY_ID: str = Field(default="v1")
    # Optional JSON map of historical key_id -> base64(32-byte key) for rotation
    TOTP_PREVIOUS_KEYS_JSON: str = Field(default="{}")
    SESSION_TTL_SECONDS: int = Field(default=28800)  # 8 hours

    # CORS Origins from environment (comma-separated or JSON list)
    CORS_ORIGINS: list[str] = Field(default=["http://localhost:3010", "http://127.0.0.1:3010"])

    # Multi-Model LLM Gateway (LiteLLM)
    ANTHROPIC_API_KEY: str | None = None
    ANTHROPIC_MODEL_ID: str = Field(default="claude-3-7-sonnet-20250219")
    OPENAI_API_KEY: str | None = None
    GEMINI_API_KEY: str | None = None
    LITELLM_DEFAULT_MODEL: str = Field(default="anthropic/claude-3-5-sonnet-20241022")
    LITELLM_FALLBACK_MODELS: list[str] = Field(default=["openai/gpt-4o", "gemini/gemini-1.5-pro"])
    LITELLM_MAX_RETRIES: int = Field(default=2)
    LITELLM_TIMEOUT: float = Field(default=30.0)

    # Open Source OCR & Ingestion Pipeline Settings (Docling + EasyOCR)
    OCR_TIMEOUT_SECONDS: float = Field(default=60.0)
    OCR_MAX_WORKERS: int = Field(default=2)
    OCR_LANGUAGES: list[str] = Field(default=["ar", "en"])
    DEFAULT_HITL_THRESHOLD_FILS: int = Field(default=1000000)  # 10,000.00 AED statutory limit

    # LangSmith Enterprise Observability & Tracing
    LANGSMITH_TRACING: bool = Field(
        default=False,
        validation_alias=AliasChoices("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"),
    )
    LANGSMITH_ENDPOINT: str = Field(
        default="https://api.smith.langchain.com",
        validation_alias=AliasChoices("LANGSMITH_ENDPOINT", "LANGCHAIN_ENDPOINT"),
    )
    LANGSMITH_API_KEY: str | None = Field(
        default=None,
        validation_alias=AliasChoices("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY"),
    )
    LANGSMITH_PROJECT: str = Field(
        default="ledger-ae-accounting",
        validation_alias=AliasChoices("LANGSMITH_PROJECT", "LANGCHAIN_PROJECT"),
    )

    # UAE E-Invoicing & Open Banking
    ASP_PROVIDER_ID: str = Field(default="PINT_AE_SANDBOX")
    ASP_API_URL: str = Field(default="https://sandbox.asp.uae-einvoicing.ae/v1")
    ASP_CLIENT_ID: str | None = None
    ASP_CLIENT_SECRET: str | None = None
    BANK_AGGREGATOR_PROVIDER: str = Field(default="LEAN_TECHNOLOGIES")
    BANK_AGGREGATOR_API_KEY: str | None = None

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: object) -> list[str]:
        if isinstance(v, str):
            s = v.strip()
            if s.startswith("["):
                return json.loads(s)
            return [origin.strip() for origin in s.split(",") if origin.strip()]
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    @field_validator("JWT_SECRET")
    @classmethod
    def validate_jwt_secret(cls, v: str) -> str:
        if len(v) < 32:
            raise ValueError(
                "JWT_SECRET must be at least 32 characters long for cryptographic security."
            )
        return v

    @field_validator("TOTP_ENCRYPTION_KEY")
    @classmethod
    def validate_totp_key(cls, v: str) -> str:
        try:
            decoded = base64.b64decode(v, validate=True)
        except Exception as exc:
            raise ValueError(
                "TOTP_ENCRYPTION_KEY must be valid base64 encoding of exactly 32 bytes."
            ) from exc
        if len(decoded) != 32:
            raise ValueError(
                f"TOTP_ENCRYPTION_KEY must decode to exactly 32 bytes (got {len(decoded)})."
            )
        return v

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if self.ENVIRONMENT.lower() == "production":
            if self.JWT_SECRET in _WEAK_SECRET_VALUES or len(set(self.JWT_SECRET)) < 10:
                raise ValueError("Refusing to start in production with weak or placeholder JWT_SECRET.")
            if (
                self.TOTP_ENCRYPTION_KEY in _WEAK_SECRET_VALUES
                or base64.b64decode(self.TOTP_ENCRYPTION_KEY) == b"\x00" * 32
            ):
                raise ValueError(
                    "Refusing to start in production with weak or placeholder TOTP_ENCRYPTION_KEY."
                )
            for weak in _WEAK_SECRET_VALUES:
                if weak in self.DATABASE_URL:
                    raise ValueError(
                        "Refusing to start in production with placeholder password in DATABASE_URL."
                    )
        return self

    @property
    def docs_enabled(self) -> bool:
        return self.ENVIRONMENT.lower() != "production"

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT.lower() == "production"

    @property
    def sync_database_url(self) -> str:
        """Returns standard synchronous connection string for migrations/scripts."""
        url = self.DATABASE_URL
        if url.startswith("postgresql+asyncpg://"):
            return url.replace("postgresql+asyncpg://", "postgresql://")
        return url


settings = Settings()
