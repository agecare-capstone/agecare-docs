"""La pantalla "Hoy" de la app de la cuidadora: paciente, turno y tareas.

Sin patient_id la app armaba /patients//checkin (405) y sin shift_status mostraba siempre
"Fuera de turno", así que no se podía marcar la entrada ni la salida.
"""

import pytest

from tests.conftest import API, auth
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def test_today_has_the_fields_the_app_uses_and_tracks_the_shift(client):
    _, cg, pid = await setup_family_and_caregiver(client)
    C = auth(cg["access_token"])

    today = (await client.get(f"{API}/caregiver/today", headers=C)).json()
    assert today["patient_id"] == pid
    assert today["patient_name"] == "Elena Ramírez"
    assert today["shift_status"] == "checked_out"
    assert isinstance(today["pending_tasks"], list)
    assert all("due" in t for t in today["pending_tasks"])
    assert today["observations_count"] == 0 and isinstance(today["alerts_count"], int)

    # Entrada y salida como las hace la app.
    entry = await client.post(f"{API}/patients/{today['patient_id']}/checkin", json={"type": "in"}, headers=C)
    assert entry.status_code == 201, entry.text
    assert (await client.get(f"{API}/caregiver/today", headers=C)).json()["shift_status"] == "checked_in"

    # El check-in de la app también anota "Inicio de turno." en la bitácora: se compara antes y después.
    before = (await client.get(f"{API}/caregiver/today", headers=C)).json()["observations_count"]
    await client.post(f"{API}/patients/{pid}/observations", json={"text": "Todo tranquilo"}, headers=C)
    assert (await client.get(f"{API}/caregiver/today", headers=C)).json()["observations_count"] == before + 1

    exit_ = await client.post(f"{API}/patients/{pid}/checkin", json={"type": "out"}, headers=C)
    assert exit_.status_code == 201, exit_.text
    assert (await client.get(f"{API}/caregiver/today", headers=C)).json()["shift_status"] == "checked_out"
