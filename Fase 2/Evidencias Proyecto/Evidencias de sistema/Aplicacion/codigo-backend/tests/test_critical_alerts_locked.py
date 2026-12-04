"""DAC05-92: las alertas críticas (caída y SOS) aparecen bloqueadas y siempre se notifican."""

import pytest
from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import NotificationSetting, User
from app.services import push
from tests.conftest import API, auth, register

CRITICAL = ("fall", "sos")
OPTIONAL = ("vital_out_of_range", "missed_dose", "wearable_offline")


async def test_settings_show_fall_and_sos_locked(client):
    user = await register(client, "fam@agecare.cl")
    res = await client.get(f"{API}/users/me/notification-settings", headers=auth(user["access_token"]))
    assert res.status_code == 200
    items = {i["alert_type"]: i for i in res.json()["items"]}
    for alert_type in CRITICAL:
        assert items[alert_type] == {"alert_type": alert_type, "push_enabled": True, "is_locked": True}
    for alert_type in OPTIONAL:
        assert items[alert_type]["is_locked"] is False


@pytest.mark.parametrize("alert_type", CRITICAL)
async def test_critical_alert_cannot_be_disabled(client, alert_type):
    H = auth((await register(client, "fam@agecare.cl"))["access_token"])
    url = f"{API}/users/me/notification-settings"

    res = await client.put(url, json={"items": [{"alert_type": alert_type, "push_enabled": False}]}, headers=H)
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "CRITICAL_ALERT_LOCKED"
    items = {i["alert_type"]: i for i in (await client.get(url, headers=H)).json()["items"]}
    assert items[alert_type]["push_enabled"] is True

    # Una alerta no crítica sí se puede apagar.
    ok = await client.put(url, json={"items": [{"alert_type": "missed_dose", "push_enabled": False}]}, headers=H)
    assert ok.status_code == 200
    assert {i["alert_type"]: i for i in ok.json()["items"]}["missed_dose"]["push_enabled"] is False


async def test_push_reaches_critical_alerts_even_if_disabled_in_db(client, monkeypatch):
    """Aunque la base tenga la caída desactivada (fila antigua o editada a mano), el push sale igual."""
    await register(client, "fam@agecare.cl")

    async def no_fcm():
        return None

    monkeypatch.setattr(push, "_access_token", no_fcm)
    async with SessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == "fam@agecare.cl"))
        session.add_all(
            NotificationSetting(user_id=user_id, alert_type=t, push_enabled=False) for t in ("fall", "sos", "vital_out_of_range")
        )
        await session.flush()

        def send(alert_type):
            return push.send_to_users(session, [user_id], title="Alerta", body="Detalle", data={}, alert_type=alert_type)

        assert await send("fall") == 1
        assert await send("sos") == 1
        assert await send("vital_out_of_range") == 0
