"""Controlled rollout runs on the loopback training desk only."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from models import Appointment, TimeSlot
from outpatient.schema import Case, Event, now
from tests.test_outpatient import act, create, training_client, login, queue


@pytest_asyncio.fixture
async def desk(tmp_path):
    async with training_client(tmp_path, rollout=True) as client:
        yield client


async def view(client):
    q = await queue(client)
    client.headers["X-Rollout-Version"] = str(q["rollout"]["version"])
    return q


async def control(client, action, expected=200, **fields):
    reply = await client.post("/api/rollout", json={"action": action, **fields})
    assert reply.status_code == expected, reply.text
    return (await view(client))["rollout"]


async def booked(client):
    await login(client)
    await view(client)
    key = await create(client)
    await login(client, "schedule")
    await view(client)
    await control(client, "staff")
    first = (await view(client))["slots"][0]
    await act(client, key, "book", slot=first["id"])
    await view(client)
    return key, first


async def test_locked_service_and_stale_writes(desk):
    assert (await desk.post("/api/rollout", json={"action": "staff"})).status_code == 401
    await login(desk)
    q = await view(desk)
    state = q["rollout"]
    assert state["mode"] == "shadow" and not state["staffed"]
    assert not state["independent"] and not state["expansion"]
    await control(desk, "staff", 403)
    key = await create(desk)
    await login(desk, "schedule")
    assert not (await view(desk))["slots"]
    await act(desk, key, "book", 409, slot=str(uuid4()))
    await control(desk, "staff")
    slot = (await view(desk))["slots"][0]
    old = desk.headers["X-Rollout-Version"]
    await act(desk, key, "book", slot=slot["id"])
    assert desk.headers["X-Rollout-Version"] == old
    await act(desk, key, "cancel", 409)
    assert (await view(desk))["cases"][0]["state"] == "booked"
    await control(desk, "promote", 422)
    await control(desk, "expand", 422)
    await control(desk, "stop", 422, service=str(uuid4()))


@pytest.mark.parametrize(
    "fault",
    ["missing", "duplicate", "wrong_patient", "incorrect_cancellation", "delivery_lost", "wrong_slot"],
)
async def test_all_stop_rules_and_rehearsed_return(desk, fault):
    key, slot = await booked(desk)
    await login(desk, "lead")
    state = await control(desk, "drill", fault=fault)
    assert state["mode"] == "stopped" and state["reason"] == fault
    await control(desk, "resume", 409)
    await login(desk, "schedule")
    assert not (await view(desk))["slots"]
    await act(desk, key, "cancel", 409)
    assert (await desk.post("/api/leave", json={"day": slot["day"]})).status_code == 409
    await control(desk, "takeover")
    await control(desk, "register_cancel", case=key)
    await login(desk, "audit")
    await control(desk, "review", 409)
    await login(desk, "schedule")
    state = await control(desk, "reconcile", case=key)
    assert state["pending"] == 0 and state["mode"] == "fallback"
    await control(desk, "reconcile", 409, case=key)
    await login(desk, "audit")
    await control(desk, "review")
    await login(desk, "lead")
    state = await control(desk, "resume")
    assert state["mode"] == "shadow" and state["cycle"] == 2 and not state["gates"]
    await login(desk, "schedule")
    assert slot["id"] in [s["id"] for s in (await view(desk))["slots"]]
    async with desk.factory() as db:
        actions = (await db.scalars(select(Event.action))).all()
        assert actions.count("cancel") == 1 and "stop_" + fault in actions


@pytest.mark.parametrize("damage", ["patient", "slot", "receipt", "missing"])
async def test_real_drift_detected_without_drill_button(desk, damage):
    key, slot = await booked(desk)
    async with desk.factory() as db:
        case = await db.get(Case, UUID(key))
        visit = await db.get(Appointment, case.appointment)
        if damage == "patient":
            visit.patient_id = desk.lab.people["P300"]
        elif damage == "slot":
            await db.execute(update(TimeSlot).where(TimeSlot.id == UUID(slot["id"])).values(is_booked=False))
        elif damage == "receipt":
            await db.execute(
                update(Event).where(Event.case_id == case.id, Event.action == "book").values(payload=None)
            )
        else:
            case.appointment = None
        await db.commit()
    await act(desk, key, "cancel", 409)
    assert (await view(desk))["rollout"]["mode"] == "stopped"
    await control(desk, "takeover")
    await login(desk, "audit")
    await control(desk, "review", 409)


async def test_full_cycle_is_evidence_only(desk, monkeypatch):
    from services.scheduling import utc

    key, first = await booked(desk)
    await login(desk, "lead")
    await control(desk, "close", 409)
    await login(desk, "schedule")
    assert (await desk.post("/api/leave", json={"day": first["day"]})).status_code == 200
    next_slot = (await view(desk))["slots"][0]
    await act(desk, key, "move", slot=next_slot["id"])
    await login(desk)
    q = await view(desk)
    from datetime import datetime

    start = utc(datetime.fromisoformat(q["cases"][0]["start"]))
    monkeypatch.setattr("outpatient.operations.now", lambda: start)
    await act(desk, key, "check_in")
    await login(desk, "doctor")
    await view(desk)
    await act(desk, key, "finish")
    await login(desk, "lead")
    await view(desk)
    state = await control(desk, "close")
    assert state["mode"] == "closed" and not state["review_ready"]
    await control(desk, "attest", 403, gate="booking")
    for gate, alias in {
        "booking": "audit",
        "worklists": "schedule",
        "performance": "lead",
        "continuity": "lead",
        "clinical": "doctor",
    }.items():
        await login(desk, alias)
        state = await control(desk, "attest", gate=gate)
    assert state["review_ready"] and not state["independent"] and not state["expansion"]
    assert state["compared"] >= 6
    await login(desk, "schedule")
    await act(desk, key, "cancel", 409)


async def test_coverage_and_urgent_handoff(desk):
    from outpatient.schema import Rollout

    key, _ = await booked(desk)
    async with desk.factory() as db:
        await db.execute(update(Rollout).values(staff_until=now() - timedelta(minutes=1)))
        await db.commit()
    assert (await view(desk))["rollout"]["reason"] == "fallback_unavailable"
    await act(desk, key, "escalate")
    await login(desk, "nurse")
    await view(desk)
    await act(desk, key, "acknowledge")
    await login(desk, "cover")
    q = await view(desk)
    assert not q["cases"] and key not in str(q["rollout"])


async def test_change_rolled_back_before_durable_stop(desk, monkeypatch):
    from outpatient import operations

    await login(desk)
    await view(desk)
    key = await create(desk)
    await login(desk, "schedule")
    await view(desk)
    await control(desk, "staff")
    slot = (await view(desk))["slots"][0]["id"]
    reserve = operations.reserve

    async def broken_reservation(*args):
        visit = await reserve(*args)
        visit.patient_id = desk.lab.people["P300"]
        return visit

    monkeypatch.setattr(operations, "reserve", broken_reservation)
    await act(desk, key, "book", 409, slot=slot)
    q = await view(desk)
    assert q["rollout"]["reason"] == "wrong_patient"
    assert q["cases"][0]["state"] == "waiting"
    async with desk.factory() as db:
        assert not (await db.get(TimeSlot, UUID(slot))).is_booked
        assert not await db.scalar(select(Appointment).filter_by(clinical_service_id=desk.lab.service))


async def test_offboarding_and_stale_control(desk):
    key, slot = await booked(desk)
    await login(desk, "lead")
    r = await desk.post("/api/staff/schedule/disable")
    assert r.status_code == 200
    q = await view(desk)
    assert q["rollout"]["mode"] == "stopped" and not q["rollout"]["staffed"]
    await control(desk, "takeover", 403)
    assert (await desk.post("/api/cases", json={"patient": "P100", "channel": "desk"})).status_code == 409
    assert (await desk.post("/api/session/start", json={"alias": "schedule"})).status_code == 403


async def test_concurrent_booking_and_stale_stop(desk):
    import asyncio

    await login(desk)
    await view(desk)
    first = await create(desk)
    await view(desk)
    second = await create(desk, "P300")
    await login(desk, "schedule")
    await view(desk)
    await control(desk, "staff")
    slot = (await view(desk))["slots"][0]["id"]
    replies = await asyncio.gather(
        *(
            desk.post(f"/api/cases/{key}/action", json={"action": "book", "slot": slot})
            for key in (first, second)
        )
    )
    assert sorted(r.status_code for r in replies) == [200, 409]
    # Even a stale screen must be able to request a stop.
    state = await control(desk, "stop")
    assert state["mode"] == "stopped"
    assert sorted(c["state"] for c in (await view(desk))["cases"]) == ["booked", "waiting"]


async def test_renew_fallback_and_invalidate_review(desk):
    from outpatient.schema import Rollout

    key, _ = await booked(desk)
    await control(desk, "stop")
    await control(desk, "takeover")
    async with desk.factory() as db:
        await db.execute(update(Rollout).values(staff_until=now() - timedelta(seconds=1)))
        await db.commit()
    assert (await view(desk))["rollout"]["mode"] == "stopped"
    await control(desk, "takeover")
    await login(desk, "audit")
    await control(desk, "review")
    await login(desk, "schedule")
    state = await control(desk, "register_cancel", case=key)
    assert not state["reviewed"]
    await login(desk, "lead")
    await control(desk, "resume", 409)


async def test_wrong_patient_in_outgoing_handoff_stops_and_rolls_back(desk, monkeypatch):
    from outpatient import hospital

    key, _ = await booked(desk)
    original = hospital.appointment_resource
    monkeypatch.setattr(
        hospital,
        "appointment_resource",
        lambda appointment, subject, state: original(appointment, "P300", state),
    )
    await act(desk, key, "cancel", 409)
    q = await view(desk)
    assert q["rollout"]["reason"] == "wrong_patient" and q["cases"][0]["state"] == "booked"


async def test_unreadable_identity_stops_but_preserves_urgent_handoff(desk):
    key, _ = await booked(desk)
    async with desk.factory() as db:
        await db.execute(update(Case).where(Case.id == UUID(key)).values(identity="unreadable"))
        await db.commit()
    await login(desk)
    q = await view(desk)
    assert q["rollout"]["reason"] == "wrong_patient" and q["cases"][0]["patient"] == "Identity unavailable"
    await act(desk, key, "escalate")
    await login(desk, "nurse")
    await act(desk, key, "acknowledge")


async def test_missing_control_register_is_never_an_uncontrolled_desk(desk):
    from outpatient.schema import Rollout
    from sqlalchemy import delete

    key, _ = await booked(desk)
    async with desk.factory() as db:
        await db.execute(delete(Rollout).where(Rollout.service == desk.lab.service))
        await db.commit()
    assert (await desk.get("/api/desk")).status_code == 503
    await act(desk, key, "cancel", 503)
    for path in (
        "/api/patient/appointments",
        "/api/cron/trigger",
        "/webhooks/gmail",
        "/api/rollout/connect",
        "/api/rollout/expand",
        "/api/rollout/promote",
    ):
        assert (await desk.post(path)).status_code == 404


async def test_previous_schedule_remains_visible_when_shadow_time_drifts(desk):
    key, _ = await booked(desk)
    original = (await view(desk))["cases"][0]["start"]
    async with desk.factory() as db:
        case = await db.get(Case, UUID(key))
        visit = await db.get(Appointment, case.appointment)
        visit.scheduled_at += timedelta(minutes=1)
        await db.commit()
    assert (await view(desk))["rollout"]["mode"] == "stopped"
    state = await control(desk, "takeover")
    from datetime import datetime

    assert datetime.fromisoformat(state["previous"][0]["start"]) == datetime.fromisoformat(original)
    assert state["previous"][0]["case"] == key
    assert "patient" not in state["previous"][0]
    await control(desk, "register_cancel", case=key)
    await control(desk, "reconcile", 409, case=key)
    await login(desk, "audit")
    state = (await view(desk))["rollout"]
    assert "previous" not in state and state["pending"] == 1
    await control(desk, "review", 409)
