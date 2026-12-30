"""Run with python -m outpatient. Single-user, disposable, local qualification only."""
import asyncio
import ipaddress
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker


def certificate(folder):
    host = ipaddress.ip_address("127.0.0.1")
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(host))])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(host)]), critical=False)
            .sign(key, hashes.SHA256()))
    private, public = Path(folder)/"key.pem", Path(folder)/"cert.pem"
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    public.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(private), str(public)


async def run(display, stop=None, *, rollout=False):
    # Override every database selector before importing app settings, even next to a .env file.
    url = "sqlite+aiosqlite://"
    os.environ.update(OUTPATIENT_OFFLINE="1", APP_ENV="test", DATABASE_URL=url, ASYNC_DATABASE_URL=url,
                      CLINIC_TIMEZONE="Asia/Kolkata", DRY_RUN_MODE="true")
    from core.database import Base
    from .schema import LabBase
    from .fixtures import seed
    from .app import create_app, ORIGIN
    from .identity import LocalIssuer
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(LabBase.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        lab = await seed(factory, rollout=rollout)
        app = create_app(factory, lab, LocalIssuer(display), Fernet.generate_key())
        with tempfile.TemporaryDirectory() as folder:
            private, public = certificate(folder)
            print("Synthetic outpatient desk at", ORIGIN, "with a temporary local certificate.", flush=True)
            config = uvicorn.Config(app, host="127.0.0.1", port=8443, ssl_keyfile=private,
                                    ssl_certfile=public, proxy_headers=False, access_log=False,
                                    timeout_graceful_shutdown=8)
            server = uvicorn.Server(config)
            if stop is None:
                await server.serve()
            else:
                task = asyncio.create_task(server.serve())
                await stop.wait()
                server.should_exit = True
                await task
    finally:
        await engine.dispose()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--rollout", action="store_true", help="Run the isolated Phase 4 shadow exercise")
    args = parser.parse_args()
    asyncio.run(run(lambda alias, code: print(f"Local training code for {alias} is {code}", flush=True),
                    rollout=args.rollout))
