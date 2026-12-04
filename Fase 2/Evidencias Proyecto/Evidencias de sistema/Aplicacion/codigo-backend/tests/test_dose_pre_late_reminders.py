"""5 minutos antes de cada toma, y 5 minutos después si sigue sin confirmar, se avisa a la
cuidadora y a la familia. El adulto mayor sigue recibiendo solo el aviso de la hora."""

import uuid
from datetime import timedelta

import pytest

from app.db.session import SessionLocal
from app.models import ScheduledDose
from app.services import push
from app.services.doses import send_late_reminders, send_pre_reminders
from tests.conftest import API, auth
from tests.test_medication_reminders import _circle, _doses, _to

pytestmark = pytest.mark.asyncio


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        if user_ids:
            calls.append({"user_ids": {str(u) for u in user_ids}, "title": title, "body": body, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)
    return calls


async def _run(fn, dose_id: str, minutes_after: float) -> int:
    async with SessionLocal() as session:
        dose = await session.get(ScheduledDose, uuid.UUID(dose_id))
        count = await fn(session, now=dose.scheduled_at + timedelta(minutes=minutes_after))
        await session.commit()
        return count


async def _losartan(client, user, pid, times=("08:00",)) -> list[dict]:
    H = auth(user["access_token"])
    res = await client.post(
        f"{API}/patients/{pid}/medications", json={"name": "Losartán", "dose": "50 mg", "times": list(times)}, headers=H
    )
    assert res.status_code == 201, res.text
    return await _doses(client, pid, H)


async def test_caregiver_and_family_are_warned_five_minutes_before(client, sent):
    fam, _cg, pid, ids = await _circle(client)
    dose_id = (await _losartan(client, fam, pid))[0]["dose_id"]
    sent.clear()

    assert await _run(send_pre_reminders, dose_id, minutes_after=-6) == 0
    assert await _run(send_pre_reminders, dose_id, minutes_after=-5) == 1

    for who in ("cg", "fam"):
        msgs = _to(sent, ids[who])
        assert len(msgs) == 1
        assert msgs[0]["title"] == "En 5 minutos · Elena Ramírez"
        assert msgs[0]["body"] == "A las 08:00 toca Losartán 50 mg."
        assert msgs[0]["data"]["type"] == "dose_pre_reminder"
    assert _to(sent, ids["elder"]) == []

    # Una sola vez, y nunca a la hora o después (ese es el aviso de la hora).
    sent.clear()
    assert await _run(send_pre_reminders, dose_id, minutes_after=-3) == 0
    assert await _run(send_pre_reminders, dose_id, minutes_after=0) == 0
    assert sent == []


async def test_unconfirmed_dose_is_warned_five_minutes_after(client, sent):
    _fam, cg, pid, ids = await _circle(client)
    dose_id = (await _losartan(client, cg, pid))[0]["dose_id"]
    sent.clear()

    assert await _run(send_late_reminders, dose_id, minutes_after=4) == 0
    assert await _run(send_late_reminders, dose_id, minutes_after=5) == 1

    caregiver = _to(sent, ids["cg"])
    assert len(caregiver) == 1
    assert caregiver[0]["title"] == "Remedio sin confirmar · Elena Ramírez"
    assert caregiver[0]["body"] == "La toma de las 08:00 (Losartán 50 mg) aún no se confirma."
    assert caregiver[0]["data"]["dose_id"] == dose_id  # abre la confirmación de la toma
    family = _to(sent, ids["fam"])
    assert len(family) == 1 and "dose_id" not in family[0]["data"]
    assert _to(sent, ids["elder"]) == []

    sent.clear()
    assert await _run(send_late_reminders, dose_id, minutes_after=6) == 0
    assert sent == []


async def test_confirmed_or_too_old_doses_are_not_warned_late(client, sent):
    _fam, cg, pid, _ids = await _circle(client)
    C = auth(cg["access_token"])
    first, second = (await _losartan(client, cg, pid, times=("08:00", "20:00")))[:2]
    sent.clear()

    # Ya administrada: no hay aviso de "sin confirmar".
    assert (await client.post(f"{API}/doses/{first['dose_id']}/log", json={"status": "taken"}, headers=C)).status_code == 200
    sent.clear()  # registrar la toma ya avisa a la familia que se administró; aquí interesa solo el aviso tardío
    assert await _run(send_late_reminders, first["dose_id"], minutes_after=5) == 0

    # Si el proceso no corrió a tiempo (API caída), pasada la media hora ya no se avisa.
    assert await _run(send_late_reminders, second["dose_id"], minutes_after=40) == 0
    assert sent == []


async def test_family_that_muted_medication_reminders_is_not_warned(client, sent):
    fam, _cg, pid, ids = await _circle(client)
    dose_id = (await _losartan(client, fam, pid))[0]["dose_id"]
    res = await client.put(
        f"{API}/users/me/notification-settings", json={"medication_reminders": False}, headers=auth(fam["access_token"])
    )
    assert res.status_code == 200, res.text
    sent.clear()

    assert await _run(send_pre_reminders, dose_id, minutes_after=-5) == 1
    assert _to(sent, ids["fam"]) == [] and len(_to(sent, ids["cg"])) == 1


async def test_a_postponed_dose_is_warned_again_for_the_new_time(client, sent):
    _fam, cg, pid, ids = await _circle(client)
    dose_id = (await _losartan(client, cg, pid))[0]["dose_id"]
    assert await _run(send_pre_reminders, dose_id, minutes_after=-5) == 1
    assert await _run(send_late_reminders, dose_id, minutes_after=5) == 1

    async with SessionLocal() as session:
        dose = await session.get(ScheduledDose, uuid.UUID(dose_id))
        dose.status, dose.postponed_until = "postponed", dose.scheduled_at + timedelta(hours=1)
        await session.commit()

    sent.clear()
    assert await _run(send_pre_reminders, dose_id, minutes_after=55) == 1
    assert await _run(send_late_reminders, dose_id, minutes_after=65) == 1
    assert _to(sent, ids["fam"])[0]["body"] == "A las 09:00 toca Losartán 50 mg."
