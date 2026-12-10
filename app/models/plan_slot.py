from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class PlanSlot(Base):
    """One device slot bought with a plan that does not name a device.

    A student or staff account buys a plan with N slots (N = the plan's device_count).
    The clock starts at purchase, so every slot shares expires_at. A slot is given to the
    next device that needs one: first the devices with no access, oldest first, then any
    device that binds during the plan. claimed_at stays set after the device is removed.
    """

    __tablename__ = "plan_slots"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    reference: Mapped[str] = mapped_column(String(100), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    claimed_device_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_devices.id", ondelete="SET NULL"), nullable=True
    )
