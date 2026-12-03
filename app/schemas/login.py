from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.schemas.common import UtcDatetime


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=6, max_length=256)
    # Optional: a sign-in on the website (not through the router) has no device to bind.
    mac: str | None = Field(default=None, max_length=32)
    ip: str | None = Field(default=None, max_length=45)
    deviceName: str | None = Field(default=None, max_length=100)


class LoginResponse(BaseModel):
    username: str
    token: str | None
    expires_in: int
    has_active_plan: bool
    access_expires_at: UtcDatetime = None


class DeviceLoginResponse(BaseModel):
    """Result of /api/login/device: the device's MAC and whether it may connect by MAC."""

    mac: str
    has_active_plan: bool
    access_expires_at: UtcDatetime = None
