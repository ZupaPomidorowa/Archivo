from uuid import UUID

from pydantic import EmailStr, Field, SecretStr

from app.schemas.common import Name, PatchRequest, RequestModel, ResponseModel, Timestamp


class UserRead(ResponseModel):
    id: UUID
    email: EmailStr
    display_name: Name | None = None
    created_at: Timestamp


class ProfileUpdate(PatchRequest):
    display_name: Name | None = Field(default=None, description="null removes the name.")


class PasswordChange(RequestModel):
    current_password: SecretStr = Field(min_length=1, max_length=128)
    new_password: SecretStr = Field(min_length=12, max_length=128)


class AccountDeletion(RequestModel):
    password: SecretStr = Field(min_length=1, max_length=128, description="Confirms the deletion.")


class RegisterRequest(RequestModel):
    email: EmailStr
    password: SecretStr = Field(min_length=12, max_length=128)


class LoginRequest(RequestModel):
    email: EmailStr
    password: SecretStr = Field(min_length=1, max_length=128)


class SessionRead(ResponseModel):
    user: UserRead
    expires_at: Timestamp


class CsrfTokenRead(ResponseModel):
    csrf_token: str = Field(min_length=1, repr=False)


class PasswordResetRequest(RequestModel):
    email: EmailStr


class PasswordResetConfirm(RequestModel):
    token: SecretStr = Field(min_length=16, max_length=512)
    password: SecretStr = Field(min_length=12, max_length=128)


class PasswordResetAccepted(ResponseModel):
    message: str = "If an account exists, password reset instructions will be sent."
