import structlog
import uuid
import re


def minimize(logger, method, fields):
    """Routine events carry metric values and labels only. No free text or record identifiers."""
    event = fields.get("event", "")
    safe = {"event": event if isinstance(event, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", event) else "application_event"}
    for key in ("duration_ms", "status_code", "count", "attempt", "total", "items",
                "warned_count", "reminded_count", "cancelled_count", "ok"):
        if isinstance(fields.get(key), (int, float, bool)):
            safe[key] = fields[key]
    trace = fields.get("correlation_id")
    if isinstance(trace, str) and re.fullmatch("[a-f0-9-]{12,36}", trace):
        safe["correlation_id"] = trace
    return safe


def configure_logging(service_name="patient-intake"):
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            minimize,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.dev.ConsoleRenderer() if __import__("os").getenv("APP_ENV") == "development" else structlog.processors.JSONRenderer(),
        ],
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(20),
        cache_logger_on_first_use=True,
    )
    return structlog.get_logger(service_name)


def correlation_id() -> str:
    return uuid.uuid4().hex[:12]


def get_logger(name: str = "patient-intake") -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)

configure_logging()
