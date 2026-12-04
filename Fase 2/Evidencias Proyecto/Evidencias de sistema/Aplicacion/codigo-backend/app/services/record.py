"""Arma el contexto del expediente que lee el asistente IA (sección 10), respetando
lo que el rol del usuario puede ver según la matriz de permisos (sección 2.7)."""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutil import local_day_bounds, local_today, now_utc, tz
from app.models import (
    Alert,
    Document,
    HandoverNote,
    Medication,
    Observation,
    Patient,
    ScheduledDose,
)
from app.services import vitals as vitals_svc


async def build_context(session: AsyncSession, patient: Patient, role: str) -> tuple[str, list[dict]]:
    zone = tz(patient.timezone)
    fmt = lambda d: d.astimezone(zone).strftime("%d-%m %H:%M")  # noqa: E731
    lines: list[str] = []
    sources: list[dict] = []

    age = (local_today(patient.timezone) - patient.birth_date).days // 365
    lines.append(f"Paciente: {patient.full_name}, {age} años. Condiciones: {', '.join(patient.conditions or []) or 'sin registrar'}.")
    if patient.notes:
        lines.append(f"Notas del expediente: {patient.notes}")

    thresholds = await vitals_svc.thresholds_by_type(session, patient.id)
    latest = await vitals_svc.latest_by_type(session, patient.id)
    if latest:
        lines.append("\nÚltimos vitals:")
        for r in latest:
            label = vitals_svc.LABELS.get(r.type, r.type)
            rng = "en rango" if vitals_svc.in_range(r.value, thresholds.get(r.type), r.value_secondary) else "FUERA DE RANGO"
            lines.append(f"- {label}: {r.value:g} {vitals_svc.UNITS.get(r.type, '')} ({fmt(r.measured_at)}, {rng})")
            sources.append({"kind": "vital", "id": r.type, "label": f"Vital: {label} {fmt(r.measured_at)}"})

    alerts = (
        await session.scalars(
            select(Alert).where(Alert.patient_id == patient.id).order_by(Alert.created_at.desc()).limit(10)
        )
    ).all()
    if alerts:
        lines.append("\nAlertas recientes:")
        for a in alerts:
            lines.append(f"- [{a.status}] {a.title} ({fmt(a.created_at)}): {a.detail}")
            sources.append({"kind": "alert", "id": str(a.id), "label": f"Alerta: {a.title}"})

    if role != "elder":
        meds = (
            await session.scalars(
                select(Medication).where(Medication.patient_id == patient.id, Medication.discontinued_at.is_(None))
            )
        ).all()
        if meds:
            lines.append("\nPlan de medicamentos:")
            for m in meds:
                lines.append(f"- {m.name} {m.dose}, a las {', '.join(m.times)}. {m.instructions or ''}".strip())
                sources.append({"kind": "medication", "id": str(m.id), "label": f"Medicamento: {m.name}"})
        start, _ = local_day_bounds(local_today(patient.timezone) - timedelta(days=6), patient.timezone)
        doses = (
            await session.execute(
                select(ScheduledDose, Medication)
                .join(Medication, Medication.id == ScheduledDose.medication_id)
                .where(Medication.patient_id == patient.id, ScheduledDose.scheduled_at.between(start, now_utc()))
                .order_by(ScheduledDose.scheduled_at)
            )
        ).all()
        if doses:
            taken = sum(1 for d, _ in doses if d.status == "taken")
            missed = [d for d, _ in doses if d.status == "missed"]
            lines.append(f"\nAdherencia últimos 7 días: {taken} tomadas, {len(missed)} no tomadas de {len(doses)} programadas.")
            for d, m in doses[-12:]:
                lines.append(f"- {m.name} {fmt(d.scheduled_at)}: {d.status}{' (' + d.reason + ')' if d.reason else ''}")

    observations = (
        await session.scalars(
            select(Observation)
            .where(Observation.patient_id == patient.id, Observation.deleted_at.is_(None))
            .order_by(Observation.created_at.desc())
            .limit(10)
        )
    ).all()
    if observations:
        lines.append("\nBitácora (más reciente primero):")
        for o in observations:
            lines.append(f"- {fmt(o.created_at)} [{o.category}] {o.text}")
            sources.append({"kind": "observation", "id": str(o.id), "label": f"Observación {fmt(o.created_at)}"})

    handover = await session.scalar(
        select(HandoverNote).where(HandoverNote.patient_id == patient.id).order_by(HandoverNote.created_at.desc()).limit(1)
    )
    if handover:
        lines.append(f"\nÚltima nota de relevo ({fmt(handover.created_at)}): {handover.text}")

    if role != "elder":
        docs = (
            await session.scalars(
                select(Document)
                .where(Document.patient_id == patient.id, Document.deleted_at.is_(None))
                .order_by(Document.created_at.desc())
                .limit(10)
            )
        ).all()
        if docs:
            lines.append("\nDocumentos del expediente: " + "; ".join(f"{d.title} ({d.category})" for d in docs))
            for d in docs:
                sources.append({"kind": "document", "id": str(d.id), "label": f"Documento: {d.title}"})

    return "\n".join(lines), sources
