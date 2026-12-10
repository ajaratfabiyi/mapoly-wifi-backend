"""Student and staff plans give device slots, not one named device.

Bought with points here (no payment provider). Same rules as a cash plan.
"""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import SessionLocal, engine
from app.db_setup import seed_plans
from app.main import app
from app.models import Base, UserDevice
from app.radius_database import radius_engine
from app.redis_client import get_redis
from app.utils.time import utc_now
from radius_schema import radius_tables
from test_points import EMAIL, MAC1, MAC2, PASSWORD, make_user, sign_in

MAC3 = "A4:C3:F0:88:91:03"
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


def set_device_count(plan_id: str, count: int) -> None:
    db = SessionLocal()
    db.execute(text("UPDATE plans SET device_count = :c WHERE id = :p"), {"c": count, "p": plan_id})
    db.commit()
    db.close()


def expire_all_devices() -> None:
    db = SessionLocal()
    past = utc_now() - timedelta(days=1)
    for d in db.query(UserDevice).all():
        d.access_expires_at = past
    db.commit()
    db.close()


def redeem(client: TestClient, plan_id: str):
    return client.post("/api/points/redeem", json={"plan_id": plan_id})


def access_of(mac: str):
    db = SessionLocal()
    d = db.query(UserDevice).filter(UserDevice.mac_address == mac).one_or_none()
    value = d.access_expires_at if d else None
    db.close()
    # Only an expiry still in the future counts as access.
    return value if value is not None and value > utc_now() else None


def test_two_slot_plan_gives_both_bound_devices_access():
    make_user(points=5000)
    set_device_count("plan_1day", 2)
    client = sign_in(mac=MAC1)
    sign_in(mac=MAC2)  # same account, second device

    resp = redeem(client, "plan_1day")

    assert resp.status_code == 200, resp.text
    assert access_of(MAC1) is not None
    assert access_of(MAC2) is not None


def test_device_joining_during_plan_takes_a_free_slot():
    make_user(points=5000)
    set_device_count("plan_1day", 2)
    client = sign_in(mac=MAC1)
    assert redeem(client, "plan_1day").status_code == 200
    assert access_of(MAC2) is None  # no second device yet

    sign_in(mac=MAC2)

    assert access_of(MAC2) is not None
    assert access_of(MAC2) == access_of(MAC1)


def test_one_slot_plan_after_multi_device_plan_goes_to_top_priority_device():
    make_user(points=5000)
    set_device_count("plan_1day", 2)
    first = sign_in(mac=MAC1)
    sign_in(mac=MAC2)
    assert redeem(first, "plan_1day").status_code == 200
    expire_all_devices()

    set_device_count("plan_1day", 1)
    resp = redeem(first, "plan_1day")

    assert resp.status_code == 200, resp.text
    assert access_of(MAC1) is not None  # first device to join is top priority
    assert access_of(MAC2) is None


def test_device_ownership_still_checked_when_device_id_sent():
    make_user(points=5000)
    client = sign_in(mac=MAC1)
    resp = client.post("/api/points/redeem", json={"plan_id": "plan_1day", "device_id": 999999})
    assert resp.status_code == 404
