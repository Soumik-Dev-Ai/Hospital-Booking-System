"""Structured intake adapter. No client or connection until approval is verified."""
from google import genai
from google.genai import types

from schemas.schemas import IntakeSummary
from core.config import settings
from core.logging import get_logger
from core.metrics import metrics

logger = get_logger("gemini")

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


def _csv_set(value: str) -> set[str]:
    return {item.strip().rstrip("/") for item in (value or "").split(",") if item.strip()}


class GeminiClient:
    def __init__(self):
        self.model_name = settings.gemini_model
        self.endpoint = "https://generativelanguage.googleapis.com"

    def _approved(self):
        providers = _csv_set(settings.approved_intake_provider)
        endpoints = _csv_set(settings.approved_intake_endpoint)
        models = _csv_set(settings.approved_intake_model)
        if not ("gemini" in providers and settings.gemini_api_key and self.endpoint in endpoints):
            return False
        return not models or (self.model_name and self.model_name in models)

    async def _pick_model(self, api) -> str:
        if self.model_name and self.model_name.strip().lower() not in {"", "auto", "dynamic", "none"}:
            return self.model_name.strip()
        pager = await api.models.list()
        async for m in pager:
            actions = getattr(m, "supported_actions", None) or []
            name = (getattr(m, "name", "") or "").removeprefix("models/")
            if name and ("generateContent" in actions or not actions) and "embedding" not in name.lower():
                return name
        raise RuntimeError("No dynamically available Gemini model found")

    async def _generate(self, prompt, config=None):
        if not self._approved():
            raise RuntimeError("No approved Gemini intake destination")
        options = types.HttpOptions(base_url=self.endpoint, timeout=30000)
        async with genai.Client(api_key=settings.gemini_api_key, vertexai=False, http_options=options).aio as api:
            model = await self._pick_model(api)
            self.last_model = model
            return await api.models.generate_content(model=model, contents=prompt, config=config)

    async def parse_intake(self, raw_reply_text: str) -> IntakeSummary:
        prompt = (
            f"Parse the following patient email reply into the structured intake JSON schema. "
            f"Output only the raw JSON object.\n\n"
            f"Schema:\n{INTAKE_SCHEMA_DESCRIPTION}\n\n"
            f"Patient email:\n{raw_reply_text}"
        )
        response = await self._generate(prompt, types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT, response_mime_type="application/json",
            response_schema=IntakeSummary,
        ))
        summary = IntakeSummary.model_validate_json(response.text or "")
        metrics.increment("ai.gemini.success")
        logger.info("gemini_parse_success", completeness=summary.completeness_score)
        return summary

    async def health_check(self) -> bool:
        if not self._approved():
            return False
        try:
            await self._generate("hi")
            return True
        except Exception:
            return False


class _LazyGeminiClient:
    """Lazy-initializes GeminiClient so module import never fails when API key is missing."""
    def __init__(self):
        self._client = None

    def _get(self):
        if self._client is None:
            self._client = GeminiClient()
        return self._client

    def __getattr__(self, name):
        return getattr(self._get(), name)


gemini_client = _LazyGeminiClient()
