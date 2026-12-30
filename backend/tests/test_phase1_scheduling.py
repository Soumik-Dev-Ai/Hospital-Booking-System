"""Run against SQLite or an isolated, migrated PostgreSQL CI database."""
import os
import uuid
from datetime import date, datetime, time, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api import patient, appointments, routes
from core.database import Base
from models import Appointment, AppointmentStatus as Status, Checklist, ChecklistItem, Doctor, Patient, TimeSlot
from pipeline import ai_parser
from schemas.schemas import PatientBookAppointmentRequest, PatientRescheduleRequest, ChecklistSubmitRequest

DAY = date.today() + timedelta(days=7)


@pytest_asyncio.fixture
async def clinic(monkeypatch):
    engine = create_async_engine(os.getenv("PHASE1_TEST_DATABASE_URL", "sqlite+aiosqlite://"))
    if engine.dialect.name == "sqlite":
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(ai_parser, "async_session_factory", factory)
    monkeypatch.setattr(type(patient.calendar_client), "configured", property(lambda self: False))
    try:
        async with factory() as db:
            doc = Doctor(full_name="Test", email=f"{uuid.uuid4()}@example.org")
            pat = Patient(full_name="Example", email=f"{uuid.uuid4()}@example.org")
            db.add_all([doc, pat])
            await db.flush()
            for day in (DAY, DAY + timedelta(days=3)):
                db.add(TimeSlot(doctor_id=doc.id, date=day, start_time=time(9), end_time=time(10)))
            await db.commit()
            yield db, doc, pat, factory
    finally:
        await engine.dispose()


async def book(clinic, start="09:00", **options):
    db, doc, pat, _ = clinic
    return await patient.book_appointment(PatientBookAppointmentRequest(
        doctor_id=doc.id, scheduled_date=DAY, time_slot=start, **options
    ), BackgroundTasks(), db, pat.email)


async def test_full_day_never_invents_times(clinic):
    db, doc, _, _ = clinic
    await book(clinic)
    assert await routes.get_free_slots(doc.id, DAY.isoformat(), db=db) == []


async def test_unpublished_time(clinic):
    with pytest.raises(HTTPException) as exc:
        await book(clinic, "03:17")
    assert exc.value.status_code == 409


async def test_retry_of_committed_booking(clinic):
    key = uuid.uuid4()
    first = await book(clinic, request_id=key)
    assert (await book(clinic, request_id=key)).id == first.id
    with pytest.raises(HTTPException):
        await book(clinic, "10:30", request_id=key)


async def test_replaced_shift(clinic):
    db, doc, _, _ = clinic
    old = await db.scalar(select(TimeSlot).filter_by(doctor_id=doc.id, date=DAY))
    old_id = old.id
    await db.delete(old)
    await db.flush()
    db.add(TimeSlot(doctor_id=doc.id, date=DAY, start_time=time(9), end_time=time(10)))
    await db.commit()
    with pytest.raises(HTTPException):
        await book(clinic, slot_id=old_id)


async def test_staff_cancel_releases_slot_and_closes_tasks(clinic):
    db, _, pat, _ = clinic
    visit = await book(clinic)
    staff = dict(role="admin", email="staff@example.org")
    await appointments.force_cancel(visit.id, db, staff)
    replacement = await book(clinic)
    assert replacement.id != visit.id
    with pytest.raises(HTTPException):
        await appointments.force_cancel(visit.id, db, staff)
    assert [c.appointment_id for c in await patient.list_my_checklists(db, pat.email)] == [replacement.id]


async def test_move_only_relative_deadline(clinic):
    db, doc, pat, _ = clinic
    visit = await book(clinic)
    cl = await db.scalar(select(Checklist).filter_by(appointment_id=visit.id))
    before = cl.due_date
    fixed = Checklist(appointment_id=visit.id, doctor_id=doc.id, patient_id=pat.id,
                      title="Other", assigned_for="Other", due_date=before)
    db.add(fixed)
    await db.commit()
    await patient.reschedule_my_appointment(visit.id, PatientRescheduleRequest(
        scheduled_date=DAY + timedelta(days=3), time_slot="09:00"
    ), db, pat.email)
    await db.refresh(cl)
    await db.refresh(fixed)
    assert cl.due_date == before + timedelta(days=3)
    assert fixed.due_date == before


async def test_all_answers_and_all_forms_required(clinic):
    db, doc, pat, _ = clinic
    visit = await book(clinic)
    cl = await db.scalar(select(Checklist).filter_by(appointment_id=visit.id))
    db.add(Checklist(appointment_id=visit.id, doctor_id=doc.id, patient_id=pat.id,
                     title="Other", assigned_for="Other", items=[ChecklistItem(label="More", required=True, position=0)]))
    await db.commit()
    items = (await db.scalars(select(ChecklistItem).filter_by(checklist_id=cl.id))).all()
    def answers(value):
        return ChecklistSubmitRequest(items=[dict(id=str(i.id), done=True, value=value) for i in items])
    with pytest.raises(HTTPException):
        await patient.submit_checklist(cl.id, answers("   "), db, pat.email)
    await patient.submit_checklist(cl.id, answers("None"), db, pat.email)
    assert (await db.get(Appointment, visit.id)).status != Status.COMPLIANT


@pytest.mark.parametrize("terminal", [Status.CANCELLED_BY_PATIENT, Status.COMPLETED])
async def test_late_parser_failure_cannot_reopen(clinic, monkeypatch, terminal):
    db, _, _, factory = clinic
    visit = await book(clinic)
    async def delayed(*args):
        async with factory() as other:
            row = await other.get(Appointment, visit.id)
            row.status = terminal
            await other.commit()
        raise RuntimeError("offline")
    monkeypatch.setattr(ai_parser, "parse_intake_with_fallback", delayed)
    await ai_parser.process_intake_reply({}, str(visit.id), "synthetic")
    async with factory() as other:
        assert (await other.get(Appointment, visit.id)).status == terminal


async def test_clinic_day_crosses_utc_midnight(monkeypatch):
    monkeypatch.setattr(appointments.settings, "clinic_timezone", "Asia/Kolkata")
    assert appointments._parse_iso_dt("2030-01-02") == datetime(2030, 1, 1, 18, 30, tzinfo=timezone.utc)


async def test_service_resource_and_patient_interval_conflicts(clinic):
    from models import ClinicalService
    db, doc, pat, _ = clinic
    other = Doctor(full_name="Second", email=f"{uuid.uuid4()}@example.org")
    second = Patient(full_name="Second", email=f"{uuid.uuid4()}@example.org")
    resource = str(uuid.uuid4())
    svc = ClinicalService(name=f"Scan {resource}", department="Imaging", duration="60 min",
                          resource_key=resource, doctors=[doc, other])
    db.add_all([svc, second])
    await db.flush()
    db.add(TimeSlot(doctor_id=other.id, date=DAY, start_time=time(9, 30), end_time=time(10, 30)))
    db.add(TimeSlot(doctor_id=other.id, date=DAY, start_time=time(11), end_time=time(11, 30)))
    await db.commit()
    await book(clinic, clinical_service_id=svc.id)
    assert not await routes.get_service_slots(svc.id, DAY.isoformat(), None, db)
    for patient_row, service in [(pat, None), (second, svc.id)]:
        with pytest.raises(HTTPException) as exc:
            await book((db, other, patient_row, None), "09:30", clinical_service_id=service)
        assert exc.value.status_code == 409
    with pytest.raises(HTTPException):
        await book((db, other, second, None), "11:00", clinical_service_id=svc.id)


async def test_calendar_retry_after_timeout(clinic, monkeypatch):
    from models.models import BookingAction
    from services.booking_delivery import deliver
    db, _, _, _ = clinic
    monkeypatch.setattr(type(patient.calendar_client), "configured", property(lambda self: True))
    create = AsyncMock(side_effect=[TimeoutError(), "gcal:accepted"])
    monkeypatch.setattr(type(patient.calendar_client), "create_event", create)
    visit = await book(clinic)
    action = await db.scalar(select(BookingAction).filter_by(appointment_id=visit.id, kind="calendar"))
    assert action.attempts == 1 and action.completed_at is None
    action.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await db.commit()
    await deliver(db, visit.id)
    await db.refresh(action)
    assert action.completed_at
    assert create.await_args_list[0].kwargs["event_id"] == create.await_args_list[1].kwargs["event_id"]
    assert create.await_args.kwargs["duration_minutes"] == 60


async def test_reschedule_conflict_preserves_original_slot(clinic):
    db, doc, pat, _ = clinic
    visit = await book(clinic)
    with pytest.raises(HTTPException):
        await patient.reschedule_my_appointment(visit.id, PatientRescheduleRequest(
            scheduled_date=DAY, time_slot="04:00"), db, pat.email)
    original = await db.scalar(select(TimeSlot).filter_by(doctor_id=doc.id, date=DAY))
    assert original.is_booked and (await db.get(Appointment, visit.id)).time_slot_id == original.id


async def test_retired_job_is_safe_even_in_live_mode(clinic):
    from pipeline.enforcement_actions import cancel_appointment_via_calendly
    db, _, _, _ = clinic
    visit = await book(clinic)
    assert not (await cancel_appointment_via_calendly({}, str(visit.id)))["cancelled"]
    assert (await db.get(Appointment, visit.id)).status == Status.PENDING_INTAKE


async def test_postgres_same_slot_race(clinic):
    import asyncio
    db, doc, pat, factory = clinic
    if db.bind.dialect.name != "postgresql":
        pytest.skip("SQLite race is covered in test_phase5_e2e_concurrency")
    patients = [pat] + [Patient(full_name="Racer", email=f"{uuid.uuid4()}@example.org") for _ in range(7)]
    db.add_all(patients)
    await db.commit()

    async def attempt(person):
        async with factory() as session:
            try:
                await book((session, doc, person, factory))
                return 201
            except HTTPException as exc:
                return exc.status_code

    assert sorted(await asyncio.gather(*(attempt(p) for p in patients))) == [201] + [409] * 7


async def test_no_standalone_service_booking():
    with pytest.raises(HTTPException) as exc:
        await routes.create_service_record()
    assert exc.value.status_code == 410


async def test_no_elapsed_visits_in_review_queue(clinic, monkeypatch):
    from types import SimpleNamespace
    import cron_enforcement
    db, _, _, _ = clinic
    visit = await book(clinic)
    row = await db.get(Appointment, visit.id)
    row.scheduled_at = datetime.now(timezone.utc) - timedelta(days=1)
    row.ends_at = row.scheduled_at + timedelta(hours=1)
    await db.commit()
    monkeypatch.setattr(cron_enforcement.settings, "clinic_timezone", "UTC")
    result = await cron_enforcement._purge_today(
        db, SimpleNamespace(dry_run_mode=True), row.scheduled_at.date(), None)
    assert result["review_count"] == result["cancelled"] == 0


@pytest.mark.parametrize("cancel_first", [False, True])
async def test_calendar_creation_and_cancellation_are_distinct(clinic, monkeypatch, cancel_first):
    import json
    from unittest.mock import MagicMock
    from webhooks import calendly
    from services.scheduling import clinic_time
    db, doc, pat, _ = clinic
    ref = str(uuid.uuid4())
    doc.calendly_event_type_uri = f"event-type/{ref}"
    await db.commit()
    monkeypatch.setattr(calendly.settings, "calendly_webhook_signing_key", "test")
    monkeypatch.setattr(calendly, "verify_calendly_webhook", lambda *args: True)
    req = MagicMock()
    req.headers = {"Calendly-Webhook-Signature": "test", "Calendly-Webhook-Timestamp": "123"}
    data = {"scheduled_event": {"uri": f"events/{ref}", "event_type": doc.calendly_event_type_uri,
                               "start_time": clinic_time(DAY, time(9)).isoformat()},
            "email": pat.email, "name": pat.full_name}

    async def receive(kind):
        req.body = AsyncMock(return_value=json.dumps({"event": kind, "payload": data}).encode())
        return await calendly.calendly_webhook(req, db, BackgroundTasks())

    if cancel_first:
        await receive("invitee.canceled")
    await receive("invitee.created")
    if not cancel_first:
        await receive("invitee.canceled")
    assert (await receive("invitee.canceled"))["status"] == "duplicate_ignored"
    apt = await db.scalar(select(Appointment).filter_by(calendly_event_uuid=ref))
    if cancel_first:
        assert apt is None
    else:
        assert apt.status == Status.CANCELLED_BY_PATIENT and apt.time_slot_id is None
    assert len(await routes.get_free_slots(doc.id, DAY.isoformat(), db=db)) == 1


@pytest.mark.parametrize("day,wall", [(date(2030, 3, 10), time(2, 30)), (date(2030, 11, 3), time(1, 30))])
async def test_dst_gap_and_repeat_require_staff_review(monkeypatch, day, wall):
    from services.scheduling import clinic_time
    monkeypatch.setattr(appointments.settings, "clinic_timezone", "America/New_York")
    with pytest.raises(HTTPException) as exc:
        clinic_time(day, wall)
    assert exc.value.status_code == 409
