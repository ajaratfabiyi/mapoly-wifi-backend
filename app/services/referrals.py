"""Referrals: every account has a code. A new account that signs up with a code is linked to
the account that owns it. When the new account makes its first cash purchase, the referrer
earns points (1 point = ₦1), once per referee.
"""

import secrets
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Plan, ReferralSettings, User
from app.services.points import record_points

DEFAULT_SIGNUP_POINTS = 0
DEFAULT_PURCHASE_PERCENT = 10
REFERRAL_EARNING = "referral"
# No 0, O, 1 or I, so codes read out loud or typed from a screen are not confused.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8


def current_settings(db: Session) -> ReferralSettings:
    """The referral rules. Creates the row with the defaults the first time. Caller commits."""
    row = db.get(ReferralSettings, 1)
    if row is None:
        row = ReferralSettings(id=1, signup_points=DEFAULT_SIGNUP_POINTS, purchase_percent=DEFAULT_PURCHASE_PERCENT)
        db.add(row)
        db.flush()
    return row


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


def reward_signup(db: Session, referrer: User, referee: User, now: datetime) -> int:
    """Credit the referrer when a referred account is linked to them. Call once per link,
    inside the sign-up transaction. Returns the points awarded."""
    points = current_settings(db).signup_points
    if points <= 0:
        return 0
    record_points(db, referrer, points, REFERRAL_EARNING, f"referral_signup_{referee.id}", now)
    return points


def reward_referrer(db: Session, referee_id: int, plan: Plan, reference: str, now: datetime) -> int:
    """Credit the referrer for a cash purchase by a referred account. Every purchase earns,
    not only the first. Call inside the transaction that marks the charge successful.
    Returns the points awarded (0 if none are due)."""
    referee = db.scalar(select(User).where(User.id == referee_id).with_for_update())
    if referee is None or referee.referred_by_id is None:
        return 0
    if referee.referral_rewarded_at is None:
        referee.referral_rewarded_at = now  # first purchase: counted as a referral that bought
    percent = current_settings(db).purchase_percent
    points = (plan.price_kobo // 100) * percent // 100
    if points <= 0:
        return 0
    referrer = db.scalar(select(User).where(User.id == referee.referred_by_id).with_for_update())
    if referrer is None:
        return 0
    record_points(db, referrer, points, REFERRAL_EARNING, reference, now)
    return points
