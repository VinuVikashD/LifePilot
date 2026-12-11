"""Tests for explicit selected-route WhatsApp sharing without real delivery."""

import io
import json
from urllib.error import HTTPError

from lifepilot.config import Settings
from lifepilot.routing.base import GeocodedLocation, RouteAlternative, RouteRecommendation
from lifepilot.routing.whatsapp import WhatsAppCloudConfig, WhatsAppCloudSender
from lifepilot.routing.whatsapp_route_sharing import (
    RouteShareOutcome,
    cancel_route_share_confirmation,
    invalidate_route_share_confirmation,
    make_route_share_confirmation,
    normalize_route_share_parameter,
    route_share_config_from_settings,
    route_share_config_missing_fields,
    route_share_confirmation_fingerprint,
    route_share_message_preview,
    record_route_share_outcome,
    send_selected_route_once,
)
from lifepilot.sharing import (
    google_maps_directions_url,
    route_share_options,
    travel_summary_message,
)
RECIPIENT = "+919876543210"
def _origin():
    return GeocodedLocation(
        formatted_address="Confirmed origin", latitude=13.01, longitude=80.21,
        user_confirmed=True,
    )


def _destination():
    return GeocodedLocation(
        formatted_address="Confirmed destination", latitude=13.08, longitude=80.27,
        user_confirmed=True,
    )


def _recommendation():
    return RouteRecommendation(
        summary="TomTom route", estimated_duration_minutes=48,
        distance_kilometers=27.05, provider_name="TomTom Calculate Route",
        resolved_origin=_origin().display_label,
        resolved_destination=_destination().display_label,
        alternatives=[RouteAlternative(
            label="Alternative 1", estimated_duration_minutes=55,
            distance_kilometers=25.30,
        )],
    )


class _Response:
    status = 200

    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


def _message(route_label="Primary Route"):
    selected = next(
        item for item in route_share_options(_recommendation())
        if item.label == route_label
    )
    return travel_summary_message(
        origin=_origin(), destination=_destination(), selected_route=selected,
        maps_url=google_maps_directions_url(_origin(), _destination()),
    )


def _sender(opener, *, template_name="route_monitoring_update"):
    config = WhatsAppCloudConfig(
        access_token="mock-token", phone_number_id="123456", api_version="v25.0",
        template_name=template_name, template_language="en",
        template_has_body_parameter=True,
    )
    return WhatsAppCloudSender(config, opener=opener)


def _send(sender, used=None, **overrides):
    kwargs = {"sender": sender}
    kwargs.update({
        "recipient_number": RECIPIENT,
        "message": _message(),
        "confirmation_id": "confirmation-one",
        "used_confirmation_ids": used if used is not None else set(),
        "confirmed": True,
        "recipient_verified": True,
        "alerts_enabled": True,
        "consent_confirmed": True,
    })
    kwargs.update(overrides)
    return send_selected_route_once(**kwargs)


def test_primary_and_alternative_messages_use_the_selected_route_metrics():
    primary = _message("Primary Route")
    alternative = _message("Alternative 1")
    assert "Selected route: Primary Route" in primary
    assert "Estimated duration: 48 minutes" in primary
    assert "Distance: 27.05 km" in primary
    assert "Selected route: Alternative 1" in alternative
    assert "Estimated duration: 55 minutes" in alternative
    assert "Distance: 25.30 km" in alternative
    assert "Estimated duration: 48 minutes" not in alternative
    assert "Open Google Maps for navigation:" in alternative
    assert route_share_message_preview(alternative) == normalize_route_share_parameter(alternative)


def test_route_sharing_reuses_existing_alert_template_contract():
    settings = Settings(
        openai_api_key=None, openai_model=None,
        whatsapp_access_token="token", whatsapp_phone_number_id="123456",
        whatsapp_api_version="v25.0",
        whatsapp_alert_template_name="route_monitoring_update",
        whatsapp_template_language="en",
        whatsapp_template_has_body_parameter=True,
    )
    config = route_share_config_from_settings(settings)
    assert config.template_name == "route_monitoring_update"
    assert config.template_language == "en"
    assert config.template_has_body_parameter is True
    assert route_share_config_missing_fields(settings) == ()


def test_existing_template_configuration_must_match_name_language_and_parameter_count():
    settings = Settings(
        openai_api_key=None, openai_model=None,
        whatsapp_access_token="token", whatsapp_phone_number_id="123456",
        whatsapp_api_version="v25.0",
        whatsapp_alert_template_name="other_alert",
        whatsapp_template_language="en_US",
        whatsapp_template_has_body_parameter=False,
    )
    missing = route_share_config_missing_fields(settings)
    assert "WHATSAPP_ALERT_TEMPLATE_NAME (must be route_monitoring_update)" in missing
    assert "WHATSAPP_TEMPLATE_LANGUAGE (must be en)" in missing
    assert "WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER (must be true)" in missing


def test_missing_existing_alert_template_configuration_blocks_send():
    settings = Settings(openai_api_key=None, openai_model=None)
    missing = route_share_config_missing_fields(settings)
    assert "WHATSAPP_ACCESS_TOKEN" in missing
    assert "WHATSAPP_PHONE_NUMBER_ID" in missing
    assert "WHATSAPP_API_VERSION" in missing
    assert "WHATSAPP_ALERT_TEMPLATE_NAME" in missing
    calls = []
    outcome = _send(WhatsAppCloudSender(route_share_config_from_settings(settings), opener=lambda *args, **kwargs: calls.append(args)))
    assert outcome.status == "DISABLED"
    assert outcome.error_category == "configuration_missing"
    assert calls == []


def test_confirmation_is_required_and_unverified_or_missing_recipient_is_blocked():
    calls = []
    sender = _sender(lambda request, timeout: calls.append(request))
    assert _send(sender, confirmed=False).status == "CONFIRMATION_REQUIRED"
    assert _send(sender, recipient_verified=False).error_category == "recipient_not_verified"
    assert _send(sender, recipient_number=None).error_category == "recipient_missing"
    assert _send(sender, alerts_enabled=False).error_category == "user_opt_in_disabled"
    assert _send(sender, consent_confirmed=False).error_category == "user_opt_in_disabled"
    assert calls == []


def test_duplicate_confirmation_submission_sends_only_once_to_saved_recipient():
    calls = []

    def opener(request, timeout):
        calls.append(request)
        return _Response({"messages": [{"id": "wamid.mock"}]})

    sender = _sender(opener)
    used = set()
    first = _send(sender, used)
    second = _send(sender, used)
    assert first.status == "ACCEPTED"
    assert second.status == "DUPLICATE"
    assert len(calls) == 1
    payload = json.loads(calls[0].data)
    assert payload["to"] == "919876543210"
    assert payload["template"]["name"] == "route_monitoring_update"
    assert payload["template"]["language"] == {"code": "en"}
    assert len(payload["template"]["components"]) == 1
    component = payload["template"]["components"][0]
    assert component["type"] == "body"
    assert len(component["parameters"]) == 1
    parameter = component["parameters"][0]
    assert parameter["type"] == "text"
    assert parameter["text"] == route_share_message_preview(_message())
    assert parameter["text"] == route_share_message_preview(_message())
    assert "Selected route: Primary Route" in parameter["text"]
    assert "Estimated duration: 48 minutes" in parameter["text"]
    assert "Distance: 27.05 km" in parameter["text"]
    assert "Open Google Maps for navigation:" in parameter["text"]
    assert "\n" not in parameter["text"]
    assert "\t" not in parameter["text"]


def test_route_share_parameter_normalizes_newlines_tabs_and_whitespace():
    raw = "  From: Origin\r\nTo:\tDestination   \nSelected route: Primary  "
    assert normalize_route_share_parameter(raw) == (
        "From: Origin | To: Destination | Selected route: Primary"
    )


def test_route_share_normalization_preserves_available_trip_details():
    details = (
        "Origin: Confirmed origin\nDestination: Confirmed destination\n"
        "Selected route: Alternative 1\nEstimated duration: 55 minutes\n"
        "Distance: 25.30 km\nArrival deadline: 9:00 AM\n"
        "TomTom traffic delay: 8 minutes\nGoogle Maps: https://example.test/maps?q=a%20b"
    )
    normalized = route_share_message_preview(details)
    for detail in (
        "Origin: Confirmed origin", "Destination: Confirmed destination",
        "Selected route: Alternative 1", "Estimated duration: 55 minutes",
        "Distance: 25.30 km", "Arrival deadline: 9:00 AM",
        "TomTom traffic delay: 8 minutes", "https://example.test/maps?q=a%20b",
    ):
        assert detail in normalized
    assert "\n" not in normalized and "\t" not in normalized


def test_route_share_ui_renders_one_exact_preview_and_no_duplicate_confirmation_copy():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    start = source.index("def _render_route_sharing(")
    end = source.index("@st.fragment", start)
    renderer = source[start:end]
    assert renderer.count("st.code(full_preview, language=None)") == 1
    assert 'st.code(pending["preview_message"]' not in renderer
    assert "Verified recipient:" in renderer
    assert "This action sends one real WhatsApp message through Meta." in renderer
    assert "Confirm and send selected route" in renderer


def test_changing_selected_route_invalidates_pending_confirmation():
    route_message = _message("Primary Route")
    recipient = "919876543210"
    pending = make_route_share_confirmation(
        selected_route_label="Primary Route", message=route_message,
        preview_message=route_share_message_preview(route_message),
        recipient_number=recipient, preferences_updated_at="2026-12-10T10:00:00+05:30",
    )
    assert pending["fingerprint"] == route_share_confirmation_fingerprint(
        selected_route_label="Primary Route",
        message=route_share_message_preview(route_message),
        recipient_number=recipient,
        preferences_updated_at="2026-12-10T10:00:00+05:30",
    )
    alternative_fingerprint = route_share_confirmation_fingerprint(
        selected_route_label="Alternative 1", message=route_share_message_preview(_message("Alternative 1")),
        recipient_number=recipient, preferences_updated_at="2026-12-10T10:00:00+05:30",
    )
    assert invalidate_route_share_confirmation(
        pending, current_fingerprint=alternative_fingerprint
    ) is None
    assert "919876543210" not in json.dumps(pending)


def test_confirmation_preview_is_the_exact_normalized_text_sent_to_template():
    details = _message("Alternative 1") + "\r\nTomTom traffic delay:\t8 minutes"
    preview = route_share_message_preview(details)
    pending = make_route_share_confirmation(
        selected_route_label="Alternative 1", message=preview,
        preview_message=preview, recipient_number="919876543210",
        preferences_updated_at=None,
    )
    sent = []

    class CaptureSender:
        config = _sender(lambda request, timeout: None).config

        def send(self, recipient, message):
            sent.append(message)
            return type("Result", (), {"status": "SENT", "provider_status_code": 200})()

    outcome = send_selected_route_once(
        sender=CaptureSender(), recipient_number=RECIPIENT,
        message=pending["message"], confirmation_id=pending["confirmation_id"],
        used_confirmation_ids=set(), confirmed=True, recipient_verified=True,
        alerts_enabled=True, consent_confirmed=True,
    )
    assert outcome.status == "ACCEPTED"
    assert pending["preview_message"] == preview
    assert sent == [pending["preview_message"]]
    assert "TomTom traffic delay: 8 minutes" in sent[0]


def test_successful_mocked_delivery_and_meta_failure_are_reported_safely():
    successful = _send(
        _sender(lambda request, timeout: _Response({"messages": [{"id": "wamid.mock"}]}))
    )
    assert successful.status == "ACCEPTED"
    assert successful.http_status == 200

    def fail(request, timeout):
        raise HTTPError(
            request.full_url, 401, "Unauthorized", {},
            io.BytesIO(b'{"error":{"message":"Invalid token","code":190}}'),
        )

    failed = _send(_sender(fail))
    assert failed.status == "FAILED"
    assert failed.error_category == "authentication_failed"
    assert failed.http_status == 401
    assert failed.meta_error_code == 190


def test_route_share_ui_shows_safe_delivery_failure_details():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    assert "FAILED — selected-route message was not accepted" in source
    assert "last_outcome.safe_detail" in source
    assert "last_outcome.meta_error_subcode" in source


def test_route_share_ui_guards_cancel_button_and_handles_empty_pending_state():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    guard = source.index("if pending is not None and cancel_col.button(")
    confirmation_lookup = source.index("pending['confirmation_id']", guard)
    assert confirmation_lookup > guard
    # If pending is None, that guarded branch is skipped and no key lookup occurs.
    state = {}
    cancel_route_share_confirmation(state, pending_key="pending")
    assert state == {}


def test_success_and_failure_outcomes_survive_pending_cleanup_and_rerender():
    for outcome in (
        RouteShareOutcome("ACCEPTED", http_status=200),
        RouteShareOutcome("FAILED", error_category="authentication_failed", http_status=401),
    ):
        state = {"pending": {"confirmation_id": "single-use"}}
        record_route_share_outcome(
            state,
            pending_key="pending",
            result_key="result",
            fingerprint="route-fingerprint",
            outcome=outcome,
        )
        assert "pending" not in state
        assert state["result"]["outcome"] is outcome
        # A subsequent render reads the saved outcome and has no pending send control.
        assert state.get("pending") is None
        assert state["result"]["fingerprint"] == "route-fingerprint"


def test_cancelled_confirmation_stays_cleared_after_rerender():
    state = {"pending": {"confirmation_id": "cancel-me"}}
    cancel_route_share_confirmation(state, pending_key="pending")
    cancel_route_share_confirmation(state, pending_key="pending")
    assert "pending" not in state


def test_failed_confirmation_id_cannot_trigger_second_send_attempt():
    calls = []

    def fail(request, timeout):
        calls.append(request)
        raise HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"code":190}}'))

    used = set()
    sender = _sender(fail)
    first = _send(sender, used)
    second = _send(sender, used)
    assert first.status == "FAILED"
    assert second.status == "DUPLICATE"
    assert len(calls) == 1
