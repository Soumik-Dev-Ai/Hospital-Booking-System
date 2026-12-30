"""One synthetic facility and care team. No registered external transport."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from core.config import settings
from models import ClinicalService, Doctor, TimeSlot, Patient
from .schema import Staff, Rollout

FACILITY = "north"
TEAM = "outpatients"
ROLES = {"desk": "reception", "schedule": "scheduling", "nurse": "nursing",
         "doctor": "clinician", "audit": "auditor", "lead": "operations",
         "cover": "clinician"}
PEOPLE = ("P100", "P200", "P300")


@dataclass
class Service:
    service: UUID
    doctor: UUID
    people: dict[str, UUID]
    rollout: bool = False


async def seed(factory, *, rollout=False):
    async with factory() as db:
        doc = Doctor(full_name="Demo clinician", email="test-clinician@example.invalid")
        svc = ClinicalService(name="North · Outpatient review", department="Outpatient",
                              duration="30 min", doctors=[doc])
        patients = {key: Patient(full_name="Synthetic " + key, email=key+"@example.invalid")
                    for key in PEOPLE}
        db.add_all([svc, *patients.values()])
        for alias, role in ROLES.items():
            db.add(Staff(alias=alias, role=role, facility=FACILITY,
                         team=TEAM if alias != "cover" else "relief"))
        await db.flush()
        today = datetime.now(ZoneInfo(settings.clinic_timezone)).date()
        for offset in range(5):
            for hour in range(8, 18):
                db.add(TimeSlot(doctor_id=doc.id, date=today+timedelta(days=offset),
                                start_time=time(hour), end_time=time(hour, 30)))
        if rollout:
            db.add(Rollout(service=svc.id))
        await db.commit()
        return Service(svc.id, doc.id, {key: value.id for key, value in patients.items()}, rollout)
