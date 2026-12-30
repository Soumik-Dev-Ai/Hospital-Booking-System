import logging
from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from core.database import Base, engine, async_session_factory
from core.readiness import prepare_web, probe_web
from api.routes import router as api_router
from api.patient import router as patient_router
from api.doctor import router as doctor_router
from api.admin import router as admin_router
from api.appointments import router as appointments_router
from api.dashboard import router as dashboard_router
from api.audit import router as audit_router
from api.briefings import router as briefings_router
from api.export import router as export_router
from api.settings import router as settings_router
from api.patients import router as patients_router
from api.cron_api import router as cron_router
from api.intake import router as intake_router
from api.lives import router as lives_router
from api.webhooks_admin import router as webhooks_admin_router
from webhooks.calendly import router as calendly_webhook_router
from webhooks.gmail import router as gmail_webhook_router
from core.middleware import setup_security_middleware
from config.settings import settings
from utils.alerts import notify_startup

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.app_env.lower() in ("production", "prod"):
        await prepare_web(async_session_factory)
    else:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    try:
        await notify_startup('Alder & Sage backend started successfully')
    except Exception as e:
        logger.warning(f'Startup notification notice: {e}')
    import asyncio
    from api.lives import relay
    from core.readiness import snapshot_loop
    tasks = []
    if settings.app_env.lower() in ("prod", "production"):
        tasks = [asyncio.create_task(job()) for job in (relay, snapshot_loop)]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    # Shutdown
    logger.info('Shutting down Alder & Sage backend')

app = FastAPI(
    title='Alder & Sage - Concierge Medical Clinic API',
    description='Production-grade backend for premium concierge medical clinic',
    version='1.0.0',
    lifespan=lifespan,
)

setup_security_middleware(app)

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    first_err = exc.errors()[0] if exc.errors() else {}
    msg = first_err.get("msg", "Invalid input")
    return JSONResponse(status_code=422, content={'detail': str(msg)})

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    return JSONResponse(status_code=exc.status_code, content={'detail': exc.detail}, headers=exc.headers)

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled request error (%s)", type(exc).__name__)
    return JSONResponse(status_code=500, content={'detail': 'Internal Server Error'})


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)

app.include_router(api_router, prefix='/api/v1', tags=['Public API'])
app.include_router(patient_router, tags=['Patient Portal'])
app.include_router(doctor_router, tags=['Doctor Dashboard'])
app.include_router(admin_router, tags=['Admin Dashboard'])
app.include_router(appointments_router, tags=['Appointments'])
app.include_router(dashboard_router, tags=['Dashboard API'])
app.include_router(audit_router, tags=['Audit & Logs'])
app.include_router(briefings_router, tags=['Briefing Endpoints'])
app.include_router(export_router, tags=['Data Export API'])
app.include_router(settings_router, tags=['Settings API'])
app.include_router(patients_router, tags=['Patients API'])
app.include_router(cron_router, tags=['Cron Execution'])
app.include_router(intake_router, tags=['Intake API'])
app.include_router(lives_router)
app.include_router(webhooks_admin_router, tags=['Admin Webhooks'])
app.include_router(calendly_webhook_router, prefix='/webhooks', tags=['Webhooks'])
app.include_router(gmail_webhook_router, prefix='/webhooks', tags=['Webhooks'])


@app.get("/ready")
async def ready():
    try:
        await probe_web(async_session_factory)
    except Exception:
        return JSONResponse({"ready": False}, status_code=503)
    return {"ready": True}


@app.get('/health')
async def health_compat():
    return {'status': 'healthy'}

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8000)


