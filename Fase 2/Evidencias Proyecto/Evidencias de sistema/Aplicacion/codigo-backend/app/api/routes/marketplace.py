"""Sección 14 — Marketplace (vitrina sin transacciones)."""

import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from app.api.deps import CAREGIVER, FAMILY, CurrentUser, DbSession, page_params
from app.core.errors import ApiError, forbidden, not_found
from app.core.timeutil import dt, now_utc, uid
from app.models import (
    CaregiverLanguage,
    CaregiverProfile,
    CaregiverReview,
    CaregiverSpecialty,
    CaregiverZone,
    ContactRequest,
    MarketplaceProduct,
    PatientMember,
    User,
)
from app.services import push
from app.services.ratings import rating_for, rating_subquery

router = APIRouter(tags=["Marketplace"])

ProductCategory = Literal["mobility", "monitoring", "home_safety", "daily_care"]


class ContactIn(BaseModel):
    message: str | None = Field(default=None, max_length=500)


class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)


async def _roles(session, user: User) -> set[str]:
    return set((await session.scalars(select(PatientMember.role).where(PatientMember.user_id == user.id))).all())


async def _require(session, user: User, allowed: set[str]) -> None:
    roles = await _roles(session, user)
    # Un familiar que aún no crea pacientes también puede explorar la vitrina.
    if roles and not roles & allowed:
        raise forbidden()


def card_out(p: CaregiverProfile, u: User, rating_avg: float | None = None, reviews_count: int = 0) -> dict:
    return {
        "profile_id": uid(p.id),
        "full_name": u.full_name,
        "photo_url": u.avatar_url,
        "headline": p.headline,
        "years_experience": p.years_experience,
        "specialties": p.specialties,
        "zones": p.zones,
        "rating_avg": float(rating_avg) if rating_avg is not None else None,
        "reviews_count": reviews_count or 0,
        "is_featured": p.is_featured,
    }


@router.get("/marketplace/caregivers", summary="Buscar cuidadoras")
async def search_caregivers(
    user: CurrentUser,
    session: DbSession,
    q: str | None = None,
    zone: str | None = None,
    specialty: str | None = None,
    language: str | None = None,
    min_rating: float | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    await _require(session, user, {FAMILY})
    page, page_size, offset = page_params(page, page_size)
    filters = [CaregiverProfile.is_listed.is_(True)]
    if q:
        like = f"%{q}%"
        filters.append(or_(User.full_name.ilike(like), CaregiverProfile.headline.ilike(like), CaregiverProfile.bio.ilike(like)))
    if zone:
        filters.append(CaregiverProfile.id.in_(select(CaregiverZone.profile_id).where(CaregiverZone.name.ilike(f"%{zone}%"))))
    if specialty:
        filters.append(
            CaregiverProfile.id.in_(select(CaregiverSpecialty.profile_id).where(CaregiverSpecialty.name.ilike(f"%{specialty}%")))
        )
    if language:
        filters.append(
            CaregiverProfile.id.in_(select(CaregiverLanguage.profile_id).where(CaregiverLanguage.name.ilike(f"%{language}%")))
        )
    ratings = rating_subquery()
    if min_rating is not None:
        filters.append(ratings.c.rating_avg >= min_rating)
    base = (
        select(CaregiverProfile, User, ratings.c.rating_avg, ratings.c.reviews_count)
        .join(User, User.id == CaregiverProfile.user_id)
        .join(ratings, ratings.c.profile_id == CaregiverProfile.id, isouter=True)
        .where(*filters)
    )
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    rows = await session.execute(
        base.order_by(CaregiverProfile.is_featured.desc(), ratings.c.rating_avg.desc().nulls_last())
        .offset(offset)
        .limit(page_size)
    )
    return {"items": [card_out(p, u, avg, count) for p, u, avg, count in rows.all()], "total": total}


async def _listed(session, profile_id: uuid.UUID) -> tuple[CaregiverProfile, User]:
    row = (
        await session.execute(
            select(CaregiverProfile, User).join(User, User.id == CaregiverProfile.user_id).where(CaregiverProfile.id == profile_id)
        )
    ).first()
    if row is None or not row[0].is_listed:
        raise not_found()
    return row[0], row[1]


@router.get("/marketplace/caregivers/{profile_id}", summary="Perfil público de cuidadora")
async def caregiver_public(profile_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    await _require(session, user, {FAMILY})
    p, u = await _listed(session, profile_id)
    reviews = await session.execute(
        select(CaregiverReview, User.full_name)
        .join(User, User.id == CaregiverReview.author_id)
        .where(CaregiverReview.profile_id == profile_id)
        .order_by(CaregiverReview.created_at.desc())
        .limit(50)
    )
    avg, count = await rating_for(session, p.id)
    return {
        **card_out(p, u, avg, count),
        "bio": p.bio,
        "languages": p.languages,
        "certifications": p.certifications,
        "reviews": [
            {
                "review_id": uid(r.id), "rating": r.rating, "comment": r.comment,
                "author_name": name, "created_at": dt(r.created_at),
            }
            for r, name in reviews.all()
        ],
    }


@router.post("/marketplace/caregivers/{profile_id}/contact", status_code=201, summary="Contactar cuidadora")
async def contact(profile_id: uuid.UUID, user: CurrentUser, session: DbSession, body: ContactIn | None = None) -> dict:
    await _require(session, user, {FAMILY})
    p, u = await _listed(session, profile_id)
    recent = await session.scalar(
        select(ContactRequest.id).where(
            ContactRequest.profile_id == profile_id,
            ContactRequest.family_user_id == user.id,
            ContactRequest.created_at > now_utc() - timedelta(days=1),
        )
    )
    if recent:
        raise ApiError(409, "CONTACT_ALREADY_SENT", "Ya enviaste una solicitud de contacto a esta cuidadora hoy.")
    session.add(
        ContactRequest(profile_id=profile_id, family_user_id=user.id, message=body.message if body else None, created_at=now_utc())
    )
    await push.send_to_users(
        session, [u.id], title="Una familia quiere contactarte", body=f"{user.full_name} vio tu perfil en AgeCare.",
        data={"type": "marketplace_contact", "profile_id": str(profile_id)},
    )
    return {"contact_channel": p.contact_channel, "contact_value": p.contact_value or u.phone or u.email}


@router.post("/marketplace/caregivers/{profile_id}/reviews", status_code=201, summary="Calificar cuidadora")
async def review(profile_id: uuid.UUID, body: ReviewIn, user: CurrentUser, session: DbSession) -> dict:
    await _require(session, user, {FAMILY})
    p, _ = await _listed(session, profile_id)
    family_patients = select(PatientMember.patient_id).where(PatientMember.user_id == user.id, PatientMember.role == FAMILY)
    worked = await session.scalar(
        select(PatientMember.id).where(
            PatientMember.user_id == p.user_id, PatientMember.role == CAREGIVER, PatientMember.patient_id.in_(family_patients)
        )
    )
    if worked is None:
        raise ApiError(403, "REVIEW_NOT_ALLOWED", "Solo puedes reseñar a cuidadoras que hayan trabajado contigo.")
    if await session.scalar(
        select(CaregiverReview.id).where(CaregiverReview.profile_id == profile_id, CaregiverReview.author_id == user.id)
    ):
        raise ApiError(409, "ALREADY_REVIEWED", "Ya dejaste una reseña para esta cuidadora.")
    r = CaregiverReview(profile_id=profile_id, author_id=user.id, rating=body.rating, comment=body.comment, created_at=now_utc())
    session.add(r)
    await session.flush()
    return {"review_id": uid(r.id)}


@router.get("/marketplace/products", summary="Catálogo de artículos de apoyo")
async def products(
    user: CurrentUser,
    session: DbSession,
    category: ProductCategory | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    await _require(session, user, {FAMILY, CAREGIVER})
    page, page_size, offset = page_params(page, page_size)
    filters = [MarketplaceProduct.is_active.is_(True)]
    if category:
        filters.append(MarketplaceProduct.category == category)
    if q:
        filters.append(or_(MarketplaceProduct.name.ilike(f"%{q}%"), MarketplaceProduct.description.ilike(f"%{q}%")))
    total = await session.scalar(select(func.count()).select_from(MarketplaceProduct).where(*filters))
    rows = (
        await session.scalars(
            select(MarketplaceProduct).where(*filters).order_by(MarketplaceProduct.name).offset(offset).limit(page_size)
        )
    ).all()
    return {
        "items": [
            {
                "product_id": uid(p.id), "name": p.name, "category": p.category,
                "thumbnail_url": p.photos[0] if p.photos else None, "price_range": p.price_range,
            }
            for p in rows
        ],
        "total": total,
    }


@router.get("/marketplace/products/{product_id}", summary="Ficha de producto")
async def product(product_id: uuid.UUID, user: CurrentUser, session: DbSession) -> dict:
    await _require(session, user, {FAMILY, CAREGIVER})
    p = await session.get(MarketplaceProduct, product_id)
    if p is None or not p.is_active:
        raise not_found()
    return {
        "product_id": uid(p.id), "name": p.name, "category": p.category, "description": p.description,
        "photos": p.photos, "price_range": p.price_range, "external_url": p.external_url, "contact_info": p.contact_info,
    }
