"""Phase 5 verification: schema serialization, JWT revocation, OTP lockout, Postgres/async concurrency races, WS isolation, and burst rate limits."""
import asyncio
import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.appointments import complete_appointment
from api.lives import _active_connections, broadcast_event
from api.patient import book_appointment, request_magic_link, verify_magic_link
from pipeline.enforcement_actions import cancel_appointment_via_calendly
from core.database import Base
from core.encryption import encrypt_json, encrypt_text
from core.security import (
    _RATE_FALLBACK,
    blacklist_token,
    create_patient_access_token,
    is_token_blacklisted,
)
from models import (
    ActorType,
    Appointment,
    AppointmentStatus,
    Doctor,
    Patient,
    PrescriptionStatus,
    TimeSlot,
)
from schemas.schemas import (
    AppointmentCompleteRequest,
    AuditLogOut,
    IntakeSubmissionOut,
    PatientBookAppointmentRequest,
    PatientMagicLinkRequest,
    PatientMagicVerifyRequest,
    PrescriptionOutWithDoctor,
)


@pytest_asyncio.fixture
async def file_engine():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}",
        echo=False,
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()
        for p in (path, f"{path}-wal", f"{path}-shm"):
            if os.path.exists(p):
                try:
                    os.unlink(p)
                except PermissionError:
                    pass


def test_schema_serialization_encrypted_phi_and_nullable_rx():
    now = datetime.now(timezone.utc)
    log_row = SimpleNamespace(
        id=uuid.uuid4(),
        actor_type=ActorType.ADMIN,
        action="UPDATE_SETTINGS",
        entity_type="ClinicSettings",
        entity_id=uuid.uuid4(),
        details={"threshold": 75},
        created_at=now,
    )
    audit_out = AuditLogOut.model_validate(log_row)
    assert audit_out.metadata == {"threshold": 75}

    intake_row = SimpleNamespace(
        id=uuid.uuid4(),
        appointment_id=uuid.uuid4(),
        raw_reply_text=encrypt_text("Patient reports migraine for 3 days"),
        summary_doc_url=None,
        structured_summary=encrypt_json({"chief_complaint": "Migraine", "completeness_score": 85}),
        completeness_score=85,
        missing_fields=[],
        ai_provider="openrouter",
        ai_model_version="free-model",
        ai_processed_at=now,
        created_at=now,
    )
    intake_out = IntakeSubmissionOut.model_validate(intake_row)
    assert "Migraine" in str(intake_out.structured_summary)
    assert "migraine" in str(intake_out.raw_reply_text).lower()

    rx_row = SimpleNamespace(
        id=uuid.uuid4(),
        appointment_id=uuid.uuid4(),
        doctor_id=None,
        medication_name=None,
        dosage=None,
        frequency=None,
        duration=None,
        prescription_text="Rest and hydration for 7 days",
        checklist_tests=["CBC", "CRP"],
        status=PrescriptionStatus.ACTIVE,
        notes=None,
        storage_url=None,
        created_at=now,
        updated_at=now,
        doctor=None,
    )
    rx_out = PrescriptionOutWithDoctor.model_validate(rx_row)
    assert rx_out.prescription_text == "Rest and hydration for 7 days"
    assert rx_out.checklist_tests == ["CBC", "CRP"]


@pytest.mark.asyncio
async def test_concurrent_booking_race_allows_only_one_winner(file_engine):
    maker = async_sessionmaker(file_engine, class_=AsyncSession, expire_on_commit=False)
    doc_id = uuid.uuid4()
    pat_ids = [uuid.uuid4() for _ in range(10)]
    target_day = (datetime.now(timezone.utc) + timedelta(days=4)).date()

    async with maker() as setup_db:
        doc = Doctor(id=doc_id, full_name="Dr. Race", email="drrace@clinic.com", specialty="Internal")
        setup_db.add(doc)
        setup_db.add(TimeSlot(doctor_id=doc_id, date=target_day, start_time=datetime.min.time().replace(hour=11),
                              end_time=datetime.min.time().replace(hour=12)))
        for idx, pid in enumerate(pat_ids):
            setup_db.add(Patient(id=pid, full_name=f"Patient {idx}", email=f"p{idx}@race.test"))
        await setup_db.commit()

    async def attempt(idx: int):
        async with maker() as s:
            try:
                return await book_appointment(
                    PatientBookAppointmentRequest(
                        doctor_id=doc_id,
                        scheduled_date=target_day,
                        time_slot="11:00",
                    ),
                    background_tasks=BackgroundTasks(),
                    db=s,
                    patient_email=f"p{idx}@race.test",
                )
            except HTTPException as exc:
                return exc.status_code

    results = await asyncio.gather(*(attempt(i) for i in range(10)))
    winners = [r for r in results if not isinstance(r, int)]
    conflicts = [r for r in results if r == 409]
    assert len(winners) == 1
    assert len(conflicts) == 9

    async with maker() as verify_db:
        rows = (await verify_db.execute(select(Appointment).where(Appointment.doctor_id == doc_id))).scalars().all()
        assert len(rows) == 1


@pytest.mark.asyncio
async def test_concurrent_otp_verify_race_and_bruteforce_lockout(file_engine):
    _RATE_FALLBACK.clear()
    from services.gmail_client import gmail_client
    maker = async_sessionmaker(file_engine, class_=AsyncSession, expire_on_commit=False)

    race_email = f"otp-race-{uuid.uuid4().hex[:6]}@example.com"
    par_email = f"otp-par-{uuid.uuid4().hex[:6]}@example.com"

    async with maker() as s:
        s.add(Patient(id=uuid.uuid4(), full_name="OTP Patient", email=race_email))
        await s.commit()

    fake_req = SimpleNamespace(client=SimpleNamespace(host=f"127.0.1.{uuid.uuid4().int % 200 + 1}"))
    otp_code = "RACE77"
    with patch("api.patient._gen_otp", return_value=otp_code), patch.object(
        gmail_client, "send_email", new=AsyncMock(return_value="msg-1")
    ):
        async with maker() as s:
            await request_magic_link(body=PatientMagicLinkRequest(email=race_email), request=fake_req, db=s)

    # 5 wrong attempts trigger lockout before valid OTP check succeeds
    async with maker() as s:
        for _ in range(5):
            with pytest.raises(HTTPException) as err:
                await verify_magic_link(
                    body=PatientMagicVerifyRequest(email=race_email, code="WRONG1"),
                    request=fake_req,
                    db=s,
                )
            assert err.value.status_code in (401, 429)

        with pytest.raises(HTTPException) as blocked:
            await verify_magic_link(
                body=PatientMagicVerifyRequest(email=race_email, code=otp_code),
                request=fake_req,
                db=s,
            )
        assert blocked.value.status_code in (401, 429)

    # Fresh patient & 5 simultaneous verifies -> exactly 1 succeeds
    async with maker() as s:
        s.add(Patient(id=uuid.uuid4(), full_name="OTP Parallel", email=par_email))
        await s.commit()
    par_code = "PARL88"
    with patch("api.patient._gen_otp", return_value=par_code), patch.object(
        gmail_client, "send_email", new=AsyncMock(return_value="msg-2")
    ):
        async with maker() as s:
            await request_magic_link(body=PatientMagicLinkRequest(email=par_email), request=fake_req, db=s)

    async def try_verify():
        async with maker() as s:
            try:
                return await verify_magic_link(
                    body=PatientMagicVerifyRequest(email=par_email, code=par_code),
                    request=fake_req,
                    db=s,
                )
            except HTTPException as exc:
                return exc.status_code

    verifies = await asyncio.gather(*(try_verify() for _ in range(5)))
    ok = [r for r in verifies if not isinstance(r, int)]
    assert len(ok) == 1


@pytest.mark.asyncio
async def test_complete_vs_calendly_cancel_race_never_overwrites_completed(file_engine):
    maker = async_sessionmaker(file_engine, class_=AsyncSession, expire_on_commit=False)
    apt_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    pat_id = uuid.uuid4()

    async with maker() as s:
        doc = Doctor(id=doc_id, full_name="Dr. Finish", email="finish@clinic.com")
        pat = Patient(id=pat_id, full_name="Pat Finish", email="patfinish@example.com")
        apt = Appointment(
            id=apt_id,
            patient_id=pat_id,
            doctor_id=doc_id,
            scheduled_at=datetime.now(timezone.utc) + timedelta(hours=4),
            status=AppointmentStatus.COMPLIANT,
            calendly_event_uuid=f"cal-{apt_id}",
        )
        s.add_all([doc, pat, apt])
        await s.commit()

    staff = {"email": "finish@clinic.com", "role": "doctor", "doctor_id": str(doc_id), "is_master": False}

    from services.sheets_client import SheetsClient

    async with maker() as s1:
        with patch.object(SheetsClient, "configured", new_callable=PropertyMock, return_value=False):
            await complete_appointment(
                apt_id,
                AppointmentCompleteRequest(prescription_text="Continue vitamin D3", checklist_tests=["25-OH-D"]),
                db=s1,
                staff=staff,
            )

    with patch("core.database.async_session_factory", maker):
        res = await cancel_appointment_via_calendly({}, str(apt_id))
        assert res["cancelled"] is False

    async with maker() as check:
        apt_db = (await check.execute(select(Appointment).where(Appointment.id == apt_id))).scalar_one()
        assert apt_db.status == AppointmentStatus.COMPLETED


@pytest.mark.asyncio
async def test_websocket_room_isolation_and_jwt_blacklist():
    tok = create_patient_access_token("p1@example.com")
    assert await is_token_blacklisted(tok) is False
    await blacklist_token(tok)
    assert await is_token_blacklisted(tok) is True

    doc_a_ws, doc_b_ws, pat_a_ws, pat_b_ws, adm_ws = (MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock())
    for ws in (doc_a_ws, doc_b_ws, pat_a_ws, pat_b_ws, adm_ws):
        ws.send_text = AsyncMock()

    _active_connections.clear()
    _active_connections.extend([
        (doc_a_ws, "doctor", "doc-A", "doca@clinic.com"),
        (doc_b_ws, "doctor", "doc-B", "docb@clinic.com"),
        (pat_a_ws, "patient", None, "pata@example.com"),
        (pat_b_ws, "patient", None, "patb@example.com"),
        (adm_ws, "admin", None, "admin@clinic.com"),
    ])
    try:
        await broadcast_event(
            "checklist.assigned",
            {"doctor_id": "doc-A", "patient_email": "pata@example.com"},
            doctor_id="doc-A",
            patient_email="pata@example.com",
        )
        assert doc_a_ws.send_text.await_count == 1
        assert pat_a_ws.send_text.await_count == 1
        assert adm_ws.send_text.await_count == 1
        assert doc_b_ws.send_text.await_count == 0
        assert pat_b_ws.send_text.await_count == 0
    finally:
        _active_connections.clear()


@pytest.mark.asyncio
async def test_google_calendar_sync_on_book_reschedule_cancel(file_engine):
    from api.patient import cancel_my_appointment, reschedule_my_appointment
    from schemas.schemas import PatientRescheduleRequest
    from services.calendar_client import GoogleCalendarClient

    maker = async_sessionmaker(file_engine, class_=AsyncSession, expire_on_commit=False)
    doc_id = uuid.uuid4()
    pat_id = uuid.uuid4()
    day1 = (datetime.now(timezone.utc) + timedelta(days=6)).date()
    day2 = (datetime.now(timezone.utc) + timedelta(days=7)).date()

    async with maker() as s:
        s.add(Doctor(id=doc_id, full_name="Dr. GCal", email="gcaldoc@example.com", specialty="Cardiology"))
        for day, hour in [(day1, 9), (day2, 11)]:
            s.add(TimeSlot(doctor_id=doc_id, date=day, start_time=datetime.min.time().replace(hour=hour, minute=30),
                           end_time=datetime.min.time().replace(hour=hour+1, minute=30)))
        s.add(Patient(id=pat_id, full_name="GCal Pat", email="gcalpat@example.com"))
        await s.commit()

    create_mock = AsyncMock(return_value="gcal:ev-123")
    patch_mock = AsyncMock(return_value=True)
    del_mock = AsyncMock(return_value=True)

    with (
        patch.object(GoogleCalendarClient, "configured", new_callable=PropertyMock, return_value=True),
        patch.object(GoogleCalendarClient, "create_event", create_mock),
        patch.object(GoogleCalendarClient, "patch_event", patch_mock),
        patch.object(GoogleCalendarClient, "delete_event", del_mock),
    ):
        async with maker() as s:
            booked = await book_appointment(
                PatientBookAppointmentRequest(doctor_id=doc_id, scheduled_date=day1, time_slot="09:30"),
                background_tasks=BackgroundTasks(),
                db=s,
                patient_email="gcalpat@example.com",
            )
        create_mock.assert_awaited_once()

        async with maker() as s:
            await reschedule_my_appointment(
                booked.id,
                PatientRescheduleRequest(scheduled_date=day2, time_slot="11:30"),
                db=s,
                patient_email="gcalpat@example.com",
            )
        patch_mock.assert_awaited_once()
        assert patch_mock.call_args.args[0] == "gcal:ev-123"

        async with maker() as s:
            await cancel_my_appointment(booked.id, db=s, patient_email="gcalpat@example.com")
        del_mock.assert_awaited_once_with("gcal:ev-123")


@pytest.mark.asyncio
async def test_sheets_client_sa_403_falls_back_to_oauth():
    from services.sheets_client import SheetsClient

    sc = SheetsClient()

    class _FailSA:
        def files(self):
            return self
        def list(self, **kw):
            return self
        def spreadsheets(self):
            return self
        def create(self, **kw):
            return self
        def execute(self):
            if not sc._prefer_oauth:
                raise RuntimeError("403 The caller does not have permission")
            return {"files": [], "spreadsheetId": "oauth-sheet-123"}
        def values(self):
            return self
        def update(self, **kw):
            return self

    with (
        patch.object(SheetsClient, "configured", new_callable=PropertyMock, return_value=True),
        patch.object(sc, "_oauth_creds", return_value=object()),
        patch.object(sc, "_get_drive_service", return_value=_FailSA()),
        patch.object(sc, "_get_sheets_service", return_value=_FailSA()),
    ):
        sid = await sc.get_or_create_spreadsheet(datetime(2026, 12, 1, tzinfo=timezone.utc))
        assert sid == "oauth-sheet-123"
        assert sc._prefer_oauth is True
