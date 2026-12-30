"""Offline release contracts against core metadata or a migrated loopback DB."""
import asyncio
import os
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from api.routes import router
from core.database import Base, get_db
from core.middleware import RequestTracingMiddleware, setup_security_middleware
from core.security import create_staff_access_token
from models import Appointment, Doctor, Patient


@pytest_asyncio.fixture
async def directory():
    url = os.getenv("PHASE1_TEST_DATABASE_URL", "sqlite+aiosqlite://")
    engine = create_async_engine(url)
    try:
        if engine.dialect.name == "sqlite":
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as db:
            await db.execute(update(Doctor).values(is_active=False))
            app = FastAPI()
            app.include_router(router)
            from api.admin import router as admin
            from api.doctor import router as doctor
            app.include_router(admin)
            app.include_router(doctor)
            app.dependency_overrides[get_db] = lambda: db
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
                yield db, client
            await db.rollback()
    finally:
        await engine.dispose()


async def test_empty_inactive_and_active(directory):
    db, client = directory
    for name in ("doctors", "services"):
        assert (await client.get("/public/" + name)).json() == []
    doc = Doctor(full_name="Synthetic", email="only@example.invalid", is_active=False)
    db.add(doc)
    await db.flush()
    assert (await client.get("/public/doctors")).json() == []
    doc.is_active = True
    await db.flush()
    rows = (await client.get("/public/doctors")).json()
    assert [r["id"] for r in rows] == [str(doc.id)]


async def test_catalogue_failure_never_switches_schema(directory, monkeypatch):
    db, client = directory
    operation = AsyncMock(side_effect=RuntimeError("database unavailable"))
    monkeypatch.setattr(db, "execute", operation)
    with pytest.raises(RuntimeError):
        await client.get("/public/doctors")
    operation.assert_awaited_once()


async def test_staff_workload_uses_core(directory):
    _, client = directory
    token = create_staff_access_token("ops@example.invalid", "admin")
    response = await client.get("/admin/doctors/workload", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200
    assert isinstance(response.json()["doctors"], list)


async def test_shared_network_and_account_limits():
    app = FastAPI()
    setup_security_middleware(app)

    @app.get("/{path:path}")
    async def ok(path: str):
        return []

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        for _ in range(3):
            for i in range(16):
                for path in ("doctors", "services", "clinic"):
                    assert (await client.get("/api/v1/public/" + path)).status_code == 200
        for i in range(16):
            token = create_staff_access_token(f"ops{i}@example.invalid", "admin")
            for _ in range(8):
                assert (await client.get("/api/patients", headers={"Authorization": "Bearer " + token})).status_code == 200
        for _ in range(110):
            response = await client.get("/api/patients", headers={"Authorization": "Bearer " + token})
        assert response.status_code == 429
        assert 1 <= int(response.headers["Retry-After"]) <= 60
        assert (await client.get("/api/appointments", headers={"Authorization": "Bearer " + token})).status_code == 200


async def test_conflict_tracing():
    app = FastAPI()
    app.add_middleware(RequestTracingMiddleware)

    @app.post("/appointments")
    async def conflict():
        raise HTTPException(409)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        assert (await client.post("/appointments")).status_code == 409


async def test_bounded_staff_views(directory):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    db, client = directory
    doctor = Doctor(full_name="Roster", email=f"{uuid4()}@example.invalid")
    person = Patient(full_name="Synthetic", email=f"{uuid4()}@example.invalid", medical_history="private")
    db.add_all([person, doctor])
    await db.flush()
    now = datetime.now(timezone.utc)
    for i in range(121):
        db.add(Appointment(doctor_id=doctor.id, patient_id=person.id, calendly_event_uuid=str(uuid4()),
                           scheduled_at=now - timedelta(days=i+1)))
    await db.flush()
    def auth(role):
        return {"Authorization": "Bearer " + create_staff_access_token("staff@example.org", role, str(doctor.id))}
    path = f"/api/admin/worklist?scope=open&patient={person.id}"
    assert (await client.get(path, headers=auth("doctor"))).status_code == 403
    ids = []
    for page in (1, 2, 3):
        result = await client.get(f"{path}&page={page}", headers=auth("admin"))
        assert result.status_code == 200
        data = result.json()
        assert data["total"] == 121 and len(data["appointments"]) <= 50
        assert len(data["patients"]) == 1 and "medical_history" not in result.text
        ids.extend(row["id"] for row in data["appointments"])
    assert len(set(ids)) == 121
    assert (await client.get(f"/api/admin/worklist?scope=day&patient={person.id}", headers=auth("admin"))).json()["total"] == 0
    own = await client.get("/api/doctor/appointments?open_only=true&page_size=50", headers=auth("doctor"))
    assert own.json()["total"] == 121 and len(own.json()["items"]) == 50


async def test_worker_supervision(monkeypatch):
    from worker import drain_committed_work, ensure_recent
    from datetime import datetime, timedelta, timezone
    recent = datetime.now(timezone.utc)
    ensure_recent(recent, recent)
    for stamp in (None, recent - timedelta(seconds=121)):
        with pytest.raises(RuntimeError):
            ensure_recent(stamp, recent)
    mock = AsyncMock()
    monkeypatch.setattr("core.readiness.heartbeat", mock)
    monkeypatch.setattr("services.intake_queue.drain", AsyncMock(side_effect=RuntimeError("offline")))
    monkeypatch.setattr("services.booking_delivery.retry_due", AsyncMock())
    with pytest.raises(RuntimeError):
        await drain_committed_work({})
    mock.assert_not_awaited()
    monkeypatch.setattr("services.intake_queue.drain", AsyncMock())
    await drain_committed_work({})
    mock.assert_awaited_once_with("worker")


def test_existing_bcrypt_and_unicode_limits():
    import bcrypt
    from core.security import hash_password, verify_password
    password = "é" * 36
    original = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    assert verify_password(password, original)
    assert verify_password(password, hash_password(password))
    assert not verify_password(password + "1", original)
    assert not verify_password("incorrect", original)
    with pytest.raises(ValueError):
        hash_password(password + "1")


async def test_progress_notifications_do_not_claim_success_on_failure(monkeypatch):
    from unittest.mock import MagicMock
    import worker
    monkeypatch.setenv("NOTIFY_SOCKET", "/tmp/synthetic-supervisor")
    channel = MagicMock()
    socket = MagicMock()
    socket.return_value.__enter__.return_value = channel
    monkeypatch.setattr(worker, "socket", MagicMock(socket=socket))
    monkeypatch.setattr("core.readiness.heartbeat", AsyncMock())
    monkeypatch.setattr("services.intake_queue.drain", AsyncMock())
    monkeypatch.setattr("services.booking_delivery.retry_due", AsyncMock())
    await worker.drain_committed_work({})
    channel.sendto.assert_called_once_with(b"READY=1\nWATCHDOG=1", "/tmp/synthetic-supervisor")


async def test_renewed_token_keeps_staff_budget(monkeypatch):
    from core.config import settings
    monkeypatch.setattr(settings,"rate_limit_general",1)
    app = FastAPI()
    setup_security_middleware(app)

    @app.get("/api/admin/worklist")
    async def ok():
        return []

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        for expected in (200,429):
            token = create_staff_access_token("same@example.invalid","admin")
            response = await client.get("/api/admin/worklist",headers={"Authorization":"Bearer "+token})
            assert response.status_code == expected
        assert (await client.get("/api/admin/worklist")).status_code == 200


@pytest.mark.skipif(not os.getenv("PHASE1_TEST_DATABASE_URL"), reason="PostgreSQL connection recycling")
async def test_cold_enum_cursor_after_recycling():
    from core.database import _connect_args
    from sqlalchemy import select
    from models import AppointmentStatus
    url = os.environ["PHASE1_TEST_DATABASE_URL"]
    engine = create_async_engine(url, connect_args=_connect_args, pool_recycle=0)
    try:
        for _ in range(4):
            async with engine.connect() as connection:
                stream = await connection.stream(select(Appointment.status).limit(2))
                assert all([isinstance(row[0], AppointmentStatus) async for row in stream])
    finally:
        await engine.dispose()


async def test_redis_probe_coalesces_slow_outage_and_recovers(monkeypatch):
    from importlib import import_module
    cache = import_module("core.redis_client")

    async def slow_ping():
        await asyncio.sleep(1)
        raise ConnectionError()

    client = AsyncMock()
    client.ping.side_effect = slow_ping
    monkeypatch.setattr(cache, "get_redis", AsyncMock(return_value=client))
    monkeypatch.setattr(cache, "_redis_down_until", 0)
    monkeypatch.setattr(cache.settings, "app_env", "development")
    async with asyncio.timeout(0.8):
        results = await asyncio.gather(*(cache.get_redis_or_none() for _ in range(16)))
    assert results == [None] * 16
    assert await cache.get_redis_or_none() is None
    client.ping.assert_awaited_once()
    monkeypatch.setattr(cache, "_redis_down_until", 0)
    client.ping.side_effect = None
    assert await cache.get_redis_or_none() is client
    assert client.ping.await_count == 2


@pytest.mark.parametrize("kind", ["doctors", "services"])
async def test_only_concurrent_public_catalogue_reads_are_shared(directory, monkeypatch, kind):
    db, client = directory
    execute = db.execute

    async def delayed(*args, **kwargs):
        await asyncio.sleep(0.1)
        return await execute(*args, **kwargs)

    calls = AsyncMock(side_effect=delayed)
    monkeypatch.setattr(db, "execute", calls)
    path = "/public/" + kind
    responses = await asyncio.gather(*(client.get(path) for _ in range(8)))
    assert all(r.status_code == 200 and r.json() == [] for r in responses)
    calls.assert_awaited_once()
    assert (await client.get(path)).status_code == 200
    assert calls.await_count == 2


async def test_patient_session_is_never_a_staff_session(monkeypatch):
    from core import security
    from fastapi.security import HTTPAuthorizationCredentials
    email = "operator@example.invalid"
    monkeypatch.setenv("MASTER_ADMIN_EMAIL", email)
    token = security.create_patient_access_token(email)
    bearer = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    for dependency in (security.get_current_staff, security.require_doctor):
        with pytest.raises(HTTPException) as caught:
            await dependency(bearer)
        assert caught.value.status_code == 403


@pytest.mark.parametrize("connected", [False, True])
async def test_production_revocation_requires_shared_store(monkeypatch, connected):
    from importlib import import_module
    from core import security
    cache = import_module("core.redis_client")
    monkeypatch.setattr(cache.settings, "app_env", "production")
    broker = AsyncMock() if connected else None
    if connected:
        broker.get.side_effect = ConnectionError()
        broker.setex.side_effect = ConnectionError()
    monkeypatch.setattr(cache, "get_redis_or_none", AsyncMock(return_value=broker))
    token = security.create_staff_access_token("admin@example.invalid", "admin")
    for operation in (security.is_token_blacklisted, security.blacklist_token):
        with pytest.raises(HTTPException) as caught:
            await operation(token)
        assert caught.value.status_code == 503
    assert await security.is_token_blacklisted(token)  # local denial survives failed publication


def test_worklist_response_declares_only_page_fields():
    from api.admin import router as admin
    app = FastAPI()
    app.include_router(admin)
    document = app.openapi()
    schema = document["paths"]["/api/admin/worklist"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    types = document["components"]["schemas"]
    properties = types[schema["$ref"].split("/")[-1]]["properties"]
    assert set(properties) == {"today", "timezone", "total", "page", "page_size", "patients", "appointments", "records"}
    for field in ("patients", "appointments", "records"):
        item = properties[field]["items"]["$ref"].split("/")[-1]
        assert not {"medical_history", "password_hash", "notes", "result_summary", "override_reason"}.intersection(
            types[item]["properties"])


async def test_populated_worklist_page_uses_one_statement(directory):
    from sqlalchemy import event
    from datetime import datetime, timezone
    from uuid import uuid4

    db, client = directory
    person = Patient(full_name="Synthetic", email=f"{uuid4()}@example.invalid")
    db.add(person)
    await db.flush()
    db.add(Appointment(patient_id=person.id, calendly_event_uuid=str(uuid4()), scheduled_at=datetime.now(timezone.utc)))
    await db.flush()
    statements = []

    @event.listens_for(db.bind.sync_engine, "before_cursor_execute")
    def count(*args):
        statements.append(1)

    token = create_staff_access_token("admin@example.invalid", "admin")
    path = f"/api/admin/worklist?scope=all&patient={person.id}"
    headers = {"Authorization": "Bearer " + token}
    data = (await client.get(path, headers=headers)).json()
    assert len(data["appointments"]) == data["total"] == 1
    assert len(statements) == 1
    last = (await client.get(path + "&page=2", headers=headers)).json()
    assert last["total"] == 1 and last["appointments"] == [] and last["patients"] == []


async def test_web_readiness_requires_revocation_store_in_production(monkeypatch):
    from importlib import import_module
    from core import readiness
    cache = import_module("core.redis_client")
    monkeypatch.setattr(cache.settings, "app_env", "production")
    monkeypatch.setattr(readiness, "probe", AsyncMock())
    ping = AsyncMock(return_value=None)
    monkeypatch.setattr(cache, "get_redis_or_none", ping)
    with pytest.raises(RuntimeError, match="revocation"):
        await readiness.probe_web(None)
    ping.return_value = AsyncMock()
    await readiness.probe_web(None)
    assert ping.await_count == 2


def test_pool_age_limit_is_optional_and_validated(monkeypatch):
    monkeypatch.delenv("DB_POOL_RECYCLE_SECONDS", raising=False)
    from core.config import Settings
    from pydantic import ValidationError
    assert Settings(_env_file=None).db_pool_recycle_seconds is None
    assert Settings(_env_file=None, db_pool_recycle_seconds=300).db_pool_recycle_seconds == 300
    with pytest.raises(ValidationError):
        Settings(_env_file=None, db_pool_recycle_seconds=0)
