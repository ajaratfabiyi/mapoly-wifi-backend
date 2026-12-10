"""Device slots for plans bought without naming a device (student and staff accounts).

Rules:
- A plan with N slots gives up to N devices access. The clock starts at purchase.
- At purchase, the slots go first to devices that have no access, oldest first, so the
  top-priority device (the first device that joined) gets access on a 1-device plan.
- A device that binds while a slot is free takes the oldest free slot.
"""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PlanSlot, User, UserDevice


def _has_access(device: UserDevice, now: datetime) -> bool:
    return device.access_expires_at is not None and device.access_expires_at > now


def _free_slot(db: Session, user: User, now: datetime) -> PlanSlot | None:
    return db.scalar(
        select(PlanSlot)
        .where(
            PlanSlot.user_id == user.id,
            PlanSlot.claimed_at.is_(None),
            PlanSlot.expires_at > now,
        )
        .order_by(PlanSlot.created_at, PlanSlot.id)
        .limit(1)
        .with_for_update()
    )


def _claim(db: Session, slot: PlanSlot, device: UserDevice, now: datetime) -> None:
    """Give the slot to the device. Flushes, so the next lookup does not see it as free."""
    device.access_expires_at = slot.expires_at
    device.expiry_handled_for = None
    slot.claimed_at = now
    slot.claimed_device_id = device.id
    db.flush()


def open_slots(db: Session, user: User, reference: str, count: int, duration_hours: int,
               now: datetime) -> list[PlanSlot]:
    """Create the slots for one paid plan and give them to devices waiting for access.
    Does not commit."""
    expires_at = now + timedelta(hours=duration_hours)
    slots = [
        PlanSlot(user_id=user.id, reference=reference, created_at=now, expires_at=expires_at)
        for _ in range(count)
    ]
    db.add_all(slots)
    db.flush()

    waiting = db.scalars(
        select(UserDevice)
        .where(UserDevice.user_id == user.id)
        .order_by(UserDevice.bound_at, UserDevice.id)
        .with_for_update()
    ).all()
    for device in waiting:
        if _has_access(device, now):
            continue
        slot = _free_slot(db, user, now)
        if slot is None:
            break
        _claim(db, slot, device, now)
    db.flush()
    return slots


def has_free_slot(db: Session, user: User, now: datetime) -> bool:
    return db.scalar(
        select(PlanSlot.id).where(
            PlanSlot.user_id == user.id,
            PlanSlot.claimed_at.is_(None),
            PlanSlot.expires_at > now,
        ).limit(1)
    ) is not None


def claim_for_new_device(db: Session, user: User, device: UserDevice, now: datetime) -> bool:
    """Give a free slot to a device that has just been bound. Returns True if one was used.
    Does not commit."""
    slot = _free_slot(db, user, now)
    if slot is None:
        return False
    _claim(db, slot, device, now)
    db.flush()
    return True


def devices_for_reference(db: Session, reference: str) -> list[UserDevice]:
    """Devices that a plan's slots were given to."""
    return list(db.scalars(
        select(UserDevice)
        .join(PlanSlot, PlanSlot.claimed_device_id == UserDevice.id)
        .where(PlanSlot.reference == reference)
        .order_by(UserDevice.bound_at, UserDevice.id)
    ).all())
