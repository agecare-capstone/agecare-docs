"""Calificación de cuidadoras calculada desde caregiver_reviews (no se guarda: 3FN)."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CaregiverReview


def rating_subquery():
    return (
        select(
            CaregiverReview.profile_id.label("profile_id"),
            func.round(func.avg(CaregiverReview.rating), 2).label("rating_avg"),
            func.count().label("reviews_count"),
        )
        .group_by(CaregiverReview.profile_id)
        .subquery()
    )


async def rating_for(session: AsyncSession, profile_id: uuid.UUID) -> tuple[float | None, int]:
    avg, count = (
        await session.execute(
            select(func.round(func.avg(CaregiverReview.rating), 2), func.count()).where(
                CaregiverReview.profile_id == profile_id
            )
        )
    ).one()
    return (float(avg) if avg is not None else None), count
