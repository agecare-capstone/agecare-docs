"""Tareas en "Hoy": el primer toque de versiones anteriores de la app envía "in_progress" (antes 422)."""

import pytest

from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def _task(client, pid, C) -> str:
    res = await client.post(f"{API}/patients/{pid}/tasks", json={"title": "Caminar 15 min", "category": "activity"}, headers=C)
    assert res.status_code == 201, res.text
    return res.json()["task_id"]


async def test_in_progress_is_saved_as_done(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    task_id = await _task(client, pid, C)
    res = await client.post(f"{API}/tasks/{task_id}/status", json={"status": "in_progress"}, headers=C)
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "done"


async def test_back_to_pending(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    task_id = await _task(client, pid, C)
    await client.post(f"{API}/tasks/{task_id}/status", json={"status": "done"}, headers=C)
    res = await client.post(f"{API}/tasks/{task_id}/status", json={"status": "pending"}, headers=C)
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "pending"


async def test_unknown_status_is_still_rejected(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])
    task_id = await _task(client, pid, C)
    res = await client.post(f"{API}/tasks/{task_id}/status", json={"status": "cualquiera"}, headers=C)
    assert res.status_code == 422
