from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.routers.admin import router as admin_router
from app.routers.admin_counts import router as admin_counts_router
from app.routers.admin_create import router as admin_create_router
from app.routers.admin_delete import router as admin_delete_router
from app.routers.history import router as history_router
from app.routers.admin_finance import router as admin_finance_router
from app.routers.admin_referrals import router as admin_referrals_router
from app.routers.admin_network import router as admin_network_router
from app.routers.admin_users import router as admin_users_router
from app.routers.announcements import admin_router as announcements_admin_router
from app.routers.announcements import public as announcements_public_router
from app.routers.auth import router as auth_router
from app.routers.devices import router as devices_router
from app.routers.login import router as login_router
from app.routers.me import router as me_router
from app.routers.payments import router as payments_router
from app.routers.router_access import router as router_access_router
from app.routers.plans import router as plans_router
from app.routers.points import router as points_router
from app.routers.webhook import router as webhook_router

settings = get_settings()

def parse_origins(value: str) -> list[str]:
    """FRONTEND_ORIGIN may list several origins, separated by commas."""
    return [o.strip() for o in value.split(",") if o.strip()]


app = FastAPI(title="MAPOLY WiFi Portal API", version="0.1.0")


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """Every 422 uses the same shape as the rest of the API: {"detail": "<string>"}.

    The frontend shows `detail` to the user, so it must be a string, and it must not
    echo the submitted value back.
    """
    first = exc.errors()[0]
    field = str(first["loc"][-1]) if first.get("loc") else "request"
    return JSONResponse(
        status_code=422,
        content={"detail": f"Invalid value for {field}."},
    )

# Only the portal's own origin may call the API from a browser (Section 8).
app.add_middleware(
    CORSMiddleware,
    allow_origins=parse_origins(settings.FRONTEND_ORIGIN),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


for router in (
    # Registered before admin_users, whose /users/{user_id} would otherwise match /users/counts.
    admin_counts_router,
    login_router,
    auth_router,
    me_router,
    devices_router,
    plans_router,
    payments_router,
    router_access_router,
    points_router,
    admin_router,
    admin_users_router,
    admin_network_router,
    admin_finance_router,
    admin_referrals_router,
    admin_delete_router,
    admin_create_router,
    history_router,
    announcements_public_router,
    announcements_admin_router,
    webhook_router,
):
    app.include_router(router)
