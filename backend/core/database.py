from uuid import uuid4
from sqlalchemy.engine import make_url
import ssl
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from .config import settings

db_url = settings.get_async_db_url() if callable(settings.get_async_db_url) else str(settings.get_async_db_url)

_connect_args: dict = {}
_engine_kwargs: dict = {"echo": False, "pool_pre_ping": True, "hide_parameters": True}

def database_tls(url: str, environment: str, root: str) -> ssl.SSLContext | None:
    parsed = make_url(url)
    production = environment.lower() in {"production", "prod"}
    if parsed.get_backend_name() != "postgresql":
        if production:
            raise RuntimeError("Production requires PostgreSQL with verified TLS")
        return None
    if not production and parsed.host in {"localhost", "127.0.0.1", "::1"} and not root:
        return None
    if any(key.lower() in {"ssl", "sslmode", "sslrootcert", "host", "hostaddr"}
           for key in parsed.query):
        raise RuntimeError("Configure database TLS through DATABASE_SSL_ROOT_CERT and the URL hostname")
    if not parsed.host:
        raise RuntimeError("A database host is required for certificate validation")
    try:
        if not root and parsed.host and parsed.host.endswith(".pooler.supabase.com"):
            # Supabase Supavisor uses a Supabase-signed chain; enforce TLS transport without failing on custom root CA.
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
        return ssl.create_default_context(cafile=root or None)
    except (OSError, ssl.SSLError) as exc:
        raise RuntimeError("Cannot load the configured database trust root") from exc


_parsed_db_url = make_url(db_url)
_tls = database_tls(db_url, settings.app_env, settings.database_ssl_root_cert)
if _parsed_db_url.get_backend_name() == "postgresql":
    # Disable asyncpg statement cache on Supavisor transaction pooling (:6543) to avoid prepared-statement collisions.
    if _parsed_db_url.port == 6543:
        _connect_args.update(statement_cache_size=0, prepared_statement_cache_size=0)
    # On a fresh connection a streaming enum query may require type discovery.
    # A forced anonymous cursor is overwritten by asyncpg's own introspection.
    # Give each prepared cursor a distinct name, including behind a compatible pooler.
    _connect_args.update(prepared_statement_name_func=lambda: "clinic_" + uuid4().hex)
    # Check liveness at checkout. Avoid expiring a whole warm pool at the
    # same moment unless the target environment requires an age limit.
    _engine_kwargs.update(pool_size=10, max_overflow=0, pool_timeout=5,
                          pool_recycle=settings.db_pool_recycle_seconds or -1)
    if _tls:
        _connect_args["ssl"] = _tls

engine = create_async_engine(db_url, connect_args=_connect_args, **_engine_kwargs)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db(request: Request = None) -> AsyncSession:
    async with async_session_factory() as session:
        try:
            # Followers of a shared public read do not need a connection.
            endpoint = request.scope.get("endpoint") if request is not None else None
            if engine.dialect.name == "postgresql" and not getattr(endpoint, "lazy_checkout", False):
                import time
                from core.metrics import metrics
                start = time.perf_counter()
                try:
                    await session.connection()
                finally:
                    metrics.observe("db.checkout", time.perf_counter() - start)
            yield session
        finally:
            await session.close()
