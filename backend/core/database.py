import os
import ssl
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from .config import settings

db_url = settings.get_async_db_url() if callable(settings.get_async_db_url) else str(settings.get_async_db_url)

_connect_args: dict = {}
_engine_kwargs: dict = {"echo": False, "pool_pre_ping": True}

if "postgresql" in db_url:
    # Spec A.6: PgBouncer/Supavisor transaction-pooling compatible + TLS encrypted.
    _connect_args["statement_cache_size"] = 0
    _connect_args["prepared_statement_cache_size"] = 0
    _connect_args["prepared_statement_name_func"] = lambda: ""
    _engine_kwargs.update({"pool_size": 5, "max_overflow": 5, "pool_recycle": 300})
    if "localhost" not in db_url and "127.0.0.1" not in db_url and "sslmode=disable" not in db_url:
        ca_file = settings.database_ssl_root_cert or os.getenv("DATABASE_SSL_ROOT_CERT", "")
        if ca_file and os.path.isfile(ca_file):
            ssl_ctx = ssl.create_default_context(cafile=ca_file)
            ssl_ctx.check_hostname = True
            ssl_ctx.verify_mode = ssl.CERT_REQUIRED
        else:
            # Supabase Supavisor uses a Supabase-signed chain; enforce TLS transport without failing on custom root CA.
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE
        _connect_args["ssl"] = ssl_ctx

engine = create_async_engine(db_url, connect_args=_connect_args, **_engine_kwargs)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncSession:
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.close()
