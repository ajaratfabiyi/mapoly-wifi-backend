"""Sign-in on the website (no router, so no MAC): the account is checked, no device is bound."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.database import SessionLocal, engine
from app.main import app
from app.models import Base, User, UserDevice
from app.radius_database import radius_engine
from app.redis_client import get_redis
from app.security.passwords import hash_password
from radius_schema import radius_tables

EMAIL = "website@mapoly.edu.ng"
PASSWORD = "Password1!"
RADIUS_TABLES = radius_tables()


@pytest.fixture(autouse=True)
def clean_state():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with radius_engine.begin() as conn:
        for name, ddl in RADIUS_TABLES.items():
            conn.execute(text(f"DROP TABLE IF EXISTS {name}"))
            conn.execute(text(ddl))
    get_redis().flushdb()
    db = SessionLocal()
    db.add(User(
        email=EMAIL,
        password_hash=hash_password(PASSWORD),
        status="active",
        user_type="student",
        access_type="paid",
        is_active=True,
    ))
    db.commit()
    db.close()
    yield


def test_website_sign_in_without_mac_succeeds_and_binds_no_device():
    client = TestClient(app)

    resp = client.post("/api/login", json={"email": EMAIL, "password": PASSWORD})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["token"] is None
    assert body["has_active_plan"] is False
    db = SessionLocal()
    assert db.scalar(select(func.count()).select_from(UserDevice)) == 0
    db.close()


def test_website_sign_in_without_mac_checks_the_password():
    client = TestClient(app)

    resp = client.post("/api/login", json={"email": EMAIL, "password": "wrong-pass"})

    assert resp.status_code == 401
