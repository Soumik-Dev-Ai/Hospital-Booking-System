import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from core.database import get_db
from core.security import get_current_staff
from models import Appointment, IntakeSubmission, AuditLog, ActorType
from schemas.schemas import IntakeSubmissionOut

router = APIRouter(prefix="/api/intake", tags=["intake"])


@router.get("/{appointment_id}", response_model=IntakeSubmissionOut)
async def get_intake(
    appointment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    staff: dict = Depends(get_current_staff),
):
    apt_res = await db.execute(select(Appointment).where(Appointment.id == appointment_id))
    apt = apt_res.scalar_one_or_none()
    if not apt:
        raise HTTPException(status_code=404, detail="Appointment not found")
    if staff["role"] == "doctor" and not staff.get("is_master"):
        if not staff.get("doctor_id") or apt.doctor_id != uuid.UUID(staff["doctor_id"]):
            raise HTTPException(status_code=403, detail="This appointment is not yours")

    result = await db.execute(
        select(IntakeSubmission).where(IntakeSubmission.appointment_id == appointment_id)
    )
    intake = result.scalar_one_or_none()
    if not intake:
        raise HTTPException(status_code=404, detail="Intake not found")

    # AuditLog on clinical data access (spec A.6).
    db.add(AuditLog(
        id=uuid.uuid4(),
        actor_type=ActorType.ADMIN if staff["role"] == "admin" else ActorType.DOCTOR,
        action="READ_INTAKE",
        entity_type="Appointment",
        entity_id=appointment_id,
        details={"by": staff["email"]},
    ))
    await db.commit()

    return IntakeSubmissionOut.model_validate(intake)
