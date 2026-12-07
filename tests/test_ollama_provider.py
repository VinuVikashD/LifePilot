"""Mocked tests for Ollama; none require a running local model."""

import io
import json
import socket
from urllib.error import HTTPError, URLError

import pytest

from lifepilot.planning import create_plan
from lifepilot.providers.demo import DemoProvider
from lifepilot.providers.ollama import (
    OllamaMemoryError,
    OllamaModelMissingError,
    OllamaProvider,
    OllamaProviderError,
    OllamaResponseError,
    OllamaTimeoutError,
    OllamaUnavailableError,
)


def _model_output(**overrides):
    data = {
        "goal": "rewritten by the model",
        "category": "interview",
        "tasks": [
            {
                "title": "Review Python fundamentals",
                "priority": "high",
                "estimated_minutes": 30,
                "rationale": "Refresh core concepts for the interview.",
            },
            {
                "title": "Practice a timed coding problem",
                "priority": "medium",
                "estimated_minutes": 45,
                "rationale": "Practice applying concepts under interview conditions.",
            },
        ],
        "constraints": [],
    }
    data.update(overrides)
    return data


class _Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.value).encode("utf-8")


def _provider_with_response(value):
    calls = []

    def opener(request, timeout):
        calls.append((request, timeout))
        return _Response(value)

    return OllamaProvider(
        base_url="http://localhost:11434/",
        model="qwen3:4b",
        timeout_seconds=9,
        opener=opener,
    ), calls


def test_ollama_provider_uses_local_chat_json_schema_and_validates_goal():
    provider, calls = _provider_with_response(
        {"message": {"content": json.dumps(_model_output())}}
    )

    result = provider.understand_goal(
        "Prepare for a Python interview", time_available_minutes=60
    )

    request, timeout = calls[0]
    payload = json.loads(request.data.decode("utf-8"))
    assert request.full_url == "http://localhost:11434/api/chat"
    assert timeout == 9
    assert payload["model"] == "qwen3:4b"
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["options"]["num_ctx"] == 4096
    assert payload["options"]["num_predict"] == 800
    assert payload["format"]["properties"]["tasks"]
    assert "60 minutes" in payload["messages"][1]["content"]
    assert "chain-of-thought" in payload["messages"][0]["content"]
    assert result.goal == "Prepare for a Python interview"
    assert result.category == "interview"
    assert len(calls) == 1


def test_model_proposals_are_scheduled_with_local_time_validation():
    provider, _ = _provider_with_response(
        {"message": {"content": json.dumps(_model_output())}}
    )
    goal = provider.understand_goal("Prepare for an interview", time_available_minutes=45)

    plan = create_plan(goal, time_available_minutes=45)

    assert plan.total_estimated_minutes == 30
    assert plan.total_estimated_minutes <= plan.available_minutes
    assert len(plan.deferred_tasks) == 1
    assert "15 minutes remain as flex time" in plan.time_explanation


def test_malformed_or_schema_invalid_model_output_is_reported():
    provider, _ = _provider_with_response(
        {"message": {"content": '{"category":"not-a-category"}'}}
    )

    with pytest.raises(OllamaResponseError, match="malformed or invalid"):
        provider.understand_goal("Study for my exam")


def test_non_json_model_content_is_reported():
    provider, _ = _provider_with_response({"message": {"content": "Here is a plan"}})

    with pytest.raises(OllamaResponseError, match="malformed or invalid"):
        provider.understand_goal("Study for my exam")


def test_server_unavailable_has_setup_guidance():
    provider = OllamaProvider(opener=lambda *args, **kwargs: (_ for _ in ()).throw(URLError("refused")))

    with pytest.raises(OllamaUnavailableError, match="Start the Ollama app"):
        provider.understand_goal("Study for my exam")


def test_timeout_has_retry_guidance():
    provider = OllamaProvider(opener=lambda *args, **kwargs: (_ for _ in ()).throw(socket.timeout()))

    with pytest.raises(OllamaTimeoutError, match="Demo mode"):
        provider.understand_goal("Study for my exam")


@pytest.mark.parametrize(
    ("status", "detail", "error_type", "message"),
    [
        (404, b"model qwen3:4b not found", OllamaModelMissingError, "model is missing"),
        (500, b"unable to allocate memory", OllamaMemoryError, "available memory"),
    ],
)
def test_missing_model_and_memory_errors_are_explained(status, detail, error_type, message):
    error = HTTPError(
        "http://localhost:11434/api/chat",
        status,
        "Ollama error",
        {},
        io.BytesIO(detail),
    )
    provider = OllamaProvider(opener=lambda *args, **kwargs: (_ for _ in ()).throw(error))

    with pytest.raises(error_type, match=message):
        provider.understand_goal("Study for my exam")


def test_http_500_json_error_field_is_preserved_for_the_ui():
    body = json.dumps({"error": "runner process exited unexpectedly"}).encode("utf-8")
    error = HTTPError(
        "http://localhost:11434/api/chat",
        500,
        "Internal Server Error",
        {},
        io.BytesIO(body),
    )
    provider = OllamaProvider(
        opener=lambda *args, **kwargs: (_ for _ in ()).throw(error)
    )

    with pytest.raises(OllamaProviderError) as raised:
        provider.understand_goal("Plan an interview study session")

    assert "HTTP 500" in raised.value.user_message
    assert "runner process exited unexpectedly" in raised.value.user_message


def test_unclassified_http_500_sanitizes_and_limits_plain_text_detail():
    goal = "my private goal"
    detail = (
        "runner failed; Authorization: Bearer abc123; "
        "OPENAI_API_KEY=secret-value; "
        f"request was {goal}; "
        + ("diagnostic " * 100)
    ).encode("utf-8")
    error = HTTPError(
        "http://localhost:11434/api/chat",
        500,
        "Internal Server Error",
        {},
        io.BytesIO(detail),
    )
    provider = OllamaProvider(
        opener=lambda *args, **kwargs: (_ for _ in ()).throw(error)
    )

    with pytest.raises(OllamaProviderError) as raised:
        provider.understand_goal(goal)

    message = raised.value.user_message
    assert "runner failed" in message
    assert "abc123" not in message
    assert "secret-value" not in message
    assert goal not in message
    assert len(message.split("Ollama detail: ", 1)[1].split(" Check the", 1)[0]) <= 300


def test_demo_provider_remains_deterministic_without_ollama():
    result = DemoProvider().understand_goal("Prepare for a Python interview")

    assert result.category == "interview"
    assert result.tasks
