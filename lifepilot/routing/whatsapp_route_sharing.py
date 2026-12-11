"""Explicit, one-shot delivery of the user's selected route to their verified number."""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from typing import MutableSet, Optional

from lifepilot.config import Settings, load_settings
from lifepilot.routing.whatsapp import (
    WhatsAppCloudSender,
    WhatsAppDeliveryError,
    whatsapp_config_from_settings,
)
from lifepilot.routing.whatsapp_test_alerts import mask_recipient_number


ROUTE_MONITORING_TEMPLATE_NAME = "route_monitoring_update"
ROUTE_MONITORING_TEMPLATE_LANGUAGE = "en"


def normalize_route_share_parameter(route_details: str) -> str:
    """Normalize the single template text parameter for Meta's template rules."""
    if not isinstance(route_details, str) or not route_details.strip():
        raise ValueError("A route summary is required before preparing a message.")
    normalized = route_details.replace("\r\n", "\n").replace("\r", "\n")
    normalized = normalized.replace("\n", " | ").replace("\t", " ")
    return re.sub(r"\s+", " ", normalized).strip()


def route_share_message_preview(route_details: str) -> str:
    """Return the exact normalized text used as the template's sole {{1}} value."""
    return normalize_route_share_parameter(route_details)


@dataclass(frozen=True)
class RouteShareOutcome:
    """Safe result for the UI; credentials, recipients, and request bodies are omitted."""

    status: str
    error_category: Optional[str] = None
    http_status: Optional[int] = None
    meta_error_code: Optional[int] = None
    meta_error_subcode: Optional[int] = None
    safe_detail: Optional[str] = None


def route_share_config_from_settings(
    settings: Optional[Settings] = None,
) -> WhatsAppCloudConfig:
    """Reuse the existing automatic-alert sender configuration and approved template."""
    settings = settings or load_settings()
    return whatsapp_config_from_settings(settings)


def route_share_config_missing_fields(
    settings: Optional[Settings] = None,
) -> tuple[str, ...]:
    """Require the current alert template's exact route-monitoring contract."""
    settings = settings or load_settings()
    config = route_share_config_from_settings(settings)
    missing = list(config.missing_fields)
    if config.template_name != ROUTE_MONITORING_TEMPLATE_NAME:
        missing.append("WHATSAPP_ALERT_TEMPLATE_NAME (must be route_monitoring_update)")
    if config.template_language != ROUTE_MONITORING_TEMPLATE_LANGUAGE:
        missing.append("WHATSAPP_TEMPLATE_LANGUAGE (must be en)")
    if config.template_has_body_parameter is not True:
        missing.append("WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER (must be true)")
    return tuple(dict.fromkeys(missing))


def route_share_confirmation_fingerprint(
    *,
    selected_route_label: str,
    message: str,
    recipient_number: str,
    preferences_updated_at: Optional[str],
) -> str:
    """Bind a pending confirmation to the exact route, text, recipient, and preferences."""
    material = "\0".join((
        selected_route_label,
        message,
        recipient_number,
        preferences_updated_at or "",
    ))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def make_route_share_confirmation(
    *,
    selected_route_label: str,
    message: str,
    preview_message: str,
    recipient_number: str,
    preferences_updated_at: Optional[str],
) -> dict:
    """Create server-side pending state without retaining the raw recipient number."""
    return {
        "confirmation_id": uuid.uuid4().hex,
        "fingerprint": route_share_confirmation_fingerprint(
            selected_route_label=selected_route_label,
            message=preview_message,
            recipient_number=recipient_number,
            preferences_updated_at=preferences_updated_at,
        ),
        "selected_route_label": selected_route_label,
        "message": message,
        "preview_message": preview_message,
        "masked_recipient": mask_recipient_number(recipient_number),
    }


def invalidate_route_share_confirmation(
    pending: Optional[dict], *, current_fingerprint: str
) -> Optional[dict]:
    """Drop pending consent if route, preview, recipient, or saved settings changed."""
    if pending is None or pending.get("fingerprint") != current_fingerprint:
        return None
    return pending


def cancel_route_share_confirmation(session_state, *, pending_key: str) -> None:
    """Clear pending UI consent without changing delivery history or settings."""
    session_state.pop(pending_key, None)


def record_route_share_outcome(
    session_state,
    *,
    pending_key: str,
    result_key: str,
    fingerprint: str,
    outcome: RouteShareOutcome,
) -> None:
    """Persist a one-attempt outcome in session state before clearing its consent."""
    session_state[result_key] = {"outcome": outcome, "fingerprint": fingerprint}
    session_state.pop(pending_key, None)


def send_selected_route_once(
    *,
    sender: WhatsAppCloudSender,
    recipient_number: Optional[str],
    message: str,
    confirmation_id: str,
    used_confirmation_ids: MutableSet[str],
    confirmed: bool,
    recipient_verified: bool,
    alerts_enabled: bool,
    consent_confirmed: bool,
) -> RouteShareOutcome:
    """Send once only after explicit confirmation and saved recipient consent."""
    if not confirmed:
        return RouteShareOutcome("CONFIRMATION_REQUIRED")
    if not confirmation_id or confirmation_id in used_confirmation_ids:
        return RouteShareOutcome("DUPLICATE")
    if not alerts_enabled or not consent_confirmed:
        return RouteShareOutcome("DISABLED", error_category="user_opt_in_disabled")
    if not recipient_verified:
        return RouteShareOutcome("DISABLED", error_category="recipient_not_verified")
    if not recipient_number:
        return RouteShareOutcome("DISABLED", error_category="recipient_missing")
    if not sender.config.is_configured:
        return RouteShareOutcome("DISABLED", error_category="configuration_missing")
    if not sender.config.template_has_body_parameter:
        return RouteShareOutcome(
            "DISABLED", error_category="route_share_template_must_have_one_text_parameter"
        )
    try:
        message = normalize_route_share_parameter(message)
    except ValueError:
        return RouteShareOutcome("FAILED", error_category="invalid_message")
    if len(message) > 900:
        return RouteShareOutcome("FAILED", error_category="invalid_message")

    # Consume before dispatch so a Streamlit rerun cannot submit the same action twice.
    used_confirmation_ids.add(confirmation_id)
    try:
        result = sender.send(recipient_number, message)
    except WhatsAppDeliveryError as exc:
        return RouteShareOutcome(
            "FAILED",
            error_category=exc.category,
            http_status=exc.status_code,
            meta_error_code=exc.provider_error_code,
            meta_error_subcode=exc.provider_error_subcode,
            safe_detail=exc.safe_detail,
        )
    except Exception:
        return RouteShareOutcome("FAILED", error_category="delivery_failed")
    if result.status != "SENT":
        return RouteShareOutcome(
            "FAILED", error_category=result.error_category or "provider_not_accepted",
            http_status=result.provider_status_code,
        )
    return RouteShareOutcome("ACCEPTED", http_status=result.provider_status_code)


__all__ = [
    "RouteShareOutcome",
    "cancel_route_share_confirmation",
    "invalidate_route_share_confirmation",
    "make_route_share_confirmation",
    "normalize_route_share_parameter",
    "route_share_config_from_settings",
    "route_share_config_missing_fields",
    "route_share_confirmation_fingerprint",
    "route_share_message_preview",
    "record_route_share_outcome",
    "send_selected_route_once",
]
