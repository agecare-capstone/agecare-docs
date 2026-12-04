"""Chat en tiempo real por WebSocket (AGE-704 / DAC05-222).

httpx no abre WebSockets, así que el endpoint se ejecuta con un socket falso
que la prueba controla: así se verifica la autenticación, la entrega en vivo
de un mensaje enviado por REST y la limpieza al desconectarse.
"""

import asyncio
import json
import uuid

import pytest
from fastapi import WebSocketDisconnect
from starlette.datastructures import State

from app.api.routes.chat import chat_socket, hub
from tests.conftest import API, auth, register
from tests.test_mvp_flow import setup_family_and_caregiver

pytestmark = pytest.mark.asyncio


class FakeWebSocket:
    """Lo mínimo de starlette.WebSocket que usa chat_socket."""

    def __init__(self):
        self.state = State()
        self.accepted = asyncio.Event()
        self.close_code: int | None = None
        self.sent: list[dict] = []
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()

    async def accept(self):
        self.accepted.set()

    async def close(self, code: int = 1000):
        self.close_code = code

    async def send_text(self, text: str):
        self.sent.append(json.loads(text))

    async def receive_text(self) -> str:
        item = await self.inbox.get()
        if item is None:
            raise WebSocketDisconnect()
        return item


async def test_message_is_delivered_live_to_connected_members(client):
    fam, cg, pid = await setup_family_and_caregiver(client)
    ws = FakeWebSocket()
    task = asyncio.create_task(chat_socket(ws, uuid.UUID(pid), cg["access_token"]))
    await asyncio.wait_for(ws.accepted.wait(), timeout=5)

    res = await client.post(
        f"{API}/patients/{pid}/chat/messages", json={"kind": "text", "text": "Hola Rosa"}, headers=auth(fam["access_token"])
    )
    assert res.status_code == 201

    # La cuidadora lo recibe sin pedir el historial (sin recargar).
    assert ws.sent[0]["event"] == "message.new"
    assert ws.sent[0]["data"]["text"] == "Hola Rosa"

    # El mensaje también quedó guardado en la base.
    history = (await client.get(f"{API}/patients/{pid}/chat/messages", headers=auth(cg["access_token"]))).json()
    assert [m["text"] for m in history["items"]] == ["Hola Rosa"]

    # ping/pong y desconexión: el socket sale de la sala.
    await ws.inbox.put(json.dumps({"event": "ping"}))
    await ws.inbox.put(None)
    await asyncio.wait_for(task, timeout=5)
    assert ws.sent[-1] == {"event": "pong", "data": {}}
    assert ws not in hub.rooms[uuid.UUID(pid)]


async def test_socket_rejects_invalid_token(client):
    _, _, pid = await setup_family_and_caregiver(client)
    ws = FakeWebSocket()
    await chat_socket(ws, uuid.UUID(pid), "token-invalido")
    assert ws.close_code == 4401 and not ws.accepted.is_set()


async def test_socket_rejects_users_outside_the_care_group(client):
    _, _, pid = await setup_family_and_caregiver(client)
    other = await register(client, "otra@agecare.cl", "Otra Familia")
    ws = FakeWebSocket()
    await chat_socket(ws, uuid.UUID(pid), other["access_token"])
    assert ws.close_code == 4403 and not ws.accepted.is_set()
