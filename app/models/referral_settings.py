from datetime import datetime

from sqlalchemy import DateTime, Integer, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ReferralSettings(Base):
    """The referral reward rules, set by an admin. One row, always id 1."""

    __tablename__ = "referral_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Points the referrer gets when someone signs up with their code.
    signup_points: Mapped[int] = mapped_column(Integer, default=0)
    # Fixed points paid to the referrer for every cash plan purchase by the referred account.
    purchase_points: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
