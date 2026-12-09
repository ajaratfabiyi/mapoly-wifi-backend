"""Plan audiences: who may see and buy a plan, and the admin create and delete routes."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.database import SessionLocal, engine
from app.db_setup import seed_plans
from app.main import app
from app.models import Base, Ledger, Plan, User
from app.radius_database import radius_engine
from app.redis_client import get_redis
from app.security.passwords import hash_password
from app.utils.time import utc_now
from radius_schema import radius_tables

PASSWORD = "secret123"
ADMIN = "admin@mapoly.edu.ng"
STUDENT = "student@mapoly.edu.ng"
STAFF = "staff@mapoly.edu.ng"
VISITOR = "visitor@mapoly.edu.ng"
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


def add_user(email, user_type="student", is_admin=False):
    db = SessionLocal()
    db.add(User(email=email, password_hash=hash_password(PASSWORD), status="active",
                user_type=user_type, access_type="paid", max_devices=2, is_active=True,
                is_admin=is_admin))
    db.commit()
    db.close()


def sign_in(email, mac) -> TestClient:
    client = TestClient(app, base_url="https://testserver")
    resp = client.post("/api/login", json={"email": email, "password": PASSWORD, "mac": mac, "ip": "10.30.2.25"})
    assert resp.status_code == 200, resp.text
    return client


def plan_ids_for(client) -> set[str]:
    return {p["id"] for p in client.get("/api/plans").json()}


def new_plan(admin, plan_id, audience, **extra):
    body = {"id": plan_id, "title": f"Plan {plan_id}", "duration_hours": 24, "price_kobo": 50000,
            "device_count": 1, "audience": audience}
    body.update(extra)
    return admin.post("/api/admin/plans", json=body)


def admin_client():
    add_user(ADMIN, is_admin=True)
    return sign_in(ADMIN, "A4:C3:F0:88:93:01")


def test_anonymous_visitors_see_only_plans_open_to_everyone():
    admin = admin_client()
    assert new_plan(admin, "staff_only", ["lecturer"]).status_code == 201
    assert new_plan(admin, "open_all", []).status_code == 201

    anonymous = TestClient(app, base_url="https://testserver")
    ids = plan_ids_for(anonymous)
    assert "open_all" in ids
    assert "staff_only" not in ids


def test_a_plan_shows_only_to_the_account_types_it_is_for():
    admin = admin_client()
    assert new_plan(admin, "staff_only", ["lecturer"]).status_code == 201
    assert new_plan(admin, "students_and_visitors", ["student", "guest"]).status_code == 201
    add_user(STUDENT, "student")
    add_user(STAFF, "lecturer")
    add_user(VISITOR, "guest")
    student = sign_in(STUDENT, "A4:C3:F0:88:92:11")
    staff = sign_in(STAFF, "A4:C3:F0:88:92:12")
    visitor = sign_in(VISITOR, "A4:C3:F0:88:92:13")

    assert "staff_only" not in plan_ids_for(student)
    assert "staff_only" in plan_ids_for(staff)
    assert "students_and_visitors" in plan_ids_for(student)
    assert "students_and_visitors" in plan_ids_for(visitor)
    assert "students_and_visitors" not in plan_ids_for(staff)


def test_buying_a_plan_outside_your_audience_is_refused():
    admin = admin_client()
    assert new_plan(admin, "staff_only", ["lecturer"]).status_code == 201
    add_user(STUDENT, "student")
    student = sign_in(STUDENT, "A4:C3:F0:88:92:11")
    device_id = student.get("/api/me").json()["devices"][0]["id"]

    resp = student.post("/api/payments/initialize", json={"plan_id": "staff_only", "device_id": device_id})
    assert resp.status_code == 403
    assert "not available for your account type" in resp.json()["detail"]


def test_creating_a_plan_with_an_existing_id_is_refused():
    admin = admin_client()
    assert new_plan(admin, "dup_plan", []).status_code == 201
    assert new_plan(admin, "dup_plan", []).status_code == 409


def test_only_admins_can_create_or_delete_plans():
    add_user(STUDENT, "student")
    student = sign_in(STUDENT, "A4:C3:F0:88:92:11")
    assert new_plan(student, "nope_plan", []).status_code == 403
    assert student.delete("/api/admin/plans/plan_1day").status_code == 403


def test_deleting_an_unbought_plan_removes_it():
    admin = admin_client()
    assert new_plan(admin, "temp_plan", []).status_code == 201
    assert admin.delete("/api/admin/plans/temp_plan").status_code == 204
    db = SessionLocal()
    assert db.get(Plan, "temp_plan") is None
    db.close()


def test_deleting_a_plan_with_past_purchases_switches_it_off_and_keeps_the_purchase():
    admin = admin_client()
    db = SessionLocal()
    user = User(email=STUDENT, password_hash=hash_password(PASSWORD), status="active", user_type="student",
                access_type="paid", max_devices=2, is_active=True)
    db.add(user)
    db.commit()
    db.add(Ledger(reference="old_buy", user_id=user.id, device_id=None, plan_id="plan_1day",
                  amount_kobo=30000, status="success", created_at=utc_now()))
    db.commit()
    db.close()

    resp = admin.delete("/api/admin/plans/plan_1day")
    assert resp.status_code == 409
    assert "switched off instead" in resp.json()["detail"]
    db = SessionLocal()
    assert db.get(Plan, "plan_1day").is_active is False
    assert db.scalar(select(Ledger).where(Ledger.reference == "old_buy")) is not None
    db.close()


def test_a_restart_does_not_switch_a_switched_off_plan_back_on():
    db = SessionLocal()
    db.get(Plan, "plan_1day").is_active = False
    db.commit()
    db.close()
    seed_plans(engine)
    db = SessionLocal()
    assert db.get(Plan, "plan_1day").is_active is False
    db.close()
