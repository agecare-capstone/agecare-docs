"""Carga datos de demostración realistas (una semana de historia) para presentar la app.

Usuarios (contraseña para todos: agecare123):
  demo@agecare.app       Familiar (Carolina Ramírez) — dueña de los pacientes Elena y José
  cuidadora@agecare.app  Cuidadora (Rosa Pérez) — cuida a Elena
  medico@agecare.app     Médico (Dr. Tomás Vidal) — médico de Elena
  elena@agecare.app      Adulto mayor (Elena Ramírez)

Uso:
  python scripts/seed_demo.py          # crea los datos si no existen
  python scripts/seed_demo.py --reset  # borra TODO y vuelve a cargar
"""

import asyncio
import math
import random
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, text

import app.models  # noqa: F401
from app.core.security import hash_password
from app.core.timeutil import tz
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.models import (
    Alert,
    CaregiverProfile,
    CaregiverReview,
    CaregiverSubscription,
    CareTask,
    CareTaskCompletion,
    ChatMessage,
    ContentItem,
    HandoverNote,
    JobOffer,
    MarketplaceProduct,
    Medication,
    Observation,
    Patient,
    PatientMember,
    ScheduledDose,
    User,
    VitalReading,
    Wearable,
)
from app.services.doses import ensure_doses
from app.services.vitals import create_default_thresholds

PASSWORD = "agecare123"
TZ = "America/Santiago"
random.seed(42)


async def reset() -> None:
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


def user(email: str, name: str, phone: str) -> User:
    return User(email=email, full_name=name, phone=phone, password_hash=hash_password(PASSWORD), locale="es")


async def seed() -> None:
    now = datetime.now(UTC)
    zone = tz(TZ)
    today = now.astimezone(zone).date()
    week_ago = now - timedelta(days=7)

    async with SessionLocal() as s:
        if await s.scalar(select(User.id).where(User.email == "demo@agecare.app")):
            print("Los datos de demo ya existen. Usa --reset para recargarlos.")
            return

        fam = user("demo@agecare.app", "Carolina Ramírez", "+56911112222")
        cg = user("cuidadora@agecare.app", "Rosa Pérez", "+56933334444")
        doc = user("medico@agecare.app", "Dr. Tomás Vidal", "+56955556666")
        elder = user("elena@agecare.app", "Elena Ramírez", "+56977778888")
        cg2 = user("marta@agecare.app", "Marta Soto", "+56999990000")
        s.add_all([fam, cg, doc, elder, cg2])
        await s.flush()

        elena = Patient(
            full_name="Elena Ramírez", birth_date=date(1948, 3, 12), sex="female", timezone=TZ,
            conditions=["Hipertensión", "Artrosis de rodilla", "Diabetes tipo 2"],
            notes="Vive sola en Ñuñoa. Le gusta caminar por la plaza en la mañana.",
            address="Av. Irarrázaval 2850, depto. 304, Ñuñoa",
            created_at=week_ago, updated_at=week_ago,
        )
        jose = Patient(
            full_name="José Ramírez", birth_date=date(1945, 11, 2), sex="male", timezone=TZ,
            conditions=["EPOC leve"], created_at=week_ago, updated_at=week_ago,
        )
        s.add_all([elena, jose])
        await s.flush()
        s.add_all([
            PatientMember(patient_id=elena.id, user_id=fam.id, role="family", is_owner=True, joined_at=week_ago),
            PatientMember(patient_id=jose.id, user_id=fam.id, role="family", is_owner=True, joined_at=week_ago),
            PatientMember(patient_id=elena.id, user_id=cg.id, role="caregiver", joined_at=week_ago),
            PatientMember(patient_id=elena.id, user_id=doc.id, role="doctor", joined_at=week_ago),
            PatientMember(patient_id=elena.id, user_id=elder.id, role="elder", joined_at=week_ago),
        ])
        await create_default_thresholds(s, elena.id, fam.id)
        await create_default_thresholds(s, jose.id, fam.id)

        s.add(Wearable(patient_id=elena.id, serial_number="AGC-W-0001", model="Simulador AgeCare", battery_pct=72,
                       last_sync_at=now - timedelta(minutes=12), linked_at=week_ago))
        s.add(Wearable(patient_id=jose.id, serial_number="AGC-W-0002", model="Simulador AgeCare", battery_pct=41,
                       last_sync_at=now - timedelta(minutes=25), linked_at=week_ago))

        # Vitals: cada hora durante 7 días (FC, SpO2), temperatura 3 veces al día, pasos y sueño diarios.
        readings = []
        for pid, base_hr in ((elena.id, 74), (jose.id, 80)):
            t = (now - timedelta(days=7)).replace(minute=0, second=0, microsecond=0)
            while t <= now - timedelta(minutes=15):
                local_h = t.astimezone(zone).hour
                hr = base_hr + 8 * math.sin(local_h / 24 * 2 * math.pi) + random.uniform(-4, 4)
                spo2 = random.uniform(94, 98) if pid == elena.id else random.uniform(92, 96)
                readings.append(dict(patient_id=pid, type="heart_rate", value=round(hr), measured_at=t, source="wearable"))
                readings.append(dict(patient_id=pid, type="spo2", value=round(spo2, 1), measured_at=t, source="wearable"))
                if local_h in (8, 14, 20):
                    readings.append(dict(patient_id=pid, type="temperature", value=round(random.uniform(36.1, 36.9), 1), measured_at=t, source="wearable"))
                t += timedelta(hours=1)
            for i in range(7, 0, -1):
                day_end = datetime.combine(today - timedelta(days=i), datetime.min.time(), tzinfo=zone) + timedelta(hours=21)
                readings.append(dict(patient_id=pid, type="steps", value=random.randint(2500, 6000), measured_at=day_end, source="wearable"))
                readings.append(dict(patient_id=pid, type="sleep", value=round(random.uniform(5.8, 7.6), 1), measured_at=day_end - timedelta(hours=14), source="wearable"))
        # Hoy: una baja de SpO2 de Elena que genera alerta.
        dip = now - timedelta(hours=2, minutes=28)
        readings.append(dict(patient_id=elena.id, type="spo2", value=90.0, measured_at=dip, source="wearable"))
        s.add_all([VitalReading(**r) for r in readings])

        # Medicamentos (creados hace una semana, con historial de tomas)
        meds = [
            Medication(patient_id=elena.id, name="Losartán", dose="50 mg", form="comprimido",
                       instructions="Con el desayuno y la cena", times=["08:00", "20:00"], start_date=today - timedelta(days=7),
                       prescribed_by=doc.id, created_by=doc.id, created_at=week_ago, updated_at=week_ago),
            Medication(patient_id=elena.id, name="Metformina", dose="850 mg", form="comprimido",
                       instructions="Después de almuerzo", times=["14:00"], start_date=today - timedelta(days=7),
                       prescribed_by=doc.id, created_by=doc.id, created_at=week_ago, updated_at=week_ago),
            Medication(patient_id=elena.id, name="Vitamina D", dose="1000 UI", form="cápsula",
                       times=["09:00"], days_of_week=[0, 2, 4], start_date=today - timedelta(days=7),
                       created_by=cg.id, created_at=week_ago, updated_at=week_ago),
            Medication(patient_id=jose.id, name="Salbutamol", dose="2 puff", form="inhalador",
                       instructions="Si hay falta de aire", times=["09:00", "21:00"], start_date=today - timedelta(days=7),
                       created_by=fam.id, created_at=week_ago, updated_at=week_ago),
        ]
        s.add_all(meds)
        await s.flush()
        for m in meds:
            patient = elena if m.patient_id == elena.id else jose
            await ensure_doses(s, m, patient.timezone, today - timedelta(days=7), today + timedelta(days=7))
        await s.flush()
        past = (await s.scalars(select(ScheduledDose).where(ScheduledDose.scheduled_at < now - timedelta(hours=1)))).all()
        for i, d in enumerate(sorted(past, key=lambda x: x.scheduled_at)):
            if i % 11 == 5:
                d.status, d.reason = "missed", "La paciente estaba dormida."
            else:
                d.status = "taken"
            d.logged_by = cg.id
            d.logged_at = d.scheduled_at + timedelta(minutes=random.randint(2, 25))

        # Bitácora, relevo y tareas
        notes = [
            (6, "mood", "Amaneció de buen ánimo, conversó harto en el desayuno."),
            (5, "appetite", "Almorzó cazuela completa y postre."),
            (4, "activity", "Caminamos 20 minutos por la plaza."),
            (3, "sleep", "Se despertó dos veces en la noche, dice que le dolía la rodilla."),
            (2, "hygiene", "Ducha asistida sin problemas."),
            (1, "mood", "Videollamada con su nieta, quedó muy contenta."),
            (0, "general", "Hoy se sintió un poco cansada después de almuerzo."),
        ]
        for days, cat, txt in notes:
            when = now - timedelta(days=days, hours=random.randint(1, 4))
            s.add(Observation(patient_id=elena.id, author_id=cg.id, category=cat, text=txt, created_at=when))
        s.add(HandoverNote(patient_id=elena.id, author_id=cg.id, created_at=now - timedelta(hours=10),
                           text="Queda pendiente pedir hora con el traumatólogo. La crema para la rodilla está en el velador."))
        for title, cat, hour in (("Desayuno", "meal", 8), ("Caminata corta", "activity", 10), ("Almuerzo", "meal", 13), ("Ducha", "hygiene", 18)):
            task = CareTask(patient_id=elena.id, category=cat, title=title, start_date=today - timedelta(days=7),
                            time_of_day=time(hour, 0), recurrence="daily", created_by=cg.id, created_at=week_ago)
            s.add(task)
            await s.flush()
            sched = datetime.combine(today, time(hour, 0), tzinfo=zone)
            if sched < now:
                s.add(CareTaskCompletion(task_id=task.id, task_date=today, status="done", done_by=cg.id, done_at=sched))

        # Alertas
        s.add(Alert(patient_id=elena.id, type="vital_out_of_range", severity="warning", title="Oxígeno (SpO2) fuera de rango",
                    detail="Elena Ramírez: Oxígeno (SpO2) de 90 %.", status="active", created_at=dip,
                    payload={"vital_type": "spo2", "value": 90.0, "min_value": 92.0}, dedupe_key=f"seed:spo2:{elena.id}"))
        s.add(Alert(patient_id=elena.id, type="missed_dose", severity="warning", title="Dosis no confirmada: Metformina",
                    detail="Elena Ramírez no tiene confirmada la toma de Metformina (850 mg) de las 14:00.", status="resolved",
                    created_at=now - timedelta(days=3), resolved_at=now - timedelta(days=3, hours=-1), resolved_by=fam.id,
                    acknowledged_by=fam.id, resolution_note="Se tomó más tarde.", dedupe_key=f"seed:missed:{elena.id}"))

        # Chat
        for mins, who, txt in ((300, fam, "Hola Rosa, ¿cómo amaneció mi mamá?"), (290, cg, "Muy bien, ya desayunó y tomó su Losartán."),
                               (120, cg, "Le bajó un poco la saturación, la dejé descansando sentada."), (110, fam, "Gracias por avisar, la llamo en un rato.")):
            s.add(ChatMessage(patient_id=elena.id, sender_id=who.id, kind="text", text=txt, created_at=now - timedelta(minutes=mins)))

        # Cuidadoras en el marketplace
        s.add(CaregiverProfile(user_id=cg.id, headline="Técnico en enfermería, 8 años de experiencia",
                               bio="Acompañamiento diario, administración de medicamentos y cuidados de movilidad reducida.",
                               years_experience=8, specialties=["demencia", "movilidad reducida", "diabetes"],
                               languages=["español"], zones=["Ñuñoa", "Providencia", "La Reina"], contact_channel="whatsapp",
                               contact_value="+56933334444", is_listed=True, is_featured=True))
        s.add(CaregiverProfile(user_id=cg2.id, headline="Cuidadora con curso de primeros auxilios",
                               bio="Turnos de noche y fines de semana.", years_experience=3, specialties=["acompañamiento", "turnos de noche"],
                               languages=["español", "inglés"], zones=["Maipú", "Santiago Centro"], contact_channel="phone",
                               contact_value="+56999990000", is_listed=True))
        await s.flush()
        cg_profile = await s.scalar(select(CaregiverProfile).where(CaregiverProfile.user_id == cg.id))
        s.add(CaregiverReview(profile_id=cg_profile.id, author_id=fam.id, rating=5,
                              comment="Rosa es cariñosa y muy responsable con los remedios de mi mamá.", created_at=now - timedelta(days=2)))
        s.add(CaregiverSubscription(user_id=cg.id, plan="premium", store="google_play", purchase_token="sandbox",
                                    valid_until=now + timedelta(days=20), created_at=week_ago))

        products = [
            ("Silla de ruedas plegable de aluminio", "mobility", "Liviana, con frenos y apoyabrazos acolchados.", "$120.000 – $180.000"),
            ("Andador con ruedas y asiento", "mobility", "Permite descansar durante la caminata.", "$60.000 – $90.000"),
            ("Oxímetro de pulso", "monitoring", "Mide SpO2 y frecuencia cardíaca en segundos.", "$15.000 – $30.000"),
            ("Barras de apoyo para baño", "home_safety", "Instalación en muro, soportan hasta 120 kg.", "$20.000 – $45.000"),
            ("Pastillero semanal con alarma", "daily_care", "Siete días, cuatro tomas por día.", "$12.000 – $25.000"),
        ]
        for name, cat, desc, price in products:
            s.add(MarketplaceProduct(name=name, category=cat, description=desc, price_range=price, photos=[],
                                     external_url="https://www.google.com/search?q=" + name.replace(" ", "+"), created_at=week_ago))
        for title, zone_name, sched in (("Cuidadora para adulta mayor con movilidad reducida", "Providencia", "Lunes a viernes, 9:00 a 18:00"),
                                        ("Turno de noche para adulto mayor con demencia", "Las Condes", "Noches de domingo a jueves")):
            s.add(JobOffer(title=title, description="Familia busca cuidadora con experiencia y referencias.", zone=zone_name,
                           schedule=sched, pay_range="$650.000 – $800.000 líquido", contact_info="+56912345678", published_at=week_ago))

        content = [
            ("joke", "¿Qué le dice un jardinero a otro?", "¡Disfrutemos mientras podamos!"),
            ("joke", "El colmo de un astronauta", "Que lo dejen plantado en la Luna."),
            ("joke", "¿Por qué el libro de matemáticas estaba triste?", "Porque tenía demasiados problemas."),
            ("news", "Comienza la temporada de cerezas", "Las ferias de Santiago ya venden las primeras cerezas de la temporada."),
            ("news", "Nuevo taller de memoria en la municipalidad", "Los talleres gratuitos para personas mayores parten el próximo lunes."),
        ]
        for i, (kind, title, body) in enumerate(content):
            s.add(ContentItem(kind=kind, title=title, body=body, source="AgeCare" if kind == "joke" else "Equipo editorial AgeCare",
                              locale="es", published_at=now - timedelta(hours=i * 5)))

        await s.commit()
    print("Datos de demo cargados. Usuarios (contraseña agecare123): demo@agecare.app, cuidadora@agecare.app, "
          "medico@agecare.app, elena@agecare.app")


async def main() -> None:
    if "--reset" in sys.argv:
        await reset()
    await seed()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
