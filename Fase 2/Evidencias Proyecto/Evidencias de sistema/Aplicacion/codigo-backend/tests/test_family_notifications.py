"""Todo lo que la cuidadora registra del adulto mayor le llega a la familia como push."""

from datetime import date, timedelta

import pytest

from app.services import push
from tests.conftest import API, auth
from tests.test_documents_api import _upload
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        calls.append({"user_ids": {str(u) for u in user_ids}, "title": title, "body": body, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)
    return calls


async def _ids(client, fam, cg):
    family_id = (await client.get(f"{API}/users/me", headers=auth(fam["access_token"]))).json()["user_id"]
    caregiver_id = (await client.get(f"{API}/users/me", headers=auth(cg["access_token"]))).json()["user_id"]
    return family_id, caregiver_id


def _of(sent: list[dict], kind: str) -> list[dict]:
    return [s for s in sent if s["data"].get("type") == kind]


async def _medication(client, pid, C) -> tuple[str, str]:
    med = await client.post(
        f"{API}/patients/{pid}/medications", json={"name": "Losartán", "dose": "50 mg", "times": ["09:00"]}, headers=C
    )
    assert med.status_code == 201, med.text
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    doses = (await client.get(f"{API}/patients/{pid}/doses", params={"date": tomorrow}, headers=C)).json()["items"]
    return med.json()["medication_id"], doses[0]["dose_id"]


async def test_every_caregiver_record_reaches_only_the_family(client, sent):
    fam, cg, pid = await setup_family_and_caregiver(client)
    family_id, caregiver_id = await _ids(client, fam, cg)
    C = auth(cg["access_token"])

    async def ok(res, code=201):
        assert res.status_code == code, res.text

    await ok(await client.post(f"{API}/patients/{pid}/checkin", json={"type": "in"}, headers=C))
    await ok(await client.post(f"{API}/patients/{pid}/handover-notes", json={"text": "Durmió poco"}, headers=C))
    await ok(await client.post(
        f"{API}/patients/{pid}/incidents", json={"type": "pain", "severity": "medium", "description": "Dolor de rodilla"},
        headers=C,
    ))
    task = await client.post(f"{API}/patients/{pid}/tasks", json={"title": "Caminar 15 min", "category": "activity"}, headers=C)
    await ok(task)
    await ok(await client.post(f"{API}/tasks/{task.json()['task_id']}/status", json={"status": "done"}, headers=C), 200)
    await ok(await client.post(f"{API}/patients/{pid}/meals", json={"meal_type": "almuerzo", "percent_eaten": 75}, headers=C))
    await ok(await client.post(f"{API}/patients/{pid}/fluids", json={"glasses": 2}, headers=C))
    await ok(await client.post(f"{API}/patients/{pid}/vitals/manual", json={"type": "heart_rate", "value": 72}, headers=C))
    med_id, dose_id = await _medication(client, pid, C)
    # La dosis va antes del cambio: modificar el remedio regenera las dosis futuras.
    await ok(await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=C), 200)
    await ok(await client.patch(f"{API}/patients/{pid}/medications/{med_id}", json={"dose": "100 mg"}, headers=C), 200)
    await ok(await client.delete(f"{API}/patients/{pid}/medications/{med_id}", headers=C), 204)
    upload_id, _ = await _upload(client, C)
    await ok(await client.post(
        f"{API}/patients/{pid}/documents", json={"upload_id": upload_id, "title": "Control presión"}, headers=C
    ))
    await ok(await client.post(f"{API}/patients/{pid}/checkin", json={"type": "out"}, headers=C))

    expected = {
        "shift_start": "Inicio de turno · Elena Ramírez",
        "handover": "Nota de relevo · Elena Ramírez",
        "incident": "Incidente moderado · Elena Ramírez",
        "task_created": "Nueva tarea · Elena Ramírez",
        "task": "Tarea realizada · Elena Ramírez",
        "meal": "Comida registrada · Elena Ramírez",
        "fluid": "Líquidos registrados · Elena Ramírez",
        "vital_manual": "Medición registrada · Elena Ramírez",
        "dose_logged": "Remedio administrado · Elena Ramírez",
        "document": "Nuevo documento · Elena Ramírez",
        "shift_end": "Fin de turno · Elena Ramírez",
    }
    for kind, title in expected.items():
        got = _of(sent, kind)
        assert len(got) == 1, (kind, got)
        assert got[0]["title"] == title
        assert got[0]["user_ids"] == {family_id}, kind
        assert got[0]["body"].startswith("Rosa Pérez: ")
        assert got[0]["data"]["patient_id"] == pid

    medication = [s["title"] for s in _of(sent, "medication")]
    assert medication == [
        "Nuevo remedio en el plan · Elena Ramírez",
        "Remedio modificado · Elena Ramírez",
        "Remedio suspendido · Elena Ramírez",
    ]
    assert all(caregiver_id not in s["user_ids"] for s in sent if s["data"].get("type") != "alert")
    # La app abre la pantalla de confirmar toma (de la cuidadora) si el push trae dose_id.
    assert all("dose_id" not in s["data"] for s in sent if s["data"].get("type") != "alert")
    assert _of(sent, "meal")[0]["body"] == "Rosa Pérez: Almuerzo: comió el 75 %."
    assert _of(sent, "vital_manual")[0]["body"] == "Rosa Pérez: midió ritmo cardíaco: 72 bpm."


async def test_skipping_a_medication_from_tasks_alerts_the_family(client, sent):
    """Antes, omitir el remedio desde Tareas u Hoy no generaba alerta (ni la generaba después el job)."""
    fam, cg, pid = await setup_family_and_caregiver(client)
    family_id, _ = await _ids(client, fam, cg)
    C, F = auth(cg["access_token"]), auth(fam["access_token"])
    _, dose_id = await _medication(client, pid, C)

    res = await client.post(f"{API}/tasks/{dose_id}/status", json={"status": "skipped", "note": "Vomitó"}, headers=C)
    assert res.status_code == 200, res.text

    alerts = (await client.get(f"{API}/users/me/alerts", headers=F)).json()["items"]
    missed = [a for a in alerts if a["type"] == "missed_dose"]
    assert len(missed) == 1
    assert "Motivo: Vomitó" in missed[0]["detail"]
    pushed = [s for s in _of(sent, "alert") if s["data"]["alert_type"] == "missed_dose"]
    assert any(family_id in s["user_ids"] for s in pushed)

    # Marcarla como dada desde Tareas avisa como remedio administrado.
    sent.clear()
    await client.post(f"{API}/tasks/{dose_id}/status", json={"status": "done"}, headers=C)
    assert [s["title"] for s in _of(sent, "dose_logged")] == ["Remedio administrado · Elena Ramírez"]


async def test_repeating_the_same_action_does_not_repeat_the_notice(client, sent):
    _fam, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    task = (await client.post(f"{API}/patients/{pid}/tasks", json={"title": "Ducha"}, headers=C)).json()["task_id"]

    for _ in range(2):
        await client.post(f"{API}/tasks/{task}/status", json={"status": "done"}, headers=C)
        await client.post(f"{API}/patients/{pid}/checkin", json={"type": "in"}, headers=C)
    assert len(_of(sent, "task")) == 1
    assert len(_of(sent, "shift_start")) == 1

    # Volver a "pendiente" no avisa.
    await client.post(f"{API}/tasks/{task}/status", json={"status": "pending"}, headers=C)
    assert len(_of(sent, "task")) == 1


async def test_daily_task_and_contract_check_in_notify_the_family(client, sent):
    fam, cg, pid = await setup_family_and_caregiver(client)
    family_id, _ = await _ids(client, fam, cg)
    C = auth(cg["access_token"])

    assert (await client.post(f"{API}/caregivers/check-in", json={"patient_id": pid}, headers=C)).status_code == 201
    task = (await client.post(f"{API}/patients/{pid}/tasks", json={"title": "Almuerzo"}, headers=C)).json()["task_id"]
    skip = await client.patch(f"{API}/daily-tasks/{task}", json={"status": "skipped", "note": "No quiso"}, headers=C)
    assert skip.status_code == 200, skip.text
    assert (await client.post(f"{API}/caregivers/check-out", json={"patient_id": pid}, headers=C)).status_code == 200

    assert [s["title"] for s in _of(sent, "task")] == ["Tarea omitida · Elena Ramírez"]
    assert _of(sent, "task")[0]["body"] == "Rosa Pérez: Almuerzo (No quiso)"
    assert len(_of(sent, "shift_start")) == 1 and len(_of(sent, "shift_end")) == 1
    assert all(s["user_ids"] == {family_id} for s in sent if s["data"]["type"] != "alert")


async def test_critical_incident_stays_an_alert_without_a_second_notice(client, sent):
    _fam, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    res = await client.post(
        f"{API}/patients/{pid}/incidents", json={"type": "fall", "severity": "critical", "description": "Se cayó"},
        headers=C,
    )
    assert res.json()["alert_triggered"] is True
    assert _of(sent, "incident") == []
    assert [s["data"]["alert_type"] for s in _of(sent, "alert")] == ["fall", "fall"]  # familia y cuidadoras


async def test_elder_check_in_reaches_only_the_family(client, sent):
    from tests.test_elder_agenda import _elder

    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    family_id, caregiver_id = await _ids(client, fam, cg)
    E = auth(elder["access_token"])

    assert (await client.post(f"{API}/patients/{pid}/checkin", json={"feeling": "bad"}, headers=E)).status_code == 201
    # Repetir el mismo estado no repite el aviso; cambiarlo sí avisa.
    await client.post(f"{API}/patients/{pid}/checkin", json={"feeling": "bad"}, headers=E)
    await client.post(f"{API}/patients/{pid}/checkin", json={"feeling": "good"}, headers=E)

    got = _of(sent, "elder_checkin")
    assert [s["title"] for s in got] == ["Hoy se siente mal · Elena Ramírez", "Hoy se siente bien · Elena Ramírez"]
    assert got[0]["body"] == "Elena Ramírez: Me siento mal hoy."
    assert all(s["user_ids"] == {family_id} for s in got)
    assert all(caregiver_id not in s["user_ids"] for s in got)
