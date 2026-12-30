"""Lab-only tables. Never migrate synthetic identities into the hospital database."""
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Column, String, Date, DateTime, ForeignKey, Text, Boolean, Uuid, JSON, Integer
from sqlalchemy.orm import DeclarativeBase


def now():
    return datetime.now(timezone.utc)


class LabBase(DeclarativeBase):
    pass


class Staff(LabBase):
    __tablename__ = "lab_staff"
    alias = Column(String, primary_key=True)
    role = Column(String, nullable=False)
    facility = Column(String, nullable=False)
    team = Column(String, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)


class Session(LabBase):
    __tablename__ = "lab_sessions"
    digest = Column(String, primary_key=True)
    alias = Column(ForeignKey("lab_staff.alias"), nullable=False, index=True)
    created = Column(DateTime(timezone=True), nullable=False, default=now)
    last_seen = Column(DateTime(timezone=True), nullable=False, default=now)
    emergency_case = Column(Uuid)
    emergency_until = Column(DateTime(timezone=True))


class Case(LabBase):
    __tablename__ = "lab_cases"
    id = Column(Uuid, primary_key=True, default=uuid4)
    service = Column(Uuid, nullable=False, index=True)
    channel = Column(String, nullable=False)
    identity = Column(Text, nullable=False)
    patient = Column(Uuid)
    appointment = Column(Uuid, unique=True)
    state = Column(String, nullable=False, default="waiting")
    opened = Column(DateTime(timezone=True), nullable=False, default=now)
    # Each change assigns a new dict so SQLAlchemy persists the entire transition.
    tasks = Column(JSON, nullable=False, default=dict)


class Leave(LabBase):
    __tablename__ = "lab_leave"
    doctor = Column(Uuid, primary_key=True)
    day = Column(Date, primary_key=True)


class Event(LabBase):
    __tablename__ = "lab_events"
    id = Column(Uuid, primary_key=True, default=uuid4)
    at = Column(DateTime(timezone=True), nullable=False, default=now)
    actor = Column(String, nullable=False)
    action = Column(String, nullable=False)
    case_id = Column(Uuid, index=True)
    payload = Column(Text)  # encrypted, minimal simulated HIS handoff only


class Rollout(LabBase):
    """One disposable register per simulated service. Never used by the portal."""
    __tablename__ = "lab_rollouts"
    service = Column(Uuid, primary_key=True)
    version = Column(Integer, nullable=False, default=1)
    cycle = Column(Integer, nullable=False, default=1)
    mode = Column(String, nullable=False, default="shadow")
    staff_until = Column(DateTime(timezone=True))
    reason = Column(String)
    register = Column(JSON, nullable=False, default=dict)
    leave = Column(JSON, nullable=False, default=list)
    receipts = Column(JSON, nullable=False, default=dict)
    pending = Column(JSON, nullable=False, default=list)
    compared = Column(Integer, nullable=False, default=0)
    completed = Column(Integer, nullable=False, default=0)
    reviewed = Column(Boolean, nullable=False, default=False)
    gates = Column(JSON, nullable=False, default=dict)
