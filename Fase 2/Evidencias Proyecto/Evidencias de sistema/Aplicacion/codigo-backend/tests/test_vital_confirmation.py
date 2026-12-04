"""Un pico aislado del reloj no genera alerta; dos lecturas seguidas fuera de rango sí."""

from datetime import UTC, datetime, timedelta

from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver


async def _batch(client, pid, headers, *readings) -> int:
    now = datetime.now(UTC)
    body = {
        "readings": [{"type": t, "value": v, "measured_at": (now - timedelta(minutes=m)).isoformat()} for t, v, m in readings]
    }
    res = await client.post(f"{API}/patients/{pid}/vitals/batch", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["alerts_triggered"]


async def test_isolated_spike_from_the_watch_does_not_alert(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    # Caso real: 70, 123, 70 bpm en minutos seguidos (máximo de advertencia 110).
    assert await _batch(client, pid, C, ("heart_rate", 70, 32), ("heart_rate", 123, 31), ("heart_rate", 70, 30)) == 0


async def test_two_high_readings_in_a_row_alert(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    assert await _batch(client, pid, C, ("heart_rate", 118, 6), ("heart_rate", 121, 5)) == 1


async def test_a_late_reading_confirms_an_earlier_one(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    assert await _batch(client, pid, C, ("heart_rate", 119, 5)) == 0
    # Llega después una lectura anterior, también alta: confirma el episodio.
    assert await _batch(client, pid, C, ("heart_rate", 117, 8)) == 1


async def test_critical_values_alert_immediately(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    # 150 bpm supera el crítico (140) y 85 % de SpO2 está bajo el crítico (88).
    assert await _batch(client, pid, C, ("heart_rate", 150, 5)) == 1
    assert await _batch(client, pid, C, ("spo2", 85, 4)) == 1


async def test_manual_measurement_alerts_immediately(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    res = await client.post(
        f"{API}/patients/{pid}/vitals/manual",
        json={"type": "heart_rate", "value": 118},
        headers=auth(cg["access_token"]),
    )
    assert res.status_code == 201 and res.json()["alert_triggered"] is True
