"""Cubre las partes del modelo normalizado: listas en tablas hijas, valores calculados
(calificación) y estados por día (tareas), verificando que la API responda igual que el contrato."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import PatientMember, User
from tests.conftest import API, auth, register

pytestmark = pytest.mark.asyncio


async def _family_with_patient(client):
    fam = await register(client, "fam@agecare.cl", "Carolina Ramírez")
    res = await client.post(
        f"{API}/patients",
        json={"full_name": "Elena Ramírez", "birth_date": "1948-03-12", "conditions": ["Hipertensión", "Artrosis", "Hipertensión"]},
        headers=auth(fam["access_token"]),
    )
    return fam, res.json()["patient_id"]


async def _invite(client, fam, pid, role, email, name):
    code = (await client.post(f"{API}/patients/{pid}/invitations", json={"role": role}, headers=auth(fam["access_token"]))).json()["code"]
    return await register(client, email, name, invitation_token=code)


async def test_patient_conditions_are_child_rows(client):
    fam, pid = await _family_with_patient(client)
    F = auth(fam["access_token"])
    detail = (await client.get(f"{API}/patients/{pid}", headers=F)).json()
    assert detail["conditions"] == ["Artrosis", "Hipertensión"]  # sin duplicados
    patched = await client.patch(f"{API}/patients/{pid}", json={"conditions": ["Hipertensión", "Diabetes tipo 2"]}, headers=F)
    assert patched.status_code == 200 and patched.json()["conditions"] == ["Diabetes tipo 2", "Hipertensión"]


async def test_medication_times_and_days(client):
    fam, pid = await _family_with_patient(client)
    cg = await _invite(client, fam, pid, "caregiver", "cg@agecare.cl", "Rosa Pérez")
    C = auth(cg["access_token"])
    med = (await client.post(
        f"{API}/patients/{pid}/medications",
        json={"name": "Vitamina D", "dose": "1000 UI", "times": ["20:00", "08:00", "08:00"], "days_of_week": [4, 0, 2]},
        headers=C,
    )).json()
    assert med["times"] == ["08:00", "20:00"] and med["days_of_week"] == [0, 2, 4]
    patched = await client.patch(f"{API}/patients/{pid}/medications/{med['medication_id']}", json={"times": ["09:00"], "days_of_week": []}, headers=C)
    assert patched.json()["times"] == ["09:00"] and patched.json()["days_of_week"] is None


async def test_elder_checkin_shows_in_journal_without_duplicating(client):
    fam, pid = await _family_with_patient(client)
    elder = await _invite(client, fam, pid, "elder", "elena@agecare.cl", "Elena Ramírez")
    E = auth(elder["access_token"])
    assert (await client.post(f"{API}/patients/{pid}/checkin", json={"feeling": "regular"}, headers=E)).status_code == 201
    again = await client.post(f"{API}/patients/{pid}/checkin", json={"feeling": "good"}, headers=E)
    assert again.status_code == 201
    journal = (await client.get(f"{API}/patients/{pid}/observations", headers=auth(fam["access_token"]))).json()
    assert journal["total"] == 1 and journal["items"][0]["text"] == "Me siento bien hoy."
    assert journal["items"][0]["category"] == "mood"


async def test_daily_task_has_status_per_day(client):
    fam, pid = await _family_with_patient(client)
    cg = await _invite(client, fam, pid, "caregiver", "cg@agecare.cl", "Rosa Pérez")
    C = auth(cg["access_token"])
    task = (await client.post(
        f"{API}/patients/{pid}/tasks",
        json={"category": "meal", "title": "Almuerzo", "recurrence": "daily", "scheduled_at": datetime.now(UTC).isoformat()},
        headers=C,
    )).json()
    done = await client.post(f"{API}/tasks/{task['task_id']}/status", json={"status": "done"}, headers=C)
    assert done.json()["status"] == "done"
    today_tasks = (await client.get(f"{API}/patients/{pid}/tasks", headers=C)).json()["items"]
    assert next(t for t in today_tasks if t["task_id"] == task["task_id"])["status"] == "done"
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    next_day = (await client.get(f"{API}/patients/{pid}/tasks", params={"date": tomorrow}, headers=C)).json()["items"]
    assert next(t for t in next_day if t["task_id"] == task["task_id"])["status"] == "pending"


async def test_caregiver_profile_lists_and_computed_rating(client):
    fam, pid = await _family_with_patient(client)
    cg = await _invite(client, fam, pid, "caregiver", "cg@agecare.cl", "Rosa Pérez")
    C, F = auth(cg["access_token"]), auth(fam["access_token"])
    profile = (await client.put(
        f"{API}/caregiver/profile",
        json={"headline": "Técnico en enfermería", "specialties": ["demencia", "movilidad reducida"], "languages": ["español"],
              "zones": ["Ñuñoa", "Providencia"], "certifications": [{"name": "Primeros auxilios", "issuer": "Cruz Roja", "year": 2022}],
              "is_listed": True},
        headers=C,
    )).json()
    assert profile["zones"] == ["Providencia", "Ñuñoa"] and profile["certifications"][0]["issuer"] == "Cruz Roja"
    assert profile["rating_avg"] is None and profile["reviews_count"] == 0

    found = (await client.get(f"{API}/marketplace/caregivers", params={"zone": "providencia", "specialty": "DEMENCIA"}, headers=F)).json()
    assert found["total"] == 1
    assert (await client.get(f"{API}/marketplace/caregivers", params={"zone": "Maipú"}, headers=F)).json()["total"] == 0

    review = await client.post(f"{API}/marketplace/caregivers/{profile['profile_id']}/reviews", json={"rating": 4}, headers=F)
    assert review.status_code == 201
    card = (await client.get(f"{API}/marketplace/caregivers/{profile['profile_id']}", headers=F)).json()
    assert card["rating_avg"] == 4.0 and card["reviews_count"] == 1
    again = await client.post(f"{API}/marketplace/caregivers/{profile['profile_id']}/reviews", json={"rating": 5}, headers=F)
    assert again.status_code == 409


async def test_app_preferences_and_locked_alerts(client):
    fam, _ = await _family_with_patient(client)
    F = auth(fam["access_token"])
    res = await client.put(f"{API}/users/me/notification-settings", json={"chat_push": False, "digest_daily": True}, headers=F)
    assert res.json()["chat_push"] is False and res.json()["digest_daily"] is True
    locked = await client.put(
        f"{API}/users/me/notification-settings", json={"items": [{"alert_type": "sos", "push_enabled": False}]}, headers=F
    )
    assert locked.status_code == 400 and locked.json()["error"]["code"] == "CRITICAL_ALERT_LOCKED"


async def test_database_rejects_values_outside_domain(client):
    """Regla 10 de Codd: la integridad vive en la base, no solo en la API."""
    _, pid = await _family_with_patient(client)
    async with SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == "fam@agecare.cl"))
        session.add(PatientMember(patient_id=pid, user_id=user_id, role="superadmin", joined_at=datetime.now(UTC)))
        with pytest.raises(Exception) as exc:
            await session.commit()
        assert "ck_patient_members_role" in str(exc.value)
