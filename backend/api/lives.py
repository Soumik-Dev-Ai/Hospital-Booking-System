import json
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query

from core.security import is_token_blacklisted, verify_access_token
from core.logging import get_logger

router = APIRouter(tags=["live"])
logger = get_logger("api.lives")

# (websocket, role, doctor_id, email)
_active_connections: list[tuple[WebSocket, str, str | None, str | None]] = []


async def broadcast_event(
    event_type: str,
    data: dict,
    doctor_id: str | None = None,
    patient_email: str | None = None,
):
    target_doc = str(doctor_id) if doctor_id else (str(data["doctor_id"]) if data.get("doctor_id") else None)
    target_pat = (patient_email or data.get("patient_email") or "").strip().lower() or None
    target_pat_id = str(data["patient_id"]) if data.get("patient_id") else None
    message = json.dumps({"type": event_type, "data": data})
    dead = []
    for conn in list(_active_connections):
        ws, role, conn_doc_id, conn_email = conn
        if role == "admin":
            pass
        elif role == "doctor":
            if not target_doc or conn_doc_id != target_doc:
                continue
        elif role == "patient":
            if not (target_pat and conn_email == target_pat):
                continue
        else:
            continue
        try:
            await ws.send_text(message)
        except Exception:
            dead.append(conn)
    for conn in dead:
        if conn in _active_connections:
            _active_connections.remove(conn)


@router.websocket("/api/live")
async def websocket_endpoint(
    websocket: WebSocket,
    token: str | None = Query(default=None),
):
    """WebSocket with JWT auth, blacklist check, and role/doctor/patient room isolation."""
    if not token:
        await websocket.close(code=4401)
        return
    payload = verify_access_token(token)
    role = (payload.get("role") or "").lower() if payload else ""
    if payload is None or role not in ("doctor", "admin", "patient"):
        await websocket.close(code=4403)
        return
    if await is_token_blacklisted(token):
        await websocket.close(code=4401)
        return

    conn = (
        websocket,
        role,
        str(payload["doctor_id"]) if payload.get("doctor_id") else None,
        (payload.get("sub") or "").strip().lower() or None,
    )
    await websocket.accept()
    _active_connections.append(conn)
    try:
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "data": {}}))
    except WebSocketDisconnect:
        pass
    finally:
        if conn in _active_connections:
            _active_connections.remove(conn)


def get_broadcast_fn():
    return broadcast_event
