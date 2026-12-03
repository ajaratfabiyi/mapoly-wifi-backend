"""Access rules (Section 4). Access is per device.

- Each device has its own plan and expiry (user_devices.access_expires_at). A plan
  bought for one device works only on that device.
- A gated account's primary device has no expiry and is open while the account is active.
- A gated account may buy a plan for an extra device. That device has an expiry, and it
  is removed when the plan ends, which frees its slot.
- Renewal extends a device's plan from the later of now or that device's expiry.
"""

from datetime import datetime, timedelta

from app.models import User, UserDevice


def is_gated(user: User) -> bool:
    """Admin-created gated accounts. Admins also have free access, so exclude them."""
    return user.access_type == "free" and not user.is_admin


def account_usable(user: User, now: datetime) -> bool:
    return user.is_active and user.status != "disabled"


def has_device_access(user: User, device: UserDevice, now: datetime) -> bool:
    """True if this device may connect right now."""
    if not account_usable(user, now):
        return False
    if device.access_expires_at is not None:
        return device.access_expires_at > now
    if user.access_type == "free":
        return gated_access_open(user, now)
    return False


def gated_access_open(user: User, now: datetime) -> bool:
    """Gated accounts have no end date unless an admin sets one."""
    return user.gated_until is None or user.gated_until > now


def any_device_has_access(user: User, devices: list[UserDevice], now: datetime) -> bool:
    return any(has_device_access(user, d, now) for d in devices)


def extend_device_access(device: UserDevice, duration_hours: int, now: datetime) -> datetime:
    """Set and return this device's new expiry. Does not commit."""
    base = now
    if device.access_expires_at is not None and device.access_expires_at > now:
        base = device.access_expires_at
    device.access_expires_at = base + timedelta(hours=duration_hours)
    return device.access_expires_at


def device_seconds_left(user: User, device: UserDevice, now: datetime) -> int | None:
    """Seconds until this device's expiry, for RADIUS Session-Timeout. None means no timeout."""
    if device.access_expires_at is not None:
        return max(1, int((device.access_expires_at - now).total_seconds()))
    if user.access_type == "free":
        if user.gated_until is None:
            return None
        return max(1, int((user.gated_until - now).total_seconds()))
    return None
