"""Run on an empty, migrated loopback database. No external delivery."""
import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import insert, select, text
from sqlalchemy.engine import make_url


async def qualify():
    url = os.environ["PHASE5_SCALE_DATABASE_URL"]
    parsed = make_url(url)
    if (parsed.host != "127.0.0.1" or not parsed.port or parsed.query
            or parsed.drivername != "postgresql+asyncpg" or os.getenv("DATABASE_URL") != url):
        raise RuntimeError("Use a fresh disposable local PostgreSQL database")
    os.environ.update(APP_ENV="test", DRY_RUN_MODE="true", OUTPATIENT_OFFLINE="1",
                      REDIS_URL="redis://127.0.0.1:1/0", ASYNC_DATABASE_URL=url, CLINIC_TIMEZONE="UTC")
    from api import admin, doctor, routes
    from core.config import settings
    from core.database import engine, async_session_factory
    from core.middleware import setup_security_middleware
    from core.security import create_staff_access_token
    from core.readiness import prepare_web, probe
    from models import Appointment, AppointmentStatus, Doctor, Patient, ServiceRecord, ClinicalService
    from models.models import BookingAction, IntakeJob
    from worker import check_worker, drain_committed_work
    from tests.run_phase3_load import stats

    await probe(async_session_factory)
    async with async_session_factory() as db:
        for model in (Doctor, Patient, ClinicalService, BookingAction, IntakeJob):
            if (await db.execute(select(model).limit(1))).first():
                raise RuntimeError("The scale test needs an empty database")
        doc = Doctor(full_name="Synthetic doctor", email="doctor@example.invalid")
        service = ClinicalService(name="Synthetic visit", department="Training")
        db.add_all([doc, service])
        await db.commit()
        now = datetime.now(timezone.utc)
        for start in range(0, 10000, 500):
            people, visits, records = [], [], []
            for i in range(start, start + 500):
                pid, aid = uuid4(), uuid4()
                dt = now - timedelta(hours=i+1)
                people.append(dict(id=pid, full_name=f"Training {i}", email=f"p{i}@example.invalid"))
                visits.append(dict(id=aid, patient_id=pid, doctor_id=doc.id, clinical_service_id=service.id,
                                   scheduled_at=dt, ends_at=dt+timedelta(minutes=30), ref_code=f"T{i:07d}",
                                   status=AppointmentStatus.COMPLETED, calendly_event_uuid=str(aid)))
                records.append(dict(patient_id=pid, doctor_id=doc.id, clinical_service_id=service.id,
                                    appointment_id=aid, service_name=service.name, booking_date=dt.date(),
                                    time_slot=dt.strftime("%H:%M"), status="COMPLETED"))
            for table, batch in ((Patient,people),(Appointment,visits),(ServiceRecord,records)):
                await db.execute(insert(table), batch)
            await db.commit()
        await db.execute(text("ANALYZE appointments, service_records, patients"))
        await db.commit()

        # Inspect the same ordered key scans as the unrestricted worklist.
        scans = {}
        for table, column in (("appointments", "scheduled_at"), ("patients", "created_at"),
                              ("service_records", "booking_date")):
            sql = (f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT id FROM {table} "
                   f"ORDER BY {column} DESC, id DESC LIMIT 50")
            plan = (await db.scalar(text(sql)))[0]
            scan = plan["Plan"]["Plans"][0]
            scans[table] = {"node": scan["Node Type"], "index": scan.get("Index Name"),
                            "rows": scan["Actual Rows"], "elapsed_ms": plan["Execution Time"]}

    # Verify the production drain function and heartbeat on empty, isolated queues.
    await drain_committed_work({})
    await check_worker()
    # Start from an empty connection pool, including actual web preflight.
    await engine.dispose()
    started = time.perf_counter()
    await prepare_web(async_session_factory)
    startup_ms = round((time.perf_counter() - started) * 1000, 2)
    app = FastAPI()
    for router in (admin.router,doctor.router):
        app.include_router(router)
    app.include_router(routes.router, prefix="/api/v1")
    setup_security_middleware(app)
    timings = {}
    stations = [create_staff_access_token(f"desk{i}@example.invalid","admin") for i in range(16)]
    clinician = create_staff_access_token("doctor@example.invalid","doctor",str(doc.id))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://localhost") as client:
        async def read(path,token,kind):
            before = time.perf_counter()
            response = await client.get(path,headers={"Authorization":"Bearer "+token})
            timings.setdefault(kind,[]).append((time.perf_counter()-before)*1000)
            assert response.status_code == 200, (path,response.status_code)
            return response.json()

        for count in (8,16):
            for _ in range(3):
                results = await asyncio.gather(*(read(path,token,"shared_network") for token in stations[:count]
                    for path in ("/api/v1/public/clinic","/api/v1/public/doctors","/api/v1/public/services")))
                assert len(results) == count*3
            pages = await asyncio.gather(*(read("/api/admin/worklist?scope=all",token,f"admin_{count}")
                                           for token in stations[:count]))
            for page in pages:
                assert page["total"] == 10000 and len(page["appointments"]) == 50
                assert {a["patient_id"] for a in page["appointments"]} == {p["id"] for p in page["patients"]}
        traversal = {}
        for view, field in (("directory","patients"),("services","records"),("visits","appointments")):
            seen = set()
            for index in range(1, 201):
                token = stations[(index - 1) % len(stations)]
                result = await read(f"/api/admin/worklist?view={view}&scope=all&page={index}", token, view)
                assert result["total"] == 10000 and len(result[field]) == 50
                assert len(result["patients"]) == 50 and result["page"] == index
                if view != "directory":
                    assert {row["patient_id"] for row in result[field]} == {p["id"] for p in result["patients"]}
                seen.update(row["id"] for row in result[field])
            assert len(seen) == 10000
            traversal[view] = len(seen)
        for index in (1,100,200):
            result = await read(f"/api/doctor/appointments?page={index}&page_size=50",clinician,"doctor")
            assert result["total"] == 10000 and len(result["items"]) == 50
            assert all(item["doctor_id"] == str(doc.id) for item in result["items"])
        filtered = await read(f"/api/admin/worklist?scope=all&service={uuid4()}",stations[0],"empty_service")
        assert filtered["total"] == 0
    await engine.dispose()
    evidence = dict(web_preflight_ms=startup_ms, warm_connections=settings.db_warm_connections,
                    rows_per_list=10000, requests=sum(map(len,timings.values())), errors=0,
                    max_page_size=50, worker_drain_heartbeat=True, unique_rows=traversal,
                    first_page_plans=scans, timings_ms={k:stats(v) for k,v in timings.items()})
    Path("scale.json").write_text(json.dumps(evidence,indent=2),encoding="utf8")
    print(json.dumps(evidence))


if __name__ == "__main__":
    asyncio.run(qualify())
