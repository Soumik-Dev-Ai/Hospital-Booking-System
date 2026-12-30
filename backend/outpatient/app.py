"""Standalone loopback lab. Deliberately never mounted on the deployed portal."""
import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, Request, Response, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from core.config import settings
from models import Appointment, ClinicalService
from services.scheduling import availability, utc
from . import identity, rollout
from .operations import open_case, transition, authorize, require, assign, record
from .schema import Case, Leave, Session, Event, now

ORIGIN = "https://127.0.0.1:8443"
STATIC = Path(__file__).parent / "static"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Start(Input):
    alias: str = Field(pattern=r"^[a-z]{1,16}$")


class Verify(Input):
    code: str = Field(pattern=r"^[0-9]{6}$")


class NewCase(Input):
    patient: Literal["P100","P200","P300","DUP","UNKNOWN"]
    channel: Literal["phone","desk","walk_in"]
    proxy: Literal["G200","C100","OTHER"] | None = None
    consent: bool = False
    interpreter: bool = False
    urgent: bool = False


class Action(Input):
    action: str = Field(max_length=24)
    slot: UUID | None = None
    patient: Literal["P100","P200","P300"] | None = None
    proxy: Literal["G200","C100","OTHER"] | None = None
    reason: Literal["urgent_cover"] | None = None


class Absence(Input):
    day: date


def create_app(factory, lab, issuer, key):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    cipher = Fernet(key)
    lock = asyncio.Lock()

    def seal(payload):
        return cipher.encrypt(json.dumps(payload).encode()).decode()

    def unseal(payload):
        return json.loads(cipher.decrypt(payload.encode()))

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if (request.url.scheme != "https" or request.headers.get("host") != "127.0.0.1:8443"
                or request.client.host != "127.0.0.1"):
            return Response(status_code=403)
        if request.method != "GET" and (request.headers.get("origin") != ORIGIN
                                       or request.headers.get("x-desk") != "1"):
            return Response(status_code=403)
        response = await call_next(request)
        response.headers.update({"Cache-Control":"no-store", "Referrer-Policy":"no-referrer",
            "X-Frame-Options":"DENY", "X-Content-Type-Options":"nosniff",
            "Content-Security-Policy":"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"})
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail":"Only the listed synthetic options are accepted"}, status_code=422)

    @app.exception_handler(IntegrityError)
    async def conflict(request, exc):
        return JSONResponse({"detail":"Schedule changed. Refresh and retry."}, status_code=409)

    async def database():
        # One local workstation process. Also serialize writes for SQLite, which lacks row locks.
        async with lock, factory() as db:
            yield db

    @app.get("/")
    async def desk():
        return FileResponse(STATIC/"index.html")

    @app.get("/desk.js")
    async def javascript():
        return FileResponse(STATIC/"desk.js", media_type="text/javascript")

    @app.get("/desk.css")
    async def stylesheet():
        return FileResponse(STATIC/"desk.css", media_type="text/css")

    @app.post("/api/session/start")
    async def start(data: Start, response: Response, db=Depends(database)):
        await identity.staff(db, data.alias)
        challenge = issuer.start(data.alias)
        response.set_cookie(identity.CHALLENGE, challenge, secure=True, httponly=True,
                            samesite="strict", max_age=90)
        return {"expires_in":90}

    @app.post("/api/session/verify")
    async def verify(data: Verify, request: Request, response: Response, db=Depends(database)):
        return await identity.sign_in(db, issuer, request, response, data.code)

    @app.post("/api/session/logout")
    async def logout(request: Request, response: Response, db=Depends(database)):
        session = await db.get(Session, identity.digest(request.cookies.get(identity.COOKIE,"")))
        if session:
            db.add(Event(actor=session.alias, action="signed_out"))
            await db.delete(session)
            await db.commit()
        for name in (identity.COOKIE, identity.CHALLENGE):
            response.delete_cookie(name, secure=True, httponly=True, samesite="strict")
        return {"locked":True}

    @app.get("/api/desk")
    async def worklist(request: Request, db=Depends(database)):
        actor, session = await identity.current(db, request)
        today = datetime.now(ZoneInfo(settings.clinic_timezone)).date()
        run = await rollout.inspect(db, lab, actor, unseal)
        panel = await rollout.panel(db, run, actor) if run else None
        slots = []
        absent = set((await db.scalars(select(Leave.day).filter_by(doctor=lab.doctor))).all())
        if actor.role == "scheduling" and (not run or (run.mode == "shadow" and panel["staffed"])):
            for offset in range(5):
                day = today + timedelta(days=offset)
                if day in absent:
                    continue
                for slot in await availability(db, day, lab.doctor, lab.service):
                    slots.append({"id":slot.id, "time":slot.start_time.strftime("%H:%M"), "day":day})
        cases = []
        query = select(Case, Appointment).outerjoin(Appointment, Case.appointment == Appointment.id
            ).where(Case.service == lab.service).order_by(Case.opened)
        if actor.alias == "cover":
            if not session.emergency_until or utc(session.emergency_until) <= now():
                query = query.where(False)
            else:
                query = query.where(Case.id == session.emergency_case)
        for case, visit in (await db.execute(query)).all():
            tasks = case.tasks
            if actor.role == "auditor":
                tasks = {k:v for k,v in tasks.items() if k == "review_access"}
                if not tasks:
                    continue
            entry = {"id":case.id, "channel":case.channel, "state":case.state, "tasks":tasks}
            if actor.role in {"operations","reception","nursing","clinician"}:
                try:
                    entry["patient"] = unseal(case.identity)["subject"]
                except (InvalidToken, ValueError, KeyError):
                    entry["patient"] = "Identity unavailable"
            if visit and actor.role != "auditor":
                entry["start"] = utc(visit.scheduled_at)
            cases.append(entry)
        record(db, actor, "read_worklist")
        await db.commit()
        return {"rollout":panel, "alias":actor.alias, "role":actor.role, "cases":cases, "slots":slots,
                "zone":settings.clinic_timezone, "today":today, "leave":sorted(absent),
                "expires": min(utc(session.emergency_until) if session.emergency_until else
                               utc(session.last_seen) + timedelta(seconds=identity.IDLE),
                               utc(session.created) + timedelta(seconds=identity.MAX_AGE))}

    if lab.rollout:
        @app.post("/api/rollout")
        async def exercise(data: rollout.Command, request: Request, db=Depends(database)):
            actor, session = await identity.current(db, request)
            run = await rollout.inspect(db, lab, actor, unseal)
            await rollout.control(db, lab, run, actor, session, data, request, seal, unseal)
            await db.commit()
            return {"mode":run.mode}

    @app.post("/api/cases", status_code=201)
    async def create(data: NewCase, request: Request, db=Depends(database)):
        actor, _ = await identity.current(db, request)
        run = await rollout.inspect(db, lab, actor, unseal)
        await rollout.guard(db, run, request, "opened")
        case = await open_case(db, lab, actor, data, seal)
        if run:
            await rollout.expected_change(db, run, case, "opened")
            await rollout.compare(db, lab, run, actor, unseal, case)
        await db.commit()
        return {"id":case.id}

    @app.post("/api/cases/{case_id}/action")
    async def change(case_id: UUID, data: Action, request: Request, db=Depends(database)):
        actor, session = await identity.current(db, request)
        run = await rollout.inspect(db, lab, actor, unseal)
        case = await db.scalar(select(Case).filter_by(id=case_id, service=lab.service).with_for_update())
        if not case:
            raise HTTPException(404, "Case unavailable")
        await rollout.guard(db, run, request, data.action)
        event = await transition(db, lab, actor, session, case, data, seal, unseal)
        if run:
            await rollout.expected_change(db, run, case, data.action, data.slot, event)
            if run.mode == "shadow":
                await rollout.compare(db, lab, run, actor, unseal, case, event)
            else:
                run.version += 1
                run.reviewed = False
        await db.commit()
        return {"state":case.state}

    @app.post("/api/leave")
    async def absence(data: Absence, request: Request, db=Depends(database)):
        actor, _ = await identity.current(db, request)
        authorize(actor.role == "scheduling")
        run = await rollout.inspect(db, lab, actor, unseal)
        await rollout.guard(db, run, request, "leave")
        first = datetime.now(ZoneInfo(settings.clinic_timezone)).date()
        require(first <= data.day < first+timedelta(days=5), "Select a published day")
        await db.scalar(select(ClinicalService.id).where(ClinicalService.id == lab.service).with_for_update())
        require(not await db.get(Leave, (lab.doctor, data.day)), "Already marked on leave")
        db.add(Leave(doctor=lab.doctor, day=data.day))
        for case, visit in (await db.execute(select(Case, Appointment).join(
                Appointment, Case.appointment == Appointment.id).where(
                    Case.service == lab.service, Appointment.doctor_id == lab.doctor,
                    Case.state == "booked"))).all():
            if utc(visit.scheduled_at).astimezone(ZoneInfo(settings.clinic_timezone)).date() == data.day:
                await assign(db, case, "move")
                record(db, actor, "rebooking_needed", case)
        record(db, actor, "leave_marked")
        if run:
            run.leave = [*run.leave, data.day.isoformat()]
            await rollout.compare(db, lab, run, actor, unseal)
        await db.commit()
        return {"day":data.day}

    @app.post("/api/staff/{alias}/disable")
    async def disable(alias: str, request: Request, db=Depends(database)):
        actor, _ = await identity.current(db, request)
        authorize(actor.role == "operations" and alias != actor.alias)
        target = await identity.staff(db, alias)
        target.enabled = False
        await db.execute(delete(Session).where(Session.alias == alias))
        for case in (await db.scalars(select(Case).filter_by(service=lab.service))).all():
            if any(t["owner"] == alias for t in case.tasks.values()):
                case.tasks = {k:{**t, "owner":"lead"} if t["owner"] == alias else t
                              for k,t in case.tasks.items()}
                record(db, actor, "owner_offboarded", case)
        record(db, actor, "disabled_"+target.alias)
        if lab.rollout:
            await rollout.inspect(db, lab, actor, unseal)
        await db.commit()
        return {"disabled":alias}

    @app.get("/api/audit")
    async def audit(request: Request, db=Depends(database)):
        actor, _ = await identity.current(db, request)
        authorize(actor.role == "auditor")
        rows = await db.scalars(select(Event).order_by(Event.at.desc()).limit(100))
        items = [{"actor":e.actor, "action":e.action, "at":utc(e.at), "case":e.case_id} for e in rows]
        record(db, actor, "read_audit")
        await db.commit()
        return items

    return app
