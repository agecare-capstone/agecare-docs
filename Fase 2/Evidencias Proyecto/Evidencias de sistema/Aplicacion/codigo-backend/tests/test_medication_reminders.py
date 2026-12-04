"""A la hora de cada toma se avisa al adulto mayor, a la cuidadora y a la familia; el familiar también programa remedios."""

import uuid
from datetime import date, timedelta

import pytest

from app.db.session import SessionLocal
from app.models import ScheduledDose
from app.services import push
from app.services.doses import send_due_reminders
from tests.conftest import API, auth
from tests.test_elder_agenda import _elder
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio
TOMORROW = (date.today() + timedelta(days=1)).isoformat()


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        if user_ids:
            calls.append({"user_ids": {str(u) for u in user_ids}, "title": title, "body": body, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)
    return calls


async def _me(client, user) -> str:
    return (await client.get(f"{API}/users/me", headers=auth(user["access_token"]))).json()["user_id"]


async def _circle(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    ids = {k: await _me(client, u) for k, u in {"fam": fam, "cg": cg, "elder": elder}.items()}
    return fam, cg, pid, ids


async def _doses(client, pid, headers) -> list[dict]:
    return (await client.get(f"{API}/patients/{pid}/doses", params={"date": TOMORROW}, headers=headers)).json()["items"]


async def _run_at(dose_id: str, minutes_after: float = 1) -> int:
    async with SessionLocal() as session:
        dose = await session.get(ScheduledDose, uuid.UUID(dose_id))
        count = await send_due_reminders(session, now=dose.scheduled_at + timedelta(minutes=minutes_after))
        await session.commit()
        return count


def _to(sent, user_id):
    return [s for s in sent if user_id in s["user_ids"]]


async def test_family_schedules_and_everyone_is_reminded_on_time(client, sent):
    fam, _cg, pid, ids = await _circle(client)
    F = auth(fam["access_token"])
    med = await client.post(
        f"{API}/patients/{pid}/medications", json={"name": "Losartán", "dose": "50 mg", "times": ["08:00"]}, headers=F
    )
    assert med.status_code == 201, med.text
    dose_id = (await _doses(client, pid, F))[0]["dose_id"]
    sent.clear()

    # Un minuto antes no avisa; a la hora sí.
    assert await _run_at(dose_id, minutes_after=-1) == 0
    assert await _run_at(dose_id) == 1

    elder = _to(sent, ids["elder"])
    assert len(elder) == 1
    assert elder[0]["title"] == "Hora de tu remedio"
    assert elder[0]["body"] == "Son las 08:00: toma Losartán 50 mg."
    assert "dose_id" not in elder[0]["data"]  # la confirmación de la toma es de la cuidadora

    caregiver = _to(sent, ids["cg"])
    assert len(caregiver) == 1
    assert caregiver[0]["title"] == "Hora del remedio · Elena Ramírez"
    assert caregiver[0]["data"]["dose_id"] == dose_id
    assert caregiver[0]["data"]["type"] == "dose_reminder"

    # La familia también se entera de la hora de la toma, sin dose_id (confirmarla es de la cuidadora).
    family = _to(sent, ids["fam"])
    assert len(family) == 1
    assert family[0]["title"] == "Hora del remedio · Elena Ramírez"
    assert family[0]["body"] == "08:00: le toca Losartán 50 mg."
    assert family[0]["data"]["type"] == "dose_reminder"
    assert "dose_id" not in family[0]["data"]

    # Cada toma se avisa una sola vez.
    sent.clear()
    assert await _run_at(dose_id, minutes_after=2) == 0
    assert sent == []


async def test_doses_at_the_same_time_go_in_one_reminder(client, sent):
    _fam, cg, pid, ids = await _circle(client)
    C = auth(cg["access_token"])
    for name, dose in (("Losartán", "50 mg"), ("Metformina", "850 mg")):
        res = await client.post(f"{API}/patients/{pid}/medications", json={"name": name, "dose": dose, "times": ["09:00"]}, headers=C)
        assert res.status_code == 201
    dose_id = (await _doses(client, pid, C))[0]["dose_id"]
    sent.clear()

    assert await _run_at(dose_id) == 2
    elder = _to(sent, ids["elder"])
    assert len(elder) == 1 and elder[0]["title"] == "Hora de tus remedios"
    assert "Losartán 50 mg" in elder[0]["body"] and "Metformina 850 mg" in elder[0]["body"]
    caregiver = _to(sent, ids["cg"])
    assert len(caregiver) == 1 and "dose_id" not in caregiver[0]["data"]


async def test_taken_late_and_muted_doses_are_not_reminded(client, sent):
    _fam, cg, pid, ids = await _circle(client)
    C = auth(cg["access_token"])
    await client.post(f"{API}/patients/{pid}/medications", json={"name": "Losartán", "dose": "50 mg", "times": ["08:00", "20:00"]}, headers=C)
    first, second = (await _doses(client, pid, C))[:2]

    # Pasada la media hora ya no se avisa (por ejemplo, si la API estuvo caída).
    sent.clear()
    assert await _run_at(first["dose_id"], minutes_after=45) == 0

    # Ya administrada: no se recuerda.
    assert (await client.post(f"{API}/doses/{first['dose_id']}/log", json={"status": "taken"}, headers=C)).status_code == 200
    assert await _run_at(first["dose_id"]) == 0

    # La cuidadora apagó los recordatorios de medicación: solo le llega al adulto mayor.
    res = await client.put(f"{API}/users/me/notification-settings", json={"medication_reminders": False}, headers=C)
    assert res.status_code == 200, res.text
    assert await _run_at(second["dose_id"]) == 1
    assert _to(sent, ids["cg"]) == [] and len(_to(sent, ids["elder"])) == 1


async def test_a_postponed_dose_is_reminded_again_at_the_new_time(client, sent):
    _fam, cg, pid, ids = await _circle(client)
    C = auth(cg["access_token"])
    await client.post(f"{API}/patients/{pid}/medications", json={"name": "Losartán", "dose": "50 mg", "times": ["08:00"]}, headers=C)
    dose_id = (await _doses(client, pid, C))[0]["dose_id"]
    assert await _run_at(dose_id) == 1

    async with SessionLocal() as session:
        dose = await session.get(ScheduledDose, uuid.UUID(dose_id))
        dose.status, dose.postponed_until = "postponed", dose.scheduled_at + timedelta(hours=1)
        await session.commit()

    sent.clear()
    assert await _run_at(dose_id, minutes_after=30) == 0  # todavía no es la nueva hora
    assert await _run_at(dose_id, minutes_after=61) == 1
    assert _to(sent, ids["elder"])[0]["body"] == "Son las 09:00: toma Losartán 50 mg."
