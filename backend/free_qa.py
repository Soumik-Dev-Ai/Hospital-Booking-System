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
from sqlalchemy import func, select

ORIGIN = "https://aurelis-qa-7d2c901e.vercel.app"
MARKER = "7d2c901e-0b64270ee3b34772a2e45c29791ed417f45b9f12"
MODE = "free-synthetic-v1"
if (os.getenv("QA_PROFILE") != MODE or os.getenv("RENDER_SERVICE_NAME") != "aurelis-qa-7d2c901e"
        or os.getenv("RENDER_GIT_BRANCH") != "qa/aurelis-free-7d2c901e"):
    raise RuntimeError("Wrong deployment for disposable QA")
verify_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(os.environ["QA_DEVICE_PUBLIC"]))
for name in list(os.environ):
    if name.startswith(("GOOGLE_", "GMAIL_", "CALENDLY_", "APPROVED_", "GROQ_", "CEREBRAS_",
                        "OPENROUTER_", "GEMINI_", "NIM_", "SENDGRID_", "SLACK_", "DISCORD_",
                        "MODERATION_", "HOSPITAL_", "ALERT_", "SMTP_", "FHIR_", "EHR_", "MASTER_")):
        del os.environ[name]
folder = tempfile.TemporaryDirectory(prefix="aurelis-disposable-")
database = Path(folder.name) / "fixture.sqlite"
url = "sqlite+aiosqlite:///" + str(database)
os.environ.update(APP_ENV="test", OUTPATIENT_OFFLINE="1", DRY_RUN_MODE="true", DATABASE_URL=url,
                  ASYNC_DATABASE_URL=url, REDIS_URL="redis://127.0.0.1:1/0",
                  JWT_SECRET_KEY=secrets.token_hex(48), PHI_ENCRYPTION_KEY=Fernet.generate_key().decode(),
                  MASTER_ADMIN_EMAIL="", FRONTEND_URL=ORIGIN, CORS_ORIGINS=json.dumps([ORIGIN]),
                  APP_BASE_URL=os.environ["RENDER_EXTERNAL_URL"], CLINIC_TIMEZONE="Asia/Kolkata")


def local_only(event, args):
    if event == "socket.connect" and args[1] != ("127.0.0.1", 1):
        raise PermissionError("Outbound connections disabled in QA")


sys.addaudithook(local_only)
from core.config import settings
from core.database import Base, engine, async_session_factory as sessions
from core.security import hash_password
from models import (Appointment, AuditLog, ClinicalService, Doctor, Patient,
                    StaffRole, StaffUser, TimeSlot)
from models.models import BookingAction
from main import app as clinic
from services import booking_delivery

if (engine.url.database != str(database) or not settings.dry_run_mode or settings.master_admin_email
        or settings.app_env != "test" or settings.approved_intake_provider):
    raise RuntimeError("QA isolation failed")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
state = {}
lock = asyncio.Lock()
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


async def discard():
    state.clear()
    settings.jwt_secret_key = secrets.token_hex(48)
    await engine.dispose()
    # Only this process's generated SQLite database. No shared server or user path.
    database.unlink(missing_ok=True)


async def expire(lease):
    await asyncio.sleep(900)
    async with lock:
        if lease == state.get("lease"):
            await discard()


async def seed(secret):
    from datetime import time as wall_time
    patient, doctor, slot = uuid4(), uuid4(), uuid4()
    day = datetime.now(timezone(timedelta(hours=5, minutes=30))).date() + timedelta(days=1)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessions.begin() as db:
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
    state.update(lease=lease, until=time.monotonic() + 900, slot=slot, patient=patient,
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
        return dict(appointments=total, matched=len(ids), occupied=int(bool(occupied)), audits=audits,
                    pending=pending, simulated=state["simulated"],
                    metrics={k: state[k] for k in ("samples", "peak_cpu", "peak_memory")})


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
            async def marked(message):
                if message["type"] == "http.response.start":
                    message["headers"] = list(message["headers"]) + [
                        (b"x-aurelis-qa", MARKER.encode()), (b"x-aurelis-isolation", MODE.encode())]
                await send(message)
            await clinic(scope, receive, marked)
            state["samples"] += 1
            state["peak_cpu"] = max(state["peak_cpu"], process.cpu_percent())
            state["peak_memory"] = max(state["peak_memory"], process.memory_percent())


app.mount("/", Gate())
