"""GET /api/me lists the account's open plan slots.

Covers: only credits with slots left that have not ended are listed; soonest expiry first;
open_slots is the total of slots_left; an account with no credits gets an empty list.
"""

from datetime import timedelta

import pytest
from sqlalchemy import select, text

from app.database import SessionLocal, engine
from app.db_setup import seed_plans
from app.models import AccountPlanCredit, Plan, User
from app.radius_database import radius_engine
from app.redis_client import get_redis
from app.security.passwords import hash_password
from app.services.account import build_me
from app.utils.time import utc_now
from radius_schema import radius_tables

RADIUS_TABLES = radius_tables()


@pytest.fixture(autouse=True)
def clean_state():
    from app.models import Base
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with radius_engine.begin() as conn:
        for name, ddl in RADIUS_TABLES.items():
            conn.execute(text(f"DROP TABLE IF EXISTS {name}"))
            conn.execute(text(ddl))
    seed_plans(engine)
    get_redis().flushdb()
    yield


def make_user() -> int:
    db = SessionLocal()
    user = User(email="student@mapoly.edu.ng", password_hash=hash_password("secret123"),
                status="active", user_type="student", access_type="paid", is_active=True,
                max_devices=None)
    db.add(user)
    db.commit()
    uid = user.id
    db.close()
    return uid


def add_credit(uid: int, plan_id: str, expires_in: timedelta, slots: int) -> None:
    db = SessionLocal()
    now = utc_now()
    db.add(AccountPlanCredit(user_id=uid, plan_id=plan_id, expires_at=now + expires_in,
                             slots_left=slots, created_at=now))
    db.commit()
    db.close()


def test_open_slots_are_listed_with_plan_title_and_total():
    uid = make_user()
    db = SessionLocal()
    plan = db.scalar(select(Plan).order_by(Plan.id))
    db.close()
    add_credit(uid, plan.id, timedelta(hours=24), 2)

    db = SessionLocal()
    me = build_me(db, db.get(User, uid), utc_now())
    db.close()
    assert me.open_slots == 2
    assert len(me.plan_credits) == 1
    assert me.plan_credits[0].plan_title == plan.title
    assert me.plan_credits[0].slots_left == 2


def test_ended_and_empty_credits_are_hidden_and_order_is_soonest_first():
    uid = make_user()
    db = SessionLocal()
    plan = db.scalar(select(Plan).order_by(Plan.id))
    db.close()
    add_credit(uid, plan.id, timedelta(days=7), 1)     # later expiry
    add_credit(uid, plan.id, timedelta(hours=2), 3)    # soonest expiry
    add_credit(uid, plan.id, timedelta(hours=5), 0)    # no slots left: hidden
    add_credit(uid, plan.id, timedelta(hours=-1), 4)   # already ended: hidden

    db = SessionLocal()
    me = build_me(db, db.get(User, uid), utc_now())
    db.close()
    assert [c.slots_left for c in me.plan_credits] == [3, 1]
    assert me.open_slots == 4


def test_account_without_credits_gets_empty_list():
    uid = make_user()
    db = SessionLocal()
    me = build_me(db, db.get(User, uid), utc_now())
    db.close()
    assert me.plan_credits == []
    assert me.open_slots == 0
