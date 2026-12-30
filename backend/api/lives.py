import asyncio
import hashlib
import hmac
import json
import uuid

from core.config import settings
from core.metrics import metrics
from core.redis_client import get_redis_or_none
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, Query

from core.security import is_token_blacklisted, verify_access_token
from core.logging import get_logger

router = APIRouter(tags=["live"])
logger = get_logger("api.lives")

# (websocket, role, doctor_id, email)
_active_connections: list[tuple[WebSocket, str, str | None, str | None]] = []


CHANNEL = "booking.invalidate.v1"
ORIGIN = uuid.uuid4().hex
_outboxes = {}
relay_connected = False


def _target(value):
    if not value:
        return None
    return hmac.new(settings.jwt_secret_key.encode(), str(value).encode(), hashlib.sha256).hexdigest()


async def _send(conn, message):
    ws = conn[0]
    try:
        await asyncio.wait_for(ws.send_text(message), timeout=2)
        return True
    except Exception:
        if conn in _active_connections:
            _active_connections.remove(conn)
        try:
            await asyncio.wait_for(ws.close(code=1013), timeout=1)
        except Exception:
            pass
        return False


async def _writer(conn, queue):
    while await _send(conn, await queue.get()):
        pass


async def _fanout(event, data=None):
    message = json.dumps({"type": event["type"], "version": event["version"], "data": data or {}})
    direct = []
    for conn in list(_active_connections):
        ws, role, doctor, email = conn
        audience = {"doctor": doctor, "patient": email}.get(role)
        if role != "admin" and event["type"] != "sync.required":
            if not audience or event.get(role) != _target(audience):
                continue
        queue = _outboxes.get(ws)
        if queue is None:
            direct.append(_send(conn, message))
        elif queue.full():
            _active_connections.remove(conn)
            metrics.increment("live.slow_consumers")
            direct.append(_disconnect(ws))
        else:
            queue.put_nowait(message)
    if direct:
        await asyncio.gather(*direct)


async def _disconnect(ws):
    try:
        await asyncio.wait_for(ws.close(code=1013), timeout=1)
    except Exception:
        pass


async def broadcast_event(event_type: str, data: dict, doctor_id=None, patient_email=None):
    event = {
        "type": event_type,
        "version": uuid.uuid4().hex,
        "origin": ORIGIN,
        "doctor": _target(doctor_id or data.get("doctor_id")),
        "patient": _target((patient_email or data.get("patient_email") or "").strip().lower()),
    }
    await _fanout(event, data)
    if settings.app_env.lower() in ("prod", "production"):
        try:
            async with asyncio.timeout(1):
                client = await get_redis_or_none()
                if client is None:
                    raise ConnectionError()
                # Publish invalidations only. Each portal re-reads through its authorized API.
                await client.publish(CHANNEL, json.dumps(event))
        except Exception:
            metrics.increment("live.publish_failed")


async def relay():
    global relay_connected
    while True:
        try:
            client = await get_redis_or_none()
            if client is None:
                raise ConnectionError()
            async with client.pubsub() as sub:
                await sub.subscribe(CHANNEL)
                while True:
                    item = await sub.get_message(timeout=1.0)
                    if item is None:
                        continue
                    if item["type"] == "subscribe":
                        relay_connected = True
                        await _fanout({"type": "sync.required", "version": uuid.uuid4().hex})
                    elif item["type"] == "message":
                        event = json.loads(item["data"])
                        if event.get("origin") != ORIGIN:
                            await _fanout(event)
        except Exception:
            metrics.increment("live.reconnects")
        finally:
            relay_connected = False
        await asyncio.sleep(15)
        await _fanout({"type": "sync.required", "version": uuid.uuid4().hex})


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
    try:
        revoked = await is_token_blacklisted(token)
    except HTTPException:
        await websocket.close(code=1013)
        return
    if revoked:
        await websocket.close(code=4401)
        return

    conn = (
        websocket,
        role,
        str(payload["doctor_id"]) if payload.get("doctor_id") else None,
        (payload.get("sub") or "").strip().lower() or None,
    )
    await websocket.accept()
    queue = _outboxes[websocket] = asyncio.Queue(maxsize=32)
    writer = asyncio.create_task(_writer(conn, queue))
    _active_connections.append(conn)
    try:
        while True:
            msg = await websocket.receive_text()
            if msg == "ping":
                if not queue.full():
                    queue.put_nowait(json.dumps({"type": "pong", "data": {}}))
    except WebSocketDisconnect:
        pass
    finally:
        _outboxes.pop(websocket, None)
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)
        if conn in _active_connections:
            _active_connections.remove(conn)


def get_broadcast_fn():
    return broadcast_event
