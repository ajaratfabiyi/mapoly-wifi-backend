from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import desc, func, select, text
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_admin
from app.models import Ledger, Plan, User, UserDevice
from app.radius_database import get_radius_db
from app.schemas.admin_tools import PaymentOut, PlanAdminOut, PlanCreate, PlanPatch, ReportOut
from app.services.admin_log import record_admin_action
from app.services.plan_access import encode_audience, parse_audience
from app.utils.time import utc_now

router = APIRouter(prefix="/api/admin", tags=["admin"])

PAYMENT_STATUSES = ("pending", "success", "failed")
REPLACE_NOT_NULL = ("title", "price_kobo", "points_award", "is_active")


@router.get("/payments", response_model=list[PaymentOut])
def list_payments(
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[PaymentOut]:
    if status is not None and status not in PAYMENT_STATUSES:
        raise HTTPException(status_code=422, detail="Invalid status.")
    stmt = (
        select(Ledger, User.email, Plan.title)
        .join(User, User.id == Ledger.user_id)
        .join(Plan, Plan.id == Ledger.plan_id)
        .order_by(desc(Ledger.id)).limit(limit)
    )
    if status:
        stmt = stmt.where(Ledger.status == status)
    return [
        PaymentOut(
            reference=l.reference, email=email, plan_title=title,
            amount_naira=(l.amount_kobo or 0) // 100, status=l.status,
            payment_method=l.payment_method, paid_at=l.paid_at,
            refunded_at=l.refunded_at, created_at=l.created_at,
        )
        for l, email, title in db.execute(stmt).all()
    ]


@router.post("/payments/{reference}/refund", status_code=204)
def mark_refunded(
    reference: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """Record that a payment has been sent back. The money itself is returned through Paystack."""
    ledger = db.scalar(select(Ledger).where(Ledger.reference == reference))
    if ledger is None:
        raise HTTPException(status_code=404, detail="Payment not found.")
    if ledger.status != "success":
        raise HTTPException(status_code=422, detail="Only successful payments can be marked refunded.")
    if ledger.refunded_at is not None:
        raise HTTPException(status_code=409, detail="Already marked refunded.")
    now = utc_now()
    ledger.refunded_at = now
    record_admin_action(db, admin, "mark_refunded", ledger.user_id, reference, now)
    db.commit()
    return Response(status_code=204)


@router.get("/plans", response_model=list[PlanAdminOut])
def list_plans_admin(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[PlanAdminOut]:
    plans = db.scalars(select(Plan).order_by(Plan.duration_hours)).all()
    return [_plan_out(p) for p in plans]


def _plan_out(p: Plan) -> PlanAdminOut:
    return PlanAdminOut(
        id=p.id, title=p.title, duration_hours=p.duration_hours,
        price_naira=p.price_kobo // 100, speed_limit_mbps=p.speed_limit_mbps,
        points_award=p.points_award, points_cost=p.points_cost,
        device_count=p.device_count, audience=parse_audience(p.audience),
        is_active=bool(p.is_active),
    )


@router.post("/plans", status_code=201, response_model=PlanAdminOut)
def create_plan(
    body: PlanCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PlanAdminOut:
    """Add a plan to the store. An empty audience means everyone may buy it."""
    if db.get(Plan, body.id) is not None:
        raise HTTPException(status_code=409, detail="A plan with this id already exists.")
    plan = Plan(
        id=body.id, title=body.title.strip(), duration_hours=body.duration_hours,
        price_kobo=body.price_kobo, speed_limit_mbps=body.speed_limit_mbps,
        points_award=body.points_award, points_cost=body.points_cost,
        device_count=body.device_count, audience=encode_audience(body.audience),
        is_active=body.is_active,
    )
    db.add(plan)
    now = utc_now()
    audience_text = plan.audience or "everyone"
    record_admin_action(db, admin, "create_plan", None, f"{plan.id}: {plan.title}, for {audience_text}", now)
    db.commit()
    return _plan_out(plan)


@router.delete("/plans/{plan_id}", status_code=204)
def delete_plan(
    plan_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """Remove a plan that nobody has bought. A plan with past purchases is switched off instead,
    because those purchases still point to it. Existing access is not affected either way."""
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found.")
    purchases = db.scalar(select(func.count()).select_from(Ledger).where(Ledger.plan_id == plan_id)) or 0
    now = utc_now()
    if purchases:
        plan.is_active = False
        record_admin_action(db, admin, "switch_off_plan", None, f"{plan_id}: {purchases} past purchases", now)
        db.commit()
        raise HTTPException(
            status_code=409,
            detail=f"This plan has {purchases} past purchase(s), so it cannot be deleted. It has been switched off instead.",
        )
    record_admin_action(db, admin, "delete_plan", None, plan_id, now)
    db.delete(plan)
    db.commit()
    return Response(status_code=204)


@router.patch("/plans/{plan_id}", response_model=PlanAdminOut)
def update_plan(
    plan_id: str,
    body: PlanPatch,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PlanAdminOut:
    """Change a plan's price, points or on-sale status. Existing purchases are not affected."""
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found.")
    for field in REPLACE_NOT_NULL:
        if field in body.model_fields_set and getattr(body, field) is None:
            raise HTTPException(status_code=422, detail=f"{field} cannot be empty.")

    changes = []
    for field in body.model_fields_set:
        value = getattr(body, field)
        if field == "price_kobo":
            changes.append(f"price {plan.price_kobo // 100} -> {value // 100}")
            plan.price_kobo = value
        elif field == "title":
            plan.title = value.strip()
            changes.append("title")
        elif field == "speed_limit_mbps":
            plan.speed_limit_mbps = value
            changes.append("speed")
        elif field == "points_award":
            changes.append(f"earns {plan.points_award} -> {value}")
            plan.points_award = value
        elif field == "points_cost":
            changes.append(f"costs {plan.points_cost} -> {value}")
            plan.points_cost = value
        elif field == "is_active":
            plan.is_active = value
            changes.append("on sale" if value else "off sale")
    if changes:
        record_admin_action(db, admin, "update_plan", None, f"{plan.id}: " + ", ".join(changes), utc_now())
    db.commit()
    return _plan_out(plan)


@router.get("/reports/summary", response_model=ReportOut)
def report_summary(
    days: int = Query(default=7, ge=1, le=366),
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    radius_db: Session = Depends(get_radius_db),
) -> ReportOut:
    now = utc_now()
    since = now - timedelta(days=days)

    paid = db.execute(
        select(func.count(), func.coalesce(func.sum(Ledger.amount_kobo), 0))
        .where(Ledger.status == "success", Ledger.amount_kobo > 0, Ledger.paid_at >= since)
    ).one()
    new_users = db.scalar(select(func.count()).select_from(User).where(User.created_at >= since))
    total_users = db.scalar(select(func.count()).select_from(User))
    gated = db.scalar(select(func.count()).select_from(User).where(User.user_type == "gated"))
    seen = db.scalar(select(func.count()).select_from(UserDevice)
                     .where(UserDevice.last_seen >= now - timedelta(minutes=15)))
    connected = radius_db.execute(text(
        "SELECT COUNT(*) FROM radacct WHERE acctstoptime IS NULL"
    )).scalar()

    return ReportOut(
        days=days,
        payments_count=int(paid[0]),
        payments_naira_total=int(paid[1]) // 100,
        new_users=int(new_users or 0),
        total_users=int(total_users or 0),
        gated_users=int(gated or 0),
        devices_seen_15_min=int(seen or 0),
        devices_connected_now=int(connected or 0),
    )
