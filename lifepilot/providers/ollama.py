"""Ollama local-chat provider with structured output and local validation."""

import json
import re
import socket
from typing import Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import ValidationError

from lifepilot.config import load_settings
from lifepilot.models import GoalRequest, GoalUnderstanding


class OllamaProviderError(RuntimeError):
    """Base class for errors that the UI can explain without a traceback."""

    @property
    def user_message(self) -> str:
        """Safe, intentionally curated text for display in the Streamlit UI."""
        return str(self)


class OllamaUnavailableError(OllamaProviderError):
    """The local Ollama server could not be reached."""


class OllamaModelMissingError(OllamaProviderError):
    """The requested model is not available in Ollama."""


class OllamaTimeoutError(OllamaProviderError):
    """Ollama did not finish within the configured timeout."""


class OllamaMemoryError(OllamaProviderError):
    """Ollama could not load or run the model with available memory."""


class OllamaResponseError(OllamaProviderError):
    """Ollama returned output that failed local validation."""


_SYSTEM_PROMPT = """Return only a JSON object matching the supplied schema. Create 3-5
concise, ordered tasks for the user's goal. Use category interview, study, task, travel,
activity, work, health, personal, or general. Each task needs a short title, priority (high,
medium, low), estimated_minutes as a positive integer, and one short rationale sentence.
Keep proposed work within the available time where reasonable. Capture explicit deadlines,
time limits, and preferences in constraints. Do not provide analysis, explanations, or
chain-of-thought outside the JSON. Do not claim live data or machine learning."""

_MAX_OUTPUT_TOKENS = 800
_MAX_ERROR_EXCERPT = 300
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|authorization|"
    r"password|passwd|secret)\b(\s*[:=]\s*)([^\s,;]+)"
)
_ENV_ASSIGNMENT = re.compile(
    r"\b[A-Z][A-Z0-9_]{2,}\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_URL_CREDENTIALS = re.compile(r"(?i)(https?://)[^/@\s]+@")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")


class OllamaProvider:
    """Call Ollama's local ``/api/chat`` endpoint without an extra SDK dependency."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        num_ctx: Optional[int] = None,
        opener: Optional[Callable[..., object]] = None,
    ) -> None:
        settings = load_settings()
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self.model = model or settings.ollama_model
        self.timeout_seconds = timeout_seconds or settings.ollama_timeout_seconds
        self.num_ctx = num_ctx or settings.ollama_num_ctx
        self._opener = opener or urlopen

    def understand_goal(
        self, goal: str, *, time_available_minutes: int = 120
    ) -> GoalUnderstanding:
        request_data = GoalRequest(
            goal=goal, time_available_minutes=time_available_minutes
        )
        payload = {
            "model": self.model,
            "stream": False,
            "think": False,
            "format": GoalUnderstanding.model_json_schema(),
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Available time: {request_data.time_available_minutes} minutes.\n"
                        f"Goal: {request_data.goal}"
                    ),
                },
            ],
            "options": {
                "temperature": 0.2,
                "num_ctx": self.num_ctx,
                "num_predict": _MAX_OUTPUT_TOKENS,
            },
        }
        req = Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with self._opener(req, timeout=self.timeout_seconds) as response:
                raw = response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            self._raise_http_error(
                exc.code, detail, sensitive_values=(request_data.goal,)
            )
        except (TimeoutError, socket.timeout) as exc:
            raise OllamaTimeoutError(
                f"Ollama did not respond within {self.timeout_seconds:g} seconds. "
                "Try again, reduce OLLAMA_NUM_CTX, or switch to Demo mode. "
                "If this happens repeatedly, consider a smaller local model."
            ) from exc
        except (URLError, ConnectionError, OSError) as exc:
            raise OllamaUnavailableError(
                "Could not reach Ollama at "
                f"{self.base_url}. Start the Ollama app and confirm its local API is running."
            ) from exc

        try:
            envelope = json.loads(raw.decode("utf-8"))
            content = envelope["message"]["content"]
            parsed = json.loads(content)
            result = GoalUnderstanding.model_validate(parsed)
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValidationError) as exc:
            raise OllamaResponseError(
                "Ollama returned malformed or invalid goal data. Try again, or use Demo mode."
            ) from exc

        # The user-provided goal is authoritative even if the model rewrites it.
        return result.model_copy(update={"goal": request_data.goal})

    @staticmethod
    def _raise_http_error(
        status: int, detail: str, *, sensitive_values: tuple[str, ...] = ()
    ) -> None:
        diagnostic = OllamaProvider._extract_error_detail(detail)
        message = diagnostic.casefold()
        if status == 404 or "model" in message and "not found" in message:
            raise OllamaModelMissingError(
                "The configured Ollama model is missing. Pull the model shown in "
                "OLLAMA_MODEL, or change that setting."
            )
        if any(term in message for term in ("memory", "alloc", "cuda out of memory", "unable to allocate")):
            raise OllamaMemoryError(
                "Ollama could not fit the model in available memory. Try a smaller Qwen3 "
                "model, close memory-heavy applications, or lower OLLAMA_NUM_CTX."
            )
        safe_excerpt = OllamaProvider._sanitize_error_detail(
            diagnostic, sensitive_values=sensitive_values
        )
        suffix = f" Ollama detail: {safe_excerpt}" if safe_excerpt else ""
        raise OllamaProviderError(
            f"Ollama returned HTTP {status}.{suffix} "
            "Check the local server logs and try again."
        )

    @staticmethod
    def _extract_error_detail(detail: str) -> str:
        """Use Ollama's JSON error field, or retain plain-text response bodies."""
        try:
            body = json.loads(detail)
        except (json.JSONDecodeError, TypeError):
            return detail
        if isinstance(body, dict) and isinstance(body.get("error"), str):
            return body["error"]
        return ""

    @staticmethod
    def _sanitize_error_detail(
        detail: str, *, sensitive_values: tuple[str, ...] = ()
    ) -> str:
        """Return a short excerpt without common credentials or request text."""
        for value in sensitive_values:
            if value:
                detail = detail.replace(value, "[request text redacted]")

        detail = _URL_CREDENTIALS.sub(r"\1[credentials redacted]@", detail)
        detail = _BEARER_TOKEN.sub("Bearer [redacted]", detail)
        detail = _SECRET_ASSIGNMENT.sub(r"\1\2[redacted]", detail)
        detail = _ENV_ASSIGNMENT.sub("[environment setting redacted]", detail)
        detail = _CONTROL_CHARS.sub(" ", detail)
        detail = " ".join(detail.split())
        if len(detail) > _MAX_ERROR_EXCERPT:
            detail = detail[: _MAX_ERROR_EXCERPT - 1].rstrip() + "…"
        return detail
