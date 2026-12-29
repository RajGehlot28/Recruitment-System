from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.core.tenancy import Role


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)


class CandidateRegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=160)
    phone: str | None = Field(default=None, max_length=40)
    location: str | None = Field(default=None, max_length=160)


class AuthUserResponse(BaseModel):
    user_id: UUID
    organization_id: UUID
    organization_slug: str
    account_type: str
    email: EmailStr
    full_name: str
    roles: list[Role]
