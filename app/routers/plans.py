from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_optional_user
from app.models import Plan, User
from app.schemas.plans import PlanOut
from app.services.plan_access import plan_allowed_for

router = APIRouter(prefix="/api", tags=["plans"])

# Shown as the highlighted plan on the storefront (see the draft's example in 5.8).
POPULAR_PLAN_ID = "plan_weekly"


@router.get("/plans", response_model=list[PlanOut])
def list_plans(
    user: User | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> list[PlanOut]:
    # Signed-in users see the plans for their account type. Anyone else sees the open plans only.
    user_type = user.user_type if user else None
    plans = [
        p
        for p in db.scalars(
            select(Plan).where(Plan.is_active.is_(True)).order_by(Plan.duration_hours)
        ).all()
        if plan_allowed_for(p, user_type)
    ]
    return [
        PlanOut(
            id=p.id,
            title=p.title,
            duration_hours=p.duration_hours,
            price_naira=p.price_kobo // 100,
            speed_limit_mbps=p.speed_limit_mbps,
            popular=p.id == POPULAR_PLAN_ID,
            points_award=p.points_award,
            points_cost=p.points_cost,
        )
        for p in plans
    ]
