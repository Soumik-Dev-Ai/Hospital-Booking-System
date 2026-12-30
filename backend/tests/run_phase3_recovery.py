"""Offline rehearsal using a fresh disposable local PostgreSQL cluster and local pg tools."""

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from datetime import date, time as wall_time, timedelta
from unittest.mock import AsyncMock, patch

from cryptography.fernet import Fernet, InvalidToken
from fastapi import BackgroundTasks
from sqlalchemy import func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker


def pg(cmd, *args, data=None):
    path = Path(os.getenv("PGBINDIR", "")) / cmd
    return subprocess.run([str(path), *args], input=data, stdout=subprocess.PIPE, check=True).stdout


async def rehearse(url):
    from api.patient import book_appointment
    from api.cron_api import operations
    from core.readiness import probe
    from models import Doctor, Patient, Appointment, TimeSlot
    from models.models import BookingAction
    from schemas.schemas import PatientBookAppointmentRequest
    from services import booking_delivery as delivery
    from services.scheduling import utc

    source = create_async_engine(url)
    sessions = async_sessionmaker(source, expire_on_commit=False)
    await probe(sessions)
    day = date.today() + timedelta(days=7)
    email = "recovery@example.invalid"
    async with sessions() as db:
        for table in (Patient, Doctor, Appointment, BookingAction):
            if await db.scalar(select(table.id).limit(1)):
                raise RuntimeError("Recovery requires a fresh synthetic cluster")
        doctor = Doctor(full_name="Training", email="training@example.invalid")
        db.add_all([doctor, Patient(full_name="Training", email=email)])
        await db.flush()
        for hour in [9, 11]:
            db.add(
                TimeSlot(
                    doctor_id=doctor.id, date=day, start_time=wall_time(hour), end_time=wall_time(hour + 1)
                )
            )
        await db.commit()

        def slip(hour):
            return PatientBookAppointmentRequest(
                doctor_id=doctor.id, scheduled_date=day, time_slot=hour, request_id=uuid.uuid4()
            )

        original, offline = slip("09:00"), slip("11:00")
        confirmed = await book_appointment(original, BackgroundTasks(), db, email)

    # Terminate only the child handling our synthetic action after it commits its claim.
    worker = subprocess.run(
        [sys.executable, "-m", "tests.run_phase3_recovery", "--interrupt", str(confirmed.id)], timeout=75
    )
    if worker.returncode != 71:
        raise RuntimeError("Worker did not reach the simulated interruption")
    archive_key = Fernet(Fernet.generate_key())
    archive = archive_key.encrypt(pg("pg_dump", "--format=custom", "--no-owner", url.database))
    try:
        Fernet(Fernet.generate_key()).decrypt(archive)
        raise AssertionError("Wrong backup key accepted")
    except InvalidToken:
        pass
    await source.dispose()
    started = time.monotonic()
    name = "training_restore_" + uuid.uuid4().hex[:10]
    pg("createdb", name)
    pg("pg_restore", "--exit-on-error", "--no-owner", "-d", name, data=archive_key.decrypt(archive))
    restored = create_async_engine(url.set(database=name))
    sessions = async_sessionmaker(restored, expire_on_commit=False)
    await probe(sessions)
    async with sessions() as db:
        assert (await db.get(Appointment, confirmed.id)).request_id == original.request_id
        claim = await db.scalar(select(BookingAction).filter_by(appointment_id=confirmed.id))
        assert claim.attempts == 1 and not claim.completed_at
        print(
            "Restore through verified write readiness and confirmed visit (seconds)",
            round(time.monotonic() - started, 2),
        )
        assert (await book_appointment(original, BackgroundTasks(), db, email)).id == confirmed.id
        added = await book_appointment(offline, BackgroundTasks(), db, email)
        assert (await book_appointment(offline, BackgroundTasks(), db, email)).id == added.id
        assert await db.scalar(select(func.count()).select_from(Appointment)) == 2
        sink = AsyncMock(return_value=True)
        with patch.object(delivery, "_dispatch", sink):
            await delivery.deliver(db, confirmed.id, include_intake=True)
            assert not sink.await_count
            # Simulated lease expiry, with no wall-clock wait or real provider.
            await db.execute(
                update(BookingAction)
                .where(BookingAction.id == claim.id)
                .values(available_at=utc(claim.created_at) - timedelta(seconds=1))
            )
            await db.commit()
            await delivery.deliver(db)
            await delivery.deliver(db)
            assert sink.await_count == 2
        summary = await operations(db, {"role": "admin"})
        assert not summary["slot_discrepancies"] and not summary["delivery"]["pending"]
    await restored.dispose()
    print("PASS wrong-key rejection, restore, interrupted worker, replay and downtime reconciliation")


async def interrupt(visit):
    from services import booking_delivery as delivery
    from core.database import async_session_factory

    async def halt(*args):
        os._exit(71)

    async with async_session_factory() as db:
        with patch.object(delivery, "_dispatch", halt):
            await delivery.deliver(db, visit, include_intake=True)


if __name__ == "__main__":
    raw = os.environ["PHASE3_RECOVERY_DATABASE_URL"]
    url = make_url(raw)
    if (
        url.host != "127.0.0.1"
        or url.drivername != "postgresql+asyncpg"
        or url.query
        or not url.port
        or not url.database
        or not url.username
        or not url.password
    ):
        raise RuntimeError("Use an explicit local disposable PostgreSQL cluster")
    for key in list(os.environ):
        if key.startswith("PG") and key != "PGBINDIR":
            del os.environ[key]
    os.environ.update(
        PGUSER=url.username,
        PGPASSWORD=url.password,
        PGHOST=url.host,
        PGPORT=str(url.port),
        APP_ENV="test",
        DATABASE_URL=raw,
        ASYNC_DATABASE_URL=raw,
        OUTPATIENT_OFFLINE="1",
        REDIS_URL="redis://127.0.0.1:1/0",
        DRY_RUN_MODE="true",
        CLINIC_TIMEZONE="UTC",
        GOOGLE_SERVICE_ACCOUNT_JSON="",
        GOOGLE_SHEETS_SERVICE_ACCOUNT_FILE="",
        GMAIL_REFRESH_TOKEN="",
    )
    if sys.argv[1:2] == ["--interrupt"]:
        asyncio.run(interrupt(uuid.UUID(sys.argv[2])))
    else:
        asyncio.run(rehearse(url))
