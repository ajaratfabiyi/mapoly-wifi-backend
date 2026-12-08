"""Referrals and admin paging. Uses SQLite and Redis, like the other route tests."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.database import SessionLocal, engine
from app.db_setup import seed_plans
from app.main import app
from app.models import Base, Ledger, PointsEntry, User
from app.radius_database import radius_engine
from app.redis_client import get_redis
from app.security.passwords import hash_password
from app.services.payments import APPLIED, apply_successful_charge
from app.services.referrals import DEFAULT_PURCHASE_POINTS, find_referrer
from app.utils.time import utc_now
from radius_schema import radius_tables

PASSWORD = "secret123"
REFERRER = "owner@mapoly.edu.ng"
REFEREE = "newstudent@mapoly.edu.ng"
MAC_REFERRER = "A4:C3:F0:88:92:01"
MAC_REFEREE = "A4:C3:F0:88:92:02"
MAC_NEW = "A4:C3:F0:88:92:03"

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


def add_user(email, is_admin=False, user_type="student") -> int:
    db = SessionLocal()
    user = User(
        email=email,
        password_hash=hash_password(PASSWORD),
        status="active",
        user_type=user_type,
        access_type="paid",
        max_devices=2,
        is_active=True,
        is_admin=is_admin,
    )
    db.add(user)
    db.commit()
    user_id = user.id
    db.close()
    return user_id


def sign_in(email, mac) -> TestClient:
    client = TestClient(app, base_url="https://testserver")
    resp = client.post("/api/login", json={"email": email, "password": PASSWORD, "mac": mac, "ip": "10.30.2.25"})
    assert resp.status_code == 200, resp.text
    return client


def register(email, mac, referral_code=None):
    client = TestClient(app, base_url="https://testserver")
    body = {"user_type": "student", "email": email, "password": PASSWORD, "mac": mac, "ip": "10.30.2.30"}
    if referral_code is not None:
        body["referral_code"] = referral_code
    return client.post("/api/auth/register", json=body)


def referral_code_of(client: TestClient) -> str:
    return client.get("/api/me/referral").json()["code"]


def user_row(email) -> User:
    db = SessionLocal()
    user = db.scalar(select(User).where(User.email == email))
    db.close()
    return user


def points_of(email) -> int:
    db = SessionLocal()
    balance = db.scalar(select(User.points).where(User.email == email))
    db.close()
    return balance


def pay_for_plan(user_email, client, plan_id, reference, amount_kobo):
    """Create a pending cash ledger row for the user's device and apply the charge."""
    db = SessionLocal()
    user = db.scalar(select(User).where(User.email == user_email))
    device_id = client.get("/api/me").json()["devices"][0]["id"]
    now = utc_now()
    db.add(Ledger(reference=reference, user_id=user.id, device_id=device_id, plan_id=plan_id,
                  amount_kobo=amount_kobo, status="pending", created_at=now))
    db.commit()
    db.close()
    db = SessionLocal()
    assert apply_successful_charge(db, reference, amount_kobo, now, now) == APPLIED
    db.close()


# ---------- codes and sign-up ----------


def test_summary_creates_a_stable_code_for_the_user():
    add_user(REFERRER)
    client = sign_in(REFERRER, MAC_REFERRER)
    first = client.get("/api/me/referral").json()
    second = client.get("/api/me/referral").json()
    assert first["code"] == second["code"]
    assert len(first["code"]) == 8
    assert first["referred_count"] == 0 and first["earnings_points"] == 0
    assert first["purchase_points"] == DEFAULT_PURCHASE_POINTS


def test_sign_up_with_a_valid_code_links_the_new_account():
    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))

    resp = register(REFEREE, MAC_REFEREE, referral_code=code.lower())  # codes are not case sensitive
    assert resp.status_code == 201, resp.text

    referee = user_row(REFEREE)
    assert referee.referred_by_id == user_row(REFERRER).id


def test_sign_up_with_an_unknown_code_is_refused_and_creates_nothing():
    resp = register(REFEREE, MAC_REFEREE, referral_code="NOSUCHCD")
    assert resp.status_code == 422
    assert "not valid" in resp.json()["detail"]
    assert user_row(REFEREE) is None


def test_sign_up_without_a_code_still_works():
    resp = register(REFEREE, MAC_REFEREE, referral_code="   ")
    assert resp.status_code == 201, resp.text
    assert user_row(REFEREE).referred_by_id is None


def test_find_referrer_ignores_spaces_and_case():
    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))
    db = SessionLocal()
    assert find_referrer(db, f"  {code.lower()} ").email == REFERRER
    assert find_referrer(db, "   ") is None
    db.close()


# ---------- rewards ----------


def test_referrer_earns_a_fixed_amount_on_every_cash_purchase_by_the_referee():
    admin = admin_client()
    assert set_rules(admin, 0, 25).status_code == 200
    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))
    assert register(REFEREE, MAC_REFEREE, referral_code=code).status_code == 201
    referee_client = sign_in(REFEREE, MAC_REFEREE)

    # The price of the plan does not change the reward: 25 points each time.
    pay_for_plan(REFEREE, referee_client, "plan_weekly", "ref_first", 200000)
    assert points_of(REFERRER) == 25
    entry = SessionLocal().scalar(select(PointsEntry).where(PointsEntry.reference == "ref_first", PointsEntry.user_id == user_row(REFERRER).id))
    assert (entry.delta, entry.reason) == (25, "referral")

    pay_for_plan(REFEREE, referee_client, "plan_1day", "ref_second", 30000)
    assert points_of(REFERRER) == 50
    assert user_row(REFEREE).referral_rewarded_at is not None


def test_summary_reports_referrals_and_earnings():
    admin = admin_client()
    set_rules(admin, 0, 30)
    add_user(REFERRER)
    referrer_client = sign_in(REFERRER, MAC_REFERRER)
    code = referral_code_of(referrer_client)
    assert register(REFEREE, MAC_REFEREE, referral_code=code).status_code == 201
    pay_for_plan(REFEREE, sign_in(REFEREE, MAC_REFEREE), "plan_1day", "ref_sum", 30000)

    summary = referrer_client.get("/api/me/referral").json()
    assert summary["referred_count"] == 1
    assert summary["rewarded_count"] == 1
    assert summary["earnings_points"] == 30
    assert summary["points_balance"] == 30


def test_a_free_purchase_pays_no_reward():
    # Points paid for a plan (no cash) must not trigger a referral reward.
    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))
    assert register(REFEREE, MAC_REFEREE, referral_code=code).status_code == 201
    assert points_of(REFERRER) == 0


# ---------- admin paging ----------


def admin_client():
    add_user("admin@mapoly.edu.ng", is_admin=True)
    return sign_in("admin@mapoly.edu.ng", "A4:C3:F0:88:93:01")


def test_admin_total_counts_every_match_not_just_the_page():
    client = admin_client()
    for i in range(25):
        add_user(f"gated{i}@mapoly.edu.ng", user_type="gated")
    total = client.get("/api/admin/users/total").json()["total"]
    assert total == 26  # 25 gated accounts plus the admin who is signed in

    page = client.get("/api/admin/users?limit=20&offset=0").json()
    assert len(page) == 20


def test_admin_list_and_total_filter_by_user_type():
    client = admin_client()
    for i in range(3):
        add_user(f"gated{i}@mapoly.edu.ng", user_type="gated")
    add_user("plain@mapoly.edu.ng")

    gated_total = client.get("/api/admin/users/total?user_type=gated").json()["total"]
    assert gated_total == 3
    gated = client.get("/api/admin/users?user_type=gated&limit=20&offset=0").json()
    assert len(gated) == 3
    assert {row["user_type"] for row in gated} == {"gated"}


def test_admin_total_respects_the_search_text():
    client = admin_client()
    add_user("ada@mapoly.edu.ng")
    add_user("bola@mapoly.edu.ng")
    assert client.get("/api/admin/users/total?q=ada").json()["total"] == 1


# ---------- admin-set rules ----------


def set_rules(client, signup_points, purchase_points):
    return client.put("/api/admin/referral-settings",
                      json={"signup_points": signup_points, "purchase_points": purchase_points})


def test_defaults_are_no_rewards():
    client = admin_client()
    assert client.get("/api/admin/referral-settings").json() == {"signup_points": 0, "purchase_points": 0}


def test_admin_sets_points_for_a_sign_up_and_the_referrer_is_paid_on_registration():
    admin = admin_client()
    assert set_rules(admin, 50, 0).status_code == 200

    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))
    assert register(REFEREE, MAC_REFEREE, referral_code=code).status_code == 201

    assert points_of(REFERRER) == 50
    # Signing up is not a purchase, so nothing is marked as a referral that bought yet.
    assert user_row(REFEREE).referral_rewarded_at is None


def test_sign_up_points_are_paid_once_per_referee():
    admin = admin_client()
    set_rules(admin, 50, 30)
    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))
    assert register(REFEREE, MAC_REFEREE, referral_code=code).status_code == 201
    pay_for_plan(REFEREE, sign_in(REFEREE, MAC_REFEREE), "plan_1day", "ref_once", 30000)
    assert points_of(REFERRER) == 50 + 30


def test_admin_points_apply_to_later_purchases():
    admin = admin_client()
    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))
    assert register(REFEREE, MAC_REFEREE, referral_code=code).status_code == 201
    assert set_rules(admin, 0, 40).status_code == 200  # changed after sign-up
    pay_for_plan(REFEREE, sign_in(REFEREE, MAC_REFEREE), "plan_1day", "ref_pts", 30000)
    assert points_of(REFERRER) == 40


def test_zero_points_stops_purchase_rewards():
    admin = admin_client()
    set_rules(admin, 0, 0)
    add_user(REFERRER)
    code = referral_code_of(sign_in(REFERRER, MAC_REFERRER))
    assert register(REFEREE, MAC_REFEREE, referral_code=code).status_code == 201
    pay_for_plan(REFEREE, sign_in(REFEREE, MAC_REFEREE), "plan_1day", "ref_zero", 30000)
    assert points_of(REFERRER) == 0


def test_referee_summary_shows_the_sign_up_points_rule():
    admin = admin_client()
    set_rules(admin, 40, 15)
    add_user(REFERRER)
    client = sign_in(REFERRER, MAC_REFERRER)
    summary = client.get("/api/me/referral").json()
    assert summary["signup_points"] == 40
    assert summary["purchase_points"] == 15


def test_only_admins_can_change_the_rules_and_values_are_checked():
    add_user(REFERRER)
    member = sign_in(REFERRER, MAC_REFERRER)
    assert set_rules(member, 50, 10).status_code == 403
    assert member.get("/api/admin/referral-settings").status_code == 403

    admin = admin_client()
    assert set_rules(admin, -1, 10).status_code == 422
    assert set_rules(admin, 10, 100001).status_code == 422
    assert set_rules(admin, 10, 10).status_code == 200


def test_changing_the_rules_is_recorded_in_the_admin_log():
    admin = admin_client()
    set_rules(admin, 25, 12)
    db = SessionLocal()
    from app.models import AdminAction
    entry = db.scalar(select(AdminAction).where(AdminAction.action == "update_referral_settings"))
    db.close()
    assert "signup 25 pts, purchase 12 pts" in entry.detail
