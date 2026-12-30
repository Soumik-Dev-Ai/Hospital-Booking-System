"""Phase 4 shadow exercise. No transport, live approval, promotion or second service."""

from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace
from typing import Literal
from uuid import UUID

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import select

from models import Appointment, AppointmentStatus, ServiceRecord, ServiceRecordStatus, TimeSlot
from services.scheduling import clinic_time, utc
from .fixtures import FACILITY, TEAM
from .operations import authorize, record, require, transition
from .schema import Case, Event, Leave, Rollout, Staff, now

GATES = {
    "booking": "audit",
    "worklists": "schedule",
    "performance": "lead",
    "continuity": "lead",
    "clinical": "doctor",
}
VISITS = {
    "book": "booked",
    "move": "booked",
    "check_in": "checked_in",
    "no_show": "no_show",
    "finish": "completed",
    "cancel": "cancelled",
}
SAFETY = {"emergency", "review", "escalate", "acknowledge", "withdraw", "flag_identity", "followed_up"}


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "staff",
        "stop",
        "drill",
        "takeover",
        "register_cancel",
        "reconcile",
        "review",
        "resume",
        "close",
        "attest",
    ]
    fault: (
        Literal[
            "missing", "duplicate", "wrong_patient", "incorrect_cancellation", "delivery_lost", "wrong_slot"
        ]
        | None
    ) = None
    case: UUID | None = None
    gate: Literal["booking", "worklists", "performance", "continuity", "clinical"] | None = None

    @model_validator(mode="after")
    def check_arguments(self):
        if (
            (self.action == "drill") != bool(self.fault)
            or (self.action == "attest") != bool(self.gate)
            or (self.action in ("register_cancel", "reconcile")) != bool(self.case)
        ):
            raise ValueError("Invalid exercise action")
        return self


async def staffed(db, run):
    operator = await db.get(Staff, "schedule")
    return bool(
        operator
        and operator.enabled
        and operator.role == "scheduling"
        and operator.facility == FACILITY
        and operator.team == TEAM
        and run.staff_until
        and utc(run.staff_until) > now()
    )


async def panel(db, run, actor):
    active = await staffed(db, run)
    result = dict(
        mode=run.mode,
        version=run.version,
        cycle=run.cycle,
        staffed=active,
        staff_until=run.staff_until and utc(run.staff_until),
        reason=run.reason,
        independent=False,
        expansion=False,
        pending=len(run.pending),
        compared=run.compared,
        reviewed=run.reviewed,
        gates=run.gates,
        review_ready=run.mode == "closed" and set(run.gates) == set(GATES),
    )
    if actor.alias == "schedule" and run.mode == "fallback":
        result["previous"] = [
            {"case": key, "start": row["start"], "state": row["state"], "pending": key in run.pending}
            for key, row in sorted(run.register.items(), key=lambda item: item[1].get("start", ""))
            if row["visit"] and row["state"] in ("booked", "checked_in")
        ]
    return result


def receipt_entry(event):
    digest = sha256(event.payload.encode()).hexdigest() if event.payload else None
    return [str(event.case_id), event.action, digest]


def check_handoff(lab, run, case, event, unseal):
    """Independently check the actual message before accepting a simulated receipt."""
    if not event or not event.payload:
        return None
    try:
        payload = unseal(event.payload)
        subject = "Patient/" + unseal(case.identity)["subject"]
        if event.action in ("withdraw", "consent_verified"):
            if payload["patient"]["reference"] != subject:
                return "wrong_patient"
            return (
                None
                if payload["status"] == ("inactive" if event.action == "withdraw" else "active")
                else "delivery_lost"
            )
        ref = run.register[str(case.id)]
        people = [p["actor"]["reference"] for p in payload["participant"]]
        if people != [subject, "Practitioner/" + str(lab.doctor)]:
            return "wrong_patient"
        if payload["resourceType"] != "Appointment" or payload["id"] != ref["visit"]:
            return "delivery_lost"
        if (payload["start"], payload["end"]) != (ref["start"], ref["end"]):
            return "wrong_slot"
        status = {
            "booked": "booked",
            "checked_in": "checked-in",
            "no_show": "noshow",
            "completed": "fulfilled",
            "cancelled": "cancelled",
        }[ref["state"]]
        if payload["status"] != status:
            return (
                "incorrect_cancellation" if "cancelled" in (status, payload["status"]) else "status_mismatch"
            )
    except (InvalidToken, ValueError, KeyError, TypeError):
        return "delivery_lost"
    return None


async def expected_change(db, run, case, action, slot_id=None, receipt=None):
    # Build the previous desk's schedule from the request and published slot, never
    # by copying the resulting appointment's patient, time or lifecycle status.
    key = str(case.id)
    if action == "opened":
        row = {"patient": str(case.patient), "state": "waiting", "visit": None}
    else:
        if key not in run.register and action in SAFETY:
            return
        row = dict(run.register[key])
    if action == "verify":
        row["patient"] = str(case.patient)
    if action == "waitlist":
        row["state"] = "waitlist"
    if action in VISITS:
        row["state"] = VISITS[action]
    if action in ("book", "move"):
        slot = await db.get(TimeSlot, slot_id)
        row.update(
            slot=str(slot.id),
            start=clinic_time(slot.date, slot.start_time).isoformat(),
            end=clinic_time(slot.date, slot.end_time).isoformat(),
        )
        if action == "book":
            row["visit"] = str(case.appointment)
    run.register = {**run.register, key: row}
    if receipt and (
        (action in VISITS and row["visit"])
        or receipt.payload
        or (action in ("withdraw", "consent_verified") and case.patient)
    ):
        run.receipts = {**run.receipts, str(receipt.id): receipt_entry(receipt)}
    if action == "finish":
        run.completed += 1


async def mismatch(db, lab, run, unseal, fault=None):
    """Compare both directions, including orphaned reservations and past acknowledgements."""
    await db.flush()
    cases = {str(c.id): c for c in await db.scalars(select(Case).filter_by(service=lab.service))}
    visit_rows = await db.execute(
        select(
            Appointment.id,
            Appointment.patient_id,
            Appointment.doctor_id,
            Appointment.clinical_service_id,
            Appointment.time_slot_id,
            Appointment.status,
            Appointment.scheduled_at,
            Appointment.ends_at,
        ).where((Appointment.clinical_service_id == lab.service) | (Appointment.doctor_id == lab.doctor))
    )
    visits = [SimpleNamespace(**v) for v in visit_rows.mappings()]
    slots = {str(s.id): s for s in await db.scalars(select(TimeSlot).filter_by(doctor_id=lab.doctor))}
    records = list(await db.scalars(select(ServiceRecord).filter_by(clinical_service_id=lab.service)))
    days = {d.isoformat() for d in await db.scalars(select(Leave.day).filter_by(doctor=lab.doctor))}
    if days != set(run.leave):
        return "wrong_slot"
    if cases.keys() != run.register.keys():
        return "missing" if run.register.keys() - cases.keys() else "unexpected"
    active = next((r for r in run.register.values() if r["state"] == "booked"), None)
    # Exercise the same detector with a perturbed observation. No source row is changed.
    if fault:
        require(active, "Book a synthetic visit before injecting a discrepancy")
        target = next(v for v in visits if str(v.id) == active["visit"])
        if fault == "missing":
            visits.remove(target)
        elif fault == "duplicate":
            visits.append(target)
        elif fault == "wrong_patient":
            target.patient_id = next(p for p in lab.people.values() if p != target.patient_id)
        elif fault == "wrong_slot":
            target.time_slot_id = None
        elif fault == "incorrect_cancellation":
            target.status = AppointmentStatus.CANCELLED_BY_STAFF
    by_id = {str(v.id): v for v in visits}
    by_visit = {str(r.appointment_id): r for r in records}
    expected = {r["visit"] for r in run.register.values() if r["visit"]}
    if len(by_id) != len(visits) or len(by_visit) != len(records):
        return "duplicate"
    claimed = [v.time_slot_id for v in visits if v.time_slot_id]
    if len(claimed) != len(set(claimed)):
        return "duplicate"
    if expected - by_id.keys() or expected - by_visit.keys():
        return "missing"
    if expected != by_id.keys() or expected != by_visit.keys():
        return "unexpected"
    occupied = set()
    for key, ref in run.register.items():
        case = cases[key]
        if (str(case.appointment) if case.appointment else None) != ref["visit"]:
            return "missing"
        if str(case.patient) != ref["patient"]:
            return "wrong_patient"
        if case.patient:
            try:
                subject = unseal(case.identity)["subject"]
            except (InvalidToken, KeyError, ValueError):
                return "wrong_patient"
            if lab.people.get(subject) != case.patient:
                return "wrong_patient"
        if case.state != ref["state"]:
            return (
                "incorrect_cancellation" if "cancelled" in (case.state, ref["state"]) else "status_mismatch"
            )
        if not ref["visit"]:
            continue
        visit, rec = by_id[ref["visit"]], by_visit[ref["visit"]]
        if visit.patient_id != case.patient or rec.patient_id != case.patient:
            return "wrong_patient"
        if (
            visit.clinical_service_id != lab.service
            or visit.doctor_id != lab.doctor
            or rec.doctor_id != lab.doctor
        ):
            return "wrong_service"
        cancelled = case.state == "cancelled"
        if (visit.status == AppointmentStatus.CANCELLED_BY_STAFF) != cancelled or (
            rec.status == ServiceRecordStatus.CANCELLED
        ) != cancelled:
            return "incorrect_cancellation"
        if not cancelled:
            finished = case.state == "completed"
            status = AppointmentStatus.COMPLETED if finished else AppointmentStatus.PENDING_INTAKE
            service_status = ServiceRecordStatus.PENDING_RESULTS if finished else ServiceRecordStatus.BOOKED
            if visit.status != status or rec.status != service_status:
                return "status_mismatch"
            if ref["slot"] in occupied:
                return "duplicate"
            occupied.add(ref["slot"])
        slot = slots.get(ref["slot"])
        if (
            not slot
            or visit.time_slot_id != (None if cancelled else slot.id)
            or utc(visit.scheduled_at).isoformat() != ref["start"]
            or not visit.ends_at
            or utc(visit.ends_at).isoformat() != ref["end"]
            or clinic_time(slot.date, slot.start_time).isoformat() != ref["start"]
            or clinic_time(slot.date, slot.end_time).isoformat() != ref["end"]
            or rec.booking_date != slot.date
            or rec.time_slot != slot.start_time.strftime("%H:%M")
        ):
            return "wrong_slot"
    if occupied != {key for key, s in slots.items() if s.is_booked}:
        return "wrong_slot"
    receipts = {
        str(e.id): receipt_entry(e)
        for e in await db.scalars(
            select(Event)
            .join(Case, Case.id == Event.case_id)
            .where(Case.service == lab.service, Event.payload.is_not(None))
        )
    }
    if fault == "delivery_lost":
        receipts.clear()
    if receipts != run.receipts:
        return "delivery_lost"
    return None


def halt(db, run, actor, reason):
    run.mode = "stopped"
    run.reason = reason
    run.reviewed = False
    run.gates = {}
    run.version += 1
    record(db, actor, "stop_" + reason)


async def inspect(db, lab, actor, unseal):
    if not lab.rollout:
        return None
    run = await db.get(Rollout, lab.service, with_for_update=True)
    if run is None:
        raise HTTPException(503, "Rollout register unavailable. Use the fallback desk.")
    if run.mode not in ("shadow", "closed", "stopped", "fallback"):
        raise HTTPException(503, "Unknown exercise state. Use the fallback desk.")
    if run.mode != "stopped":
        reason = await mismatch(db, lab, run, unseal)
        if run.staff_until and not await staffed(db, run):
            reason = "fallback_unavailable"
        if reason and (reason == "fallback_unavailable" or run.mode != "fallback" or run.reviewed):
            halt(db, run, actor, reason)
            await db.commit()  # Preserve a stop even when the attempted write is rejected.
    return run


def fresh(request, run):
    require(request.headers.get("X-Rollout-Version") == str(run.version), "Schedule changed. Refresh first.")


async def guard(db, run, request, action):
    if not run or action in SAFETY:
        return
    fresh(request, run)
    require(run.mode == "shadow", "Shadow scheduling is paused. Use the fallback desk.")
    if action in VISITS or action == "leave":
        require(await staffed(db, run), "Scheduling must confirm fallback coverage first")


async def compare(db, lab, run, actor, unseal, case=None, event=None):
    reason = check_handoff(lab, run, case, event, unseal) or await mismatch(db, lab, run, unseal)
    if reason:
        # Never keep a partially applied schedule change. Persist the stop separately.
        alias = actor.alias
        await db.rollback()
        restored = await db.get(Rollout, lab.service, with_for_update=True)
        halt(db, restored, await db.get(Staff, alias), reason)
        await db.commit()
        raise HTTPException(409, "Reconciliation failed. Scheduling stopped.")
    run.compared += 1
    run.version += 1
    run.reviewed = False
    record(db, actor, "schedule_compared", case)


async def control(db, lab, run, actor, session, command, request, seal, unseal):
    action = command.action
    who = {
        "staff": "schedule",
        "drill": "lead",
        "takeover": "schedule",
        "register_cancel": "schedule",
        "reconcile": "schedule",
        "review": "audit",
        "resume": "lead",
        "close": "lead",
        "attest": GATES.get(command.gate),
    }
    if action == "stop":
        authorize(actor.alias != "cover")
        require(run.mode != "stopped")
        halt(db, run, actor, "manual")
        return
    authorize(actor.alias == who[action])
    fresh(request, run)
    if action == "staff":
        require(run.mode == "shadow" and not run.staff_until)
        run.staff_until = now() + timedelta(hours=8)
    elif action == "drill":
        require(run.mode == "shadow")
        reason = await mismatch(db, lab, run, unseal, command.fault)
        require(reason, "No discrepancy detected")
        record(db, actor, "exercise_" + command.fault)
        halt(db, run, actor, reason)
        return
    elif action == "takeover":
        require(run.mode == "stopped")
        run.mode = "fallback"
        run.staff_until = now() + timedelta(hours=8)
    elif action in ("register_cancel", "reconcile"):
        require(run.mode == "fallback" and await staffed(db, run))
        case = await db.get(Case, command.case, with_for_update=True)
        require(
            case and case.service == lab.service and case.state == "booked" and not case.tasks.get("urgent")
        )
        key = str(case.id)
        require(
            run.register.get(key, {}).get("state") == "booked", "No matching booking in the previous register"
        )
        if action == "register_cancel":
            require(key not in run.pending)
            run.pending = [*run.pending, key]
        else:
            require(key in run.pending)
            require(
                not await mismatch(db, lab, run, unseal),
                "Resolve the underlying discrepancy before applying a cancellation",
            )
            event = await transition(
                db, lab, actor, session, case, SimpleNamespace(action="cancel"), seal, unseal
            )
            await expected_change(db, run, case, "cancel", receipt=event)
            run.pending = [v for v in run.pending if v != key]
            await compare(db, lab, run, actor, unseal, case, event)
        run.reviewed = False
        record(db, actor, "fallback_" + action, case)
        run.version += 1
        return
    elif action in ("review", "resume"):
        require(run.mode == "fallback" and await staffed(db, run) and not run.pending)
        require(not await mismatch(db, lab, run, unseal), "The comparison is still unresolved")
        if action == "review":
            run.reviewed = True
        else:
            require(run.reviewed, "Independent review required")
            run.mode = "shadow"
            run.reason = None
            run.cycle += 1
            run.compared = run.completed = 0
            run.reviewed = False
            run.gates = {}
    elif action == "close":
        require(run.mode == "shadow" and await staffed(db, run) and run.completed > 0)
        cases = await db.scalars(select(Case).filter_by(service=lab.service))
        require(
            all(c.state in ("completed", "no_show", "cancelled") and not c.tasks for c in cases),
            "Complete all visits, follow-ups and handoffs first",
        )
        run.mode = "closed"
    elif action == "attest":
        require(run.mode == "closed" and command.gate not in run.gates)
        run.gates = {**run.gates, command.gate: {"actor": actor.alias, "at": now().isoformat()}}
    run.version += 1
    record(db, actor, "rollout_" + (command.gate or action))
