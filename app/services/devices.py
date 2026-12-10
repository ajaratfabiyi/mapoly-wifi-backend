"""Device binding rules.

Rules (backend document, Sections 4 and 11):
- Every user may have at most 2 devices (Section 11, item 5).
- A device is identified by its MAC address. A MAC belongs to at most one user.
- A MAC is bound to a user the first time it signs in with that user's credentials,
  if the user has a free slot.
"""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import PlanCredit, User, UserDevice
from app.services.access import is_gated
from app.services.plan_slots import claim_for_new_device, has_free_slot


class DeviceLimitReached(Exception):
    """The user already has the maximum number of devices."""


class DeviceOwnedByAnotherUser(Exception):
    """The MAC is already bound to a different account."""


def count_devices(db: Session, user: User) -> int:
    return db.scalar(
        select(func.count()).select_from(UserDevice).where(UserDevice.user_id == user.id)
    ) or 0


def _slots_used(db: Session, user: User) -> int:
    """Devices counted against max_devices. A gated account's extra devices, bought with a
    plan, do not use its slot: they are removed when their plan ends."""
    if not is_gated(user):
        return count_devices(db, user)
    return db.scalar(
        select(func.count()).select_from(UserDevice).where(
            UserDevice.user_id == user.id,
            UserDevice.access_expires_at.is_(None),
        )
    ) or 0


def _next_unclaimed_credit(db: Session, user: User) -> PlanCredit | None:
    return db.scalar(
        select(PlanCredit)
        .where(PlanCredit.user_id == user.id, PlanCredit.claimed_at.is_(None))
        .order_by(PlanCredit.created_at, PlanCredit.id)
        .limit(1)
        .with_for_update()
    )


def bind_device(
    db: Session,
    user: User,
    mac: str,
    ip: str | None,
    device_name: str | None,
    now: datetime,
) -> UserDevice:
    """Find or create this user's device for `mac`. Does not commit.

    Raises DeviceOwnedByAnotherUser or DeviceLimitReached; the caller maps these to 409.
    """
    existing = db.scalar(select(UserDevice).where(UserDevice.mac_address == mac))

    if existing is not None:
        if existing.user_id != user.id:
            raise DeviceOwnedByAnotherUser()
        existing.last_seen = now
        if ip:
            existing.ip_address = ip
        return existing

    if not is_gated(user) and has_free_slot(db, user, now):
        # A student or staff device takes a free slot from a plan.
        device = UserDevice(
            user_id=user.id,
            mac_address=mac,
            device_name=device_name or None,
            ip_address=ip or None,
            bound_at=now,
            last_seen=now,
        )
        db.add(device)
        db.flush()
        claim_for_new_device(db, user, device, now)
        return device

    # max_devices None means no limit.
    if user.max_devices is not None and _slots_used(db, user) >= user.max_devices:
        # A gated account that bought a plan for another device binds it here, on the
        # plan it bought, not the gated plan.
        credit = _next_unclaimed_credit(db, user)
        if credit is None:
            raise DeviceLimitReached()
        device = UserDevice(
            user_id=user.id,
            mac_address=mac,
            device_name=device_name or None,
            ip_address=ip or None,
            bound_at=now,
            last_seen=now,
            access_expires_at=now + timedelta(hours=credit.duration_hours),
        )
        db.add(device)
        db.flush()
        credit.claimed_at = now
        credit.claimed_device_id = device.id
        return device

    device = UserDevice(
        user_id=user.id,
        mac_address=mac,
        device_name=device_name or None,
        ip_address=ip or None,
        bound_at=now,
        last_seen=now,
    )
    db.add(device)
    return device
