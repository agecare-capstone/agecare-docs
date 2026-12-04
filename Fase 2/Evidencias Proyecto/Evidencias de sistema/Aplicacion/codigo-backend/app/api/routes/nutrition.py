"""Alimentación e hidratación del adulto mayor (DAC05-95, propuesta de Claudia).

La cuidadora registra cada comida con cuánto comió y los vasos de líquido; el adulto mayor
también confirma sus comidas desde su app. La familia ve el resumen del día junto a la
bitácora. Aviso opcional si pasan X horas sin registrar ingesta.
"""

import unicodedata
import uuid
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select

from app.api.deps import CAREGIVER, ELDER, FAMILY, CurrentUser, DbSession, load_member
from app.core.errors import ApiError, forbidden, not_found
from app.core.timeutil import dt, local_day_bounds, local_today, now_utc, uid
from app.models import FluidLog, MealLog, User
from app.services import nutrition as svc
from app.services.family import notify_family

FLUID_LABELS = {"water": "agua", "juice": "jugo", "tea": "té", "milk": "leche", "soup": "sopa", "other": "líquido"}

router = APIRouter(tags=["Alimentación e hidratación"])

MealType = Literal["breakfast", "lunch", "dinner", "snack"]
FluidKind = Literal["water", "juice", "tea", "milk", "soup", "other"]
MEAL_LABELS = {"breakfast": "Desayuno", "lunch": "Almuerzo", "dinner": "Cena", "snack": "Colación"}
# Como lo dice el adulto mayor al confirmar su comida ("comió el almuerzo").
MEAL_WITH_ARTICLE = {"breakfast": "el desayuno", "lunch": "el almuerzo", "dinner": "la cena", "snack": "la once"}
PORTION_TEXT = {0: "nada", 25: "poco", 50: "la mitad", 75: "casi todo", 100: "todo"}
MEAL_ORDER = ["breakfast", "lunch", "snack", "dinner"]
# La app (y la gente) usa los nombres en español; en Chile "once" es la comida de la tarde.
MEAL_ALIASES = {
    "desayuno": "breakfast",
    "almuerzo": "lunch",
    "cena": "dinner",
    "comida": "dinner",
    "colacion": "snack",
    "once": "snack",
    "merienda": "snack",
}
FLUID_ALIASES = {"agua": "water", "jugo": "juice", "te": "tea", "leche": "milk", "sopa": "soup", "otro": "other"}


def _plain(value: str) -> str:
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return " ".join(text.lower().split())


class MealIn(BaseModel):
    meal_type: MealType
    percent_eaten: int = Field(ge=0, le=100, description="Cuánto comió: 0, 25, 50, 75 o 100")
    note: str | None = Field(default=None, max_length=500)
    logged_at: datetime | None = None

    @field_validator("meal_type", mode="before")
    @classmethod
    def _meal(cls, value):
        return MEAL_ALIASES.get(_plain(value), value) if isinstance(value, str) else value


class FluidIn(BaseModel):
    glasses: int | None = Field(default=None, ge=1, le=8, description="Vasos (cada uno = glass_ml)")
    amount_ml: int | None = Field(default=None, ge=1, le=2000)
    kind: FluidKind = "water"
    logged_at: datetime | None = None

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, value):
        return FLUID_ALIASES.get(_plain(value), value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _amount(self):
        if self.glasses is None and self.amount_ml is None:
            self.glasses = 1
        return self


class NutritionSettingsIn(BaseModel):
    hydration_goal_ml: int | None = Field(default=None, ge=250, le=5000)
    glass_ml: int | None = Field(default=None, ge=50, le=1000)
    # 0 o null apaga el aviso.
    no_intake_alert_hours: int | None = Field(default=None, ge=0, le=24)


def _when(value: datetime | None) -> datetime:
    if value is None:
        return now_utc()
    if value.tzinfo is None:
        raise ApiError(422, "VALIDATION_ERROR", "logged_at debe incluir zona horaria.")
    if value > now_utc():
        raise ApiError(422, "VALIDATION_ERROR", "No se puede registrar una ingesta en el futuro.")
    return value


async def _names(session, ids: set) -> dict:
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    return dict((await session.execute(select(User.id, User.full_name).where(User.id.in_(ids)))).all())


def _settings_out(cfg) -> dict:
    return {
        "hydration_goal_ml": cfg.hydration_goal_ml,
        "glass_ml": cfg.glass_ml,
        "goal_glasses": round(cfg.hydration_goal_ml / cfg.glass_ml),
        "no_intake_alert_hours": cfg.no_intake_alert_hours,
    }


def _meal_out(m: MealLog, names: dict) -> dict:
    return {
        "meal_id": uid(m.id),
        "meal_type": m.meal_type,
        "label": MEAL_LABELS[m.meal_type],
        "percent_eaten": m.percent_eaten,
        "note": m.note,
        "logged_at": dt(m.logged_at),
        "author_name": names.get(m.author_id),
    }


def _fluid_out(f: FluidLog, names: dict) -> dict:
    return {
        "fluid_id": uid(f.id),
        "amount_ml": f.amount_ml,
        "kind": f.kind,
        "logged_at": dt(f.logged_at),
        "author_name": names.get(f.author_id),
    }


@router.post("/patients/{patient_id}/meals", status_code=201, summary="Registrar una comida")
async def create_meal(patient_id: uuid.UUID, body: MealIn, user: CurrentUser, session: DbSession) -> dict:
    # La cuidadora y la familia registran lo que comió el adulto mayor; él también confirma sus comidas.
    patient, member = await load_member(session, user, patient_id, {CAREGIVER, FAMILY, ELDER})
    by_elder = member.role == ELDER
    meal = MealLog(
        patient_id=patient_id,
        author_id=user.id,
        meal_type=body.meal_type,
        percent_eaten=body.percent_eaten,
        note=(body.note or "").strip() or None,
        logged_at=_when(body.logged_at),
        created_at=now_utc(),
    )
    session.add(meal)
    await session.flush()
    if by_elder:
        # Lo confirmó el propio adulto mayor: se enteran la familia y también la cuidadora.
        portion = PORTION_TEXT.get(meal.percent_eaten, f"{meal.percent_eaten} %")
        detail = f"comió {MEAL_WITH_ARTICLE[meal.meal_type]} ({portion})."
        roles = (FAMILY, CAREGIVER)
    else:
        detail = f"{MEAL_LABELS[meal.meal_type]}: comió el {meal.percent_eaten} %."
        roles = (FAMILY,)
    if meal.note:
        detail += f" {meal.note}"
    await notify_family(
        session, patient, user, kind="meal", title="Comida registrada", detail=detail, data={"meal_id": meal.id},
        roles=roles,
    )
    return _meal_out(meal, {user.id: user.full_name})


@router.post("/patients/{patient_id}/fluids", status_code=201, summary="Registrar líquidos (vasos)")
async def create_fluid(patient_id: uuid.UUID, body: FluidIn, user: CurrentUser, session: DbSession) -> dict:
    # La cuidadora y la familia registran lo que comió y tomó el adulto mayor.
    patient, _ = await load_member(session, user, patient_id, {CAREGIVER, FAMILY})
    cfg = await svc.settings_for(session, patient_id)
    amount = body.amount_ml if body.amount_ml is not None else body.glasses * cfg.glass_ml
    fluid = FluidLog(
        patient_id=patient_id,
        author_id=user.id,
        amount_ml=min(amount, 2000),
        kind=body.kind,
        logged_at=_when(body.logged_at),
        created_at=now_utc(),
    )
    session.add(fluid)
    await session.flush()
    await notify_family(
        session, patient, user, kind="fluid", title="Líquidos registrados",
        detail=f"tomó {fluid.amount_ml} ml de {FLUID_LABELS[fluid.kind]}.", data={"fluid_id": fluid.id},
    )
    return _fluid_out(fluid, {user.id: user.full_name})


async def _delete(session, user: User, model, item_id: uuid.UUID) -> None:
    item = await session.get(model, item_id)
    if item is None:
        raise not_found()
    _, member = await load_member(session, user, item.patient_id)
    # Corrige un registro equivocado: quien lo hizo o el familiar administrador.
    if item.author_id != user.id and not (member.role == FAMILY and member.is_owner):
        raise forbidden()
    await session.delete(item)


@router.delete("/meals/{meal_id}", status_code=204, summary="Borrar una comida registrada por error")
async def delete_meal(meal_id: uuid.UUID, user: CurrentUser, session: DbSession) -> None:
    await _delete(session, user, MealLog, meal_id)


@router.delete("/fluids/{fluid_id}", status_code=204, summary="Borrar un registro de líquido por error")
async def delete_fluid(fluid_id: uuid.UUID, user: CurrentUser, session: DbSession) -> None:
    await _delete(session, user, FluidLog, fluid_id)


@router.get(
    "/patients/{patient_id}/nutrition",
    summary="Resumen de alimentación e hidratación del día",
    description="Comidas con su porcentaje consumido, líquidos contra la meta diaria y última ingesta. "
    "`date` por defecto es hoy en la zona horaria del paciente. Cualquier miembro del círculo puede verlo.",
)
async def nutrition_day(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    request: Request,
    day: date | None = Query(default=None, alias="date"),
) -> dict:
    patient, _ = await load_member(session, user, patient_id, request=request)
    day = day or local_today(patient.timezone)
    start, end = local_day_bounds(day, patient.timezone)
    cfg = await svc.settings_for(session, patient_id)
    meals = (
        await session.scalars(
            select(MealLog)
            .where(MealLog.patient_id == patient_id, MealLog.logged_at >= start, MealLog.logged_at <= end)
            .order_by(MealLog.logged_at)
        )
    ).all()
    fluids = (
        await session.scalars(
            select(FluidLog)
            .where(FluidLog.patient_id == patient_id, FluidLog.logged_at >= start, FluidLog.logged_at <= end)
            .order_by(FluidLog.logged_at)
        )
    ).all()
    names = await _names(session, {m.author_id for m in meals} | {f.author_id for f in fluids})
    total_ml = sum(f.amount_ml for f in fluids)
    by_type: dict[str, int | None] = dict.fromkeys(MEAL_ORDER)
    for m in meals:  # la última de cada tipo manda (p. ej. si se corrigió)
        by_type[m.meal_type] = m.percent_eaten
    last = await svc.last_intake_at(session, patient_id)
    return {
        "date": day.isoformat(),
        "meals": [_meal_out(m, names) for m in meals],
        "meals_summary": [{"meal_type": t, "label": MEAL_LABELS[t], "percent_eaten": by_type[t]} for t in MEAL_ORDER],
        "fluids": {
            "total_ml": total_ml,
            "glasses": round(total_ml / cfg.glass_ml, 1),
            "goal_ml": cfg.hydration_goal_ml,
            "goal_glasses": round(cfg.hydration_goal_ml / cfg.glass_ml),
            "percent_of_goal": min(100, round(100 * total_ml / cfg.hydration_goal_ml)),
            "entries": [_fluid_out(f, names) for f in fluids],
        },
        "last_intake_at": dt(last) if last else None,
        "settings": _settings_out(cfg),
    }


@router.get("/patients/{patient_id}/nutrition/settings", summary="Meta de líquidos y aviso de ingesta")
async def get_settings(patient_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id)
    return _settings_out(await svc.settings_for(session, patient_id))


@router.put("/patients/{patient_id}/nutrition/settings", summary="Configurar meta de líquidos y aviso")
async def put_settings(patient_id: uuid.UUID, body: NutritionSettingsIn, user: CurrentUser, session: DbSession) -> dict:
    await load_member(session, user, patient_id, {FAMILY, CAREGIVER})
    cfg = await svc.settings_for(session, patient_id)
    values = body.model_dump(exclude_unset=True)
    if values.get("hydration_goal_ml") is not None:
        cfg.hydration_goal_ml = values["hydration_goal_ml"]
    if values.get("glass_ml") is not None:
        cfg.glass_ml = values["glass_ml"]
    if "no_intake_alert_hours" in values:
        cfg.no_intake_alert_hours = values["no_intake_alert_hours"] or None
    cfg.updated_at = now_utc()
    await session.flush()
    return _settings_out(cfg)
