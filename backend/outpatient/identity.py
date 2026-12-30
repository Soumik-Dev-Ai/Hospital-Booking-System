"""Single-process simulated identity provider and revocable staff sessions."""
import hashlib
import secrets
import time
from datetime import timedelta

import jwt
from fastapi import HTTPException
from sqlalchemy import delete

from services.scheduling import utc
from .fixtures import FACILITY, TEAM
from .schema import Staff, Session, Event, now

COOKIE = "__Host-outpatient"
CHALLENGE = "__Host-challenge"
IDLE = 300
MAX_AGE = 3600
ISSUER = "urn:synthetic:staff"
AUDIENCE = "outpatient-qualification"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class LocalIssuer:
    """Offline fixture only. A local code simulates, and does not establish, hospital MFA."""
    def __init__(self, display):
        self.display = display
        self.signing_key = secrets.token_bytes(32)
        self.pending = {}

    def start(self, alias):
        current = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[2] > current and v[0] != alias}
        challenge = secrets.token_urlsafe(32)
        code = f"{secrets.randbelow(1000000):06d}"
        self.pending[challenge] = (alias, code, current + 90)
        self.display(alias, code)
        return challenge

    def exchange(self, challenge, code):
        item = self.pending.pop(challenge, None)
        if not item or item[2] <= time.monotonic() or not secrets.compare_digest(item[1], code):
            raise HTTPException(401, "Code expired or incorrect. Request a new code.")
        return jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": item[0],
                           "nonce": challenge, "amr": ["mfa"], "iat": now(),
                           "exp": now() + timedelta(seconds=30)}, self.signing_key, algorithm="HS256")

    def verify(self, assertion, nonce):
        try:
            data = jwt.decode(assertion, self.signing_key, algorithms=["HS256"],
                              issuer=ISSUER, audience=AUDIENCE,
                              options={"require":["exp","iat","sub","nonce","amr"]})
        except jwt.InvalidTokenError:
            raise HTTPException(401, "Staff sign-in failed") from None
        if data["nonce"] != nonce or not isinstance(data["amr"], list) or "mfa" not in data["amr"]:
            raise HTTPException(401, "Verified staff identity and MFA required")
        return data["sub"]


async def staff(db, alias):
    account = await db.get(Staff, alias)
    if not account or not account.enabled or account.facility != FACILITY or (
        account.team != TEAM and not (account.alias == "cover" and account.team == "relief")
    ):
        raise HTTPException(403, "Staff access unavailable")
    return account


async def sign_in(db, issuer, request, response, code):
    challenge = request.cookies.get(CHALLENGE, "")
    subject = issuer.verify(issuer.exchange(challenge, code), challenge)
    account = await staff(db, subject)
    token = secrets.token_urlsafe(32)
    old = digest(request.cookies.get(COOKIE, ""))
    await db.execute(delete(Session).where((Session.alias == subject) | (Session.digest == old)))
    db.add(Session(digest=digest(token), alias=subject))
    db.add(Event(actor=subject, action="signed_in"))
    await db.commit()
    response.delete_cookie(CHALLENGE, secure=True, httponly=True, samesite="strict")
    response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite="strict", max_age=MAX_AGE)
    return {"role": account.role}


async def current(db, request):
    session = await db.get(Session, digest(request.cookies.get(COOKIE, "")), with_for_update=True)
    if not session:
        raise HTTPException(401, "Sign in required")
    current_time = now()
    if utc(session.last_seen) + timedelta(seconds=IDLE) <= current_time or (
        utc(session.created) + timedelta(seconds=MAX_AGE) <= current_time
    ):
        await db.delete(session)
        db.add(Event(actor=session.alias, action="locked"))
        await db.commit()
        raise HTTPException(401, "Workstation locked")
    actor = await staff(db, session.alias)
    session.last_seen = current_time
    return actor, session
