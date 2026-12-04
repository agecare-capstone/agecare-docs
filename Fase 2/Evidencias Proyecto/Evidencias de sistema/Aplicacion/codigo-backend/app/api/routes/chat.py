"""Sección 11 — Chat de coordinación por paciente (REST + WebSocket)."""

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Query, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from app.api.deps import CAREGIVER, CurrentUser, DbSession, load_member
from app.api.routes.assistant import ask_assistant
from app.api.routes.files import require_upload, upload_from_url
from app.core.errors import ApiError, not_found
from app.core.security import decode_access_token
from app.core.timeutil import dt, now_utc, uid
from app.db.session import SessionLocal
from app.models import (
    CaregiverSubscription,
    ChatMessage,
    ChatReadPointer,
    PatientMember,
    Upload,
    User,
)
from app.services import push, storage

router = APIRouter(tags=["Chat de coordinación"])
ws_router = APIRouter()
log = logging.getLogger("agecare.chat")

ASSISTANT_MENTION = "@asistente"


class Hub:
    """Conexiones WebSocket abiertas por paciente (una instancia del servidor)."""

    def __init__(self):
        self.rooms: dict[uuid.UUID, set[WebSocket]] = defaultdict(set)

    async def broadcast(self, patient_id: uuid.UUID, event: str, data: dict) -> int:
        dead, sent = [], 0
        for ws in list(self.rooms.get(patient_id, ())):
            try:
                await ws.send_text(json.dumps({"event": event, "data": data}))
                sent += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.rooms[patient_id].discard(ws)
        return sent

    def online_users(self, patient_id: uuid.UUID) -> set[uuid.UUID]:
        return {getattr(ws.state, "user_id", None) for ws in self.rooms.get(patient_id, ())}


hub = Hub()


class SendIn(BaseModel):
    kind: Literal["text", "voice", "photo"] | None = None
    text: str | None = Field(default=None, max_length=2000)
    upload_id: uuid.UUID | None = None
    duration_sec: int | None = Field(default=None, ge=0, le=3600)
    # Compatibilidad con la app actual
    type: Literal["text", "voice", "photo"] | None = None
    media_url: str | None = None

    @model_validator(mode="after")
    def _check(self):
        self.kind = self.kind or self.type or "text"
        if self.kind == "text" and not (self.text and self.text.strip()):
            raise ApiError(400, "EMPTY_MESSAGE", "El mensaje no puede estar vacío.")
        if self.kind in ("voice", "photo") and self.upload_id is None and not self.media_url:
            raise ApiError(400, "EMPTY_MESSAGE", "El mensaje no puede estar vacío.")
        return self


class ReadIn(BaseModel):
    last_read_message_id: uuid.UUID | None = None  # la app actual no lo envía: se usa el último mensaje


async def message_out(session, m: ChatMessage, patient_id: uuid.UUID) -> dict:
    sender = "assistant"
    if m.sender_id is not None:
        row = (
            await session.execute(
                select(User.full_name, PatientMember.role)
                .join(PatientMember, (PatientMember.user_id == User.id) & (PatientMember.patient_id == patient_id), isouter=True)
                .where(User.id == m.sender_id)
            )
        ).first()
        sender = {"user_id": uid(m.sender_id), "full_name": row[0] if row else "", "role": row[1] if row else None}
    media_url = None
    if m.upload_id:
        upload = await session.get(Upload, m.upload_id)
        if upload:
            media_url = storage.download_url(upload.blob_path)
    return {
        "message_id": uid(m.id),
        "sender": sender,
        "kind": m.kind,
        "text": m.text,
        "media_url": media_url,
        "duration_sec": m.duration_sec,
        "created_at": dt(m.created_at),
        # Compatibilidad con la app actual
        "id": uid(m.id),
        "patient_id": uid(patient_id),
        "sender_id": sender["user_id"] if isinstance(sender, dict) else "assistant",
        "sender_name": sender["full_name"] if isinstance(sender, dict) else "Asistente AgeCare",
        "sender_role": (sender["role"] or "") if isinstance(sender, dict) else "assistant",
        "type": m.kind if m.kind in ("text", "voice", "photo", "system") else "text",
    }


async def _is_premium(session, user_id: uuid.UUID) -> bool:
    sub = await session.scalar(select(CaregiverSubscription).where(CaregiverSubscription.user_id == user_id))
    return bool(sub and sub.plan == "premium" and (sub.valid_until is None or sub.valid_until > now_utc()))


@router.get("/patients/{patient_id}/chat/messages", summary="Historial del chat")
async def history(
    patient_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    before_id: uuid.UUID | None = None,
    limit: int = 50,
    before: uuid.UUID | None = Query(default=None, description="Alias de before_id usado por la app"),
) -> dict:
    await load_member(session, user, patient_id)
    before_id = before_id or before
    limit = max(1, min(limit, 100))
    stmt = select(ChatMessage).where(ChatMessage.patient_id == patient_id)
    if before_id:
        pivot = await session.get(ChatMessage, before_id)
        if pivot is None or pivot.patient_id != patient_id:
            raise not_found()
        stmt = stmt.where(ChatMessage.created_at < pivot.created_at)
    rows = (await session.scalars(stmt.order_by(ChatMessage.created_at.desc()).limit(limit + 1))).all()
    has_more = len(rows) > limit
    rows = list(reversed(rows[:limit]))
    return {"items": [await message_out(session, m, patient_id) for m in rows], "has_more": has_more}


@router.post("/patients/{patient_id}/chat/messages", status_code=201, summary="Enviar mensaje")
async def send(patient_id: uuid.UUID, body: SendIn, user: CurrentUser, session: DbSession) -> dict:
    patient, member = await load_member(session, user, patient_id)
    if member.role == "doctor":
        raise ApiError(403, "FORBIDDEN", "No tienes permisos para realizar esta acción sobre este paciente.")
    if body.kind == "photo" and member.role == CAREGIVER and not await _is_premium(session, user.id):
        raise ApiError(402, "PREMIUM_REQUIRED", "Enviar fotos al grupo familiar es una función Premium.")
    if body.upload_id is None and body.media_url:
        body.upload_id = (await upload_from_url(session, body.media_url, user)).id
    if body.upload_id:
        await require_upload(session, body.upload_id, user)
    msg = ChatMessage(
        patient_id=patient_id, sender_id=user.id, kind=body.kind, text=body.text, upload_id=body.upload_id,
        duration_sec=body.duration_sec, created_at=now_utc(),
    )
    session.add(msg)
    await session.flush()
    out = await message_out(session, msg, patient_id)

    reply_id = None
    if body.text and ASSISTANT_MENTION in body.text.lower():
        try:
            _, reply = await ask_assistant(
                session, patient, member.role, user, body.text.replace(ASSISTANT_MENTION, "").strip(), None
            )
            bot = ChatMessage(patient_id=patient_id, sender_id=None, kind="assistant_reply", text=reply.text, created_at=now_utc())
            session.add(bot)
            await session.flush()
            reply_id = bot.id
        except ApiError as exc:
            log.info("Asistente no disponible en el chat: %s", exc.code)

    await session.commit()
    await hub.broadcast(patient_id, "message.new", out)
    if reply_id:
        bot = await session.get(ChatMessage, reply_id)
        await hub.broadcast(patient_id, "message.new", await message_out(session, bot, patient_id))

    # Respaldo push para quienes no están conectados al WebSocket.
    members = (await session.scalars(select(PatientMember.user_id).where(PatientMember.patient_id == patient_id))).all()
    offline = [m for m in members if m != user.id and m not in hub.online_users(patient_id)]
    preview = body.text if body.kind == "text" else ("Nota de voz" if body.kind == "voice" else "Foto")
    await push.send_to_users(
        session, offline, title=f"{user.full_name} · {patient.full_name}", body=(preview or "")[:120],
        data={"type": "chat", "patient_id": str(patient_id), "message_id": str(msg.id)},
    )
    return {**out, "message_id": uid(msg.id), "created_at": dt(msg.created_at), "assistant_reply_id": uid(reply_id)}


@router.post("/patients/{patient_id}/chat/read", status_code=204, summary="Marcar mensajes como leídos")
async def mark_read(patient_id: uuid.UUID, user: CurrentUser, session: DbSession, body: ReadIn | None = None) -> Response:
    await load_member(session, user, patient_id)
    if body and body.last_read_message_id:
        msg = await session.get(ChatMessage, body.last_read_message_id)
    else:
        msg = await session.scalar(
            select(ChatMessage).where(ChatMessage.patient_id == patient_id).order_by(ChatMessage.created_at.desc()).limit(1)
        )
        if msg is None:
            return Response(status_code=204)
    if msg is None or msg.patient_id != patient_id:
        raise not_found()
    pointer = await session.scalar(
        select(ChatReadPointer).where(ChatReadPointer.patient_id == patient_id, ChatReadPointer.user_id == user.id)
    )
    if pointer is None:
        pointer = ChatReadPointer(patient_id=patient_id, user_id=user.id, last_read_message_id=msg.id, updated_at=now_utc())
        session.add(pointer)
    else:
        pointer.last_read_message_id = msg.id
        pointer.updated_at = now_utc()
    await session.commit()
    await hub.broadcast(patient_id, "message.read", {"user_id": uid(user.id), "last_read_message_id": uid(msg.id)})
    return Response(status_code=204)


@ws_router.websocket("/ws/patients/{patient_id}/chat")
# Alias: la app actual abre el socket bajo el prefijo de la API.
@ws_router.websocket("/api/v1/ws/patients/{patient_id}/chat")
async def chat_socket(websocket: WebSocket, patient_id: uuid.UUID, token: str):
    payload = decode_access_token(token)
    if payload is None:
        await websocket.close(code=4401)
        return
    user_id = uuid.UUID(payload["sub"])
    async with SessionLocal() as session:
        member = await session.scalar(
            select(PatientMember).where(PatientMember.patient_id == patient_id, PatientMember.user_id == user_id)
        )
    if member is None:
        await websocket.close(code=4403)
        return
    await websocket.accept()
    websocket.state.user_id = user_id
    hub.rooms[patient_id].add(websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if event.get("event") == "typing":
                await hub.broadcast(patient_id, "typing", {"user_id": str(user_id)})
            elif event.get("event") == "ping":
                await websocket.send_text(json.dumps({"event": "pong", "data": {}}))
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    finally:
        hub.rooms[patient_id].discard(websocket)
