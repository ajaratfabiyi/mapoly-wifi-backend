"""Which account types may buy a plan. A plan with no audience is open to everyone.

Account types are the ones on users.user_type. Staff are lecturers and visitors are guests.
"""

from app.models import Plan

AUDIENCES = ("student", "lecturer", "guest", "gated")


def parse_audience(value: str | None) -> list[str]:
    if not value:
        return []
    return [item for item in value.split(",") if item]


def encode_audience(types: list[str]) -> str | None:
    """Store the list without duplicates. An empty list means everyone, stored as None."""
    cleaned: list[str] = []
    for item in types:
        if item in AUDIENCES and item not in cleaned:
            cleaned.append(item)
    return ",".join(cleaned) or None


def plan_allowed_for(plan: Plan, user_type: str | None) -> bool:
    allowed = parse_audience(plan.audience)
    if not allowed:
        return True
    return user_type is not None and user_type in allowed
