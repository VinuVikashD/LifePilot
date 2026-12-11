"""Explicit, isolated simulated WhatsApp test-alert generation and sending."""

from __future__ import annotations

from dataclasses import dataclass
from typing import MutableMapping, MutableSet, Optional, Protocol

from lifepilot.routing.whatsapp import (
    WhatsAppCloudConfig,
    WhatsAppCloudSender,
    WhatsAppDeliveryError,
    validate_recipient_number,
    whatsapp_error_explanation,
)


SIMULATED_ALERT_SCENARIOS = {
    "congestion_increase": "Traffic congestion increase",
    "faster_alternative": "Faster alternative route",
    "earlier_departure": "Earlier departure recommendation",
}

_ROUTE_UPDATES = {
    "congestion_increase": (
        "SIMULATED TEST ALERT — simulated congestion increase: the journey estimate "
        "changed from 42 minutes to 68 minutes (+62%). Example values only; "
        "not live traffic data."
    ),
    "faster_alternative": (
        "SIMULATED TEST ALERT — simulated faster alternative: Alternative 1 is "
        "32 minutes and 18.4 km (simulated primary estimate: 46 minutes). "
        "Example values only; not a real route."
    ),
    "earlier_departure": (
        "SIMULATED TEST ALERT — simulated departure recommendation for a 9:00 AM "
        "appointment changed from 8:00 AM to 7:30 AM (30 minutes earlier). "
        "Example content only; not a saved appointment or live forecast."
    ),
}

_TEMPLATE_PREVIEW = (
    "Your LifePilot route monitoring service has detected an update.\n\n"
    "Route update: {route_update}\n\n"
    "Please open LifePilot to review the latest monitoring results."
)


class MessageSender(Protocol):
    def send(self, recipient_number: str, message: str): ...


@dataclass(frozen=True)
class WhatsAppTestSendOutcome:
    status: str
    provider_message_id: Optional[str] = None
    error_category: Optional[str] = None
    http_status: Optional[int] = None
    meta_error_code: Optional[int] = None
    meta_error_subcode: Optional[int] = None
    provider_error_type: Optional[str] = None
    safe_detail: Optional[str] = None
    user_facing_explanation: Optional[str] = None


def build_simulated_alert(scenario: str) -> str:
    """Return the complete approved-template preview with a simulated update."""
    try:
        return _TEMPLATE_PREVIEW.format(route_update=_ROUTE_UPDATES[scenario])
    except KeyError:
        raise ValueError("Choose one of the available simulated alert scenarios.") from None


def build_simulated_route_update(scenario: str) -> str:
    """Return only the dynamic text for the approved template's `{{1}}` slot."""
    try:
        return _ROUTE_UPDATES[scenario]
    except KeyError:
        raise ValueError("Choose one of the available simulated alert scenarios.") from None


def make_simulated_confirmation(scenario: str, confirmation_id: str) -> dict:
    """Bind preview and exact template parameter to one selected scenario."""
    return {
        "scenario": scenario,
        "message": build_simulated_alert(scenario),
        "route_update": build_simulated_route_update(scenario),
        "confirmation_id": confirmation_id,
    }


def simulated_confirmation_matches(pending: object, selected_scenario: str) -> bool:
    """Check pending preview and parameter still exactly match the selected scenario."""
    if not isinstance(pending, dict) or pending.get("scenario") != selected_scenario:
        return False
    try:
        return (
            pending.get("message") == build_simulated_alert(selected_scenario)
            and pending.get("route_update") == build_simulated_route_update(selected_scenario)
            and bool(pending.get("confirmation_id"))
        )
    except ValueError:
        return False


def invalidate_stale_confirmation(
    session_state: MutableMapping,
    selected_scenario: str,
    *,
    preferences_updated_at: Optional[str] = None,
) -> bool:
    """Remove pending confirmation after scenario or saved preference changes."""
    pending = session_state.get("_whatsapp_simulated_alert_pending")
    if pending is None:
        return False
    if not simulated_confirmation_matches(pending, selected_scenario):
        session_state.pop("_whatsapp_simulated_alert_pending", None)
        return True
    if (
        "preferences_updated_at" in pending
        and pending.get("preferences_updated_at") != preferences_updated_at
    ):
        session_state.pop("_whatsapp_simulated_alert_pending", None)
        return True
    return False


def mask_recipient_number(value: Optional[str]) -> str:
    """Return only a masked display value; never echo the full phone number."""
    if not value:
        return "Not configured"
    try:
        digits = validate_recipient_number(value)
    except ValueError:
        return "Invalid configured number"
    visible = digits[-4:]
    return "+" + ("*" * max(4, len(digits) - 4)) + visible


def send_simulated_alert_once(
    *,
    config: WhatsAppCloudConfig,
    recipient_number: Optional[str],
    route_update: str,
    alerts_enabled: bool,
    consent_confirmed: bool,
    confirmed: bool,
    confirmation_id: str,
    used_confirmation_ids: MutableSet[str],
    sender: Optional[MessageSender] = None,
) -> WhatsAppTestSendOutcome:
    """Send one user-confirmed simulated message without touching job state.

    This deliberately does not use the monitoring worker or SQLite notification
    ledger, so test alerts cannot consume alert cooldowns or dedupe conditions.
    """
    if not confirmed:
        return WhatsAppTestSendOutcome(status="CANCELLED")
    if confirmation_id in used_confirmation_ids:
        return WhatsAppTestSendOutcome(
            status="DUPLICATE_BLOCKED", error_category="confirmation_already_used"
        )
    if not alerts_enabled or not consent_confirmed:
        return WhatsAppTestSendOutcome(
            status="BLOCKED", error_category="explicit_consent_required"
        )
    if not config.is_configured:
        return WhatsAppTestSendOutcome(
            status="BLOCKED",
            error_category="configuration_missing",
            safe_detail="Configure the required WhatsApp environment variables first.",
        )
    if (
        config.template_name != "route_monitoring_update"
        or config.template_language != "en"
        or config.template_has_body_parameter is not True
    ):
        return WhatsAppTestSendOutcome(
            status="BLOCKED",
            error_category="template_configuration_mismatch",
            safe_detail=(
                "Expected route_monitoring_update, language en, and one text body parameter."
            ),
        )
    if (
        not isinstance(route_update, str)
        or not route_update.strip()
        or len(route_update) > 900
        or not route_update.startswith("SIMULATED TEST ALERT — ")
        or "Your LifePilot route monitoring service has detected an update." in route_update
        or "Please open LifePilot to review the latest monitoring results." in route_update
    ):
        return WhatsAppTestSendOutcome(
            status="BLOCKED", error_category="not_a_simulated_alert"
        )
    if not recipient_number:
        return WhatsAppTestSendOutcome(
            status="BLOCKED", error_category="recipient_missing"
        )
    try:
        recipient = validate_recipient_number(recipient_number)
    except ValueError:
        return WhatsAppTestSendOutcome(
            status="BLOCKED", error_category="recipient_invalid"
        )

    # Consume the confirmation before the network call. A rerun or double click
    # cannot submit the same approval twice, even when Meta returns an error.
    used_confirmation_ids.add(confirmation_id)
    try:
        result = (sender or WhatsAppCloudSender(config)).send(recipient, route_update)
    except WhatsAppDeliveryError as exc:
        return WhatsAppTestSendOutcome(
            status="FAILED",
            error_category=exc.category,
            http_status=exc.status_code,
            meta_error_code=exc.provider_error_code,
            meta_error_subcode=exc.provider_error_subcode,
            provider_error_type=exc.provider_error_type,
            safe_detail=exc.safe_detail,
            user_facing_explanation=whatsapp_error_explanation(
                exc.category, exc.provider_error_code, exc.provider_error_subcode
            ),
        )
    except Exception:
        return WhatsAppTestSendOutcome(
            status="FAILED", error_category="delivery_failed"
        )
    return WhatsAppTestSendOutcome(
        status="ACCEPTED",
        http_status=getattr(result, "provider_status_code", None),
        provider_message_id=getattr(result, "provider_message_id", None),
    )
