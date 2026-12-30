"""
services/ai_provider.py — Single AIProvider class with 4-tier fallback chain:
OpenRouter -> Groq -> Cerebras -> NVIDIA NIM.
All providers use the OpenAI-compatible Chat Completions API.

Features:
  - json_schema structured outputs for providers that support it (OpenRouter)
  - Dynamic routing table based on intake complexity (services/model_router)
  - Metrics tracking (core/metrics)
  - Circuit breaker via core.circuit_breaker
"""
import asyncio
import contextvars
import json
import time
import httpx

from schemas.schemas import IntakeSummary
from core.config import settings
from core.logging import get_logger
from core.metrics import metrics

logger = get_logger("ai_provider")
_last_model_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("ai_last_model", default="")

SYSTEM_PROMPT = """You are a strictly administrative clinical intake parser. Your only job is to organize the patient's own words into a fixed JSON schema. You must never diagnose, interpret symptoms, or provide medical advice.

Rules:
1. Use the patient's own words where wording matters for clinical accuracy.
2. If a field is not present or cannot be deduced from the email, mark it exactly as [Not provided].
3. For completeness_score (0-100): score based on how many of the core intake fields are meaningfully filled. chief_complaint is heavily weighted, followed by medications and allergies.
4. For missing_fields: list the field names (snake_case) that are missing or marked [Not provided].
5. Output ONLY valid JSON matching the schema below. No markdown fences, no extra text."""

INTAKE_SCHEMA_DESCRIPTION = """{
  "chief_complaint": "string",
  "current_medications": ["string"],
  "allergies": ["string"],
  "past_medical_history": "string",
  "past_surgical_history": "string",
  "family_history": "string",
  "social_history": "string",
  "additional_notes": "string",
  "completeness_score": 85,
  "missing_fields": ["family_history"]
}"""

_HTTP_TIMEOUT = httpx.Timeout(60.0, connect=10.0)


def _csv_set(value: str) -> set[str]:
    return {item.strip().rstrip("/") for item in (value or "").split(",") if item.strip()}


def _is_auto_model(model: str) -> bool:
    return (model or "").strip().lower() in {"", "auto", "dynamic", "none", "openrouter/auto"}


def _is_chat_model(model_id: str) -> bool:
    low = model_id.lower()
    blocked = (
        "embed", "whisper", "tts", "dall-e", "rerank", "moderation",
        "guard", "shield", "asr", "translate", "ocr", "retriever",
        "diffusion", "flux", "image", "audio", "speech", "realtime",
        "gliner", "-pii", "starcoder",
    )
    return not any(tok in low for tok in blocked)


class AIProvider:
    """Provider-agnostic OpenAI-compatible chat-completions client."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        name: str = "unnamed",
        supports_json_schema: bool = False,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.name = name
        self.supports_json_schema = supports_json_schema
        self._cached_models: list[str] = []
        self._cache_expires_at: float = 0.0

    @property
    def configured(self) -> bool:
        override = getattr(self, "_configured_override", None)
        if override is not None:
            return bool(override)
        return bool(self.api_key and self._approved())

    def _approved(self) -> bool:
        providers = _csv_set(settings.approved_intake_provider)
        endpoints = _csv_set(settings.approved_intake_endpoint)
        models = _csv_set(settings.approved_intake_model)
        if not (providers and endpoints and self.base_url.startswith("https://")):
            return False
        if self.name not in providers or self.base_url not in endpoints:
            return False
        if models and not _is_auto_model(self.model) and self.model not in models:
            return False
        if models and _is_auto_model(self.model) and any(_is_auto_model(m) for m in models):
            return True
        return not models or self.model in models

    def _build_response_format(self, force_json_object: bool = False) -> dict:
        if self.supports_json_schema and not force_json_object:
            return {
                "type": "json_schema",
                "json_schema": {
                    "name": "intake_summary",
                    "strict": True,
                    "schema": IntakeSummary.model_json_schema(),
                },
            }
        return {"type": "json_object"}

    async def health_check(self) -> bool:
        """Quick reachability test: hit /models endpoint."""
        if not self.configured:
            return True  # not-configured is different from down; caller handles this
        try:
            url = f"{self.base_url}/models"
            headers = {"Authorization": f"Bearer {self.api_key}"}
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url, headers=headers)
                return 200 <= resp.status_code < 500
        except Exception:
            return False

    async def _get_candidate_models(self) -> list[str]:
        explicit = self.model.strip() if not _is_auto_model(self.model) else ""
        if self._cached_models and time.monotonic() < self._cache_expires_at:
            cached = list(self._cached_models)
            return [explicit] + [m for m in cached if m != explicit] if explicit else cached

        candidates: list[str] = [explicit] if explicit else []
        try:
            url = f"{self.base_url}/models"
            headers = {"Authorization": f"Bearer {self.api_key}"}
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    raw_models = data.get("data", data if isinstance(data, list) else [])
                    fetched = [
                        m.get("id") for m in raw_models
                        if isinstance(m, dict) and m.get("id") and _is_chat_model(m["id"])
                    ]
                    free_models = [m for m in fetched if ":free" in m.lower()]
                    instruct_models = [
                        m for m in fetched
                        if m not in free_models and (
                            any(k in m.lower() for k in ("instruct", "chat", "versatile", "instant"))
                            or m.lower().endswith("-it")
                            or "-it:" in m.lower()
                        )
                    ]
                    other_models = [m for m in fetched if m not in free_models and m not in instruct_models]
                    ordered = free_models + instruct_models + other_models
                    self._cached_models = ordered[:20]
                    self._cache_expires_at = time.monotonic() + 300.0
                    for m in self._cached_models:
                        if m not in candidates:
                            candidates.append(m)
        except Exception as e:
            logger.warning("ai_model_discovery_failed", provider=self.name, error=str(e))

        return candidates

    async def _chat_complete(self, raw_reply_text: str) -> str:
        if not self._approved():
            raise RuntimeError("External intake processing has not been approved")
        candidates = await self._get_candidate_models()
        if not candidates:
            raise RuntimeError(f"No models available from provider {self.name}")
        last_exception = None

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if "openrouter.ai" in self.base_url:
            headers["HTTP-Referer"] = settings.app_base_url or "https://clinic.local"
            headers["X-Title"] = "patient-intake"

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"Parse the following patient email reply into the structured intake "
                f"JSON schema. Output only the raw JSON object.\n\n"
                f"Schema:\n{INTAKE_SCHEMA_DESCRIPTION}\n\n"
                f"Patient email:\n{raw_reply_text}"
            )},
        ]

        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            for candidate in candidates:
                for force_json_obj in ((False, True) if self.supports_json_schema else (False,)):
                    body = {
                        "model": candidate,
                        "messages": messages,
                        "response_format": self._build_response_format(force_json_object=force_json_obj),
                        "temperature": 0.2,
                    }
                    try:
                        resp = await client.post(url, headers=headers, json=body)
                        if resp.status_code in (400, 422) and not force_json_obj and self.supports_json_schema:
                            continue
                        if resp.status_code in (400, 402, 404, 422, 429, 502, 503):
                            logger.warning(
                                "ai_candidate_model_retry",
                                provider=self.name,
                                model=candidate,
                                status=resp.status_code,
                            )
                            break
                        resp.raise_for_status()
                        data = resp.json()
                        return data["choices"][0]["message"]["content"], candidate
                    except Exception as e:
                        last_exception = e
                        break

        if last_exception:
            raise last_exception
        raise RuntimeError(f"All candidate models failed for provider {self.name}")

    async def parse_intake(self, raw_reply_text: str) -> IntakeSummary:
        start = time.perf_counter()
        try:
            chat_res = await self._chat_complete(raw_reply_text)
            if isinstance(chat_res, tuple):
                raw, model_used = chat_res
            else:
                raw, model_used = chat_res, self.model
            _last_model_ctx.set(model_used)
            raw = raw.strip()
            parsed = json.loads(raw)
            summary = IntakeSummary.model_validate(parsed)
            metrics.increment(f"ai.{self.name}.success")
            logger.info(
                "ai_parse_success",
                provider=self.name,
                model=model_used,
                completeness=summary.completeness_score,
            )
            return summary
        except Exception:
            metrics.increment(f"ai.{self.name}.failure")
            raise
        finally:
            metrics.observe(f"ai.{self.name}.latency", time.perf_counter() - start)


# ---------------------------------------------------------------
#  4-tier provider chain
# ---------------------------------------------------------------

primary_provider = AIProvider(
    settings.openrouter_base_url, settings.openrouter_api_key,
    settings.openrouter_model, name="openrouter",
    supports_json_schema=True,
)
groq_provider = AIProvider(
    settings.groq_base_url, settings.groq_api_key,
    settings.groq_model, name="groq",
    supports_json_schema=False,
)
cerebras_provider = AIProvider(
    settings.cerebras_base_url, settings.cerebras_api_key,
    settings.cerebras_model, name="cerebras",
    supports_json_schema=False,
)
fallback_provider = AIProvider(
    settings.nim_base_url, settings.nim_api_key,
    settings.nim_model, name="nvidia_nim",
    supports_json_schema=False,
)

# Static fallback chain (used when dynamic routing is not needed).
_FALLBACK_CHAIN = [
    (primary_provider, 3),
    (groq_provider, 1),
    (cerebras_provider, 1),
    (fallback_provider, 1),
]

# Dynamic routing table keyed by complexity level.
# Each entry: (AIProvider instance, max_attempts)
_ROUTE_MAP = {
    "simple": [
        (groq_provider, 2),
        (cerebras_provider, 1),
        (primary_provider, 1),
    ],
    "moderate": [
        (primary_provider, 2),
        (groq_provider, 1),
        (cerebras_provider, 1),
    ],
    "complex": [
        (primary_provider, 3),
        (fallback_provider, 2),
    ],
}


_PROVIDER_BY_NAME: dict[str, "AIProvider"] = {
    "openrouter": primary_provider,
    "groq": groq_provider,
    "cerebras": cerebras_provider,
    "nvidia_nim": fallback_provider,
}


async def parse_intake_with_fallback(raw_reply_text: str):
    """Try providers in order; returns (IntakeSummary, name, model).
    Raises RuntimeError if ALL fail — caller must flag NEEDS_MANUAL_REVIEW.

    Uses the dynamic routing table based on intake complexity when possible;
    falls back to the static _FALLBACK_CHAIN if the router module is unavailable.
    """
    chain = _FALLBACK_CHAIN  # default: static chain with provider objects
    try:
        from services.model_router import classify_complexity, get_route_for_complexity
        complexity = classify_complexity(raw_reply_text)
        str_chain = get_route_for_complexity(complexity)
        # get_route_for_complexity returns string tuples — map to provider objects.
        resolved = []
        seen = set()
        for name, attempts in str_chain:
            prov = _PROVIDER_BY_NAME.get(name)
            if prov:
                resolved.append((prov, attempts))
                seen.add(name)
        for prov, _ in _FALLBACK_CHAIN:
            if prov.name not in seen:
                resolved.append((prov, 1))
                seen.add(prov.name)
        if resolved:
            chain = resolved
            logger.info("ai_routing_decision", complexity=complexity,
                        primary=str_chain[0][0])
    except Exception:
        logger.debug("ai_routing_fallback_to_static", exc_info=True)

    last_err = None
    for provider, attempts in chain:
        if not provider.configured:
            logger.warning("ai_provider_skipped_unconfigured", provider=provider.name)
            continue
        for attempt in range(1, attempts + 1):
            try:
                tok = _last_model_ctx.set(provider.model)
                try:
                    summary = await provider.parse_intake(raw_reply_text)
                    model_used = _last_model_ctx.get() or provider.model
                finally:
                    _last_model_ctx.reset(tok)
                return summary, provider.name, model_used
            except Exception as e:
                last_err = e
                logger.warning("ai_provider_retry", provider=provider.name,
                               attempt=attempt, error=str(e))
                if attempt < attempts:
                    await asyncio.sleep(2 ** attempt)
    try:
        from services.gemini_client import gemini_client
        raw_gemini = gemini_client._get()
        if raw_gemini._approved():
            summary = await raw_gemini.parse_intake(raw_reply_text)
            model_used = getattr(raw_gemini, "last_model", "") or raw_gemini.model_name or "dynamic"
            return summary, "gemini", model_used
    except Exception as e:
        last_err = e
        logger.warning("ai_provider_retry", provider="gemini", attempt=1, error=str(e))
    raise RuntimeError(f"All AI providers exhausted. last_error={last_err}") from last_err


def _core_fields_present(summary: "IntakeSummary") -> bool:
    """Check if the core fields (chief_complaint, medications, allergies) are meaningfully provided."""
    if not summary:
        return False
    chief = (summary.chief_complaint or "").strip()
    if not chief or chief.lower() in ("[not provided]", "none", "n/a", ""):
        return False
    meds = summary.current_medications or []
    if not meds or all(m.strip().lower() == "[not provided]" for m in meds):
        return False
    allergies = summary.allergies or []
    if not allergies or all(a.strip().lower() == "[not provided]" for a in allergies):
        return False
    return True


async def _resolve_threshold(sess) -> int:
    """Read compliance_threshold_pct from ClinicSettings row; fall back to env setting."""
    from models import ClinicSettings
    result = await sess.execute(
        __import__("sqlalchemy").select(ClinicSettings).limit(1)
    )
    settings_row = result.scalar_one_or_none()
    if settings_row:
        return settings_row.compliance_threshold_pct
    from config.settings import settings
    return getattr(settings, "compliance_threshold_pct", 70)


async def get_all_providers_health() -> dict[str, str]:
    """Returns dict of provider_name -> "up"/"down"/"not-configured"."""
    result = {}
    for prov, _ in _FALLBACK_CHAIN:
        if not prov.configured:
            result[prov.name] = "not-configured"
        else:
            try:
                ok = await prov.health_check()
                result[prov.name] = "up" if ok else "down"
            except Exception:
                result[prov.name] = "down"
    return result
