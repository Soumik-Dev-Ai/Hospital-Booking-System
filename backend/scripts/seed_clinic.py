"""Idempotent clinic catalog seed (settings, doctors, clinical services, 14-day slots)."""
import asyncio
import sys
import uuid
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.database import async_session_factory, engine
from models import ClinicalService, ClinicSettings, Doctor, TimeSlot, clinical_service_doctors

DOCTORS = [
    ("Dr. Lena Kovac", "Cardiology", "dr.lena@aurelis.health", 720, "Interventional cardiologist with 19 years across Vienna, Zurich and Singapore."),
    ("Dr. Marcus Hale", "Neurology", "dr.marcus@aurelis.health", 890, "Consultant neurologist specialising in cognitive neurology and advanced neuro-imaging."),
    ("Dr. Sofia Reyes", "Internal Medicine", "dr.sofia@aurelis.health", 540, "Internist and diagnostician coordinating second-opinion panels and executive assessments."),
    ("Dr. James Okafor", "Orthopaedics", "dr.james@aurelis.health", 760, "Orthopaedic surgeon focused on joint preservation, sports medicine, and surgery coordination."),
    ("Dr. Elif Demir", "Dermatology", "dr.elif@aurelis.health", 460, "Consultant dermatologist blending clinical dermatology with aesthetic precision."),
    ("Dr. Theo Lindqvist", "Psychiatry", "dr.theo@aurelis.health", 520, "Consultant psychiatrist pairing confidential psychotherapy with precise psychopharmacology."),
    ("Dr. Amara Chen", "Endocrinology", "dr.amara@aurelis.health", 640, "Endocrinologist focused on metabolic health, continuous glucose, and hormone telemetry."),
    ("Dr. Hugo Bennett", "Pulmonology", "dr.hugo@aurelis.health", 700, "Consultant pulmonologist specialising in respiratory performance and sleep medicine."),
]

SERVICES = [
    ("Executive Health Assessment", "Annual Programs", "2 days", 1850, "Fast 8 hours before morning lab draw.", ["Internal Medicine", "Cardiology"]),
    ("Concierge Cardiology Consult", "Specialist Consult", "60 min", 720, "Avoid caffeine 4 hours prior for resting ECG.", ["Cardiology"]),
    ("At-Home Diagnostics Suite", "At-Home", "90 min", 1240, "Stay hydrated prior to phlebotomy arrival.", ["Internal Medicine"]),
    ("Precision Neurology Consult", "Specialist Consult", "75 min", 890, "Bring prior MRI/CT imaging if available.", ["Neurology"]),
    ("Integrative Longevity Program", "Annual Programs", "Quarterly", 2900, "Sync wearable sleep data 48 hours prior.", ["Endocrinology", "Pulmonology"]),
    ("Private Surgery Coordination", "Care Coordination", "Bespoke", 4200, "Upload surgical referral notes in intake.", ["Orthopaedics"]),
    ("Bespoke Pharmacy & IV Therapy", "At-Home", "45 min", 480, "Confirm current allergies before infusion.", ["Dermatology", "Internal Medicine"]),
    ("24/7 Physician Hotline", "Membership", "Monthly", 240, "No preparation required.", ["Internal Medicine"]),
]

SLOT_HOURS = [(9, 0), (10, 30), (12, 0), (14, 0), (15, 30), (17, 0)]


async def seed_clinic() -> dict[str, int]:
    async with async_session_factory() as db:
        if not (await db.execute(select(ClinicSettings.id).limit(1))).scalar_one_or_none():
            db.add(ClinicSettings(
                id=uuid.uuid4(),
                warning_hours_before=24,
                reminder_hours_before=48,
                compliance_threshold_pct=70,
                daily_cron_time="08:00",
                dry_run_mode=False,
            ))

        doc_by_specialty: dict[str, list[Doctor]] = {}
        doctors_added = 0
        for full_name, specialty, email, fee, bio in DOCTORS:
            doc = (await db.execute(select(Doctor).where(func.lower(Doctor.email) == email))).scalar_one_or_none()
            if doc is None:
                doc = Doctor(
                    id=uuid.uuid4(),
                    full_name=full_name,
                    specialty=specialty,
                    email=email,
                    price_per_visit=fee,
                    bio=bio,
                    is_active=True,
                )
                db.add(doc)
                doctors_added += 1
            doc_by_specialty.setdefault(specialty, []).append(doc)
        await db.flush()

        services_added = 0
        for name, department, duration, fee, prep, specialties in SERVICES:
            svc = (await db.execute(select(ClinicalService).where(func.lower(ClinicalService.name) == name.lower()))).scalar_one_or_none()
            if svc is None:
                svc = ClinicalService(
                    id=uuid.uuid4(),
                    name=name,
                    department=department,
                    duration=duration,
                    fee=fee,
                    prep_instructions=prep,
                    is_active=True,
                )
                db.add(svc)
                await db.flush()
                services_added += 1
            for spec in specialties:
                for doc in doc_by_specialty.get(spec, []):
                    await db.execute(
                        pg_insert(clinical_service_doctors)
                        .values(clinical_service_id=svc.id, doctor_id=doc.id)
                        .on_conflict_do_nothing()
                    )

        start_day = datetime.now(timezone.utc).date() + timedelta(days=1)
        slot_rows = []
        for docs in doc_by_specialty.values():
            for doc in docs:
                for day_offset in range(14):
                    slot_date: date = start_day + timedelta(days=day_offset)
                    for h, m in SLOT_HOURS:
                        st = time(h, m)
                        et = (datetime.combine(slot_date, st) + timedelta(minutes=45)).time()
                        slot_rows.append({
                            "id": uuid.uuid4(),
                            "doctor_id": doc.id,
                            "date": slot_date,
                            "start_time": st,
                            "end_time": et,
                            "is_booked": False,
                        })
        if slot_rows:
            await db.execute(
                pg_insert(TimeSlot)
                .values(slot_rows)
                .on_conflict_do_nothing(constraint="uq_timeslot_doctor_date_time")
            )

        await db.commit()
        return {"doctors_added": doctors_added, "services_added": services_added, "slots_attempted": len(slot_rows)}


async def _main() -> None:
    try:
        print(await seed_clinic())
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
