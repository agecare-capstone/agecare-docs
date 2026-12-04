"""Alimentación e hidratación del adulto mayor (DAC05-95)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import Alert, FluidLog
from app.services.nutrition import check_no_intake
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def test_caregiver_logs_meals_and_family_sees_the_day(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    C, F = auth(cg["access_token"]), auth(fam["access_token"])

    breakfast = await client.post(f"{API}/patients/{pid}/meals", json={"meal_type": "Desayuno", "percent_eaten": 100}, headers=C)
    assert breakfast.status_code == 201, breakfast.text
    assert breakfast.json()["meal_type"] == "breakfast" and breakfast.json()["label"] == "Desayuno"
    lunch = await client.post(
        f"{API}/patients/{pid}/meals",
        json={"meal_type": "almuerzo", "percent_eaten": 50, "note": "No quiso la sopa"},
        headers=C,
    )
    assert lunch.status_code == 201, lunch.text

    day = (await client.get(f"{API}/patients/{pid}/nutrition", headers=F)).json()
    summary = {m["meal_type"]: m["percent_eaten"] for m in day["meals_summary"]}
    assert summary == {"breakfast": 100, "lunch": 50, "snack": None, "dinner": None}
    assert [m["note"] for m in day["meals"]] == [None, "No quiso la sopa"]
    assert day["meals"][0]["author_name"] == "Rosa Pérez"
    assert day["last_intake_at"] is not None


async def test_family_also_logs_meals_and_fluids(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    C, F = auth(cg["access_token"]), auth(fam["access_token"])

    dinner = await client.post(f"{API}/patients/{pid}/meals", json={"meal_type": "cena", "percent_eaten": 75}, headers=F)
    assert dinner.status_code == 201, dinner.text
    water = await client.post(f"{API}/patients/{pid}/fluids", json={"glasses": 1}, headers=F)
    assert water.status_code == 201, water.text

    # La cuidadora ve lo que registró la familia.
    day = (await client.get(f"{API}/patients/{pid}/nutrition", headers=C)).json()
    summary = {m["meal_type"]: m["percent_eaten"] for m in day["meals_summary"]}
    assert summary["dinner"] == 75
    assert day["meals"][0]["author_name"] == "Carolina Ramírez"
    assert day["last_intake_at"] is not None


async def test_glasses_of_water_count_against_the_daily_goal(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    C, F = auth(cg["access_token"]), auth(fam["access_token"])
    for _ in range(2):
        assert (await client.post(f"{API}/patients/{pid}/fluids", json={}, headers=C)).status_code == 201
    tea = await client.post(f"{API}/patients/{pid}/fluids", json={"amount_ml": 200, "kind": "té"}, headers=C)
    assert tea.status_code == 201, tea.text

    fluids = (await client.get(f"{API}/patients/{pid}/nutrition", headers=F)).json()["fluids"]
    assert fluids["total_ml"] == 700
    assert fluids["goal_ml"] == 1500 and fluids["goal_glasses"] == 6
    assert fluids["percent_of_goal"] == 47
    assert [e["kind"] for e in fluids["entries"]] == ["water", "water", "tea"]


async def test_goal_and_alert_are_configurable(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    res = await client.put(
        f"{API}/patients/{pid}/nutrition/settings",
        json={"hydration_goal_ml": 2000, "glass_ml": 200, "no_intake_alert_hours": 4},
        headers=F,
    )
    assert res.status_code == 200, res.text
    assert res.json() == {"hydration_goal_ml": 2000, "glass_ml": 200, "goal_glasses": 10, "no_intake_alert_hours": 4}

    # Un vaso ahora son 200 ml.
    await client.post(f"{API}/patients/{pid}/fluids", json={"glasses": 1}, headers=auth(cg["access_token"]))
    assert (await client.get(f"{API}/patients/{pid}/nutrition", headers=F)).json()["fluids"]["total_ml"] == 200

    off = await client.put(f"{API}/patients/{pid}/nutrition/settings", json={"no_intake_alert_hours": 0}, headers=F)
    assert off.json()["no_intake_alert_hours"] is None


async def test_validation_and_permissions(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    bad = await client.post(f"{API}/patients/{pid}/meals", json={"meal_type": "lunch", "percent_eaten": 150}, headers=C)
    assert bad.status_code == 422
    future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    late = await client.post(f"{API}/patients/{pid}/fluids", json={"glasses": 1, "logged_at": future}, headers=C)
    assert late.status_code == 422

    stranger = auth((await register(client, "otra@agecare.cl"))["access_token"])
    assert (await client.get(f"{API}/patients/{pid}/nutrition", headers=stranger)).status_code == 403
    meal = {"meal_type": "lunch", "percent_eaten": 50}
    assert (await client.post(f"{API}/patients/{pid}/meals", json=meal, headers=stranger)).status_code == 403


async def test_a_mistaken_entry_can_be_deleted_by_its_author(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    fluid = (await client.post(f"{API}/patients/{pid}/fluids", json={"glasses": 1}, headers=C)).json()
    assert (await client.delete(f"{API}/fluids/{fluid['fluid_id']}", headers=C)).status_code == 204
    day = (await client.get(f"{API}/patients/{pid}/nutrition", headers=C)).json()
    assert day["fluids"]["total_ml"] == 0


async def test_no_intake_alert_is_created_once_and_only_during_the_day(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    await client.put(
        f"{API}/patients/{pid}/nutrition/settings", json={"no_intake_alert_hours": 3}, headers=auth(fam["access_token"])
    )
    # Hora fija en Santiago (UTC-3 en enero): 15:00 local, sin registros desde las 08:00 = 7 horas.
    afternoon = datetime(2030, 1, 15, 18, 0, tzinfo=UTC)
    night = datetime(2030, 1, 16, 2, 0, tzinfo=UTC)  # 23:00 local
    async with SessionLocal() as session:
        assert await check_no_intake(session, now=night) == 0
        assert await check_no_intake(session, now=afternoon) == 1
        assert await check_no_intake(session, now=afternoon + timedelta(minutes=5)) == 0  # no se repite
        await session.commit()
        alert = (await session.scalars(select(Alert).where(Alert.type == "no_intake"))).one()
        assert alert.severity == "warning" and str(alert.patient_id) == pid


async def test_no_alert_when_the_patient_drank_recently(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await client.put(
        f"{API}/patients/{pid}/nutrition/settings", json={"no_intake_alert_hours": 3}, headers=auth(fam["access_token"])
    )
    drank = datetime(2030, 1, 15, 15, 0, tzinfo=UTC)  # 12:00 local
    await client.post(f"{API}/patients/{pid}/fluids", json={"glasses": 1}, headers=auth(cg["access_token"]))
    async with SessionLocal() as session:
        # Se registró "ahora"; para la prueba se fija su hora a las 12:00 locales del día de la prueba.
        fluid = (await session.scalars(select(FluidLog))).one()
        fluid.logged_at = drank
        await session.commit()
        assert await check_no_intake(session, now=drank + timedelta(hours=2)) == 0
        assert await check_no_intake(session, now=drank + timedelta(hours=4)) == 1
