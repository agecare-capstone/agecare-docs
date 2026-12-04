"""'¿Cómo te sientes hoy?' del adulto mayor: lo que la app vuelve a leer y lo que ve la familia."""

from datetime import datetime

import pytest

from tests.conftest import API, auth
from tests.test_elder_agenda import SANTIAGO, _elder
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


async def test_elder_reads_back_todays_feeling_and_family_sees_it(client):
    fam, _, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    E = auth(elder["access_token"])

    res = await client.post(f"{API}/patients/{pid}/checkin", json={"feeling": "bad"}, headers=E)
    assert res.status_code == 201, res.text

    # La app del adulto mayor lee el check-in de hoy (día local de Chile) desde la bitácora (categoría mood).
    today = datetime.now(SANTIAGO).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    mood = await client.get(
        f"{API}/patients/{pid}/observations", params={"category": "mood", "date_from": today, "page_size": 20}, headers=E
    )
    assert mood.status_code == 200, mood.text
    assert [i["text"] for i in mood.json()["items"]] == ["Me siento mal hoy."]

    # La familia lo ve en el semáforo de bienestar.
    wellbeing = (await client.get(f"{API}/patients/{pid}/wellbeing", headers=auth(fam["access_token"]))).json()
    assert wellbeing["status"] == "critical"
    assert "Se siente mal hoy (check-in)" in wellbeing["reasons"]
