"""Umbrales de alerta (AGE-507 / DAC05-199): validación del rango y persistencia."""

import pytest

from app.api.routes.vitals import ThresholdIn
from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"min_value": 120, "max_value": 100}, "INVALID_THRESHOLD_RANGE"),
        ({"min_value": 100, "max_value": 100}, "INVALID_THRESHOLD_RANGE"),  # iguales tampoco: no queda rango
        ({}, "EMPTY_THRESHOLD"),
        ({"min_value": None, "max_value": None}, "EMPTY_THRESHOLD"),
    ],
)
def test_range_rule_rejects_invalid_payloads(payload, code):
    error = ThresholdIn.model_validate(payload).range_error()
    assert error is not None and error.code == code and error.status_code == 400


@pytest.mark.parametrize(
    "payload",
    [{"min_value": 50, "max_value": 110}, {"min_value": 92}, {"max_value": 37.5}],
)
def test_range_rule_accepts_valid_payloads(payload):
    assert ThresholdIn.model_validate(payload).range_error() is None


@pytest.mark.asyncio
async def test_equal_min_and_max_is_rejected_by_the_api(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    res = await client.put(
        f"{API}/patients/{pid}/vitals/thresholds/heart_rate",
        json={"min_value": 80, "max_value": 80},
        headers=auth(fam["access_token"]),
    )
    assert res.status_code == 400 and res.json()["error"]["code"] == "INVALID_THRESHOLD_RANGE"


@pytest.mark.asyncio
async def test_put_then_get_returns_the_exact_values(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])

    put = await client.put(
        f"{API}/patients/{pid}/vitals/thresholds/temperature", json={"min_value": 35.8, "max_value": 37.6}, headers=F
    )
    assert put.status_code == 200, put.text
    put_spo2 = await client.put(f"{API}/patients/{pid}/vitals/thresholds/spo2", json={"min_value": 93}, headers=F)
    assert put_spo2.status_code == 200, put_spo2.text

    items = (await client.get(f"{API}/patients/{pid}/vitals/thresholds", headers=F)).json()["items"]
    by_type = {t["type"]: t for t in items}
    assert (by_type["temperature"]["min_value"], by_type["temperature"]["max_value"]) == (35.8, 37.6)
    assert (by_type["spo2"]["min_value"], by_type["spo2"]["max_value"]) == (93, None)


@pytest.mark.parametrize(
    ("vital", "payload"),
    [
        ("heart_rate", {"min_value": 20, "max_value": 110}),  # FC < 30 no es posible
        ("heart_rate", {"max_value": 300}),
        ("spo2", {"min_value": 92, "max_value": 101}),
        ("blood_pressure", {"max_value": 140, "max_secondary": 200}),  # diastólica imposible
    ],
)
def test_biological_limits_reject_typos(vital, payload):
    error = ThresholdIn.model_validate(payload).range_error(vital)
    assert error is not None and error.code == "THRESHOLD_OUT_OF_BIOLOGICAL_RANGE"


def test_diastolic_range_must_be_coherent():
    error = ThresholdIn.model_validate({"max_value": 140, "min_secondary": 90, "max_secondary": 60}).range_error(
        "blood_pressure"
    )
    assert error is not None and error.code == "INVALID_THRESHOLD_RANGE"


@pytest.mark.asyncio
async def test_blood_pressure_threshold_checks_systolic_and_diastolic(client):
    """DAC05-196: la presión tiene rango sistólico y diastólico; una diastólica alta también alerta."""
    fam, cg, pid = await setup_family_and_caregiver(client)
    F, C = auth(fam["access_token"]), auth(cg["access_token"])

    items = (await client.get(f"{API}/patients/{pid}/vitals/thresholds", headers=F)).json()["items"]
    bp = {t["type"]: t for t in items}["blood_pressure"]
    assert (bp["max_value"], bp["max_secondary"]) == (140, 90)  # valores recomendados al crear el paciente

    body = {"min_value": 90, "max_value": 135, "min_secondary": 60, "max_secondary": 85}
    put = await client.put(f"{API}/patients/{pid}/vitals/thresholds/blood_pressure", json=body, headers=F)
    assert put.status_code == 200, put.text
    assert {k: put.json()[k] for k in body} == body

    async def manual(sys: float, dia: float) -> bool:
        res = await client.post(
            f"{API}/patients/{pid}/vitals/manual",
            json={"type": "blood_pressure", "value": sys, "value_secondary": dia},
            headers=C,
        )
        assert res.status_code == 201, res.text
        return res.json()["alert_triggered"]

    assert await manual(120, 80) is False
    assert await manual(125, 92) is True  # sistólica normal, diastólica sobre 85
