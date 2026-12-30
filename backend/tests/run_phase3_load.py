"""Closed-loop ASGI qualification. Run only against a fresh local test database."""

import argparse
import asyncio
import json
import math
import os
import time
import uuid
from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import psutil
from fastapi import FastAPI
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import make_url


def stats(values):
    values = sorted(values)
    return (
        {
            "n": len(values),
            **{f"p{p}": round(values[math.ceil(len(values) * p / 100) - 1], 2) for p in (50, 95, 99)},
        }
        if values
        else {"n": 0}
    )


async def qualify(args):
    url = os.environ["PHASE3_BENCHMARK_DATABASE_URL"]
    parsed = make_url(url)
    if parsed.host != "127.0.0.1" or parsed.drivername != "postgresql+asyncpg" or parsed.query:
        raise RuntimeError("Use a disposable local PostgreSQL instance")
    os.environ.update(
        DATABASE_URL=url,
        ASYNC_DATABASE_URL=url,
        APP_ENV="test",
        DRY_RUN_MODE="true",
        CLINIC_TIMEZONE="UTC",
        REDIS_URL="redis://127.0.0.1:1/0",
        OUTPATIENT_OFFLINE="1",
        GOOGLE_SERVICE_ACCOUNT_JSON="",
        GOOGLE_SHEETS_SERVICE_ACCOUNT_FILE="",
        GMAIL_REFRESH_TOKEN="",
    )
    from api import patient, patients, appointments, export
    from core.database import async_session_factory as sessions, engine, get_db
    from core.security import require_admin, get_current_patient, get_current_staff
    from core.readiness import probe
    from models import Appointment, AppointmentStatus, Doctor, Patient, TimeSlot
    from models.models import BookingAction
    from services import booking_delivery as delivery
    from services.scheduling import utc

    connections = 0

    @event.listens_for(engine.sync_engine, "connect")
    def count_connections(*_):
        nonlocal connections
        connections += 1

    await probe(sessions)
    async with sessions() as db:
        for table in (Patient, Doctor, Appointment, BookingAction):
            if await db.scalar(select(table.id).limit(1)):
                raise RuntimeError("Refusing to run on a populated database")
        doc = Doctor(full_name="Synthetic clinician", email="clinician@example.invalid")
        people = [
            Patient(full_name=f"Training patient {i:04}", email=f"person{i}@example.invalid")
            for i in range(args.patients)
        ]
        db.add_all([doc, *people])
        await db.flush()
        start = datetime.now(timezone.utc).replace(hour=9, minute=0, second=0, microsecond=0)
        for i in range(args.history):
            dt = start - timedelta(days=i + 1)
            db.add(
                Appointment(
                    patient_id=people[0].id,
                    doctor_id=doc.id,
                    scheduled_at=dt,
                    ends_at=dt + timedelta(minutes=30),
                    calendly_event_uuid=str(uuid.uuid4()),
                    status=AppointmentStatus.COMPLETED,
                )
            )
        first = start + timedelta(days=2)
        slots = []
        for i in range(10 + args.arrivals * 3):
            dt = first + timedelta(days=i // 16, minutes=(i % 16) * 30)
            slot = TimeSlot(
                doctor_id=doc.id,
                date=dt.date(),
                start_time=dt.time(),
                end_time=(dt + timedelta(minutes=30)).time(),
            )
            db.add(slot)
            slots.append(slot)
        await db.commit()
        await db.execute(text("ANALYZE appointments"))
        await db.execute(text("ANALYZE patients"))
        plans = {}
        for field, key in (("patient_id", people[0].id), ("doctor_id", doc.id)):
            plans[field] = list(
                await db.scalars(
                    text(
                        f"EXPLAIN (ANALYZE, BUFFERS) SELECT id FROM appointments WHERE {field}=:ident "
                        "ORDER BY scheduled_at ASC, id LIMIT 20"
                    ),
                    {"ident": key},
                )
            )
    actor = ContextVar("actor", default=people[0].email)
    sample = ContextVar("sample", default=None)
    app = FastAPI()
    for router in (patient.router, patients.router, appointments.router, export.router):
        app.include_router(router)

    async def db_session():
        async with sessions() as db:
            started = time.perf_counter()
            await db.connection()
            measurements["pool_checkout"].append((time.perf_counter() - started) * 1000)

            def committed(_):
                if sample.get():
                    measurements["booking_commit"].append((time.perf_counter() - sample.get()) * 1000)

            event.listen(db.sync_session, "after_commit", committed, once=True)
            yield db

    async def admin():
        return {"role": "admin", "email": "synthetic@example.invalid"}

    async def patient_id():
        return actor.get()

    async def noop(*a, **k):
        return None

    app.dependency_overrides.update(
        {get_db: db_session, require_admin: admin, get_current_staff: admin, get_current_patient: patient_id}
    )
    measurements = defaultdict(list)
    delivered, confirmed = set(), set()
    duplicates = 0

    async def sink(visit, kind):
        nonlocal duplicates
        if (visit.id, kind) in delivered:
            duplicates += 1
        delivered.add((visit.id, kind))
        measurements["delivery_lag"].append(
            (datetime.now(timezone.utc) - utc(visit.created_at)).total_seconds() * 1000
        )
        return True

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    report = {
        "mode": "wall clock" if args.timed else "accelerated",
        "profiles": {},
        "settings": vars(args),
        "plans": plans,
    }
    process = psutil.Process()
    idx = 0
    errors = defaultdict(int)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

        async def request(name, path, payload=None, person=0, collision=False):
            actor.set(people[person].email)
            started = time.perf_counter()
            sample.set(started if payload else None)
            r = await (client.post(path, json=payload) if payload else client.get(path))
            measurements[name].append((time.perf_counter() - started) * 1000)
            if r.status_code >= 400 and not (collision and r.status_code == 409):
                errors[str(r.status_code)] += 1
            elif r.status_code == 201:
                confirmed.add(r.json()["id"])
            return r

        def booking(slot_index, person, collision=False):
            slot = slots[slot_index]
            return request(
                "booking",
                "/api/patient/appointments",
                {
                    "doctor_id": str(doc.id),
                    "scheduled_date": str(slot.date),
                    "slot_id": str(slot.id),
                    "time_slot": slot.start_time.strftime("%H:%M"),
                    "request_id": str(uuid.uuid4()),
                },
                person,
                collision,
            )

        with patch.object(patient, "retry_due", noop), patch.object(delivery, "_dispatch", sink):
            race = await asyncio.gather(*(booking(0, p, True) for p in range(8)))
            results = sorted(r.status_code for r in race)
            report["collision"] = results
            if results != [201] + [409] * 7:
                raise RuntimeError(f"Booking collision failed {results}")
            await delivery.retry_due()
            for label, minutes, concurrency, bookings in [
                ("peak", 60, args.stations, max(1, args.arrivals // 4)),
                ("double", 15, args.stations * 2, max(1, args.arrivals // 8)),
                ("shift", args.hours * 60, max(1, args.stations // 2), args.arrivals),
            ]:
                initial_connections = connections
                measurements.clear()
                errors.clear()
                process.cpu_percent()
                begin = time.perf_counter()
                samples = []
                for minute in range(minutes):
                    if args.timed:
                        await asyncio.sleep(max(0, begin + minute * 60 - time.perf_counter()))
                    jobs = []
                    for w in range(concurrency):
                        code = (w + minute) % 4
                        name, path = [
                            ("overview", "/api/patient/overview"),
                            ("staff_search", "/api/patients?search=Training&page_size=25"),
                            ("appointments", "/api/appointments?page_size=25"),
                            ("history", "/api/patient/history?page=1"),
                        ][code]
                        jobs.append(request(name, path))
                    if minute % 5 == 0:
                        jobs.append(request("export", "/api/export/appointments.csv"))
                    for _ in range((minute + 1) * bookings // minutes - minute * bookings // minutes):
                        idx += 1
                        jobs.append(booking(idx, idx % len(people)))
                    await asyncio.gather(*jobs)
                    # Stop the delivery consumer for three simulated minutes and restart it.
                    if not (3 <= minute < 6):
                        await delivery.retry_due()
                    if minute % 5 == 0 or minute == minutes - 1:
                        async with sessions() as db:
                            backlog = await db.scalar(
                                select(func.count())
                                .select_from(BookingAction)
                                .where(BookingAction.completed_at.is_(None))
                            )
                        samples.append(
                            {
                                "minute": minute,
                                "pending": backlog,
                                "new_connections": connections - initial_connections,
                                "rss_mb": round(process.memory_info().rss / 2**20, 2),
                                "cpu_percent": process.cpu_percent(),
                            }
                        )
                    if args.timed and (errors or minute % 5 == 0):
                        progress = Path(args.report).with_suffix(".progress.json")
                        progress.write_text(json.dumps({"profile":label, "minute":minute, "errors":dict(errors),
                            "elapsed_seconds":time.perf_counter()-begin, "last_sample":samples[-1]}),encoding="utf8")
                    if args.timed and errors:
                        raise RuntimeError(f"Timed profile failed at {label} minute {minute}: {dict(errors)}")
                    if minute % 60 == 0:
                        print(label, minute, "of", minutes, flush=True)
                if args.timed:
                    await asyncio.sleep(max(0, begin + minutes * 60 - time.perf_counter()))
                ops = {k: stats(v) for k, v in measurements.items()}
                requests = sum(
                    ops[k]["n"]
                    for k in ("overview", "staff_search", "history", "appointments", "booking", "export")
                )
                report["profiles"][label] = {
                    "elapsed_seconds": round(time.perf_counter() - begin, 2),
                    "requests": requests,
                    "new_connections": connections - initial_connections,
                    "errors": dict(errors),
                    "unexpected_5xx_rate": sum(n for k, n in errors.items() if k.startswith("5")) / requests,
                    "rss_change_mb": round(samples[-1]["rss_mb"] - samples[0]["rss_mb"], 2),
                    "timings_ms": ops,
                    "samples": samples,
                }
                print(label, requests, dict(errors), ops, flush=True)
            async with sessions() as db:
                actual = {
                    str(i)
                    for i in await db.scalars(
                        select(Appointment.id).where(Appointment.status != AppointmentStatus.COMPLETED)
                    )
                }
                count = await db.scalar(select(func.count()).select_from(TimeSlot).where(TimeSlot.is_booked))
                occupied = list(
                    await db.scalars(
                        select(Appointment.time_slot_id).where(
                            Appointment.status != AppointmentStatus.COMPLETED
                        )
                    )
                )
                closed = await db.scalar(
                    select(func.count())
                    .select_from(Appointment)
                    .where(Appointment.status == AppointmentStatus.COMPLETED)
                )
            pages = []
            for page in range(1, math.ceil((len(actual) + args.history) / 100) + 1):
                r = await request("worklist", f"/api/appointments?page={page}&page_size=100")
                pages.extend(row["id"] for row in r.json()["items"])
            report["integrity"] = {
                "confirmed": len(confirmed),
                "lost_or_extra": len(actual ^ confirmed),
                "duplicate_actions": duplicates,
                "delivered": len(delivered),
                "occupied": count,
                "duplicate_active_slots": len(occupied) - len(set(occupied)),
                "closed_visit_count": closed,
                "worklist_unique": len(set(pages)),
                "worklist_rows": len(pages),
            }
            report["integrity"]["delivery_mismatch"] = len({str(i) for i, kind in delivered} ^ confirmed)
            Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf8")
            assert closed == args.history and len(occupied) == len(set(occupied))
            assert None not in occupied
            assert len(pages) == len(set(pages)) == args.history + len(actual)
            assert (
                actual == confirmed and count == len(actual) == len(delivered) == idx + 1 and duplicates == 0
            )
            assert {str(i) for i, kind in delivered} == confirmed
            for result in report["profiles"].values():
                assert not result["errors"] and not result["samples"][-1]["pending"]
                assert result["timings_ms"]["booking_commit"]["n"] == result["timings_ms"]["booking"]["n"]
                assert result["timings_ms"]["booking_commit"]["p95"] < 1000
                for name in ("overview", "staff_search", "history", "appointments", "export"):
                    assert result["timings_ms"][name]["p95"] < 500, name
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--timed", action="store_true")
    for name, value in [
        ("stations", 8),
        ("patients", 500),
        ("history", 150),
        ("arrivals", 240),
        ("hours", 8),
    ]:
        parser.add_argument("--" + name, type=int, default=value)
    parser.add_argument("--report", default="phase3-load.json")
    args = parser.parse_args()
    if min(args.stations, args.hours, args.arrivals) < 1 or args.patients < 8 or args.history < 101:
        parser.error("Use positive counts, 8 or more patients and 101+ visits")
    asyncio.run(qualify(args))
