"""Offline Stage 2 contract. No real providers, identities or browser credentials."""
import os
from contextlib import asynccontextmanager
import ssl
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from cryptography.fernet import Fernet

from core.database import Base, database_tls
from models import Appointment
from outpatient.app import create_app, ORIGIN
from outpatient.schema import LabBase, Session, Event
from outpatient.fixtures import seed
from outpatient.identity import LocalIssuer

HEADERS = {"Origin": ORIGIN, "X-Desk": "1"}


@pytest_asyncio.fixture
async def desk(tmp_path):
    async with training_client(tmp_path) as client:
        yield client


@asynccontextmanager
async def training_client(tmp_path, *, rollout=False):
    url = os.getenv("OUTPATIENT_TEST_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/lab.db")
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(LabBase.metadata.create_all)
    connection = await engine.connect()
    outer = await connection.begin()
    if engine.dialect.name == "sqlite":
        await connection.exec_driver_sql("BEGIN")
    factory = async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
    lab = await seed(factory, rollout=rollout)
    codes = {}
    issuer = LocalIssuer(lambda alias, code: codes.update({alias: code}))
    key = Fernet.generate_key()
    app = create_app(factory, lab, issuer, key)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers=HEADERS) as client:
        client.cipher = Fernet(key)
        client.codes = codes
        client.factory = factory
        client.lab = lab
        yield client
    await outer.rollback()
    await connection.close()
    await engine.dispose()


async def login(client, alias="desk"):
    r = await client.post("/api/session/start", json={"alias": alias})
    assert r.status_code == 200, r.text
    r = await client.post("/api/session/verify", json={"code": client.codes[alias]})
    assert r.status_code == 200, r.text
    assert "HttpOnly" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]
    assert "token" not in r.text


async def queue(client):
    r = await client.get("/api/desk")
    assert r.status_code == 200, r.text
    assert "no-store" in r.headers["cache-control"]
    return r.json()


async def create(client, person="P100", **options):
    r = await client.post("/api/cases", json={"patient": person, "channel": "phone", "consent": True, **options})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def act(client, case, action, expected=200, **kw):
    r = await client.post(f"/api/cases/{case}/action", json={"action": action, **kw})
    assert r.status_code == expected, r.text
    return r.json()


async def test_staff_handover_and_offboarding(desk):
    assert (await desk.get("/api/desk")).status_code == 401
    assert (await desk.post("/api/session/start", headers={"Origin":"https://other.invalid"},
                            json={"alias":"desk"})).status_code == 403
    await login(desk)
    stolen = dict(desk.cookies)
    assert (await desk.post("/api/session/logout")).status_code == 200
    desk.cookies.update(stolen)
    assert (await desk.get("/api/desk")).status_code == 401
    desk.cookies.clear()
    await login(desk)
    stale = dict(desk.cookies)
    await login(desk, "lead")
    assert (await desk.post("/api/staff/desk/disable")).status_code == 200
    desk.cookies.clear()
    desk.cookies.update(stale)
    assert (await desk.get("/api/desk")).status_code == 401


async def test_idle_lock_and_unapproved_features(desk):
    await login(desk)
    for path in ("/api/doctor/123/prescription", "/api/patient/appointments", "/api/cron/trigger",
                 "/api/v1/service-records", "/webhooks/gmail", "/api/results", "/api/export"):
        assert (await desk.post(path)).status_code == 404
    async with desk.factory() as db:
        await db.execute(update(Session).values(last_seen=datetime.now(timezone.utc)-timedelta(minutes=6)))
        await db.commit()
    assert (await desk.get("/api/desk")).status_code == 401


async def test_duplicate_minor_and_guardian(desk):
    await login(desk)
    dup = await create(desk, "DUP")
    minor = await create(desk, "P200", channel="desk")
    entries = {c["id"]: c for c in (await queue(desk))["cases"]}
    for key in (minor, dup):
        assert "identity" in entries[key]["tasks"]
        assert all(t["owner"] and t["due"] for t in entries[key]["tasks"].values())
    await login(desk, "schedule")
    slot = (await queue(desk))["slots"][0]["id"]
    await act(desk, minor, "book", 409, slot=slot)
    await login(desk, "lead")
    await act(desk, minor, "verify", 409, patient="P200", proxy="OTHER")
    await act(desk, minor, "verify", patient="P200", proxy="G200")
    await act(desk, dup, "verify", patient="P100")
    assert all("identity" not in c["tasks"] for c in (await queue(desk))["cases"])


async def test_waitlist_consent_interpreter_and_walk_in(desk, monkeypatch):
    await login(desk)
    case = await create(desk, channel="walk_in", interpreter=True)
    await act(desk, case, "waitlist")
    await login(desk, "schedule")
    slot = (await queue(desk))["slots"][0]["id"]
    await act(desk, case, "book", slot=slot)
    await act(desk, case, "book", 409, slot=slot)
    await login(desk)
    await act(desk, case, "check_in", 409)
    await act(desk, case, "interpreter_ready")
    await act(desk, case, "withdraw")
    await act(desk, case, "check_in", 409)
    assert "consent" in (await queue(desk))["cases"][0]["tasks"]
    await login(desk, "lead")
    await act(desk, case, "consent_verified")
    await login(desk)
    async with desk.factory() as db:
        from services.scheduling import utc
        start = utc(await db.scalar(select(Appointment.scheduled_at).filter_by(clinical_service_id=desk.lab.service)))
    monkeypatch.setattr("outpatient.operations.now", lambda: start)
    await act(desk, case, "check_in")
    await login(desk, "doctor")
    await act(desk, case, "finish")
    async with desk.factory() as db:
        assert (await db.scalar(select(Appointment).filter_by(clinical_service_id=desk.lab.service))).status.value == "COMPLETED"
        events = (await db.scalars(select(Event))).all()
        assert all("P100" not in str(e.payload) for e in events)


async def test_leave_and_no_show(desk, monkeypatch):
    await login(desk)
    case = await create(desk)
    await login(desk, "schedule")
    slot = (await queue(desk))["slots"][0]
    await act(desk, case, "book", slot=slot["id"])
    assert (await desk.post("/api/leave", json={"day":slot["day"]})).status_code == 200
    q = await queue(desk)
    assert "move" in q["cases"][0]["tasks"]
    assert all(s["day"] != slot["day"] for s in q["slots"])
    await act(desk, case, "move", slot=q["slots"][0]["id"])
    await login(desk)
    await act(desk, case, "no_show", 409)
    async with desk.factory() as db:
        from services.scheduling import utc
        start = utc(await db.scalar(select(Appointment.scheduled_at).filter_by(clinical_service_id=desk.lab.service)))
    monkeypatch.setattr("outpatient.operations.now", lambda: start+timedelta(minutes=16))
    await act(desk, case, "no_show")
    assert "follow_up" in (await queue(desk))["cases"][0]["tasks"]


async def test_urgent_handoff_and_independent_review(desk):
    await login(desk)
    case = await create(desk, urgent=True)
    await act(desk, case, "acknowledge", 403)
    await login(desk, "nurse")
    await act(desk, case, "acknowledge")
    await login(desk, "cover")
    assert not (await queue(desk))["cases"]
    await act(desk, case, "emergency", reason="urgent_cover")
    assert "review_access" in (await queue(desk))["cases"][0]["tasks"]
    await act(desk, case, "review", 403)
    await login(desk, "audit")
    assert "P100" not in str(await queue(desk))
    await act(desk, case, "review")
    assert "P100" not in (await desk.get("/api/audit")).text


def test_database_trust():
    assert database_tls("postgresql+asyncpg://localhost/test", "test", "") is None
    ctx = database_tls("postgresql+asyncpg://localhost/test", "production", "")
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    for url in ["postgresql+asyncpg://example.invalid/db?sslmode=disable", "sqlite+aiosqlite:///db"]:
        with pytest.raises(RuntimeError):
            database_tls(url, "production", "")
    with pytest.raises(RuntimeError):
        database_tls("postgresql+asyncpg://example.invalid/db", "production", "missing.crt")


async def test_denied_representative_and_corrected_identity(desk):
    await login(desk)
    key = await create(desk, proxy="OTHER")
    assert "identity" in (await queue(desk))["cases"][0]["tasks"]
    await login(desk,"lead")
    await act(desk,key,"verify",patient="P100",proxy="C100")
    assert "consent" in (await queue(desk))["cases"][0]["tasks"]
    await act(desk,key,"consent_verified")
    await login(desk,"schedule")
    slot = (await queue(desk))["slots"][0]["id"]
    await act(desk,key,"book",slot=slot)
    await act(desk,key,"flag_identity")
    await login(desk,"lead")
    await act(desk,key,"verify",409,patient="P300")
    assert (await queue(desk))["cases"][0]["patient"] == "P100"


async def test_minimal_local_handoff_and_cancel(desk, monkeypatch):
    import json
    from unittest.mock import AsyncMock
    network = AsyncMock(side_effect=AssertionError("External transmission"))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", network)
    await login(desk)
    key = await create(desk, consent=False)
    await login(desk,"schedule")
    slot = (await queue(desk))["slots"][0]["id"]
    await act(desk,key,"book",409,slot=slot)
    await login(desk,"lead")
    await act(desk,key,"consent_verified")
    await login(desk,"schedule")
    await act(desk,key,"book",slot=slot)
    await act(desk,key,"cancel")
    assert slot in [s["id"] for s in (await queue(desk))["slots"]]
    async with desk.factory() as db:
        events = (await db.scalars(select(Event).where(Event.payload.is_not(None)))).all()
        payloads = [json.loads(desk.cipher.decrypt(e.payload.encode())) for e in events]
        assert {r["status"] for r in payloads} == {"active","booked","cancelled"}
        assert all("email" not in str(r) and "birthDate" not in str(r) for r in payloads)
    network.assert_not_awaited()


async def test_bad_code_is_consumed_and_other_facility_denied(desk):
    from outpatient.schema import Staff
    assert (await desk.post("/api/session/start", json={"alias":"desk"})).status_code == 200
    code = desk.codes["desk"]
    wrong = "000000" if code != "000000" else "111111"
    for value in (wrong, code):
        assert (await desk.post("/api/session/verify",json={"code":value})).status_code == 401
    async with desk.factory() as db:
        await db.execute(update(Staff).where(Staff.alias=="desk").values(facility="other"))
        await db.commit()
    assert (await desk.post("/api/session/start", json={"alias":"desk"})).status_code == 403


def test_mfa_and_nonce_required():
    import jwt
    from fastapi import HTTPException
    from outpatient.identity import ISSUER, AUDIENCE
    issuer = LocalIssuer(lambda *args: None)
    for nonce, methods in [("match", ["pwd"]), ("old", ["mfa"])]:
        assertion = jwt.encode({"iss":ISSUER,"aud":AUDIENCE,"sub":"desk","nonce":nonce,"amr":methods,
            "iat":datetime.now(timezone.utc),"exp":datetime.now(timezone.utc)+timedelta(seconds=10)},
            issuer.signing_key,algorithm="HS256")
        with pytest.raises(HTTPException):
            issuer.verify(assertion,"match")


def test_key_rotation_and_recovery(monkeypatch):
    import sqlite3
    from cryptography.fernet import InvalidToken
    from core import encryption
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setattr(encryption.settings, "phi_encryption_key", old)
    monkeypatch.setattr(encryption.settings, "phi_previous_keys", "")
    source = sqlite3.connect(":memory:")
    restored = sqlite3.connect(":memory:")
    try:
        source.execute("CREATE TABLE demo (note TEXT)")
        source.execute("INSERT INTO demo VALUES (?)",(encryption.encrypt_text("marker-42"),))
        source.commit()
        backup = Fernet(Fernet.generate_key())
        archive = backup.encrypt(source.serialize())
        assert b"marker-42" not in archive
        with pytest.raises(InvalidToken):
            Fernet(Fernet.generate_key()).decrypt(archive)
        restored.deserialize(backup.decrypt(archive))
        previous = restored.execute("SELECT note FROM demo").fetchone()[0]
        monkeypatch.setattr(encryption.settings, "phi_encryption_key", new)
        monkeypatch.setattr(encryption.settings, "phi_previous_keys", old)
        assert encryption.decrypt_text(previous) == "marker-42"
        rotated = encryption.rotate_text(previous)
        monkeypatch.setattr(encryption.settings, "phi_previous_keys", "")
        assert encryption.decrypt_text(rotated) == "marker-42"
        with pytest.raises(InvalidToken):
            encryption.rotate_text(previous)
    finally:
        source.close()
        restored.close()


async def test_destinations_deny_by_default(monkeypatch):
    from services.ai_provider import AIProvider
    from services.sheets_client import SheetsClient, _row_values
    from core.config import settings
    from core.logging import minimize
    marker = "synthetic-marker@example.invalid"
    monkeypatch.setattr(settings, "gmail_refresh_token", "synthetic")
    monkeypatch.setattr(settings, "approved_intake_endpoint", "")
    monkeypatch.setattr(settings, "approved_schedule_sheet", False)
    provider = AIProvider("https://example.invalid", "synthetic", "model", name="test",
                          supports_json_schema=True)
    assert not provider.configured and not SheetsClient().configured
    with pytest.raises(RuntimeError):
        await provider._chat_complete(marker)
    row = _row_values(dict(patient_name=marker,patient_email=marker,patient_phone=marker,
                           summary_link=marker,override_reason=marker,calendly_event_uuid=marker))
    assert marker not in str(row)
    assert marker not in str(minimize(None, None, {"event":"audit","subject":marker,
                                                "error":marker,"nested":{"patient":marker}}))


async def test_emergency_access_expires_and_cannot_cross_team(desk):
    await login(desk)
    first = await create(desk, urgent=True)
    await create(desk,"P300")
    await login(desk,"cover")
    await act(desk,first,"emergency",reason="urgent_cover")
    assert [c["id"] for c in (await queue(desk))["cases"]] == [first]
    await act(desk,first,"finish",403)
    async with desk.factory() as db:
        await db.execute(update(Session).where(Session.alias=="cover").values(
            emergency_until=datetime.now(timezone.utc)-timedelta(seconds=1)))
        await db.commit()
    assert not (await queue(desk))["cases"]
