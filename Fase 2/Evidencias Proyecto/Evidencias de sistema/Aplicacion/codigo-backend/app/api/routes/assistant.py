"""Sección 10 — Asistente IA sobre el expediente."""

import time
import uuid
from collections import defaultdict, deque
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession, load_member, page_params
from app.core.errors import ApiError, not_found
from app.core.timeutil import dt, now_utc, uid
from app.models import AssistantConversation, AssistantMessage, Patient, User
from app.services import ai, plans
from app.services.record import build_context

router = APIRouter(tags=["Asistente IA"])

_RATE: dict[uuid.UUID, deque] = defaultdict(deque)
RATE_LIMIT = 10  # preguntas por minuto por usuario


class ContextRef(BaseModel):
    kind: Literal["vital", "medication", "observation", "alert", "document"]
    id: str


class AskIn(BaseModel):
    conversation_id: uuid.UUID | None = None
    text: str = Field(min_length=1, max_length=2000)
    context_ref: ContextRef | None = None


def _check_rate(user_id: uuid.UUID) -> None:
    now = time.monotonic()
    q = _RATE[user_id]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        raise ApiError(429, "ASSISTANT_RATE_LIMITED", "Has hecho muchas preguntas seguidas. Espera un momento.")
    q.append(now)


async def ask_assistant(
    session, patient: Patient, role: str, user: User, text: str, conversation: AssistantConversation | None,
    context_ref: ContextRef | None = None,
) -> tuple[AssistantConversation, AssistantMessage]:
    if not ai.enabled():
        raise ApiError(503, "ASSISTANT_UNAVAILABLE", "El asistente no está disponible en este momento. Intenta más tarde.")
    await plans.check_assistant_quota(session, user.id, patient.timezone)
    _check_rate(user.id)
    if conversation is None:
        conversation = AssistantConversation(
            patient_id=patient.id, user_id=user.id, title=text[:80], created_at=now_utc(), last_message_at=now_utc()
        )
        session.add(conversation)
        await session.flush()

    history_rows = (
        await session.scalars(
            select(AssistantMessage)
            .where(AssistantMessage.conversation_id == conversation.id)
            .order_by(AssistantMessage.created_at.desc())
            .limit(10)
        )
    ).all()
    history = [
        {"role": "user" if m.sender == "user" else "assistant", "content": m.text} for m in reversed(history_rows)
    ]
    context, sources = await build_context(session, patient, role)
    question = text
    if context_ref:
        question = f"(Pregunta hecha desde la tarjeta {context_ref.kind} {context_ref.id}) {text}"

    session.add(AssistantMessage(conversation_id=conversation.id, sender="user", text=text, sources=[], created_at=now_utc()))
    answer = await ai.answer(question, context, history)
    if answer is None:
        raise ApiError(503, "ASSISTANT_UNAVAILABLE", "El asistente no está disponible en este momento. Intenta más tarde.")
    used = [s for s in sources if s["label"] in answer][:8] or sources[:5]
    reply = AssistantMessage(
        conversation_id=conversation.id, sender="assistant", text=answer, sources=used, created_at=now_utc()
    )
    session.add(reply)
    conversation.last_message_at = reply.created_at
    await session.flush()
    return conversation, reply


@router.post("/patients/{patient_id}/assistant/messages", status_code=201, summary="Preguntar al asistente")
async def ask(patient_id: uuid.UUID, body: AskIn, user: CurrentUser, session: DbSession) -> dict:
    patient, member = await load_member(session, user, patient_id)
    conversation = None
    if body.conversation_id:
        conversation = await session.get(AssistantConversation, body.conversation_id)
        if conversation is None or conversation.user_id != user.id or conversation.patient_id != patient_id:
            raise not_found()
    conversation, reply = await ask_assistant(session, patient, member.role, user, body.text, conversation, body.context_ref)
    return {
        "conversation_id": uid(conversation.id),
        "message_id": uid(reply.id),
        "answer": reply.text,
        "sources": reply.sources,
        "created_at": dt(reply.created_at),
        # Compatibilidad con la app actual
        "message": _app_message(reply),
    }


def _app_message(m: AssistantMessage) -> dict:
    return {
        "id": uid(m.id),
        "role": m.sender,
        "text": m.text,
        "created_at": dt(m.created_at),
        "citations": [{"label": s["label"], "reference": s["id"]} for s in m.sources],
    }


@router.get("/patients/{patient_id}/assistant/conversations", summary="Listar conversaciones con el asistente")
async def list_conversations(
    patient_id: uuid.UUID, user: CurrentUser, session: DbSession, page: int = 1, page_size: int = 20
) -> dict:
    await load_member(session, user, patient_id)
    page, page_size, offset = page_params(page, page_size)
    counts = (
        select(AssistantMessage.conversation_id, func.count().label("n"))
        .group_by(AssistantMessage.conversation_id)
        .subquery()
    )
    rows = await session.execute(
        select(AssistantConversation, counts.c.n)
        .join(counts, counts.c.conversation_id == AssistantConversation.id, isouter=True)
        .where(AssistantConversation.patient_id == patient_id, AssistantConversation.user_id == user.id)
        .order_by(AssistantConversation.last_message_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    return {
        "items": [
            {
                "conversation_id": uid(c.id),
                "title": c.title,
                "last_message_at": dt(c.last_message_at),
                "message_count": n or 0,
                "id": uid(c.id),
                "updated_at": dt(c.last_message_at),
            }
            for c, n in rows.all()
        ]
    }


@router.get("/assistant/conversations/{conversation_id}/messages", summary="Historial de una conversación")
async def conversation_messages(conversation_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    conversation = await session.get(AssistantConversation, conversation_id)
    if conversation is None or conversation.user_id != user.id:
        raise not_found()
    rows = await session.scalars(
        select(AssistantMessage)
        .where(AssistantMessage.conversation_id == conversation_id)
        .order_by(AssistantMessage.created_at)
    )
    return {
        "items": [
            {
                "message_id": uid(m.id),
                "sender": m.sender,
                "text": m.text,
                "sources": m.sources,
                "created_at": dt(m.created_at),
                **_app_message(m),
            }
            for m in rows.all()
        ]
    }
