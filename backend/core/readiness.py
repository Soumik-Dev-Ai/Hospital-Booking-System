"""Readiness is separate from process liveness. Never leave a synthetic audit event."""

import asyncio
import uuid
from sqlalchemy import text
from core.config import settings
from models import ActorType, AuditLog

REVISION = "0006_staff_worklists"


async def probe(factory):
    async with asyncio.timeout(15), factory() as db:
        if db.bind.dialect.name == "postgresql":
            if await db.scalar(text("select version_num from alembic_version")) != REVISION:
                raise RuntimeError("Apply the current Alembic migration before starting")
        elif settings.app_env.lower() in ("prod", "production"):
            raise RuntimeError("Unsupported production database")
        await db.execute(text("select id from appointments where false"))
        await db.execute(text("select message_id from intake_jobs where false"))
        db.add(
            AuditLog(
                actor_type=ActorType.SYSTEM,
                action="READINESS_PROBE",
                entity_type="System",
                entity_id=uuid.UUID(int=0),
            )
        )
        await db.flush()
        await db.rollback()


async def probe_web(factory):
    """Authenticated traffic relies on both the schema and shared revocations."""
    from core.redis_client import get_redis_or_none

    async with asyncio.timeout(20):
        await probe(factory)
        broker = await get_redis_or_none()
        if settings.app_env.lower() in ("prod", "production") and broker is None:
            raise RuntimeError("Session revocation store unavailable")


async def prepare_web(factory):
    """Pay part of the initial PostgreSQL connection cost before admitting traffic."""
    await probe_web(factory)

    async def connect():
        async with factory() as db:
            await db.execute(text("select status from appointments where false"))

    async with asyncio.timeout(25), asyncio.TaskGroup() as tasks:
        for _ in range(settings.db_warm_connections):
            tasks.create_task(connect())


async def heartbeat(name, details=None, factory=None, stamp=None):
    from datetime import datetime, timezone
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    from core.database import async_session_factory
    from models.models import JobState

    async with (factory or async_session_factory)() as db:
        insert = pg_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
        values = {"stamp": stamp or datetime.now(timezone.utc), "details": details}
        await db.execute(
            insert(JobState)
            .values(name=name, **values)
            .on_conflict_do_update(index_elements=["name"], set_=values)
        )
        await db.commit()


async def snapshot_loop():
    from core.metrics import metrics
    from api import lives

    key = "api:" + lives.ORIGIN
    while True:
        try:
            await heartbeat(key, {**metrics.summary(), "relay_connected": lives.relay_connected})
        except Exception:
            metrics.increment("snapshot.failed")
        await asyncio.sleep(30)
