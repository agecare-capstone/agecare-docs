"""Umbrales de alerta con niveles de advertencia y críticos (DAC05-197, DAC05-198)."""

import pytest

from app.api.routes.vitals import ThresholdIn
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver


async def _invite(client, fam, pid, role, email):
    res = await client.post(f"{API}/patients/{pid}/invitations", json={"role": role}, headers=auth(fam["access_token"]))
    return await register(client, email, invitation_token=res.json()["code"])


def _by_type(body: dict) -> dict:
    return {t["type"]: t for t in body["items"]}


async def test_new_patient_gets_default_critical_levels(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    res = await client.get(f"{API}/patients/{pid}/thresholds", headers=auth(fam["access_token"]))
    assert res.status_code == 200
    items = _by_type(res.json())
    assert (items["heart_rate"]["min_critical"], items["heart_rate"]["max_critical"]) == (40, 140)
    assert (items["spo2"]["min_critical"], items["spo2"]["max_critical"]) == (88, None)
    assert items["temperature"]["min_critical"] is None


async def test_bulk_put_is_an_idempotent_upsert(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    body = {
        "items": [
            {"type": "heart_rate", "min_value": 55, "max_value": 115, "min_critical": 45, "max_critical": 150},
            {"type": "spo2", "min_value": 93, "min_critical": 89},
        ]
    }
    first = await client.put(f"{API}/patients/{pid}/thresholds", json=body, headers=F)
    assert first.status_code == 200, first.text
    second = await client.put(f"{API}/patients/{pid}/thresholds", json=body, headers=F)
    assert second.status_code == 200
    assert len(second.json()["items"]) == len(first.json()["items"])

    items = _by_type((await client.get(f"{API}/patients/{pid}/thresholds", headers=F)).json())
    hr = items["heart_rate"]
    assert (hr["min_value"], hr["max_value"], hr["min_critical"], hr["max_critical"]) == (55, 115, 45, 150)
    assert (items["spo2"]["min_value"], items["spo2"]["min_critical"]) == (93, 89)
    # La ruta anterior por tipo ve los mismos datos.
    old = _by_type((await client.get(f"{API}/patients/{pid}/vitals/thresholds", headers=F)).json())
    assert old["heart_rate"]["max_critical"] == 150


async def test_one_invalid_item_saves_nothing(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    body = {
        "items": [
            {"type": "heart_rate", "min_value": 55, "max_value": 115},
            {"type": "temperature", "min_value": 38, "max_value": 36},
        ]
    }
    res = await client.put(f"{API}/patients/{pid}/thresholds", json=body, headers=F)
    assert res.status_code == 400
    error = res.json()["error"]
    assert error["code"] == "INVALID_THRESHOLD_RANGE"
    assert error["details"][0]["field"] == "temperature"
    hr = _by_type((await client.get(f"{API}/patients/{pid}/thresholds", headers=F)).json())["heart_rate"]
    assert (hr["min_value"], hr["max_value"]) == (50, 110)


async def test_repeated_vital_type_is_rejected(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    item = {"type": "heart_rate", "max_value": 110}
    res = await client.put(f"{API}/patients/{pid}/thresholds", json={"items": [item, item]}, headers=auth(fam["access_token"]))
    assert res.status_code == 422


@pytest.mark.parametrize(
    "payload",
    [
        {"min_value": 50, "max_value": 110, "min_critical": 60},  # crítico mínimo dentro del rango normal
        {"min_value": 50, "max_value": 110, "max_critical": 100},  # crítico máximo dentro del rango normal
        {"min_value": 50, "max_value": 110, "min_critical": 45, "max_critical": 45},
    ],
)
def test_critical_range_must_wrap_the_warning_range(payload):
    error = ThresholdIn.model_validate(payload).range_error("heart_rate")
    assert error is not None and error.code == "INVALID_THRESHOLD_RANGE"


def test_critical_values_must_be_biologically_possible():
    error = ThresholdIn.model_validate({"max_value": 110, "max_critical": 300}).range_error("heart_rate")
    assert error is not None and error.code == "THRESHOLD_OUT_OF_BIOLOGICAL_RANGE"


async def test_only_doctor_and_family_admin_can_write(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    doctor = await _invite(client, fam, pid, "doctor", "medico@agecare.cl")
    relative = await _invite(client, fam, pid, "family", "hermano@agecare.cl")
    item = {"type": "heart_rate", "min_value": 50, "max_value": 120}
    url = f"{API}/patients/{pid}/thresholds"
    per_type = f"{API}/patients/{pid}/vitals/thresholds/heart_rate"

    for reader in (cg, relative):
        H = auth(reader["access_token"])
        assert (await client.put(url, json={"items": [item]}, headers=H)).status_code == 403
        assert (await client.put(per_type, json=item, headers=H)).status_code == 403
        assert (await client.get(url, headers=H)).status_code == 200

    assert (await client.put(url, json={"items": [item]}, headers=auth(doctor["access_token"]))).status_code == 200
    assert (await client.put(url, json={"items": [item]}, headers=auth(fam["access_token"]))).status_code == 200

    # La app sabe quién es el familiar administrador para mostrar o no la edición.
    async def is_owner(member) -> bool:
        res = await client.get(f"{API}/patients", headers=auth(member["access_token"]))
        return res.json()["items"][0]["is_owner"]

    assert await is_owner(fam) is True
    assert await is_owner(relative) is False


async def _heart_rate(client, pid, caregiver, value: float) -> None:
    res = await client.post(
        f"{API}/patients/{pid}/vitals/manual",
        json={"type": "heart_rate", "value": value},
        headers=auth(caregiver["access_token"]),
    )
    assert res.status_code == 201, res.text
    assert res.json()["alert_triggered"] is True


async def _vital_alert_severities(client, fam) -> list[str]:
    res = await client.get(f"{API}/users/me/alerts", headers=auth(fam["access_token"]))
    return [a["severity"] for a in res.json()["items"] if a["type"] == "vital_out_of_range"]


async def test_default_critical_level_marks_150_bpm_as_critical(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await _heart_rate(client, pid, cg, 150)
    assert await _vital_alert_severities(client, fam) == ["critical"]


async def test_120_bpm_is_only_a_warning(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    await _heart_rate(client, pid, cg, 120)  # sobre 110 (advertencia), bajo 140 (crítico)
    assert await _vital_alert_severities(client, fam) == ["warning"]


async def test_raising_the_critical_level_turns_150_bpm_into_a_warning(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    body = {"items": [{"type": "heart_rate", "min_value": 50, "max_value": 110, "max_critical": 160}]}
    res = await client.put(f"{API}/patients/{pid}/thresholds", json=body, headers=auth(fam["access_token"]))
    assert res.status_code == 200
    await _heart_rate(client, pid, cg, 150)
    assert await _vital_alert_severities(client, fam) == ["warning"]


async def test_saving_without_critical_fields_keeps_them(client):
    """La app anterior guarda por tipo sin enviar los críticos: no deben borrarse."""
    fam, _, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    url = f"{API}/patients/{pid}/vitals/thresholds/heart_rate"

    res = await client.put(url, json={"min_value": 55, "max_value": 115}, headers=F)
    assert res.status_code == 200
    assert (res.json()["min_critical"], res.json()["max_critical"]) == (40, 140)

    # Si el máximo de advertencia supera al crítico, el crítico pasa a ser ese máximo.
    res = await client.put(url, json={"min_value": 55, "max_value": 150}, headers=F)
    assert res.status_code == 200
    assert res.json()["max_critical"] == 150


async def test_alert_thresholds_columns_match_the_model(client):
    """DAC05-198: la tabla tiene las columnas del modelo acordado (PK id)."""
    from sqlalchemy import text

    from app.db.session import SessionLocal

    async with SessionLocal() as session:
        rows = await session.execute(
            text("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'alert_thresholds'")
        )
        cols = dict(rows.all())
        pk = await session.scalar(
            text(
                "SELECT a.attname FROM pg_index i JOIN pg_attribute a "
                "ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                "WHERE i.indrelid = 'alert_thresholds'::regclass AND i.indisprimary"
            )
        )
    assert pk == "id"
    assert cols["id"] == "uuid"
    for name in ("min_warning", "max_warning", "min_critical", "max_critical"):
        assert cols[name] == "numeric"
    assert {"patient_id", "vital_type", "updated_by", "updated_at"} <= cols.keys()
    assert "threshold_id" not in cols
