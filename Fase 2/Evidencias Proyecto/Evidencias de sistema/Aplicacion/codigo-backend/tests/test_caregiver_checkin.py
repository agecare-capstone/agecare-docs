"""Check-in de turno de la cuidadora y tareas diarias (DAC05-202, DAC05-203)."""

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from app.db.session import SessionLocal
from app.models import CaregiverCheckin, CareTask
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver


async def _invite(client, fam, pid, role, email):
    res = await client.post(f"{API}/patients/{pid}/invitations", json={"role": role}, headers=auth(fam["access_token"]))
    return await register(client, email, invitation_token=res.json()["code"])


async def _task(client, headers, pid, title, hour, recurrence="daily"):
    # Hora en el día local del paciente (America/Santiago), no en UTC.
    at = datetime.now(ZoneInfo("America/Santiago")).replace(hour=hour, minute=0, second=0, microsecond=0)
    res = await client.post(
        f"{API}/patients/{pid}/tasks",
        json={"category": "meal", "title": title, "scheduled_at": at.isoformat(), "recurrence": recurrence},
        headers=headers,
    )
    assert res.status_code == 201, res.text
    return res.json()["task_id"]


async def test_caregiver_check_in_and_check_out(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])

    res = await client.post(f"{API}/caregivers/check-in", json={"patient_id": pid, "notes": "Llegué 10 min antes"}, headers=C)
    assert res.status_code == 201, res.text
    body = res.json()
    me = (await client.get(f"{API}/users/me", headers=C)).json()["user_id"]
    assert body["patient_id"] == pid and body["caregiver_id"] == me
    assert body["is_open"] is True and body["check_out_at"] is None and body["notes"] == "Llegué 10 min antes"

    again = await client.post(f"{API}/caregivers/check-in", json={"patient_id": pid}, headers=C)
    assert again.status_code == 409 and again.json()["error"]["code"] == "CHECKIN_ALREADY_OPEN"

    today = (await client.get(f"{API}/caregiver/today", headers=C)).json()
    assert today["active_checkin"]["checkin_id"] == body["checkin_id"]

    out = await client.post(f"{API}/caregivers/check-out", json={"patient_id": pid}, headers=C)
    assert out.status_code == 200 and out.json()["is_open"] is False and out.json()["check_out_at"]
    assert (await client.get(f"{API}/caregiver/today", headers=C)).json()["active_checkin"] is None

    twice = await client.post(f"{API}/caregivers/check-out", json={"patient_id": pid}, headers=C)
    assert twice.status_code == 409 and twice.json()["error"]["code"] == "NO_OPEN_CHECKIN"

    # Después del check-out se puede abrir un turno nuevo.
    assert (await client.post(f"{API}/caregivers/check-in", json={"patient_id": pid}, headers=C)).status_code == 201


async def test_check_in_from_the_current_app_is_stored(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    res = await client.post(f"{API}/patients/{pid}/checkin", json={"type": "in"}, headers=C)
    assert res.status_code == 201 and res.json()["shift_status"] == "checked_in"
    assert res.json()["checkin"]["is_open"] is True
    await client.post(f"{API}/patients/{pid}/checkin", json={"type": "out"}, headers=C)

    async with SessionLocal() as session:
        rows = (await session.scalars(select(CaregiverCheckin))).all()
    assert len(rows) == 1 and rows[0].check_out_at is not None


async def test_only_caregiver_or_admin_family_can_write(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    relative = await _invite(client, fam, pid, "family", "hijo@agecare.cl")
    R = auth(relative["access_token"])
    task_id = await _task(client, auth(cg["access_token"]), pid, "Desayuno", 9)

    denied = await client.post(f"{API}/caregivers/check-in", json={"patient_id": pid}, headers=R)
    assert denied.status_code == 403
    assert (await client.patch(f"{API}/daily-tasks/{task_id}", json={"status": "completed"}, headers=R)).status_code == 403
    # El familiar invitado sí puede leer las tareas.
    assert (await client.get(f"{API}/patients/{pid}/daily-tasks", headers=R)).status_code == 200

    # El familiar administrador (quien creó el paciente) también puede marcar.
    ok = await client.patch(f"{API}/daily-tasks/{task_id}", json={"status": "completed"}, headers=auth(fam["access_token"]))
    assert ok.status_code == 200

    stranger = await register(client, "ajeno@agecare.cl", "Persona Ajena")
    assert (await client.get(f"{API}/patients/{pid}/daily-tasks", headers=auth(stranger["access_token"]))).status_code == 403
    assert (await client.post(f"{API}/caregivers/check-in", json={"patient_id": pid})).status_code == 401


async def test_daily_tasks_are_ordered_and_change_status(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    lunch = await _task(client, C, pid, "Almuerzo", 13)
    breakfast = await _task(client, C, pid, "Desayuno", 9)

    listed = (await client.get(f"{API}/patients/{pid}/daily-tasks", headers=C)).json()
    assert {t["task_id"] for t in listed["items"]} == {breakfast, lunch}
    times = [t["scheduled_time"] for t in listed["items"]]
    assert times == sorted(times)
    assert {t["status"] for t in listed["items"]} == {"pending"}

    done = await client.patch(f"{API}/daily-tasks/{breakfast}", json={"status": "completed"}, headers=C)
    assert done.status_code == 200 and done.json()["status"] == "completed" and done.json()["completed_at"]

    no_reason = await client.patch(f"{API}/daily-tasks/{lunch}", json={"status": "skipped"}, headers=C)
    assert no_reason.status_code == 400 and no_reason.json()["error"]["code"] == "SKIP_REASON_REQUIRED"
    skipped = await client.patch(
        f"{API}/daily-tasks/{lunch}", json={"status": "skipped", "note": "Comió en el hospital"}, headers=C
    )
    assert skipped.json()["status"] == "skipped" and skipped.json()["note"] == "Comió en el hospital"

    by_id = {t["task_id"]: t for t in (await client.get(f"{API}/patients/{pid}/daily-tasks", headers=C)).json()["items"]}
    assert (by_id[breakfast]["status"], by_id[lunch]["status"]) == ("completed", "skipped")

    # El último estado queda también en daily_tasks.
    async with SessionLocal() as session:
        task = await session.get(CareTask, uuid.UUID(breakfast))
    assert task.status == "completed" and task.completed_by is not None

    reset = await client.patch(f"{API}/daily-tasks/{breakfast}", json={"status": "pending"}, headers=C)
    assert reset.json()["status"] == "pending" and reset.json()["completed_at"] is None


async def test_daily_tasks_by_date(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    task = await _task(client, C, pid, "Paseo", 17)
    await client.patch(f"{API}/daily-tasks/{task}", json={"status": "completed"}, headers=C)

    later = (datetime.now(ZoneInfo("America/Santiago")) + timedelta(days=2)).date().isoformat()
    future = (await client.get(f"{API}/patients/{pid}/daily-tasks", params={"date": later}, headers=C)).json()
    assert future["date"] == later
    assert [t["status"] for t in future["items"] if t["task_id"] == task] == ["pending"]


async def test_tables_match_the_agreed_model(client):
    async with SessionLocal() as session:
        rows = await session.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_name IN ('caregiver_checkins', 'daily_tasks')"
            )
        )
        cols = {(r[0], r[1]) for r in rows.all()}
        check = await session.scalar(
            text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_daily_tasks_status'")
        )
        indexes = (
            (
                await session.execute(
                    text("SELECT indexdef FROM pg_indexes WHERE tablename IN ('caregiver_checkins', 'daily_tasks')")
                )
            )
            .scalars()
            .all()
        )
    for c in ("id", "caregiver_id", "patient_id", "check_in_at", "check_out_at", "notes", "created_at"):
        assert ("caregiver_checkins", c) in cols
    for c in ("id", "patient_id", "title", "category", "scheduled_time", "status", "completed_at", "completed_by"):
        assert ("daily_tasks", c) in cols
    assert all(s in check for s in ("pending", "completed", "skipped"))
    assert any("(patient_id, scheduled_time)" in d for d in indexes)
    assert any("(caregiver_id, check_in_at)" in d for d in indexes)
