"""Phase 2 verification tests: clinical service booking, reschedule/cancel, 24h cron, Sheets rollover, webhooks."""
import base64
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from core.circuit_breaker import CircuitBreaker
from core.database import Base
from cron_enforcement import _reminder_24h, _warning_48h
from models import (
    Appointment,
    AppointmentStatus,
    Checklist,
    ChecklistItem,
    ClinicSettings,
    ClinicalService,
    Doctor,
    Patient,
    ServiceRecord,
    ServiceRecordStatus,
    TimeSlot,
)
from schemas.schemas import (
    ChecklistSubmitRequest,
    PatientBookAppointmentRequest,
    PatientRescheduleRequest,
)
from services.calendly_client import CalendlyClient
from services.gmail_client import GmailClient
from services.sheets_client import SheetsClient, _filename_for
from webhooks.calendly import _extract_event_uuid
from webhooks.gmail import _extract_history_id


@pytest_asyncio.fixture
async def core_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as sess:
        yield sess
    await engine.dispose()


@pytest.mark.asyncio
async def test_book_clinical_service_reschedule_cancel_and_checklist(core_db: AsyncSession):
    from api.patient import (
        book_appointment,
        cancel_my_appointment,
        reschedule_my_appointment,
        submit_checklist,
    )

    patient = Patient(id=uuid.uuid4(), full_name="Pat One", email="pat1@example.com")
    doctor = Doctor(id=uuid.uuid4(), full_name="Dr. Rivera", email="doc@clinic.com", specialty="Radiology")
    svc = ClinicalService(
        id=uuid.uuid4(),
        name="3T Brain MRI",
        department="Diagnostic Imaging",
        duration="60 min",
        fee=450,
    )
    svc.doctors.append(doctor)
    core_db.add_all([patient, doctor, svc])
    await core_db.commit()

    future_day = (datetime.now(timezone.utc) + timedelta(days=5)).date()
    for offset, hour, minute in [(0, 10, 30), (1, 14, 0)]:
        core_db.add(TimeSlot(doctor_id=doctor.id, date=future_day + timedelta(days=offset),
                             start_time=datetime.min.time().replace(hour=hour, minute=minute),
                             end_time=datetime.min.time().replace(hour=hour+1, minute=minute)))
    await core_db.commit()
    bg = BackgroundTasks()
    booked = await book_appointment(
        PatientBookAppointmentRequest(
            clinical_service_id=svc.id,
            scheduled_date=future_day,
            time_slot="10:30",
        ),
        background_tasks=bg,
        db=core_db,
        patient_email="pat1@example.com",
    )
    assert booked.kind == "service"
    assert booked.title == "3T Brain MRI"
    assert booked.record_id is not None

    rec = (await core_db.execute(select(ServiceRecord).where(ServiceRecord.appointment_id == booked.id))).scalar_one()
    assert rec.service_name == "3T Brain MRI"
    assert rec.status == ServiceRecordStatus.BOOKED

    # Double-booking same slot must raise 409 Conflict
    with pytest.raises(HTTPException) as conflict_exc:
        await book_appointment(
            PatientBookAppointmentRequest(
                doctor_id=doctor.id,
                scheduled_date=future_day,
                time_slot="10:30",
            ),
            background_tasks=BackgroundTasks(),
            db=core_db,
            patient_email="pat1@example.com",
        )
    assert conflict_exc.value.status_code == 409

    # Checklist required validation + transition to COMPLIANT
    cl = (await core_db.execute(select(Checklist).where(Checklist.appointment_id == booked.id))).scalar_one()
    items = (await core_db.execute(select(ChecklistItem).where(ChecklistItem.checklist_id == cl.id))).scalars().all()
    assert len(items) >= 1

    with pytest.raises(HTTPException) as bad_cl:
        await submit_checklist(
            cl.id,
            ChecklistSubmitRequest(items=[{"id": str(items[0].id), "done": True, "value": "Headache"}]),
            db=core_db,
            patient_email="pat1@example.com",
        )
    assert bad_cl.value.status_code == 400

    cl_out = await submit_checklist(
        cl.id,
        ChecklistSubmitRequest(
            items=[{"id": str(it.id), "done": True, "value": "ok"} for it in items],
        ),
        db=core_db,
        patient_email="pat1@example.com",
    )
    assert cl_out.submitted is True
    apt_row = (await core_db.execute(select(Appointment).where(Appointment.id == booked.id))).scalar_one()
    assert apt_row.status == AppointmentStatus.COMPLIANT

    # Reschedule & Cancel
    resched = await reschedule_my_appointment(
        booked.id,
        PatientRescheduleRequest(scheduled_date=future_day + timedelta(days=1), time_slot="14:00"),
        db=core_db,
        patient_email="pat1@example.com",
    )
    assert resched.time == "14:00"

    cancelled = await cancel_my_appointment(booked.id, db=core_db, patient_email="pat1@example.com")
    assert cancelled.status == AppointmentStatus.CANCELLED_BY_PATIENT.value
    rec_after = (await core_db.execute(select(ServiceRecord).where(ServiceRecord.id == rec.id))).scalar_one()
    assert rec_after.status == ServiceRecordStatus.CANCELLED


@pytest.mark.asyncio
async def test_cron_covers_full_24h_48h_horizon_without_blind_spot(core_db: AsyncSession):
    now = datetime.now(timezone.utc)
    patient = Patient(id=uuid.uuid4(), full_name="Alice", email="alice@example.com")
    apt_26h = Appointment(
        id=uuid.uuid4(),
        patient_id=patient.id,
        calendly_event_uuid="evt-26h",
        scheduled_at=now + timedelta(hours=26),
        status=AppointmentStatus.PENDING_INTAKE,
    )
    apt_10h = Appointment(
        id=uuid.uuid4(),
        patient_id=patient.id,
        calendly_event_uuid="evt-10h",
        scheduled_at=now + timedelta(hours=10),
        status=AppointmentStatus.COMPLIANT,
    )
    core_db.add_all([patient, apt_26h, apt_10h])
    await core_db.commit()

    cs = ClinicSettings(id=uuid.uuid4(), warning_hours_before=48, reminder_hours_before=24, dry_run_mode=True)
    with patch("cron_enforcement.gmail_client") as mock_gmail:
        mock_gmail.send_email = AsyncMock()
        w = await _warning_48h(core_db, cs, now)
        r = await _reminder_24h(core_db, cs, now)
    assert w == 1
    assert r == 1


@pytest.mark.asyncio
async def test_sheets_end_of_month_rollover_groups_months():
    client = SheetsClient()
    client._spreadsheet_ids = {}
    calls = []

    async def fake_batch(rows, anchor_dt):
        fname = _filename_for(anchor_dt)
        calls.append((fname, len(rows)))
        return f"https://docs.google.com/spreadsheets/d/{fname}/edit"

    with patch.object(SheetsClient, "configured", property(lambda self: True)):
        with patch.object(client, "batch_upsert_appointments", side_effect=fake_batch):
            urls = await client.sync_appointments_by_month([
                {"ref_code": "A1", "scheduled_at": datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)},
                {"ref_code": "B2", "scheduled_at": datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)},
            ])

    assert "Patient Intake - November 2026" in urls
    assert "Patient Intake - December 2026" in urls
    assert len(calls) == 2


def test_webhook_parsers_and_calendly_endpoints():
    # Pub/Sub base64 decoding
    encoded = base64.urlsafe_b64encode(json.dumps({"historyId": "98765"}).encode()).decode()
    assert _extract_history_id({"message": {"data": encoded}}) == "98765"

    # Calendly scheduled_event URI precedence
    assert _extract_event_uuid({"scheduled_event": {"uri": "https://api.calendly.com/scheduled_events/evt-abc"}}) == "evt-abc"

    # Multipart nested Gmail decode
    nested = base64.urlsafe_b64encode(b"Allergies: none").decode()
    gm = GmailClient()
    body = gm.decode_message_body({
        "payload": {
            "mimeType": "multipart/mixed",
            "parts": [{
                "mimeType": "multipart/alternative",
                "parts": [{"mimeType": "text/plain", "body": {"data": nested}}],
            }],
        }
    })
    assert "Allergies: none" in body


@pytest.mark.asyncio
async def test_circuit_breaker_ignores_4xx_and_calendly_urls():
    import httpx
    cb = CircuitBreaker("test4xx", failure_threshold=1)
    req = httpx.Request("GET", "https://example.com")
    resp_400 = httpx.Response(400, request=req)

    async def bad_client():
        raise httpx.HTTPStatusError("bad input", request=req, response=resp_400)

    with pytest.raises(httpx.HTTPStatusError):
        await cb.call(bad_client)
    assert cb.failure_count == 0
    assert cb.state == "CLOSED"

    # Verify CalendlyClient uses auth.calendly.com & POST /cancellation
    CalendlyClient()
    import inspect
    assert "auth.calendly.com" in inspect.getsource(CalendlyClient._get_token) or "CALENDLY_AUTH_BASE" in inspect.getsource(CalendlyClient._get_token)
    assert "cancellation" in inspect.getsource(CalendlyClient.cancel_event)
