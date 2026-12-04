"""Plan gratis / Premium de cualquier usuario (DAC05-33).

Reusa la tabla caregiver_subscriptions (una fila por usuario). En el plan gratuito el
asistente IA tiene un tope diario; con Premium es ilimitado.
"""

import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.core.timeutil import local_day_bounds, local_today, now_utc
from app.models import AssistantConversation, AssistantMessage, CaregiverSubscription

FREE_DAILY_QUESTIONS = 10
PREMIUM_DAYS = 30


async def subscription(session: AsyncSession, user_id: uuid.UUID) -> CaregiverSubscription:
    sub = await session.scalar(select(CaregiverSubscription).where(CaregiverSubscription.user_id == user_id))
    if sub is None:
        sub = CaregiverSubscription(user_id=user_id, plan="free", created_at=now_utc())
        session.add(sub)
        await session.flush()
    if sub.plan == "premium" and sub.valid_until and sub.valid_until < now_utc():
        sub.plan = "free"
    return sub


async def is_premium(session: AsyncSession, user_id: uuid.UUID) -> bool:
    return (await subscription(session, user_id)).plan == "premium"


async def questions_today(session: AsyncSession, user_id: uuid.UUID, tz_name: str = "America/Santiago") -> int:
    start, end = local_day_bounds(local_today(tz_name), tz_name)
    return (
        await session.scalar(
            select(func.count())
            .select_from(AssistantMessage)
            .join(AssistantConversation, AssistantConversation.id == AssistantMessage.conversation_id)
            .where(
                AssistantConversation.user_id == user_id,
                AssistantMessage.sender == "user",
                AssistantMessage.created_at >= start,
                AssistantMessage.created_at <= end,
            )
        )
        or 0
    )


async def check_assistant_quota(session: AsyncSession, user_id: uuid.UUID, tz_name: str) -> None:
    """Plan gratuito: hasta FREE_DAILY_QUESTIONS preguntas al día. Premium: sin límite."""
    if await is_premium(session, user_id):
        return
    if await questions_today(session, user_id, tz_name) >= FREE_DAILY_QUESTIONS:
        raise ApiError(
            402,
            "PREMIUM_REQUIRED",
            f"Llegaste a las {FREE_DAILY_QUESTIONS} preguntas diarias del plan gratuito. "
            "Con Premium el asistente no tiene límite.",
        )


def activate_sandbox(sub: CaregiverSubscription, store: str, purchase_token: str) -> None:
    sub.plan = "premium"
    sub.store = store
    sub.purchase_token = purchase_token or "sandbox"
    sub.valid_until = now_utc() + timedelta(days=PREMIUM_DAYS)
