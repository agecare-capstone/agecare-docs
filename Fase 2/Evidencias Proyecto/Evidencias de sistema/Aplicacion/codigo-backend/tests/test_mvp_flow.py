"""Flujo completo del MVP: familiar crea paciente e invita a la cuidadora; la cuidadora
gestiona medicamentos y dosis; el wearable reporta vitals; se generan alertas y SOS."""

from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import API, auth, register

pytestmark = pytest.mark.asyncio


async def setup_family_and_caregiver(client):
    fam = await register(client, "familia@agecare.cl", "Carolina Ramírez")
    res = await client.post(
        f"{API}/patients",
        json={"full_name": "Elena Ramírez", "birth_date": "1948-03-12", "sex": "female", "conditions": ["Hipertensión"]},
        headers=auth(fam["access_token"]),
    )
    assert res.status_code == 201, res.text
    patient_id = res.json()["patient_id"]

    inv = await client.post(
        f"{API}/patients/{patient_id}/invitations", json={"role": "caregiver"}, headers=auth(fam["access_token"])
    )
    assert inv.status_code == 201, inv.text
    body = inv.json()
    assert {"invitation_id", "token", "invite_url", "expires_at", "code"} <= body.keys()
    assert len(body["code"]) == 6

    # La cuidadora se registra con el código de 6 dígitos (como lo hace la app).
    cg = await register(client, "cuidadora@agecare.cl", "Rosa Pérez", invitation_token=body["code"])
    assert cg["role"] == "caregiver"
    return fam, cg, patient_id


async def test_auth_errors_follow_contract(client):
    weak = await client.post(f"{API}/auth/register", json={"full_name": "Ana", "email": "a@b.cl", "password": "corta"})
    assert weak.status_code == 400
    err = weak.json()["error"]
    assert err["code"] == "WEAK_PASSWORD" and err["request_id"].startswith("req_")

    await register(client, "dup@agecare.cl")
    dup = await client.post(f"{API}/auth/register", json={"full_name": "Ana", "email": "dup@agecare.cl", "password": "Agecare123"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"

    bad = await client.post(f"{API}/auth/login", json={"email": "dup@agecare.cl", "password": "otra12345"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "INVALID_CREDENTIALS"

    no_token = await client.get(f"{API}/users/me")
    assert no_token.status_code == 401 and no_token.json()["error"]["code"] == "UNAUTHORIZED"

    invalid = await client.post(f"{API}/auth/login", json={"email": "no-es-correo"})
    assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "VALIDATION_ERROR"
    assert invalid.json()["error"]["details"]


async def test_login_refresh_rotation_and_logout(client):
    await register(client, "rot@agecare.cl")
    login = (await client.post(f"{API}/auth/login", json={"email": "rot@agecare.cl", "password": "Agecare123"})).json()
    assert {"access_token", "refresh_token", "user", "memberships"} <= login.keys()
    r1 = await client.post(f"{API}/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert r1.status_code == 200
    reused = await client.post(f"{API}/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert reused.status_code == 401 and reused.json()["error"]["code"] == "INVALID_REFRESH_TOKEN"
    out = await client.post(f"{API}/auth/logout", json={"refresh_token": r1.json()["refresh_token"]})
    assert out.status_code == 204


async def test_account_locks_after_failed_attempts(client):
    await register(client, "lock@agecare.cl")
    for _ in range(5):
        await client.post(f"{API}/auth/login", json={"email": "lock@agecare.cl", "password": "mala12345"})
    locked = await client.post(f"{API}/auth/login", json={"email": "lock@agecare.cl", "password": "Agecare123"})
    assert locked.status_code == 423 and locked.json()["error"]["code"] == "ACCOUNT_LOCKED"


async def test_full_care_flow(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])

    # Membresías y tablero
    me = (await client.get(f"{API}/users/me", headers=C)).json()
    assert me["memberships"][0]["role"] == "caregiver"
    members = (await client.get(f"{API}/patients/{pid}/members", headers=F)).json()
    assert {m["role"] for m in members["members"]} == {"family", "caregiver"}
    assert (await client.get(f"{API}/patients/{pid}/members", headers=C)).status_code == 403

    # Umbrales por defecto
    th = (await client.get(f"{API}/patients/{pid}/vitals/thresholds", headers=F)).json()["items"]
    assert any(t["type"] == "spo2" and t["min_value"] == 92 for t in th)

    # Medicamentos: el familiar y la cuidadora programan el plan (el adulto mayor no, ver test_elder_agenda).
    med_body = {"name": "Losartán", "dose": "50 mg", "times": ["08:00", "20:00"], "instructions": "Con el desayuno y la cena"}
    med = await client.post(f"{API}/patients/{pid}/medications", json=med_body, headers=F)
    assert med.status_code == 201, med.text
    assert med.json()["times"] == ["08:00", "20:00"] and med.json()["schedule"] == ["08:00", "20:00"]

    # Formato de la app actual (schedule + unit + form)
    app_med = await client.post(
        f"{API}/patients/{pid}/medications",
        json={"name": "Vitamina D", "dose": "1000", "unit": "UI", "form": "cápsula", "schedule": ["13:00"], "start_date": datetime.now(UTC).date().isoformat()},
        headers=C,
    )
    assert app_med.status_code == 201, app_med.text
    assert app_med.json()["dose"] == "1000 UI"

    # Las tomas de hoy anteriores al alta no se generan; las de los próximos días sí.
    doses = (await client.get(f"{API}/patients/{pid}/doses", headers=F)).json()
    assert all(d["status"] == "pending" for d in doses["items"])
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    upcoming = (await client.get(f"{API}/patients/{pid}/doses", params={"date": tomorrow}, headers=F)).json()["items"]
    assert len(upcoming) >= 2
    dose_id = upcoming[0]["dose_id"]

    # Registrar dosis
    taken = await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=C)
    assert taken.status_code == 200, taken.text
    assert taken.json()["status"] == "taken" and taken.json()["scheduled_at"]
    again = await client.post(f"{API}/doses/{dose_id}/log", json={"status": "taken"}, headers=C)
    assert again.status_code == 409 and again.json()["error"]["code"] == "DOSE_ALREADY_LOGGED"

    adherence = (await client.get(f"{API}/patients/{pid}/adherence", headers=F)).json()
    assert {"adherence_pct", "taken", "missed", "by_medication", "daily", "by_day"} <= adherence.keys()

    # Wearable y vitals
    assert (await client.post(f"{API}/patients/{pid}/wearable", json={"serial_number": "SN-001", "model": "Simulador"}, headers=F)).status_code == 201
    now = datetime.now(UTC)
    readings = [
        {"type": "heart_rate", "value": 72, "measured_at": (now - timedelta(minutes=10)).isoformat()},
        {"type": "spo2", "value": 85, "measured_at": (now - timedelta(minutes=5)).isoformat()},
    ]
    batch = await client.post(f"{API}/patients/{pid}/vitals/batch", json={"readings": readings, "battery_pct": 80}, headers=C)
    assert batch.json() == {"accepted": 2, "duplicates": 0, "alerts_triggered": 1}
    dup = await client.post(f"{API}/patients/{pid}/vitals/batch", json={"readings": readings}, headers=C)
    assert dup.json()["duplicates"] == 2

    status = (await client.get(f"{API}/patients/{pid}/wearable/status", headers=F)).json()
    assert status["battery_pct"] == 80 and status["is_stale"] is False

    latest = (await client.get(f"{API}/patients/{pid}/vitals/latest", headers=F)).json()["items"]
    spo2 = next(i for i in latest if i["type"] == "spo2")
    assert spo2["in_range"] is False and spo2["unit"] == "%"

    today = now.date()
    series = await client.get(
        f"{API}/patients/{pid}/vitals",
        params={"type": "heart_rate", "date_from": (today - timedelta(days=7)).isoformat(), "date_to": today.isoformat()},
        headers=F,
    )
    assert series.status_code == 200 and series.json()["points"]

    # Caída detectada por el wearable -> alerta crítica
    fall = await client.post(
        f"{API}/patients/{pid}/vitals/batch",
        json={"readings": [{"type": "fall_event", "value": 1, "measured_at": now.isoformat()}]},
        headers=C,
    )
    assert fall.json()["alerts_triggered"] == 1

    # Semáforo
    summary = (await client.get(f"{API}/patients/{pid}/summary/today", headers=F)).json()
    assert summary["wellbeing_status"] == "attention"
    assert summary["status_reasons"] and summary["active_alerts"]
    assert {"medications_today", "latest_vitals", "highlights", "summary", "active_alerts_count"} <= summary.keys()

    # Centro de alertas del familiar
    alerts = (await client.get(f"{API}/users/me/alerts", headers=F)).json()
    assert alerts["unread_count"] == 2 and {a["type"] for a in alerts["items"]} == {"fall", "vital_out_of_range"}
    fall_alert = next(a for a in alerts["items"] if a["type"] == "fall")
    assert fall_alert["patient_name"] == "Elena Ramírez" and fall_alert["message"] == fall_alert["detail"]

    ack = await client.post(f"{API}/alerts/{fall_alert['alert_id']}/acknowledge", headers=F)
    assert ack.json() == {"alert_id": fall_alert["alert_id"], "status": "acknowledged"}
    assert (await client.post(f"{API}/alerts/{fall_alert['alert_id']}/acknowledge", headers=F)).status_code == 409
    resolved = await client.post(f"{API}/alerts/{fall_alert['alert_id']}/resolve", json={"note": "Falsa alarma"}, headers=F)
    assert resolved.json()["status"] == "resolved"

    # SOS: la cuidadora sí, el familiar no (contrato)
    assert (await client.post(f"{API}/patients/{pid}/sos", json={}, headers=F)).status_code == 403
    sos = await client.post(f"{API}/patients/{pid}/sos", json={"note": "Se desmayó", "lat": -33.45, "lng": -70.66}, headers=C)
    assert sos.status_code == 201, sos.text
    assert sos.json()["notified_count"] == 1
    assert sos.json()["emergency_contacts"][0]["full_name"] == "Carolina Ramírez"

    # Dashboard multi-paciente
    dash = (await client.get(f"{API}/users/me/dashboard", headers=F)).json()["items"]
    assert dash[0]["wellbeing_status"] == "attention" and dash[0]["active_alerts_count"] >= 2


async def test_missed_dose_requires_reason_and_alerts_family(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    await client.post(f"{API}/patients/{pid}/medications", json={"name": "Metformina", "dose": "850 mg", "times": ["09:00"]}, headers=C)
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).date().isoformat()
    dose = (await client.get(f"{API}/patients/{pid}/doses", params={"date": tomorrow}, headers=C)).json()["items"][0]
    no_reason = await client.post(f"{API}/doses/{dose['dose_id']}/log", json={"status": "missed"}, headers=C)
    assert no_reason.status_code == 400 and no_reason.json()["error"]["code"] == "MISSING_REASON"
    # 'skipped' es el valor que envía la app actual: se registra como omitida.
    skipped = await client.post(f"{API}/doses/{dose['dose_id']}/log", json={"status": "skipped"}, headers=C)
    assert skipped.status_code == 200 and skipped.json()["status"] == "missed" and skipped.json()["alert_triggered"]
    alerts = (await client.get(f"{API}/users/me/alerts", headers=auth(fam["access_token"]))).json()["items"]
    assert alerts[0]["type"] == "missed_dose"


async def test_journal_chat_and_documents(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])

    obs = await client.post(f"{API}/patients/{pid}/observations", json={"category": "mood", "text": "Animada, comió bien"}, headers=C)
    assert obs.status_code == 201
    listed = (await client.get(f"{API}/patients/{pid}/observations", headers=F)).json()
    assert listed["total"] == 1 and listed["items"][0]["author"]["full_name"] == "Rosa Pérez"

    inc = await client.post(
        f"{API}/patients/{pid}/incidents",
        json={"type": "fall", "severity": "critical", "description": "Resbaló en el baño"},
        headers=C,
    )
    assert inc.json()["alert_triggered"] is True

    note = await client.post(f"{API}/patients/{pid}/handover-notes", json={"text": "Queda pendiente la toma de las 20:00"}, headers=C)
    assert note.status_code == 201
    assert len((await client.get(f"{API}/patients/{pid}/handover-notes", headers=F)).json()["items"]) == 1

    msg = await client.post(f"{API}/patients/{pid}/chat/messages", json={"kind": "text", "text": "Hola Rosa, ¿cómo está mi mamá?"}, headers=F)
    assert msg.status_code == 201
    empty = await client.post(f"{API}/patients/{pid}/chat/messages", json={"kind": "text", "text": "  "}, headers=F)
    assert empty.status_code == 400 and empty.json()["error"]["code"] == "EMPTY_MESSAGE"
    history = (await client.get(f"{API}/patients/{pid}/chat/messages", headers=C)).json()
    assert history["items"][0]["sender"]["role"] == "family" and history["has_more"] is False
    assert (await client.post(f"{API}/patients/{pid}/chat/read", json={"last_read_message_id": msg.json()["message_id"]}, headers=C)).status_code == 204

    # Documento: URL de subida -> PUT del binario -> registro -> descarga
    up = (await client.post(
        f"{API}/uploads",
        json={"purpose": "document", "file_name": "examen.pdf", "content_type": "application/pdf", "size_bytes": 12},
        headers=F,
    )).json()
    put = await client.put(up["upload_url"].replace("http://localhost:8000", ""), content=b"%PDF-1.4 hola")
    assert put.status_code == 201
    doc = await client.post(
        f"{API}/patients/{pid}/documents", json={"upload_id": up["upload_id"], "title": "Examen de sangre", "category": "lab_result"}, headers=F
    )
    assert doc.status_code == 201, doc.text
    url = (await client.get(f"{API}/documents/{doc.json()['document_id']}/download", headers=C)).json()["download_url"]
    assert (await client.get(url.replace("http://localhost:8000", ""))).content == b"%PDF-1.4 hola"

    bad_type = await client.post(
        f"{API}/uploads", json={"purpose": "document", "file_name": "x.exe", "content_type": "application/x-msdownload", "size_bytes": 10}, headers=F
    )
    assert bad_type.status_code == 400 and bad_type.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"


async def test_assistant_unavailable_without_key(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    res = await client.post(f"{API}/patients/{pid}/assistant/messages", json={"text": "¿Cómo durmió?"}, headers=auth(fam["access_token"]))
    assert res.status_code == 503 and res.json()["error"]["code"] == "ASSISTANT_UNAVAILABLE"


async def test_other_family_cannot_see_patient(client):
    _, _, pid = await setup_family_and_caregiver(client)
    other = await register(client, "otra@agecare.cl")
    res = await client.get(f"{API}/patients/{pid}", headers=auth(other["access_token"]))
    assert res.status_code == 403 and res.json()["error"]["code"] == "FORBIDDEN"


async def test_custom_heart_rate_threshold_drives_alerts(client):
    """AGE-507: con la FC máxima en 115 bpm, 112 ya no alerta y 120 sí."""
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])

    # Solo el familiar o el médico configuran umbrales.
    body = {"min_value": 50, "max_value": 115}
    assert (await client.put(f"{API}/patients/{pid}/vitals/thresholds/heart_rate", json=body, headers=C)).status_code == 403
    res = await client.put(f"{API}/patients/{pid}/vitals/thresholds/heart_rate", json=body, headers=F)
    assert res.status_code == 200 and res.json()["max_value"] == 115

    now = datetime.now(UTC)

    async def send(value: float, minutes_ago: int) -> int:
        reading = {"type": "heart_rate", "value": value, "measured_at": (now - timedelta(minutes=minutes_ago)).isoformat()}
        batch = await client.post(f"{API}/patients/{pid}/vitals/batch", json={"readings": [reading]}, headers=C)
        assert batch.status_code == 200, batch.text
        return batch.json()["alerts_triggered"]

    assert await send(112, 10) == 0  # sobre el valor por defecto (110), pero bajo el nuevo máximo
    # Un pico aislado del reloj no alerta; la segunda lectura alta seguida sí.
    assert await send(120, 5) == 0
    assert await send(121, 3) == 1

    # Rangos inválidos se rechazan con el código del contrato.
    bad = await client.put(
        f"{API}/patients/{pid}/vitals/thresholds/heart_rate", json={"min_value": 120, "max_value": 100}, headers=F
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_THRESHOLD_RANGE"
