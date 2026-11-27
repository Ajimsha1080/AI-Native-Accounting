from pydantic import BaseModel, Field, model_validator


class LoginRequest(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=6)
    tenantSlug: str | None = None
    orgSlug: str | None = None

    @model_validator(mode="after")
    def require_tenant_slug(self) -> "LoginRequest":
        slug = (self.tenantSlug or self.orgSlug or "").strip()
        if not slug:
            raise ValueError("tenantSlug is required.")
        return self


class LoginResponse(BaseModel):
    success: bool
    requires2FA: bool = True
    tempToken: str | None = None
    message: str = "Please verify your 2FA OTP code."


class Verify2FaRequest(BaseModel):
    tempToken: str
    code: str = Field(min_length=6, max_length=12)


class UserDto(BaseModel):
    id: str
    email: str
    fullName: str
    role: str
    tenantId: str


class Verify2FaResponse(BaseModel):
    success: bool
    user: UserDto
    token: str
