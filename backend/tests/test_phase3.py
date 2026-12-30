"""Phase 3 regressions on isolated SQLite or a migrated PostgreSQL instance."""

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api import patient, export
from core.database import Base
from models import Appointment, AppointmentStatus, AuditLog, Patient, Prescription


@pytest_asyncio.fixture
async def store(tmp_path):
    engine = create_async_engine(
        os.getenv("PHASE3_TEST_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/test.db")
    )
    if engine.dialect.name == "sqlite":
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            person = Patient(email=f"{uuid.uuid4()}@example.invalid", full_name=f"=Synthetic{uuid.uuid4()}")
            db.add(person)
            await db.commit()
            yield db, person, factory
    finally:
        await engine.dispose()


def visit(person, i):
    start = datetime.now(timezone.utc) - timedelta(days=i + 1)
    return Appointment(
        id=uuid.uuid4(),
        patient_id=person.id,
        calendly_event_uuid=str(uuid.uuid4()),
        scheduled_at=start,
        ends_at=start + timedelta(minutes=30),
        status=AppointmentStatus.COMPLETED,
    )


async def test_history_and_disclosure_budget(store):
    db, person, _ = store
    visits = [visit(person, i) for i in range(125)]
    db.add_all(visits)
    await db.flush()
    db.add_all([Prescription(appointment_id=a.id, prescription_text="synthetic") for a in visits])
    await db.commit()
    first = await patient.overview(db, person.email)
    assert first["prescription_count"] == 125 and len(first["history"]) == 20
    more = await patient.history(1, db, person.email)
    assert not {a.id for a in first["history"]}.intersection(a.id for a in more["items"])
    page = await patient.prescriptions(0, db, person.email)
    assert len(page["items"]) == 20 and page["more"]
    assert (
        await db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .filter_by(action="READ_PRESCRIPTION_PAGE", entity_id=person.id)
        )
        == 1
    )


async def test_archived_checklists_and_deep_link(store):
    from models import Checklist

    db, person, _ = store
    visits = [visit(person, i+1) for i in range(25)]
    db.add_all(visits)
    await db.flush()
    rx = [
        Prescription(
            appointment_id=visits[i].id,
            prescription_text="Demo",
            created_at=datetime.now(timezone.utc) - timedelta(days=i),
        )
        for i in range(25)
    ]
    db.add_all(rx)
    db.add_all(
        [
            Checklist(patient_id=person.id, title="Example", assigned_for="Training", submitted=True)
            for _ in range(25)
        ]
    )
    await db.commit()
    assert not await patient.list_my_checklists(db, person.email, True)
    archived = await patient.record_page(0, db, person.email)
    assert len(archived["checklists"]) == 20 and archived["more"]
    assert len((await patient.record_page(1, db, person.email))["checklists"]) == 5
    result = await patient.prescriptions(0, db, person.email, rx[-1].id)
    assert result["items"][0].id == rx[-1].id


async def test_csv_batches(store):
    db, person, _ = store
    db.add_all([visit(person, i) for i in range(251)])
    await db.commit()
    result = await export.export_appointments_csv(None, None, db, {"email": "admin@example.invalid"})
    parts = [part async for part in result.body_iterator]
    assert len(parts) >= 3
    assert sum(p.count("'" + person.full_name) for p in parts) == 251


async def test_csv_reads_only_ledger_columns(store):
    import csv
    import io
    from sqlalchemy import event
    from models import IntakeSubmission

    db, person, _ = store
    row = visit(person, 0)
    row.intake_submission = IntakeSubmission(
        raw_reply_text="synthetic", structured_summary="synthetic", completeness_score=75,
        missing_fields=["one", "two"], summary_doc_url="=synthetic",
        ai_processed_at=datetime.now(timezone.utc), ai_model_version="synthetic",
    )
    db.add(row)
    await db.commit()
    queries = []

    @event.listens_for(db.bind.sync_engine, "before_cursor_execute")
    def capture(conn, cursor, statement, *args):
        if "FROM appointments" in statement:
            queries.append(statement)

    result = await export.export_appointments_csv(None, None, db, {"email": "admin@example.invalid"})
    data = "".join([part async for part in result.body_iterator])
    records = list(csv.DictReader(io.StringIO(data)))
    item, = [r for r in records if r["appointment_id"] == str(row.id)]
    assert item["patient_name"] == "'" + person.full_name
    assert item["completeness_score"] == "75" and item["missing_fields"] == "one,two"
    assert item["summary_doc_url"] == "'=synthetic"
    audit = await export.export_audit_csv(None, None, db, {"email": "admin@example.invalid"})
    trail = "".join([part async for part in audit.body_iterator])
    assert str(uuid.UUID(int=0)) in trail
    assert "EXPORT_APPOINTMENTS_CSV" in trail and "EXPORT_AUDIT_CSV" in trail
    query, = queries
    for private in ("override_reason", "booking_signature", "raw_reply_text", "structured_summary"):
        assert private not in query


async def test_durable_intake_and_replay(store, monkeypatch):
    from services import intake_queue as jobs

    db, person, factory = store
    row = visit(person, 0)
    row.status = AppointmentStatus.PENDING_INTAKE
    db.add(row)
    await db.commit()
    marker = "synthetic message body"
    key = str(uuid.uuid4())
    await jobs.enqueue(db, key, row.id, marker)
    await jobs.enqueue(db, key, row.id, marker)
    await db.commit()
    item = await db.get(jobs.IntakeJob, key)
    assert marker not in item.body
    parse = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(jobs, "process_intake_reply", parse)
    await jobs.drain(factory)
    await db.refresh(item)
    assert item.attempts == 1 and not item.completed_at
    item.attempts = jobs.MAX_ATTEMPTS
    item.available_at = datetime.now(timezone.utc) - timedelta(seconds=2)
    await db.commit()
    await jobs.drain(factory)
    assert parse.await_count == 1
    await jobs.replay(db, key, "test-admin")
    parse.side_effect = None
    parse.return_value = {"status": "review"}
    await asyncio.gather(jobs.drain(factory), jobs.drain(factory))
    await db.refresh(item)
    assert item.completed_at and not item.body and parse.await_count == 2
    await jobs.enqueue(db, key, row.id, marker)
    await db.commit()
    await jobs.drain(factory)
    assert parse.await_count == 2


async def test_ready_probe_rolls_back(store):
    from core.readiness import probe

    db, _, factory = store
    before = await db.scalar(select(func.count()).select_from(AuditLog))
    await db.commit()
    await probe(factory)
    assert await db.scalar(select(func.count()).select_from(AuditLog)) == before


async def test_worker_heartbeat_and_discrepancy(store):
    from core.readiness import heartbeat
    from api.cron_api import operations
    from models import TimeSlot, Doctor
    from datetime import time

    db, _, factory = store
    stamp = datetime.now(timezone.utc) - timedelta(hours=1)
    await heartbeat("worker", factory=factory, stamp=stamp)
    before = await operations(db, {})
    assert before["jobs"]["worker"]["overdue"]
    doctor = Doctor(email=f"{uuid.uuid4()}@example.invalid", full_name="synthetic")
    db.add(doctor)
    await db.flush()
    db.add(
        TimeSlot(
            doctor_id=doctor.id, date=stamp.date(), start_time=time(9), end_time=time(10), is_booked=True
        )
    )
    await db.commit()
    await heartbeat("worker", factory=factory)
    after = await operations(db, {})
    assert not after["jobs"]["worker"]["overdue"]
    assert after["slot_discrepancies"] == before["slot_discrepancies"] + 1


async def test_slow_consumer_is_evicted(monkeypatch):
    from api import lives

    slow, fast = AsyncMock(), AsyncMock()
    queues = {sock: asyncio.Queue(1) for sock in (slow, fast)}
    queues[slow].put_nowait("full")
    monkeypatch.setattr(lives, "_outboxes", queues)
    monkeypatch.setattr(lives, "_active_connections", [(w, "admin", None, None) for w in queues])
    await lives.broadcast_event("appointment.created", {})
    slow.close.assert_awaited_once_with(code=1013)
    assert "appointment.created" in queues[fast].get_nowait()
    assert len(lives._active_connections) == 1


async def test_invalidation_redaction_and_routing(monkeypatch):
    import json
    from api import lives

    relay = AsyncMock()
    monkeypatch.setattr(lives, "get_redis_or_none", AsyncMock(return_value=relay))
    monkeypatch.setattr(lives.settings, "app_env", "production")
    monkeypatch.setattr(lives, "_active_connections", [])
    await lives.broadcast_event(
        "appointment.created", {"patient_email": "test@example.invalid", "doctor_id": "doc-test"}
    )
    envelope = relay.publish.await_args.args[1]
    assert "test@example" not in envelope and "doc-test" not in envelope
    correct, wrong = AsyncMock(), AsyncMock()
    lives._active_connections.extend(
        [
            (correct, "patient", None, "test@example.invalid"),
            (wrong, "patient", None, "other@example.invalid"),
        ]
    )
    await lives._fanout(json.loads(envelope))
    correct.send_text.assert_awaited_once()
    wrong.send_text.assert_not_awaited()


async def test_gmail_retry_and_restart_preserve_closed_visit(store, monkeypatch):
    import base64
    from fastapi import HTTPException
    from webhooks import gmail
    from services import intake_queue as jobs

    db, person, factory = store
    row = visit(person, 1)
    db.add(row)
    await db.commit()
    key = str(uuid.uuid4())
    push = {"message": {"historyId": "99100"}}
    full = {
        "payload": {
            "mimeType": "text/plain",
            "headers": [{"name": "From", "value": person.email}],
            "body": {
                "data": base64.urlsafe_b64encode(f"Synthetic reply Ref: #{row.ref_code}".encode()).decode()
            },
        }
    }
    history = {"historyId": "99101", "history": [{"messagesAdded": [{"message": {"id": key}}]}]}
    monkeypatch.setattr(gmail.gmail_client, "history_list", AsyncMock(return_value=history))
    monkeypatch.setattr(gmail.gmail_client, "get_message", AsyncMock(side_effect=[None, full]))
    with pytest.raises(HTTPException) as exc:
        await gmail._process_gmail_push(db, push, "test")
    assert exc.value.status_code == 503 and not await gmail._get_latest_watch_state(db)
    result = await gmail._process_gmail_push(db, push, "test")
    assert result["processed_messages"] == 1 and result["cursor_advanced"]
    assert (await gmail._process_gmail_push(db, push, "test"))["status"] == "duplicate_ignored"
    item = await db.get(jobs.IntakeJob, key)
    assert item.body.startswith("enc:")
    item.available_at = jobs.now() - timedelta(seconds=1)
    previous = item.lease = uuid.uuid4()
    await db.commit()
    await jobs.drain(factory)
    await db.refresh(item)
    await db.refresh(row)
    assert item.completed_at and row.status == AppointmentStatus.COMPLETED
    with pytest.raises(RuntimeError):
        await jobs.finish(db, key, previous)


async def test_monthly_incremental_sync_retries_missing_month(store, monkeypatch):
    from contextlib import asynccontextmanager
    from jobs import sheets_sync as sync
    from core.readiness import heartbeat
    from models.models import JobState

    db, person, factory = store
    now = datetime.now(timezone.utc)
    row = visit(person, 1)
    row.updated_at = now - timedelta(minutes=10)
    db.add(row)
    await db.commit()
    await heartbeat("sheets", factory=factory, stamp=now - timedelta(hours=1))

    @asynccontextmanager
    async def unlocked():
        yield

    monkeypatch.setattr(sync, "sheets_write_lock", unlocked)
    monkeypatch.setattr(sync, "async_session_factory", factory)
    monkeypatch.setattr(sync, "set_sheets_sync_state", lambda *args: None)
    fake = AsyncMock()
    fake.configured = True
    monkeypatch.setattr(sync, "sheets_client", fake)
    fake.sync_appointments_by_month.return_value = {}
    assert await sync.run_sync_and_return_url() is None
    assert (await db.get(JobState, "sheets")).details is None
    await db.commit()
    batches = []

    async def write_batch(rows):
        assert len(rows) <= 100 and all("patient_name" not in item for item in rows)
        batches.append({r["appointment_id"] for r in rows})
        return {sync._filename_for(r["scheduled_at"]): "offline" for r in rows}

    fake.sync_appointments_by_month.side_effect = write_batch
    assert await sync.run_sync_and_return_url() == "offline"
    assert any(str(row.id) in batch for batch in batches)
    batches.clear()
    await sync.run_sync_and_return_url()
    assert not any(str(row.id) in batch for batch in batches)


async def test_missing_schema_fails_readiness(tmp_path):
    from core.readiness import probe
    from sqlalchemy.exc import OperationalError

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/missing.db")
    try:
        with pytest.raises(OperationalError):
            await probe(async_sessionmaker(engine))
    finally:
        await engine.dispose()


async def test_patient_and_staff_record_pages(store):
    from api.routes import list_service_records
    from models import ServiceRecord, Doctor

    db, person, _ = store
    doctor = Doctor(email=f"{uuid.uuid4()}@example.invalid", full_name="Test")
    db.add(doctor)
    await db.flush()
    for i in range(43):
        db.add(
            ServiceRecord(
                patient_id=person.id,
                doctor_id=doctor.id,
                service_name="Training",
                time_slot="10:00",
                booking_date=datetime.now(timezone.utc).date(),
            )
        )
    await db.commit()
    pages = [await patient.record_page(n, db, person.email) for n in range(3)]
    assert [p["more"] for p in pages] == [True, True, False]
    ids = [r.id for p in pages for r in p["items"]]
    assert len(ids) == len(set(ids)) == 43
    scope = {"role": "doctor", "doctor_id": str(doctor.id)}
    last = await list_service_records(3, 20, db, scope)
    assert last["total"] == 43 and [r.id for r in last["items"]] == ids[-3:]
    other = await list_service_records(1, 20, db, dict(scope, doctor_id=str(uuid.uuid4())))
    assert other["items"] == [] and other["total"] == 0
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await list_service_records(1, 20, db, {"role": "doctor"})
    assert exc.value.status_code == 403


async def test_relay_recovers_gap_and_skips_echo(monkeypatch):
    import json
    from unittest.mock import MagicMock
    from api import lives

    client = MagicMock()
    sub = client.pubsub.return_value.__aenter__.return_value
    incoming = {"type": "appointment.created", "origin": "remote", "version": "B"}
    sub.get_message.side_effect = [
        {"type": "subscribe"},
        None,
        {"type": "message", "data": json.dumps(dict(incoming, origin=lives.ORIGIN))},
        {"type": "message", "data": json.dumps(incoming)},
        asyncio.CancelledError(),
    ]
    monkeypatch.setattr(lives, "get_redis_or_none", AsyncMock(return_value=client))
    send = AsyncMock()
    monkeypatch.setattr(lives, "_fanout", send)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(lives.relay(), timeout=1)
    assert [args.args[0]["type"] for args in send.await_args_list] == ["sync.required", "appointment.created"]
    assert not lives.relay_connected
