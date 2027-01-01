"""Render Free QA only. Run as free_qa:app from the QA branch's backend folder.

No test runs at deployment. The sole fixture is created on an authenticated
workstation request and destroyed after one browser journey or on expiry.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import psutil
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import create_async_engine

ORIGIN = "https://aurelis-qa-7d2c901e.vercel.app"
MARKER = "7d2c901e-0b64270ee3b34772a2e45c29791ed417f45b9f12"
MODE = "hosted-supabase-v2"
SCHEMA = "aurelis_qa_7d2c901e"
HOST = "aws-0-ap-south-1.pooler.supabase.com"
PROJECT = os.environ["QA_SUPABASE_REF"]
if len(PROJECT) != 20 or not PROJECT.isascii() or not PROJECT.isalpha():
    raise RuntimeError("Invalid project reference")
if (os.getenv("QA_PROFILE") != MODE or os.getenv("RENDER_SERVICE_NAME") != "aurelis-qa-7d2c901e"
        or os.getenv("RENDER_GIT_BRANCH") != "qa/aurelis-free-7d2c901e"):
    raise RuntimeError("Wrong deployment for disposable QA")
verify_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(os.environ["QA_DEVICE_PUBLIC"]))
for name in list(os.environ):
    if name.startswith(("GOOGLE_", "GMAIL_", "CALENDLY_", "APPROVED_", "GROQ_", "CEREBRAS_",
                        "OPENROUTER_", "GEMINI_", "NIM_", "SENDGRID_", "SLACK_", "DISCORD_",
                        "MODERATION_", "HOSPITAL_", "ALERT_", "SMTP_", "FHIR_", "EHR_", "MASTER_")):
        del os.environ[name]
folder = tempfile.TemporaryDirectory(prefix="aurelis-qa-ca-")
root = Path(folder.name) / "supabase.crt"
root.write_text(os.environ.pop("QA_ROOT_CA"), encoding="ascii")
pw = os.environ.pop("QA_DB_PASSWORD")
if len(bytes.fromhex(pw)) != 32 or len(pw) != 64:
    raise RuntimeError("Invalid QA role configuration")
url = f"postgresql+asyncpg://{SCHEMA}.{PROJECT}:{pw}@{HOST}:5432/postgres"
del pw
os.environ["DATABASE_SSL_ROOT_CERT"] = str(root)
os.environ.update(APP_ENV="test", OUTPATIENT_OFFLINE="1", DRY_RUN_MODE="true", DATABASE_URL=url,
                  ASYNC_DATABASE_URL=url, REDIS_URL="redis://127.0.0.1:1/0",
                  JWT_SECRET_KEY=secrets.token_hex(48), PHI_ENCRYPTION_KEY=Fernet.generate_key().decode(),
                  MASTER_ADMIN_EMAIL="", FRONTEND_URL=ORIGIN, CORS_ORIGINS=json.dumps([ORIGIN]),
                  APP_BASE_URL=os.environ["RENDER_EXTERNAL_URL"], CLINIC_TIMEZONE="Asia/Kolkata")


def db_only(event, args):
    if event == "socket.getaddrinfo" and args[0] not in (HOST, "127.0.0.1", None):
        raise PermissionError("External provider disabled")
    if event == "socket.connect" and args[1] != ("127.0.0.1", 1):
        if args[1][:2] not in db_addresses:
            raise PermissionError("QA database only")


db_addresses = set()
sys.addaudithook(db_only)
from core.config import settings
from core import database as db_module
from core.database import async_session_factory as sessions

# Do not inherit the generic pooler TLS fallback or the production-sized pool.
tls = ssl.create_default_context()
tls.load_verify_locations(cafile=str(root))
engine = db_module.engine = create_async_engine(
    url, pool_size=2, max_overflow=0, pool_timeout=5, pool_pre_ping=True, hide_parameters=True,
    connect_args={"ssl": tls, "timeout": 12, "command_timeout": 8, "statement_cache_size": 0,
                  "prepared_statement_cache_size": 0})
sessions.configure(bind=engine)


@event.listens_for(engine.sync_engine, "connect")
def restrict_connection(connection, record):
    async def configure(raw):
        await raw.execute("SET search_path TO aurelis_qa_7d2c901e, pg_catalog")
        await raw.execute("SET statement_timeout TO '5s'")
        await raw.execute("SET lock_timeout TO '1s'")
        row = await raw.fetchrow("""SELECT current_user, current_schema(), current_database(),
            has_schema_privilege(current_user, 'aurelis_qa_7d2c901e', 'CREATE'),
            EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
                    WHERE n.nspname='public' AND c.relkind IN ('r','p','m','v')
                      AND has_table_privilege(current_user,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE'))""")
        if tuple(row) != (SCHEMA, SCHEMA, "postgres", False, False):
            raise RuntimeError("Unsafe QA database privileges")
    connection.run_async(configure)


from core.security import hash_password, create_patient_access_token, verify_access_token
from sqlalchemy.exc import DBAPIError
from models import (Appointment, AuditLog, ClinicalService, Doctor, Patient,
                    StaffRole, StaffUser, TimeSlot)
from models.models import BookingAction
from main import app as clinic
from services import booking_delivery

if (engine.url.host != HOST or not settings.dry_run_mode or settings.master_admin_email
        or settings.app_env != "test" or settings.approved_intake_provider):
    raise RuntimeError("QA isolation failed")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
state = {}
lock = asyncio.Lock()
reads = asyncio.Semaphore(2)
idle = asyncio.Event()
idle.set()
nonce = secrets.token_hex(24)
process = psutil.Process()
headers = {"X-Aurelis-QA": MARKER, "X-Aurelis-Isolation": MODE, "Cache-Control": "no-store"}
allowed = {"/api/patient/login", "/api/v1/auth/staff/login", "/api/patient/appointments", "/api/v1/auth/logout"}


def password(secret, role):
    return hmac.new(bytes.fromhex(secret), role.encode(), hashlib.sha256).hexdigest()


async def sink(appointment, kind):
    if kind != "intake" or appointment.patient_id != state.get("patient"):
        return False
    state["simulated"] += 1
    return True


booking_delivery._dispatch = sink


TABLES = ("patient_checklist_items", "patient_checklists", "booking_actions", "intake_jobs",
          "service_records", "appointments", "time_slots", "staff_users", "clinical_service_doctors",
          "clinical_services", "patients", "doctors", "audit_logs", "job_state", "clinic_settings")


async def clear_rows(db):
    for table in TABLES:
        await db.execute(text(f'DELETE FROM "{SCHEMA}"."{table}"'))
    await db.execute(text("DELETE FROM aurelis_qa_7d2c901e.qa_lease"))
    if await db.scalar(text("SELECT " + " OR ".join(
            f'EXISTS(SELECT FROM "{SCHEMA}"."{table}")' for table in (*TABLES, "qa_lease")))):
        raise RuntimeError("Cleanup incomplete")


async def discard():
    try:
        await idle.wait()
        if state.get("run_id"):
            async with sessions.begin() as db:
                owner = await db.scalar(text("SELECT run_id FROM qa_lease FOR UPDATE"))
                if owner != state["run_id"]:
                    raise RuntimeError("Lease changed")
                await clear_rows(db)
    finally:
        state.clear()
        settings.jwt_secret_key = secrets.token_hex(48)
        await engine.dispose()


async def expire(lease):
    await asyncio.sleep(900)
    async with lock:
        if lease == state.get("lease"):
            await discard()


async def seed(secret):
    from datetime import time as wall_time
    patient, doctor, slot = uuid4(), uuid4(), uuid4()
    day = datetime.now(timezone(timedelta(hours=5, minutes=30))).date() + timedelta(days=1)
    run_id = uuid4()
    loop = asyncio.get_running_loop()
    db_addresses.clear()
    db_addresses.update(x[4][:2] for x in await loop.getaddrinfo(HOST, 5432, type=socket.SOCK_STREAM))
    async with sessions.begin() as db:
        await db.execute(text("LOCK TABLE qa_lease IN EXCLUSIVE MODE NOWAIT"))
        if await db.scalar(text("SELECT EXISTS (SELECT FROM qa_lease WHERE expires_at > now())")):
            raise RuntimeError("Busy QA lease")
        if await db.scalar(text("SELECT EXISTS (SELECT FROM qa_lease)")):
            await clear_rows(db)
        await db.execute(text("INSERT INTO qa_lease(run_id,expires_at) VALUES(:run,now()+interval '16 minutes')"),
                         {"run": run_id})
        if await db.scalar(text("SELECT version_num FROM alembic_version")) != "0006_staff_worklists":
            raise RuntimeError("Unexpected QA schema")
        doc = Doctor(id=doctor, email="qa-doctor@example.com", full_name="Dr. Aurelis Fixture",
                     specialty="Synthetic outpatient", price_per_visit=100)
        service = ClinicalService(name="QA consultation", department="Training")
        service.doctors.append(doc)
        db.add_all([doc, service, Patient(id=patient, full_name="Aurelis Fixturepatient",
                    email="qa-patient@example.com", password_hash=hash_password(password(secret, "patient")))])
        await db.flush()
        for role in ("doctor", "admin"):
            db.add(StaffUser(email=f"qa-{role}@example.com", full_name=f"QA {role}",
                             doctor_id=doctor if role == "doctor" else None,
                             role=StaffRole.DOCTOR if role == "doctor" else StaffRole.ADMIN,
                             password_hash=hash_password(password(secret, role))))
        db.add(TimeSlot(id=slot, doctor_id=doctor, date=day,
                        start_time=wall_time(10), end_time=wall_time(10, 30)))
    lease = password(secret, "lease")
    process.cpu_percent()
    state.update(lease=lease, run_id=run_id, until=time.monotonic() + 900, slot=slot, patient=patient,
                 active=0, peak_requests=0, calls=0,
                 doctor=doctor, simulated=0, samples=0, peak_cpu=0, peak_memory=0, writes=0)
    state["expiry"] = asyncio.create_task(expire(lease))
    return {"doctor_id": str(doctor), "slot_id": str(slot), "day": day.isoformat()}


async def finish():
    async with sessions() as db:
        await booking_delivery.deliver(db, include_intake=True)
        ids = (await db.scalars(select(Appointment.id).where(Appointment.patient_id == state["patient"],
               Appointment.doctor_id == state["doctor"], Appointment.time_slot_id == state["slot"]))).all()
        total = await db.scalar(select(func.count()).select_from(Appointment))
        audits = await db.scalar(select(func.count()).select_from(AuditLog).where(
            AuditLog.action == "BOOK_APPOINTMENT", AuditLog.entity_id.in_(ids)))
        occupied = await db.scalar(select(TimeSlot.is_booked).where(TimeSlot.id == state["slot"]))
        pending = await db.scalar(select(func.count()).select_from(BookingAction).where(
            BookingAction.completed_at.is_(None)))
        constraints = await db.scalar(text("""SELECT count(*) FROM pg_constraint
             WHERE conrelid='aurelis_qa_7d2c901e.appointments'::regclass AND convalidated AND
             conname IN ('no_overlap_doctor_id','no_overlap_patient_id','no_overlap_resource_key',
                         'uq_patient_booking_request')"""))
        index_count = await db.scalar(text("""SELECT count(*) FROM pg_indexes WHERE schemaname=current_schema()
             AND indexname IN ('ix_appointments_doctor_id_scheduled_at_id',
             'ix_appointments_patient_id_scheduled_at_id','uq_appointment_doctor_slot')"""))
        plan = await db.scalar(text("""EXPLAIN (ANALYZE, FORMAT JSON) SELECT id FROM appointments
                                 ORDER BY scheduled_at,id LIMIT 20"""))
        if isinstance(plan, str):
            plan = json.loads(plan)
        return dict(appointments=total, matched=len(ids), occupied=int(bool(occupied)), audits=audits,
                    pending=pending, simulated=state["simulated"],
                    postgres=dict(constraints=constraints, indexes=index_count, schema=await db.scalar(text("SELECT current_schema()")),
                                  revision="0006_staff_worklists", execution_ms=plan[0]["Execution Time"]),
                    metrics={k: state[k] for k in ("samples", "peak_cpu", "peak_memory", "peak_requests")})


@app.post("/_qa/database")
async def database_regression(request: Request):
    # One disposable row. Neither transaction commits a modification.
    async with lock:
        if not authorized(request) or state.get("checked") or state["writes"]:
            return JSONResponse({}, 403)
        state["checked"] = True
        await idle.wait()
        short = create_patient_access_token("qa-patient@example.com", expires_delta=timedelta(seconds=4))
        issued = verify_access_token(short) is not None
        slot = state["slot"]
        read = select(TimeSlot.is_booked).where(TimeSlot.id == slot)
        contended = False
        start = time.monotonic()
        async with sessions() as first, sessions() as other:
            await first.execute(text("UPDATE time_slots SET is_booked=true WHERE id=:id"), {"id": slot})
            hidden = await other.scalar(read) is False
            try:
                await other.scalar(read.with_for_update(nowait=True))
            except DBAPIError as exc:
                contended = getattr(exc.orig, "sqlstate", None) == "55P03"
            finally:
                await other.rollback()
                await first.rollback()
            restored = await other.scalar(read) is False
        elapsed = round((time.monotonic() - start) * 1000, 2)
        await asyncio.sleep(5)
        return JSONResponse(dict(rollback=restored, lock_conflict=contended, isolated=hidden,
                                 jwt_expiry=issued and verify_access_token(short) is None,
                                 transaction_ms=elapsed), headers=headers)


@app.get("/health")
async def health():
    return JSONResponse({"status": "healthy", "challenge": nonce}, headers=headers)


@app.post("/_qa/start")
async def start(request: Request):
    global nonce
    if not 1 <= int(request.headers.get("content-length", "0")) <= 1024:
        return JSONResponse({}, 400)
    body = await request.body()
    async with lock:
        try:
            verify_key.verify(base64.b64decode(request.headers.get("x-qa-signature", ""), validate=True), body)
            data = json.loads(body)
            if (data["marker"] != MARKER or data["challenge"] != nonce or abs(data["time"] - time.time()) > 90
                    or len(bytes.fromhex(data["secret"])) != 32 or state):
                raise ValueError()
        except Exception:
            return JSONResponse({}, 403)
        nonce = secrets.token_hex(24)
        try:
            return JSONResponse(await seed(data["secret"]), headers=headers)
        except BaseException:
            await discard()
            raise


@app.post("/_qa/finish")
async def close(request: Request):
    async with lock:
        if not authorized(request):
            return JSONResponse({}, 403)
        try:
            await idle.wait()
            receipt = await finish()
        finally:
            await discard()
        return JSONResponse({**receipt, "cleaned": True}, headers=headers)


def authorized(request):
    return state.get("until", 0) > time.monotonic() and hmac.compare_digest(
        request.headers.get("x-aurelis-lease", "").encode(), state["lease"].encode())


class Gate:
    async def __call__(self, scope, receive, send):
        path = scope["path"]
        if scope["type"] == "websocket":
            if path != "/api/live" or not state or time.monotonic() >= state["until"]:
                await send({"type": "websocket.close", "code": 1008})
                return
            # The existing handler validates a normal login against a per-process signing key.
            lease = state["lease"]
            task = asyncio.create_task(clinic(scope, receive, send))
            try:
                while not task.done() and state.get("lease") == lease:
                    await asyncio.wait({task}, timeout=1)
                if task.done():
                    await task
                else:
                    await send({"type": "websocket.close", "code": 1000})
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            return
        async with lock:
            req = Request(scope)
            if not authorized(req) or not (
                (req.method in {"GET", "OPTIONS", "HEAD"} and (path == "/ready" or path.startswith(
                    ("/api/v1/public/", "/api/patient/", "/api/admin/", "/api/doctor/", "/api/appointments",
                     "/api/patients", "/api/settings", "/api/v1/service-records", "/api/v1/admin/",
                     "/api/dashboard", "/api/audit", "/api/briefings")) or path in allowed))
                or (req.method == "POST" and path in allowed)
            ):
                await JSONResponse({}, 403)(scope, receive, send)
                return
            if req.method == "POST" and path == "/api/patient/appointments":
                if state["writes"]:
                    await JSONResponse({}, 409)(scope, receive, send)
                    return
                state["writes"] += 1
            state["calls"] += 1
            if state["calls"] > 220:
                await JSONResponse({}, 429)(scope, receive, send)
                return
            state["active"] += 1
            idle.clear()
        try:
            async def marked(message):
                if message["type"] == "http.response.start":
                    message["headers"] = list(message["headers"]) + [
                        (b"x-aurelis-qa", MARKER.encode()), (b"x-aurelis-isolation", MODE.encode())]
                await send(message)
            async with reads:
                if not authorized(req):
                    await JSONResponse({}, 403)(scope, receive, send)
                    return
                state["processing"] = state.get("processing", 0) + 1
                state["peak_requests"] = max(state["peak_requests"], state["processing"])
                try:
                    await clinic(scope, receive, marked)
                    state["samples"] += 1
                    state["peak_cpu"] = max(state["peak_cpu"], process.cpu_percent())
                    state["peak_memory"] = max(state["peak_memory"], process.memory_percent())
                finally:
                    state["processing"] -= 1
        finally:
            state["active"] -= 1
            if not state["active"]:
                idle.set()


app.mount("/", Gate())
