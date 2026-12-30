"""Single-service transitions. Caller serializes each transition and commits its audit together."""
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from models import Appointment, AppointmentStatus, ServiceRecord, ServiceRecordStatus, TimeSlot, generate_ref_code
from services import scheduling
from . import hospital
from .schema import Case, Event, Leave, Staff, now

# Synthetic owner and timing defaults. An urgent handoff is due immediately.
RESPONSIBILITY = {
    "book": ("schedule", 30), "waitlist": ("schedule", 240), "move": ("schedule", 15),
    "check_in": ("desk", 15), "interpreter": ("desk", 15), "care": ("doctor", 30),
    "identity": ("lead", 15), "consent": ("lead", 15), "follow_up": ("nurse", 30),
    "urgent": ("nurse", 0), "review_access": ("audit", 15),
}
PERMISSIONS = {
    "waitlist": {"reception", "scheduling"}, "book": {"scheduling"}, "move": {"scheduling"},
    "verify": {"operations"}, "consent_verified": {"operations"},
    "withdraw": {"reception", "operations", "nursing"}, "interpreter_ready": {"reception"},
    "check_in": {"reception"}, "no_show": {"reception"}, "finish": {"clinician"},
    "escalate": {"reception", "scheduling", "nursing", "clinician", "operations"},
    "acknowledge": {"nursing"}, "review": {"auditor"}, "followed_up": {"nursing"},
    "cancel": {"scheduling"}, "flag_identity": {"reception", "scheduling", "nursing"},
}


def require(condition, detail="This action is not available for the current case"):
    if not condition:
        raise HTTPException(409, detail)


def authorize(condition):
    if not condition:
        raise HTTPException(403, "This role cannot perform that action")


async def assign(db, case, task, due=None):
    if task in case.tasks:
        return
    alias, minutes = RESPONSIBILITY[task]
    owner = await db.get(Staff, alias)
    if not owner or not owner.enabled:
        alias = "lead"
    case.tasks = {**case.tasks, task: {"owner": alias,
                                      "due": (due or now()+timedelta(minutes=minutes)).isoformat()}}


def clear(case, *tasks):
    case.tasks = {k: v for k, v in case.tasks.items() if k not in tasks}


def unobstructed(case):
    require(not {"identity", "consent", "urgent"}.intersection(case.tasks),
            "Resolve identity, consent and urgent holds first")


def record(db, actor, action, case=None, payload=None):
    event = Event(id=uuid4(), actor=actor.alias, action=action, case_id=case.id if case else None, payload=payload)
    db.add(event)
    return event


async def open_case(db, lab, actor, data, seal):
    authorize(actor.role == "reception")
    valid = hospital.verified(data.patient, data.proxy)
    identity = {"subject": data.patient, "proxy": data.proxy}
    case = Case(id=uuid4(), service=lab.service, channel=data.channel, tasks={},
                identity=seal(identity), patient=lab.people.get(data.patient) if valid else None)
    db.add(case)
    await assign(db, case, "book")
    if not valid:
        await assign(db, case, "identity")
    if not data.consent:
        await assign(db, case, "consent")
    if data.interpreter:
        await assign(db, case, "interpreter")
    if data.urgent:
        await assign(db, case, "urgent")
    record(db, actor, "opened", case)
    return case


async def reserve(db, lab, case, slot_id, appointment):
    require(slot_id and case.patient, "Verified identity and a published slot are required")
    slot = await db.get(TimeSlot, slot_id)
    require(slot and slot.doctor_id == lab.doctor, "Slot outside the qualified service")
    require(not await db.get(Leave, (lab.doctor, slot.date)), "Provider on leave")
    svc = await scheduling.service_for(db, lab.service, lock=True)
    claimed, end = await scheduling.claim(db, case.patient, slot.date, slot.start_time, lab.doctor,
                                          svc, slot.id, exclude=case.appointment)
    start = scheduling.clinic_time(slot.date, slot.start_time)
    if appointment:
        await scheduling.release(db, appointment)
        rec = await db.scalar(select(ServiceRecord).filter_by(appointment_id=appointment.id))
    else:
        appointment = Appointment(id=uuid4(), patient_id=case.patient, doctor_id=lab.doctor,
                                  clinical_service_id=lab.service, service_type="service",
                                  calendly_event_uuid="portal-" + str(uuid4()), ref_code=generate_ref_code(),
                                  resource_key=scheduling.resource(svc))
        db.add(appointment)
        case.appointment = appointment.id
        rec = ServiceRecord(appointment_id=appointment.id, clinical_service_id=lab.service,
                            patient_id=case.patient, doctor_id=lab.doctor, service_name=svc.name,
                            department=svc.department, status=ServiceRecordStatus.BOOKED)
    appointment.scheduled_at, appointment.ends_at, appointment.time_slot_id = start, end, claimed.id
    rec.booking_date, rec.time_slot = slot.date, slot.start_time.strftime("%H:%M")
    await db.flush()
    db.add(rec)
    clear(case, "book", "waitlist", "move", "check_in")
    await assign(db, case, "check_in", start)
    case.state = "booked"
    return appointment


async def transition(db, lab, actor, session, case, data, seal, unseal):
    action = data.action
    if action == "emergency":
        authorize(actor.alias == "cover" and data.reason == "urgent_cover")
        require(case.state not in {"completed", "cancelled", "no_show"})
        require("review_access" not in case.tasks, "Prior access needs independent review")
        session.emergency_case = case.id
        session.emergency_until = now() + timedelta(minutes=5)
        await assign(db, case, "review_access")
        return record(db, actor, "emergency_urgent_cover", case)
    authorize(actor.alias != "cover" and actor.role in PERMISSIONS.get(action, set()))
    identity = unseal(case.identity) if action in {"verify", "withdraw", "consent_verified", "book", "move", "finish", "check_in", "no_show", "cancel"} else None
    apt = await db.get(Appointment, case.appointment, with_for_update=True) if case.appointment else None
    payload = None
    if action in {"book","move","check_in","finish","no_show"}:
        unobstructed(case)
    if action in {"verify", "consent_verified", "withdraw", "flag_identity", "escalate", "interpreter_ready"}:
        require(case.state in {"waiting", "waitlist", "booked", "checked_in"})
    if action == "verify":
        require("identity" in case.tasks)
        require(hospital.verified(data.patient, data.proxy), "Unresolved MPI or representative authority")
        require(not apt or apt.patient_id == lab.people[data.patient],
                "Never transfer a booked visit. Reconcile and cancel before correcting the identity.")
        if identity["subject"] != data.patient or identity["proxy"] != data.proxy:
            await assign(db, case, "consent")
        case.patient = lab.people[data.patient]
        case.identity = seal({"subject":data.patient, "proxy":data.proxy})
        clear(case, "identity")
    elif action == "flag_identity":
        await assign(db, case, "identity")
    elif action == "withdraw":
        await assign(db, case, "consent")
        if case.patient:
            payload = seal(hospital.consent(identity["subject"], False))
    elif action == "consent_verified":
        require("consent" in case.tasks and "identity" not in case.tasks)
        clear(case, "consent")
        payload = seal(hospital.consent(identity["subject"], True))
    elif action == "waitlist":
        require(case.state == "waiting")
        unobstructed(case)
        case.state = "waitlist"
        clear(case, "book")
        await assign(db, case, "waitlist")
    elif action in {"book", "move"}:
        require(case.state in ({"waiting","waitlist"} if action == "book" else {"booked"}))
        apt = await reserve(db, lab, case, data.slot, apt)
    elif action == "interpreter_ready":
        require("interpreter" in case.tasks)
        clear(case, "interpreter")
    elif action in {"check_in", "no_show"}:
        require(case.state == "booked" and "move" not in case.tasks)
        require("interpreter" not in case.tasks, "Confirm the interpreter first")
        start = scheduling.utc(apt.scheduled_at)
        if action == "no_show":
            require(now() >= start+timedelta(minutes=15), "The arrival grace period is still open")
            case.state = "no_show"
            await assign(db, case, "follow_up")
        else:
            require(start - timedelta(minutes=30) <= now() < scheduling.utc(apt.ends_at),
                    "Check-in opens 30 minutes before the visit and closes at the end")
            case.state = "checked_in"
            await assign(db, case, "care")
        clear(case, "check_in")
    elif action == "followed_up":
        require("follow_up" in case.tasks)
        clear(case, "follow_up")
    elif action == "finish":
        require(case.state == "checked_in")
        case.state = "completed"
        apt.status = AppointmentStatus.COMPLETED
        rec = await db.scalar(select(ServiceRecord).filter_by(appointment_id=apt.id))
        rec.status = ServiceRecordStatus.PENDING_RESULTS
        clear(case, "care")
    elif action == "cancel":
        require(case.state in {"waiting","waitlist","booked"} and "urgent" not in case.tasks)
        if apt:
            await scheduling.cancel(db, apt, scheduling.ActorType.ADMIN, actor.alias, external=True)
        case.state = "cancelled"
        clear(case, *[t for t in case.tasks if t != "review_access"])
    elif action == "escalate":
        await assign(db, case, "urgent")
    else:
        task = {"review":"review_access", "acknowledge":"urgent"}[action]
        require(task in case.tasks)
        clear(case, task)
    if apt and action in {"book","move","finish","check_in","no_show","cancel"}:
        payload = seal(hospital.appointment_resource(apt, identity["subject"], case.state))
    return record(db, actor, action, case, payload)
