"""Referrals: every account has a code. A new account that signs up with a code is linked to
the account that owns it. When the new account makes its first cash purchase, the referrer
earns points (1 point = ₦1), once per referee.
"""

import secrets
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Plan, User
from app.services.points import record_points

REFERRAL_REWARD_PERCENT = 10  # of the referee's first cash purchase, paid in points
REFERRAL_EARNING = "referral"
# No 0, O, 1 or I, so codes read out loud or typed from a screen are not confused.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8


def ensure_referral_code(db: Session, user: User) -> str:
    """Return the user's referral code, creating one the first time. Caller commits."""
    if user.referral_code:
        return user.referral_code
    for _ in range(20):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        taken = db.scalar(select(User.id).where(User.referral_code == code))
        if taken is None:
            user.referral_code = code
            db.flush()
            return code
    raise RuntimeError("Could not allocate a referral code.")


def find_referrer(db: Session, code: str) -> User | None:
    """The account that owns this code, or None. Codes are not case sensitive."""
    cleaned = code.strip().upper()
    if not cleaned:
        return None
    return db.scalar(select(User).where(User.referral_code == cleaned))


def reward_referrer(db: Session, referee_id: int, plan: Plan, reference: str, now: datetime) -> int:
    """Credit the referrer for the referee's first cash purchase. Call inside the transaction
    that marks the charge successful. Returns the points awarded (0 if none are due)."""
    referee = db.scalar(select(User).where(User.id == referee_id).with_for_update())
    if referee is None or referee.referred_by_id is None or referee.referral_rewarded_at is not None:
        return 0
    referee.referral_rewarded_at = now
    points = (plan.price_kobo // 100) * REFERRAL_REWARD_PERCENT // 100
    if points <= 0:
        return 0
    referrer = db.scalar(select(User).where(User.id == referee.referred_by_id).with_for_update())
    if referrer is None:
        return 0
    record_points(db, referrer, points, REFERRAL_EARNING, reference, now)
    return points
