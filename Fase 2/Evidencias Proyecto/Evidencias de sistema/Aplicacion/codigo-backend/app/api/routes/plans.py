"""Plan Premium de la cuenta, para cualquier rol (DAC05-33).

La familia contrata Premium con una compra de prueba (sandbox) desde la app; la cuenta
cambia a Premium de inmediato y el asistente IA deja de tener tope diario.
"""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser, DbSession
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.timeutil import dt
from app.services import plans

router = APIRouter(tags=["Plan Premium"])

BENEFITS = [
    {"code": "care_circle", "name": "Círculo de cuidado, alertas y bitácora", "included_free": True, "included_premium": True},
    {"code": "nutrition", "name": "Alimentación e hidratación", "included_free": True, "included_premium": True},
    {
        "code": "assistant_unlimited",
        "name": f"Asistente IA sin límite (gratis: {plans.FREE_DAILY_QUESTIONS} preguntas al día)",
        "included_free": False,
        "included_premium": True,
    },
    {"code": "health_summary", "name": "Resumen de salud de 30, 60 y 90 días", "included_free": True, "included_premium": True},
]


class UpgradeIn(BaseModel):
    store: Literal["google_play", "app_store"] = "google_play"
    purchase_token: str = Field(default="", max_length=1024)


async def _plan_out(session, user) -> dict:
    sub = await plans.subscription(session, user.id)
    premium = sub.plan == "premium"
    used = await plans.questions_today(session, user.id)
    return {
        "plan": sub.plan,
        "valid_until": dt(sub.valid_until) if premium and sub.valid_until else None,
        "assistant": {
            "daily_limit": None if premium else plans.FREE_DAILY_QUESTIONS,
            "used_today": used,
            "remaining_today": None if premium else max(0, plans.FREE_DAILY_QUESTIONS - used),
        },
        "benefits": BENEFITS,
    }


@router.get("/users/me/plan", summary="Mi plan (gratis o Premium)")
async def get_my_plan(user: CurrentUser, session: DbSession) -> dict:
    return await _plan_out(session, user)


@router.post("/users/me/plan/upgrade", summary="Pasar a Premium (compra de prueba)")
async def upgrade_my_plan(user: CurrentUser, session: DbSession, body: UpgradeIn | None = None) -> dict:
    body = body or UpgradeIn()
    sub = await plans.subscription(session, user.id)
    if sub.plan == "premium":
        raise ApiError(409, "ALREADY_PREMIUM", "Ya tienes un plan premium activo.")
    # La validación del recibo con las tiendas queda para producción; fuera de ella la
    # compra se acepta como prueba (sandbox), igual que el plan de la cuidadora.
    if get_settings().app_env == "prod":
        raise ApiError(400, "INVALID_PURCHASE", "No pudimos validar la compra. Revisa tu método de pago e intenta de nuevo.")
    plans.activate_sandbox(sub, body.store, body.purchase_token)
    await session.flush()
    return await _plan_out(session, user)
