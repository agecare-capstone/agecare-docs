"""Premium para la familia con compra de prueba (DAC05-33): IA ilimitada."""

import pytest

from app.api.routes import assistant as assistant_routes
from app.core.config import get_settings
from app.services import ai, plans
from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def test_family_starts_free_and_upgrades_immediately(client):
    fam, _, _ = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    plan = (await client.get(f"{API}/users/me/plan", headers=F)).json()
    assert plan["plan"] == "free" and plan["valid_until"] is None
    assert plan["assistant"]["daily_limit"] == plans.FREE_DAILY_QUESTIONS
    assert any(b["code"] == "assistant_unlimited" and not b["included_free"] for b in plan["benefits"])

    up = await client.post(f"{API}/users/me/plan/upgrade", json={"store": "google_play"}, headers=F)
    assert up.status_code == 200, up.text
    assert up.json()["plan"] == "premium" and up.json()["valid_until"]
    assert up.json()["assistant"]["daily_limit"] is None
    # El cambio queda guardado y no se puede comprar dos veces.
    assert (await client.get(f"{API}/users/me/plan", headers=F)).json()["plan"] == "premium"
    again = await client.post(f"{API}/users/me/plan/upgrade", headers=F)
    assert again.status_code == 409 and again.json()["error"]["code"] == "ALREADY_PREMIUM"


async def test_purchases_are_not_accepted_in_production_without_store_validation(client, monkeypatch):
    fam, _, _ = await setup_family_and_caregiver(client)
    monkeypatch.setattr(get_settings(), "app_env", "prod")
    res = await client.post(f"{API}/users/me/plan/upgrade", headers=auth(fam["access_token"]))
    assert res.status_code == 400 and res.json()["error"]["code"] == "INVALID_PURCHASE"


async def test_free_plan_has_a_daily_assistant_limit_that_premium_removes(client, monkeypatch):
    fam, _, pid = await setup_family_and_caregiver(client)
    F = auth(fam["access_token"])
    monkeypatch.setattr(ai, "enabled", lambda: True)

    async def fake_answer(question, context, history):
        return "Durmió bien según la bitácora."

    monkeypatch.setattr(ai, "answer", fake_answer)
    monkeypatch.setattr(plans, "FREE_DAILY_QUESTIONS", 3)

    for _ in range(3):
        res = await client.post(f"{API}/patients/{pid}/assistant/messages", json={"text": "¿Cómo durmió?"}, headers=F)
        assert res.status_code == 201, res.text
    blocked = await client.post(f"{API}/patients/{pid}/assistant/messages", json={"text": "¿Y hoy?"}, headers=F)
    assert blocked.status_code == 402 and blocked.json()["error"]["code"] == "PREMIUM_REQUIRED"
    plan = (await client.get(f"{API}/users/me/plan", headers=F)).json()
    assert plan["assistant"]["used_today"] == 3 and plan["assistant"]["remaining_today"] == 0

    assert (await client.post(f"{API}/users/me/plan/upgrade", headers=F)).status_code == 200
    assistant_routes._RATE.clear()  # el límite por minuto es otro control; aquí no se prueba
    res = await client.post(f"{API}/patients/{pid}/assistant/messages", json={"text": "¿Y hoy?"}, headers=F)
    assert res.status_code == 201, res.text
