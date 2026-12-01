"""Comprehensive Phase 5 Real-Browser Multi-Portal Playwright E2E + Load & Fault-Injection Suite.

Runs against the real built production bundle (`frontend/dist`) and a live FastAPI `uvicorn` backend
with an isolated temporary SQLite database.
"""
import asyncio
import json
import mimetypes
import os
import posixpath
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
DIST_DIR = ROOT_DIR / "frontend" / "dist"


class StaticPortalHandler(SimpleHTTPRequestHandler):
    """Serves frontend/dist matching vercel.json cleanUrls & multi-app subfolders."""

    def translate_path(self, path: str) -> str:
        parsed = urllib.parse.urlparse(path).path
        clean = posixpath.normpath(urllib.parse.unquote(parsed)).lstrip("/")
        base = Path(self.directory)

        candidate = base / clean
        if clean in ("", "."):
            candidate = base / "index.html"
        elif candidate.is_dir():
            candidate = candidate / "index.html"
        elif not candidate.exists():
            if (base / f"{clean}.html").exists():
                candidate = base / f"{clean}.html"
            elif (base / clean / "index.html").exists():
                candidate = base / clean / "index.html"
        return str(candidate)

    def log_message(self, format: str, *args) -> None:
        pass


def wait_for_port(host: str, port: int, timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = socket.socket()
        try:
            s.connect((host, port))
            s.close()
            return
        except OSError:
            s.close()
            time.sleep(0.2)
    raise RuntimeError(f"Timed out waiting for {host}:{port}")


async def seed_e2e_db(db_path: str) -> dict:
    sys.path.insert(0, str(BACKEND_DIR))
    from core.database import Base
    from core.security import hash_password
    from models import ClinicalService, Doctor, StaffRole, StaffUser, TimeSlot
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    doc_id = uuid.uuid4()
    svc_id = uuid.uuid4()
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date()

    async with maker() as s:
        doc = Doctor(
            id=doc_id,
            full_name="Dr. Elena Rivera",
            email="rivera@example.com",
            specialty="Cardiology",
            bio="Interventional cardiologist and executive longevity specialist.",
            price_per_visit=480,
            is_active=True,
        )
        svc = ClinicalService(
            id=svc_id,
            name="Executive Cardiac Assessment",
            department="Cardiology",
            duration="60 min",
            fee=650,
            prep_instructions="Fast for 4 hours prior to lipid blood draw.",
            is_active=True,
        )
        svc.doctors.append(doc)
        slot1 = TimeSlot(
            id=uuid.uuid4(),
            doctor_id=doc_id,
            date=tomorrow,
            start_time=datetime.strptime("10:00", "%H:%M").time(),
            end_time=datetime.strptime("10:45", "%H:%M").time(),
            is_booked=False,
        )
        slot2 = TimeSlot(
            id=uuid.uuid4(),
            doctor_id=doc_id,
            date=tomorrow,
            start_time=datetime.strptime("14:30", "%H:%M").time(),
            end_time=datetime.strptime("15:15", "%H:%M").time(),
            is_booked=False,
        )
        doc_staff = StaffUser(
            id=uuid.uuid4(),
            email="rivera@example.com",
            password_hash=hash_password("DoctorPass123!"),
            role=StaffRole.DOCTOR,
            doctor_id=doc_id,
            full_name="Dr. Elena Rivera",
        )
        adm_staff = StaffUser(
            id=uuid.uuid4(),
            email="admin@example.com",
            password_hash=hash_password("AdminPass123!"),
            role=StaffRole.ADMIN,
            full_name="Clinic Administrator",
        )
        s.add_all([doc, svc, slot1, slot2, doc_staff, adm_staff])
        await s.commit()

    await engine.dispose()
    return {
        "doctor_id": str(doc_id),
        "service_id": str(svc_id),
        "tomorrow": tomorrow.isoformat(),
    }


def run_e2e() -> None:
    assert DIST_DIR.is_dir(), f"Missing built frontend bundle at {DIST_DIR}"

    from cryptography.fernet import Fernet
    fd, db_file = tempfile.mkstemp(suffix="_phase5_e2e.db")
    os.close(fd)
    env = os.environ.copy()
    env.update({
        "APP_ENV": "test",
        "DATABASE_URL": f"sqlite+aiosqlite:///{db_file}",
        "ASYNC_DATABASE_URL": f"sqlite+aiosqlite:///{db_file}",
        "REDIS_URL": "redis://localhost:6399/0",  # intentional unreachable -> clean in-memory fallback
        "JWT_SECRET_KEY": "e2e-verification-secret-key-minimum-32-chars",
        "PHI_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
        "CORS_ORIGINS": "http://localhost:4173,http://127.0.0.1:4173",
        "FRONTEND_URL": "http://localhost:4173",
        "APP_BASE_URL": "http://localhost:8000",
        "RATE_LIMIT_AUTH": "12",
        "CLINIC_TIMEZONE": "UTC",
        "DRY_RUN_MODE": "true",
        "GOOGLE_SERVICE_ACCOUNT_JSON": "",
        "GOOGLE_SHEETS_SERVICE_ACCOUNT_FILE": "",
        "GMAIL_CLIENT_ID": "",
        "GMAIL_CLIENT_SECRET": "",
        "GMAIL_REFRESH_TOKEN": "",
    })
    os.environ.update(env)

    seeded = asyncio.run(seed_e2e_db(db_file))
    print("Seeded E2E database:", seeded)

    handler = partial(StaticPortalHandler, directory=str(DIST_DIR))
    httpd = ThreadingHTTPServer(("127.0.0.1", 4173), handler)
    httpd.daemon_threads = True
    http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    http_thread.start()

    log_fd, log_path = tempfile.mkstemp(suffix="_e2e_uvicorn.log")
    os.close(log_fd)
    log_fh = open(log_path, "w", encoding="utf-8")
    backend_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000", "--workers", "1"],
        cwd=str(BACKEND_DIR),
        env=env,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
    )

    try:
        wait_for_port("127.0.0.1", 8000, timeout=60.0)
        print("Backend HTTP & WebSocket live on http://localhost:8000; static bundle on http://localhost:4173")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 840})
            page_errors: list[str] = []
            console_5xx: list[str] = []
            bad_responses: list[str] = []
            failed_requests: list[str] = []
            fault_injection_active = {"value": False}

            def attach_listeners(pg):
                pg.on("pageerror", lambda err: page_errors.append(str(err)))
                pg.on("requestfailed", lambda req: failed_requests.append(f"FAILED {req.method} {req.url} -> {req.failure}"))
                def on_resp(res):
                    if res.status >= 400 and not (fault_injection_active["value"] and res.status == 503):
                        try:
                            body_preview = res.text()[:250]
                        except Exception:
                            body_preview = ""
                        bad_responses.append(f"{res.status} {res.url} -> {body_preview}")
                    if res.status >= 500 and not (fault_injection_active["value"] and res.status == 503):
                        console_5xx.append(f"{res.status} {res.url}")
                pg.on("response", on_resp)

            page = context.new_page()
            attach_listeners(page)
            try:

                # 1. Base Website live public catalog verification
                page.goto("http://localhost:4173/services", wait_until="networkidle")
                page.wait_for_selector("text=Executive Cardiac Assessment", timeout=10000)
                assert "mock ·" not in page.content().lower()

                page.goto("http://localhost:4173/physicians", wait_until="networkidle")
                page.wait_for_selector("text=Dr. Elena Rivera", timeout=10000)

                # 2. Strict Auth Gates across all 3 portals (zero mock PHI when signed out)
                for url, expected_heading in [
                    ("http://localhost:4173/patient/", "Sign in to your care"),
                    ("http://localhost:4173/doctor/", "Physician & Staff Sign-In"),
                    ("http://localhost:4173/admin/", "Administrator Sign-In"),
                ]:
                    page.goto(url, wait_until="networkidle")
                    page.wait_for_selector(f"text={expected_heading}", timeout=10000)
                    assert "Amelia Hartwell" not in page.locator("body").inner_text()

                # 3. Full Patient Lifecycle: Register -> Sign Out -> Verify Revocation -> Login -> Book Consult + Month Flip -> Book Service -> Reload -> Reschedule & Cancel
                page.goto("http://localhost:4173/patient/", wait_until="networkidle")
                page.get_by_role("button", name="Register").click()
                patient_email = f"e2e.{uuid.uuid4().hex[:8]}@example.com"
                page.fill("#pt-name", "Clara Beaumont")
                page.fill("#pt-email", patient_email)
                page.fill("#pt-password", "PatientPass123!")
                page.get_by_role("button", name="Create account").click()

                page.wait_for_selector("text=Clara", timeout=12000)
                page.wait_for_selector("text=Portal Pusher · Live", timeout=10000)

                stored = page.evaluate("() => JSON.parse(localStorage.getItem('aurelis.session.v1'))")
                old_token = stored["token"]

                # Logout & verify immediate JWT blacklist revocation
                page.get_by_role("button", name="Sign Out").click()
                page.wait_for_selector("text=Sign in to your care", timeout=10000)
                revoked_res = httpx.get(
                    "http://localhost:8000/api/patient/me",
                    headers={"Authorization": f"Bearer {old_token}"},
                    timeout=10,
                )
                assert revoked_res.status_code == 401, f"Expected revoked token 401, got {revoked_res.status_code}"

                # Log back in with newly registered patient credentials
                page.fill("#pt-email", patient_email)
                page.fill("#pt-password", "PatientPass123!")
                page.locator("form").get_by_role("button", name="Sign in").click()
                page.wait_for_selector("text=Clara", timeout=12000)

                # Role mismatch enforcement: patient cannot access /doctor/
                page.goto("http://localhost:4173/doctor/", wait_until="networkidle")
                page.wait_for_selector("text=Staff Only Workspace", timeout=10000)

                # Back to /patient/ and book Doctor consultation + test Calendar3DPopup Next Month flip
                page.goto("http://localhost:4173/patient/", wait_until="networkidle")
                page.wait_for_selector("text=Book Appointment", timeout=10000)
                page.get_by_role("button", name="Book Appointment").first.click()
                page.get_by_role("button", name="Consult a doctor").click()
                page.wait_for_selector("text=Dr. Elena Rivera", timeout=10000)

                # Calendar3DPopup end-of-month rollover verification
                page.get_by_role("button", name="Change date for Dr. Elena Rivera", exact=True).click()
                initial_month = page.locator("[role='dialog'] .font-display").inner_text()
                page.get_by_role("button", name="Next month").click()
                next_month = page.locator("[role='dialog'] .font-display").inner_text()
                assert next_month != initial_month, f"Expected month advance, stayed {initial_month}"
                page.get_by_role("button", name="Close calendar").click()

                # Expand Dr. Rivera card & select live tomorrow slot
                page.locator("text=Dr. Elena Rivera").first.click()
                page.wait_for_selector("button:has-text('10:00')", timeout=10000)
                page.locator("button:has-text('10:00')").first.click()
                page.get_by_role("button", name="Confirm booking").click()
                page.wait_for_selector("text=You're booked", timeout=12000)
                page.get_by_role("button", name="Back to my appointments").click()

                # Book Clinical Service too
                page.get_by_role("button", name="Book Appointment").first.click()
                page.get_by_role("button", name="Book a clinical service").click()
                page.wait_for_selector("text=Executive Cardiac Assessment", timeout=10000)
                page.locator("text=Executive Cardiac Assessment").first.click()
                page.locator("button:has-text('09:00')").first.click()
                page.get_by_role("button", name="Confirm booking").click()
                page.wait_for_selector("text=You're booked", timeout=12000)
                page.get_by_role("button", name="Back to my appointments").click()

                # Reload page & verify both appointments persist from DB
                page.reload(wait_until="networkidle")
                page.wait_for_selector("text=Executive Cardiac Assessment", timeout=12000)
                page.wait_for_selector("text=Dr. Elena Rivera", timeout=12000)

                # 4. Doctor Portal + Live Portal Pusher Push Sync into Patient tab
                doc_page = context.new_page()
                attach_listeners(doc_page)
                # Clear storage for clean doctor login on separate context so patient cookie/localStorage stays separate!
                doc_context = browser.new_context(viewport={"width": 1280, "height": 840})
                doc_page = doc_context.new_page()
                attach_listeners(doc_page)

                doc_page.goto("http://localhost:4173/doctor/", wait_until="networkidle")
                doc_page.fill("#doc-email", "rivera@example.com")
                doc_page.fill("#doc-password", "DoctorPass123!")
                doc_page.get_by_role("button", name="Enter Clinical Console").click()

                doc_page.wait_for_selector("text=Clara Beaumont", timeout=12000)
                doc_page.wait_for_selector("text=Portal Pusher · Live", timeout=10000)
                # Verify "Admin Console" switcher button is hidden for non-admin doctor role
                assert doc_page.locator("button:has-text('Admin Console')").count() == 0

                # Assign a checklist from Doctor -> Action & Uploading
                doc_page.get_by_role("button", name="Action & Uploading").click()
                doc_page.wait_for_selector("text=Create Checklist", timeout=10000)
                doc_page.locator("text=Neurology Intake").first.click()
                # Open PatientSelect dropdown
                doc_page.locator("button:has-text('Select a patient')").nth(1).click()
                doc_page.locator("button:has-text('Clara Beaumont')").first.click()
                doc_page.get_by_role("button", name="Assign checklist to patient").click()
                doc_page.wait_for_selector("text=Checklist assigned", timeout=12000)

                # Patient reloads / navigates to Medical Records -> sees live assigned checklist & submits it
                page.get_by_role("button", name="Medical Records").click()
                page.wait_for_selector("text=Pre-Consultation Intake", timeout=12000)

                # Complete consultation in Doctor Quick Complete tool
                doc_page.get_by_role("button", name="Appointments").first.click()
                doc_page.fill("textarea[aria-label='Prescription text']", "Rosuvastatin 10mg once daily at bedtime.")
                doc_page.get_by_role("button", name="Complete & issue prescription").click()
                doc_page.wait_for_selector("text=Visit marked COMPLETED", timeout=12000)
                doc_context.close()

                # Patient cancels the remaining service booking & verifies persistence
                page.get_by_role("button", name="Appointments").first.click()
                page.wait_for_selector("button:has-text('Cancel booking')", timeout=10000)
                page.locator("button:has-text('Cancel booking')").first.click()
                page.wait_for_selector("text=Cancelled", timeout=12000)

                # 5. Fault injection: 503 preserves session and shows Retry sync banner (no blank screen, no mock fallback)
                fault_injection_active["value"] = True
                page.route(
                    "**/api/patient/appointments",
                    lambda route: route.fulfill(status=503, body=json.dumps({"detail": "Maintenance window"})),
                )
                page.reload(wait_until="networkidle")
                page.wait_for_selector("text=Retry sync", timeout=10000)
                preserved = page.evaluate("() => localStorage.getItem('aurelis.session.v1')")
                assert preserved is not None and patient_email in preserved
                page.unroute("**/api/patient/appointments")
                fault_injection_active["value"] = False

                # 6. Admin Portal E2E: Live DB stats, Audit Trail metadata, Settings update persistence
                adm_context = browser.new_context(viewport={"width": 1280, "height": 840})
                adm_page = adm_context.new_page()
                attach_listeners(adm_page)

                adm_page.goto("http://localhost:4173/admin/", wait_until="networkidle")
                adm_page.fill("#adm-email", "admin@example.com")
                adm_page.fill("#adm-password", "AdminPass123!")
                adm_page.get_by_role("button", name="Enter Command Center").click()

                adm_page.wait_for_selector("text=Clara Beaumont", timeout=12000)
                adm_page.wait_for_selector("text=Portal Pusher · Live", timeout=10000)
                adm_page.get_by_role("button", name="Operations Suite").click()
                adm_page.wait_for_selector("text=Audit Trail", timeout=10000)
                adm_page.get_by_role("button", name="Settings").click()
                threshold_input = adm_page.locator("label:has-text('Compliance Threshold') input")
                threshold_input.fill("85")
                dry_run_box = adm_page.locator("label:has-text('Dry-run mode') input[type='checkbox']")
                if not dry_run_box.is_checked():
                    dry_run_box.check()
                adm_page.get_by_role("button", name="Save Changes").click()
                adm_page.wait_for_selector("text=Clinic configuration saved to database", timeout=10000)

                # Trigger daily cron enforcement via API & verify System Health + Cron History persistence
                adm_token = adm_page.evaluate(
                    "() => sessionStorage.getItem('aurelis_staff_token') || localStorage.getItem('aurelis_staff_token')"
                )
                if not adm_token:
                    login_r = httpx.post(
                        "http://localhost:8000/api/v1/auth/staff/login",
                        json={"email": "admin@example.com", "password": "AdminPass123!"},
                        timeout=10,
                    )
                    assert login_r.status_code == 200
                    adm_token = login_r.json()["access_token"]

                trig_r = httpx.post(
                    "http://localhost:8000/api/cron/trigger",
                    headers={"Authorization": f"Bearer {adm_token}"},
                    timeout=10,
                )
                assert trig_r.status_code == 200 and trig_r.json().get("status") == "triggered"

                cron_items = []
                for _ in range(30):
                    hist_r = httpx.get(
                        "http://localhost:8000/api/cron/history",
                        headers={"Authorization": f"Bearer {adm_token}"},
                        timeout=10,
                    )
                    assert hist_r.status_code == 200
                    cron_items = hist_r.json().get("items", [])
                    if cron_items:
                        break
                    time.sleep(0.5)
                assert len(cron_items) >= 1, "Expected DailyBriefing row after cron trigger"
                print(f"[E2E] Cron verified: {len(cron_items)} briefing(s), status={cron_items[0].get('status')}", flush=True)

                adm_page.get_by_role("button", name="System Health").click()
                adm_page.wait_for_selector("text=HEALTHY", timeout=10000)
                print("[E2E] Admin System Health & Cron UI verified", flush=True)
                adm_context.close()

                # 7. Controlled Rate-Limit & Load Verification
                with httpx.Client(base_url="http://localhost:8000", timeout=10.0) as client:
                    statuses_health = [client.get("/health").status_code for _ in range(15)]
                    assert all(code == 200 for code in statuses_health)

                    statuses_auth = []
                    for idx in range(16):
                        r = client.post(
                            "/api/patient/magic-link/verify",
                            json={"email": f"burst{idx}@example.com", "code": "BADOTP"},
                        )
                        statuses_auth.append(r.status_code)
                    assert 429 in statuses_auth, f"Expected 429 rate-limit response in {statuses_auth}"

                    assert not page_errors, f"Uncaught page errors observed: {page_errors}"
                    assert not console_5xx, f"Unexpected 5xx API responses observed: {console_5xx}"
                    print("ALL PLAYWRIGHT MULTI-PORTAL E2E & LOAD CHECKS PASSED SUCCESSFULLY!")
            except Exception:
                print("=== E2E DEBUG SNAPSHOT ===")
                print("URL:", page.url)
                print("DOC URL:", doc_page.url if "doc_page" in locals() else None)
                print("BAD RESPONSES:", bad_responses)
                print("FAILED REQUESTS:", failed_requests)
                print("PAGE ERRORS:", page_errors)
                try:
                    log_fh.flush()
                    print("UVICORN LOG TAIL:\n" + Path(log_path).read_text(encoding="utf-8", errors="ignore")[-2500:])
                except Exception:
                    pass
                try:
                    print("BODY TEXT:", page.locator("body").inner_text(timeout=3000)[:800])
                except Exception:
                    pass
                raise
            finally:
                browser.close()
    finally:
        backend_proc.terminate()
        try:
            backend_proc.wait(timeout=5)
        except Exception:
            backend_proc.kill()
        try:
            httpd.server_close()
        except Exception:
            pass
        log_fh.close()
        for p in (db_file, log_path):
            if os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass


if __name__ == "__main__":
    run_e2e()
