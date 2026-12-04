"""A gated account buys a plan for an extra device. The device binds at its first login,
on that plan, and is removed when the plan ends."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.database import SessionLocal, engine
from app.db_setup import seed_plans
from app.models import Base, Ledger, Plan, PlanCredit, User, UserDevice
from app.radius_database import radius_engine
from app.redis_client import get_redis
from app.security.passwords import hash_password
from app.services.access import device_seconds_left, has_device_access
from app.services.devices import DeviceLimitReached, bind_device
from app.services.expiry import expire_user_devices
from app.services.login_tokens import GROUP_RESTRICTED, GROUP_UNRESTRICTED, group_for_device
from app.services.payments import APPLIED, apply_successful_charge
from app.utils.time import utc_now
from radius_schema import radius_tables

MAC1 = "A4:C3:F0:88:92:01"
MAC2 = "A4:C3:F0:88:92:02"
MAC3 = "A4:C3:F0:88:92:03"
RADIUS_TABLES = radius_tables()


@pytest.fixture(autouse=True)
def clean_state():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with radius_engine.begin() as conn:
        for name, ddl in RADIUS_TABLES.items():
            conn.execute(text(f"DROP TABLE IF EXISTS {name}"))
            conn.execute(text(ddl))
    seed_plans(engine)
    get_redis().flushdb()
    yield


def make_gated(max_devices: int = 1) -> int:
    db = SessionLocal()
    user = User(
        email="gated2@mapoly.edu.ng",
        password_hash=hash_password("Temp-1234"),
        status="active",
        user_type="gated",
        access_type="free",
        is_active=True,
        full_name="Gated Two",
        max_devices=max_devices,
    )
    db.add(user)
    db.commit()
    user_id = user.id
    db.close()
    return user_id


def bind(user_id: int, mac: str):
    db = SessionLocal()
    try:
        user = db.get(User, user_id)
        device = bind_device(db, user, mac, None, None, utc_now())
        db.commit()
        return device.id, device.access_expires_at
    finally:
        db.close()


def buy(user_id: int, reference: str = "ref-extra-1") -> str:
    now = utc_now()
    db = SessionLocal()
    try:
        plan = db.scalar(select(Plan).where(Plan.is_active.is_(True)).order_by(Plan.duration_hours))
        db.add(
            Ledger(
                reference=reference,
                user_id=user_id,
                device_id=None,
                plan_id=plan.id,
                amount_kobo=plan.price_kobo,
                status="pending",
                created_at=now,
            )
        )
        db.commit()
        return apply_successful_charge(db, reference, plan.price_kobo, now, now)
    finally:
        db.close()


def test_gated_purchase_makes_a_credit_not_a_device():
    user_id = make_gated()
    bind(user_id, MAC1)

    assert buy(user_id) == APPLIED

    db = SessionLocal()
    credits = db.scalars(select(PlanCredit)).all()
    assert len(credits) == 1
    assert credits[0].claimed_at is None
    devices = db.scalar(select(func.count()).select_from(UserDevice).where(UserDevice.user_id == user_id))
    assert devices == 1
    db.close()


def test_extra_device_claims_the_credit_and_gets_the_paid_plan():
    user_id = make_gated()
    primary_id, primary_expiry = bind(user_id, MAC1)
    buy(user_id)

    device_id, expires = bind(user_id, MAC2)

    assert primary_expiry is None
    assert expires is not None
    db = SessionLocal()
    user = db.get(User, user_id)
    primary = db.get(UserDevice, primary_id)
    extra = db.get(UserDevice, device_id)
    now = utc_now()
    assert has_device_access(user, extra, now)
    assert device_seconds_left(user, extra, now) > 0
    assert group_for_device(user, extra) == GROUP_RESTRICTED
    assert group_for_device(user, primary) == GROUP_UNRESTRICTED
    credit = db.scalar(select(PlanCredit))
    assert credit.claimed_device_id == device_id
    db.close()


def test_device_beyond_the_limit_without_a_credit_is_refused():
    user_id = make_gated()
    bind(user_id, MAC1)

    with pytest.raises(DeviceLimitReached):
        bind(user_id, MAC2)


def test_a_credit_is_used_only_once():
    user_id = make_gated()
    bind(user_id, MAC1)
    buy(user_id)
    bind(user_id, MAC2)

    with pytest.raises(DeviceLimitReached):
        bind(user_id, MAC3)


def test_extra_device_is_removed_when_its_plan_ends():
    user_id = make_gated()
    bind(user_id, MAC1)
    buy(user_id)
    bind(user_id, MAC2)

    db = SessionLocal()
    radius_db = Session(radius_engine)
    user = db.get(User, user_id)
    handled = expire_user_devices(db, radius_db, get_redis(), user, utc_now() + timedelta(days=400))

    assert handled == 1
    remaining = db.scalars(select(UserDevice).where(UserDevice.user_id == user_id)).all()
    assert [d.mac_address for d in remaining] == [MAC1]
    db.close()
    radius_db.close()


def test_captive_sign_in_at_the_limit_tells_a_gated_account_to_buy_a_plan():
    from fastapi.testclient import TestClient

    from app.main import app

    user_id = make_gated()
    bind(user_id, MAC1)

    resp = TestClient(app).post(
        "/api/login",
        json={"email": "gated2@mapoly.edu.ng", "password": "Temp-1234", "mac": MAC2},
    )

    assert resp.status_code == 409
    assert "buy a plan" in resp.json()["detail"]
    assert "device limit" in resp.json()["detail"]
