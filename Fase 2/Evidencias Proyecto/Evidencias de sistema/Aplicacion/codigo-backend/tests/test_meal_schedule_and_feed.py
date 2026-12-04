"""Horario de comidas armado por la familia, aviso al adulto mayor 5 min antes y "Para ti"."""

from datetime import UTC, datetime, time, timedelta

import pytest
from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import CareTask, ContentItem
from app.services import news, push
from app.services.meal_reminders import send_meal_reminders
from tests.conftest import API, auth
from tests.test_elder_agenda import SANTIAGO, _elder
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []

    async def fake_send(session, user_ids, *, title, body, data, alert_type=None):
        if user_ids:
            calls.append({"user_ids": {str(u) for u in user_ids}, "title": title, "body": body, "data": data})
        return len(user_ids)

    monkeypatch.setattr(push, "send_to_users", fake_send)
    return calls


async def _me(client, user) -> str:
    return (await client.get(f"{API}/users/me", headers=auth(user["access_token"]))).json()["user_id"]


async def _lunch_at_13(client, fam, pid) -> tuple[str, datetime]:
    """La familia agrega el almuerzo diario a las 13:00; devuelve (task_id, hora de hoy)."""
    today = datetime.now(SANTIAGO).date()
    at = datetime.combine(today, time(13, 0), tzinfo=SANTIAGO)
    body = {"category": "meal", "title": "Almuerzo", "scheduled_at": at.isoformat(), "recurrence": "daily"}
    res = await client.post(f"{API}/patients/{pid}/tasks", json=body, headers=auth(fam["access_token"]))
    assert res.status_code == 201, res.text
    return res.json()["task_id"], at


async def test_family_schedules_a_meal_and_the_elder_is_reminded_5_minutes_before(client, sent):
    fam, _cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    elder_id, fam_id = await _me(client, elder), await _me(client, fam)
    task_id, at = await _lunch_at_13(client, fam, pid)

    # Aparece en la agenda diaria (lo que lee la app).
    agenda = (await client.get(f"{API}/patients/{pid}/daily-tasks", params={"category": "meal"},
                               headers=auth(elder["access_token"]))).json()["items"]
    assert [(t["title"], t["scheduled_time"], t["recurrence"]) for t in agenda] == [("Almuerzo", "13:00", "daily")]

    sent.clear()
    async with SessionLocal() as session:
        assert await send_meal_reminders(session, now=at - timedelta(minutes=10)) == 0  # aún no
        assert await send_meal_reminders(session, now=at - timedelta(minutes=4)) == 1
        assert await send_meal_reminders(session, now=at - timedelta(minutes=2)) == 0  # una sola vez al día
        await session.commit()
    assert len(sent) == 1
    msg = sent[0]
    assert msg["user_ids"] == {elder_id} and fam_id not in msg["user_ids"]
    assert msg["title"] == "En 5 minutos: Almuerzo"
    assert msg["body"] == 'A las 13:00 es tu almuerzo. Cuando termines, toca "Ya comí".'
    assert msg["data"]["type"] == "meal_reminder" and msg["data"]["task_id"] == task_id

    # Al día siguiente vuelve a avisar.
    async with SessionLocal() as session:
        assert await send_meal_reminders(session, now=at + timedelta(days=1, minutes=-4)) == 1
        await session.commit()


async def test_no_reminder_if_the_meal_was_already_logged(client, sent):
    fam, _cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    _, at = await _lunch_at_13(client, fam, pid)
    meal = {"meal_type": "lunch", "percent_eaten": 100, "logged_at": (at - timedelta(minutes=30)).isoformat()}
    if at - timedelta(minutes=30) > datetime.now(UTC):
        meal.pop("logged_at")  # no se puede registrar en el futuro: queda con la hora actual (hoy)
    assert (await client.post(f"{API}/patients/{pid}/meals", json=meal, headers=auth(elder["access_token"]))).status_code == 201

    sent.clear()
    async with SessionLocal() as session:
        assert await send_meal_reminders(session, now=at - timedelta(minutes=4)) == 0
        await session.commit()
    assert sent == []


async def test_a_meal_can_be_removed_from_the_schedule(client, sent):
    fam, cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    task_id, at = await _lunch_at_13(client, fam, pid)

    assert (await client.delete(f"{API}/tasks/{task_id}", headers=auth(elder["access_token"]))).status_code == 403
    assert (await client.delete(f"{API}/tasks/{task_id}", headers=auth(fam["access_token"]))).status_code == 204
    assert (await client.delete(f"{API}/tasks/{task_id}", headers=auth(cg["access_token"]))).status_code == 404

    agenda = (await client.get(f"{API}/patients/{pid}/daily-tasks", params={"category": "meal"},
                               headers=auth(fam["access_token"]))).json()["items"]
    assert agenda == []
    sent.clear()
    async with SessionLocal() as session:
        assert await send_meal_reminders(session, now=at - timedelta(minutes=4)) == 0
        assert (await session.scalar(select(CareTask).where(CareTask.title == "Almuerzo"))).archived_at is not None


RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Noticias</title>
<item><title>Llueve en Santiago este fin de semana - BioBioChile</title>
<link>https://news.example.com/a</link><pubDate>Fri, 04 Dec 2026 12:00:00 GMT</pubDate>
<source url="https://www.biobiochile.cl">BioBioChile</source></item>
<item><title>Nueva línea de Metro abre en marzo - Cooperativa</title>
<link>https://news.example.com/b</link><pubDate>Fri, 04 Dec 2026 11:00:00 GMT</pubDate></item>
<item><title>Sin enlace</title><link></link></item>
</channel></rss>"""


def test_rss_headlines_are_parsed_with_source_and_link():
    items = news.parse_feed(RSS)
    assert [(i["title"], i["source"], i["url"]) for i in items] == [
        ("Llueve en Santiago este fin de semana", "BioBioChile", "https://news.example.com/a"),
        ("Nueva línea de Metro abre en marzo", "Cooperativa", "https://news.example.com/b"),
    ]
    assert items[0]["published_at"] == datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


async def test_feed_has_current_news_with_link_and_random_jokes(client, monkeypatch):
    async def fake_fetch():
        return news.parse_feed(RSS)

    monkeypatch.setattr(news, "fetch_headlines", fake_fetch)
    monkeypatch.setattr(news, "_cache", {"at": 0.0, "items": []})
    async with SessionLocal() as session:
        for i in range(5):
            session.add(ContentItem(kind="joke", title=f"Chiste {i}", body=f"Texto {i}", source="AgeCare",
                                    locale="es", published_at=datetime.now(UTC)))
        await session.commit()

    fam, _cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    E = auth(elder["access_token"])

    feed = (await client.get(f"{API}/content/feed", params={"kind": "news"}, headers=E)).json()["items"]
    assert [(n["kind"], n["title"], n["url"], n["source"]) for n in feed] == [
        ("news", "Llueve en Santiago este fin de semana", "https://news.example.com/a", "BioBioChile"),
        ("news", "Nueva línea de Metro abre en marzo", "https://news.example.com/b", "Cooperativa"),
    ]

    jokes = (await client.get(f"{API}/content/feed", params={"kind": "joke"}, headers=E)).json()["items"]
    assert sorted(j["title"] for j in jokes) == [f"Chiste {i}" for i in range(5)]
    assert all(j["kind"] == "joke" and j["url"] is None for j in jokes)

    # La app antigua filtra con "category".
    old = (await client.get(f"{API}/content/feed", params={"category": "joke"}, headers=E)).json()["items"]
    assert {j["kind"] for j in old} == {"joke"}

    mixed = (await client.get(f"{API}/content/feed", headers=E)).json()["items"]
    assert [m["kind"] for m in mixed[:4]] == ["news", "joke", "news", "joke"]
    assert len(mixed) == 7


async def test_without_internet_the_feed_still_has_jokes(client, monkeypatch):
    async def offline():
        raise news.httpx.ConnectError("sin red")

    monkeypatch.setattr(news, "fetch_headlines", offline)
    monkeypatch.setattr(news, "_cache", {"at": 0.0, "items": []})
    async with SessionLocal() as session:
        session.add(ContentItem(kind="joke", title="Chiste", body="Texto", source="AgeCare", locale="es",
                                published_at=datetime.now(UTC)))
        await session.commit()
    fam, _cg, pid = await setup_family_and_caregiver(client)
    elder = await _elder(client, fam, pid)
    items = (await client.get(f"{API}/content/feed", headers=auth(elder["access_token"]))).json()["items"]
    assert [i["kind"] for i in items] == ["joke"]
