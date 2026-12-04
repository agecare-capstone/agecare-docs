"""Agenda del adulto mayor: remedios de la semana, comidas y citas médicas."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver

SANTIAGO = ZoneInfo("America/Santiago")


async def _elder(client, fam, pid):
    inv = await client.post(f"{API}/patients/{pid}/invitations", json={"role": "elder"}, headers=auth(fam["access_token"]))
    assert inv.status_code == 201, inv.text
    return await register(client, "elena@agecare.cl", "Elena Ramírez", invitation_token=inv.json()["code"])


async def test_elder_sees_the_week_of_doses_but_cannot_edit_them(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    E, C = auth(elder["access_token"]), auth(cg["access_token"])
    med = {"name": "Losartán", "dose": "50 mg", "times": ["08:00", "20:00"]}
    assert (await client.post(f"{API}/patients/{pid}/medications", json=med, headers=C)).status_code == 201

    # El adulto mayor no puede agregar ni cambiar remedios.
    assert (await client.post(f"{API}/patients/{pid}/medications", json=med, headers=E)).status_code == 403

    # Desde mañana: las tomas de hoy que ya pasaron no se generan al crear el remedio.
    tomorrow = (datetime.now(SANTIAGO) + timedelta(days=1)).date().isoformat()
    week = await client.get(f"{API}/patients/{pid}/doses", params={"date": tomorrow, "days": 7}, headers=E)
    assert week.status_code == 200, week.text
    items = week.json()["items"]
    days = {datetime.fromisoformat(d["scheduled_at"].replace("Z", "+00:00")).astimezone(SANTIAGO).date() for d in items}
    assert len(items) == 14 and len(days) == 7
    assert {d["medication_name"] for d in items} == {"Losartán"} and {d["dose"] for d in items} == {"50 mg"}

    one_day = (await client.get(f"{API}/patients/{pid}/doses", params={"date": tomorrow}, headers=E)).json()["items"]
    assert len(one_day) == 2  # sin days, sigue siendo un solo día

    assert (await client.get(f"{API}/patients/{pid}/doses", params={"days": 30}, headers=E)).status_code == 422


async def test_tasks_created_from_the_app_and_elder_agenda(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    E, C = auth(elder["access_token"]), auth(cg["access_token"])
    now = datetime.now(SANTIAGO)

    # Así envía hoy la app la tarea: categoría en español y la fecha en "due".
    lunch = await client.post(
        f"{API}/patients/{pid}/tasks",
        json={"title": "Almuerzo", "category": "Alimentación", "due": now.replace(hour=13, minute=0).isoformat()},
        headers=C,
    )
    assert lunch.status_code == 201, lunch.text
    assert lunch.json()["category"] == "meal" and lunch.json()["scheduled_at"]

    visit = (now + timedelta(days=3)).replace(hour=10, minute=30, second=0, microsecond=0)
    appointment = await client.post(
        f"{API}/patients/{pid}/tasks",
        json={"title": "Control con cardiólogo", "category": "Cita médica", "due": visit.isoformat()},
        headers=C,
    )
    assert appointment.status_code == 201 and appointment.json()["category"] == "appointment"

    meals = (await client.get(f"{API}/patients/{pid}/daily-tasks", params={"category": "meal"}, headers=E)).json()
    assert [t["title"] for t in meals["items"]] == ["Almuerzo"] and meals["items"][0]["status"] == "pending"

    upcoming = (
        await client.get(f"{API}/patients/{pid}/daily-tasks", params={"days": 7, "category": "appointment"}, headers=E)
    ).json()
    assert [(t["title"], t["date"], t["scheduled_time"]) for t in upcoming["items"]] == [
        ("Control con cardiólogo", visit.date().isoformat(), "10:30")
    ]
    assert upcoming["days"] == 7 and date.fromisoformat(upcoming["date"]) == now.date()

    other = await client.post(f"{API}/patients/{pid}/tasks", json={"title": "Leer el diario", "category": "Compañía"}, headers=C)
    assert other.status_code == 201 and other.json()["category"] == "other"
