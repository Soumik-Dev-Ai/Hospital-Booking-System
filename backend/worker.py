"""
arq worker entrypoint — handles background tasks (AI parsing, email sending, Calendly operations).

  arq worker.WorkerSettings

"""

import sys
import os
import socket
import asyncio
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from arq.connections import RedisSettings
from arq import cron
from pipeline import process_intake_reply, send_intake_request_email, cancel_appointment_via_calendly
from pipeline.doc_generator import generate_intake_doc
from core.config import settings
from core.logging import configure_logging

configure_logging("arq-worker")


def ensure_recent(stamp, now):
    from services.scheduling import utc
    if stamp is None or not 0 <= (now - utc(stamp)).total_seconds() <= 120:
        raise RuntimeError("Worker has no recent successful drain")


async def check_worker():
    from core.database import async_session_factory
    from models.models import JobState
    async with async_session_factory() as db:
        row = await db.get(JobState, "worker")
        ensure_recent(row.stamp if row else None, datetime.now(timezone.utc))


def notify_supervisor():
    address = os.getenv("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"READY=1\nWATCHDOG=1", address.replace("@", "\0", 1) if address.startswith("@") else address)


async def drain_committed_work(ctx):
    from services.intake_queue import drain
    from services.booking_delivery import retry_due
    from core.readiness import heartbeat

    await asyncio.gather(drain(), retry_due())
    await heartbeat("worker")
    notify_supervisor()


class WorkerSettings:
    cron_jobs = [cron(drain_committed_work, second={0, 30}, run_at_startup=True, timeout=540)]
    functions = [
        process_intake_reply,
        send_intake_request_email,
        cancel_appointment_via_calendly,
        generate_intake_doc,
    ]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 10
    job_timeout = 300  # 5 min max per job (Gemini calls can be slow)
    poll_delay = 0.5
    allow_unsafe_upgrade = True


if __name__ == "__main__":
    if sys.argv[1:] != ["--check"]:
        raise SystemExit("Usage: python -m worker --check")
    asyncio.run(check_worker())
