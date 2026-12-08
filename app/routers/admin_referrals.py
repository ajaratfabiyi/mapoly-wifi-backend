"""Admin: the referral reward rules. Changes take effect for the next sign-up or purchase."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_admin
from app.models import User
from app.services.admin_log import record_admin_action
from app.services.referrals import current_settings
from app.utils.time import utc_now

router = APIRouter(prefix="/api/admin", tags=["admin"])


class ReferralSettingsOut(BaseModel):
    signup_points: int
    purchase_percent: int


class ReferralSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signup_points: int = Field(ge=0, le=100000)
    purchase_percent: int = Field(ge=0, le=100)


@router.get("/referral-settings", response_model=ReferralSettingsOut)
def get_referral_settings(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ReferralSettingsOut:
    row = current_settings(db)
    db.commit()
    return ReferralSettingsOut(signup_points=row.signup_points, purchase_percent=row.purchase_percent)


@router.put("/referral-settings", response_model=ReferralSettingsOut)
def update_referral_settings(
    body: ReferralSettingsIn,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ReferralSettingsOut:
    row = current_settings(db)
    before = f"signup {row.signup_points} pts, purchase {row.purchase_percent}%"
    row.signup_points = body.signup_points
    row.purchase_percent = body.purchase_percent
    record_admin_action(
        db, admin, "update_referral_settings", None,
        f"{before} -> signup {body.signup_points} pts, purchase {body.purchase_percent}%",
        utc_now(),
    )
    db.commit()
    return ReferralSettingsOut(signup_points=row.signup_points, purchase_percent=row.purchase_percent)
