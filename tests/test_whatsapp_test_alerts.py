"""Mocked coverage for the isolated manual simulated WhatsApp alert flow."""

import io
import json
from urllib.error import HTTPError

import pytest

from lifepilot.routing.whatsapp import (
    WhatsAppCloudConfig,
    WhatsAppCloudSender,
)
from lifepilot.routing.whatsapp_test_alerts import (
    SIMULATED_ALERT_SCENARIOS,
    build_simulated_alert,
    build_simulated_route_update,
    invalidate_stale_confirmation,
    make_simulated_confirmation,
    mask_recipient_number,
    send_simulated_alert_once,
    simulated_confirmation_matches,
)
from lifepilot.routing.whatsapp import WhatsAppDeliveryError


RECIPIENT = "+919876543210"


def _config(**overrides):
    values = {
        "access_token": "dummy-token-for-mocked-test",
        "phone_number_id": "1234567890",
        "api_version": "v25.0",
        "template_name": "route_monitoring_update",
        "template_language": "en",
        "template_has_body_parameter": True,
    }
    values.update(overrides)
    return WhatsAppCloudConfig(**values)


@pytest.mark.parametrize("scenario", list(SIMULATED_ALERT_SCENARIOS))
def test_each_scenario_is_explicitly_simulated(scenario):
    message = build_simulated_alert(scenario)
    route_update = build_simulated_route_update(scenario)
    assert "SIMULATED TEST ALERT" in message
    assert route_update.startswith("SIMULATED TEST ALERT — ")
    assert "simulated" in message.casefold()
    assert "example" in message.casefold()
    assert "Your LifePilot route monitoring service has detected an update." in message


def test_unknown_scenario_is_rejected():
    with pytest.raises(ValueError, match="available simulated"):
        build_simulated_alert("unrecognized")


def test_changing_selected_scenario_invalidates_old_confirmation():
    state = {
        "_whatsapp_simulated_alert_pending": make_simulated_confirmation(
            "congestion_increase", "confirm-old"
        )
    }
    assert simulated_confirmation_matches(
        state["_whatsapp_simulated_alert_pending"], "congestion_increase"
    )
    assert invalidate_stale_confirmation(state, "faster_alternative")
    assert "_whatsapp_simulated_alert_pending" not in state

    new_confirmation = make_simulated_confirmation("faster_alternative", "confirm-new")
    state["_whatsapp_simulated_alert_pending"] = new_confirmation
    assert not invalidate_stale_confirmation(state, "faster_alternative")
    assert simulated_confirmation_matches(new_confirmation, "faster_alternative")
    assert "faster alternative" in new_confirmation["message"].casefold()
    assert "congestion increase" not in new_confirmation["message"].casefold()
    assert new_confirmation["route_update"] in new_confirmation["message"]


def test_saved_preference_change_invalidates_pending_simulated_confirmation():
    pending = make_simulated_confirmation("faster_alternative", "pref-confirm")
    pending["preferences_updated_at"] = "2026-12-10T09:00:00+00:00"
    state = {"_whatsapp_simulated_alert_pending": pending}
    assert invalidate_stale_confirmation(
        state,
        "faster_alternative",
        preferences_updated_at="2026-12-10T09:01:00+00:00",
    )
    assert "_whatsapp_simulated_alert_pending" not in state


def test_recipient_masking_does_not_return_full_number():
    masked = mask_recipient_number(RECIPIENT)
    assert masked.endswith("3210")
    assert RECIPIENT not in masked


def test_missing_configuration_blocks_without_sending():
    calls = []
    outcome = send_simulated_alert_once(
        config=_config(access_token=None), recipient_number=RECIPIENT,
        route_update=build_simulated_route_update("congestion_increase"),
        alerts_enabled=True, consent_confirmed=True, confirmed=True,
        confirmation_id="missing-config", used_confirmation_ids=set(),
        sender=lambda *args: calls.append(args),
    )
    assert outcome.status == "BLOCKED"
    assert outcome.error_category == "configuration_missing"
    assert calls == []


@pytest.mark.parametrize("enabled,consent", [(False, True), (True, False), (False, False)])
def test_missing_opt_in_or_consent_blocks_send(enabled, consent):
    calls = []
    outcome = send_simulated_alert_once(
        config=_config(), recipient_number=RECIPIENT,
        route_update=build_simulated_route_update("faster_alternative"),
        alerts_enabled=enabled, consent_confirmed=consent, confirmed=True,
        confirmation_id="no-consent", used_confirmation_ids=set(),
        sender=lambda *args: calls.append(args),
    )
    assert outcome.status == "BLOCKED"
    assert outcome.error_category == "explicit_consent_required"
    assert calls == []


def test_cancellation_does_not_send_or_consume_confirmation():
    calls = []
    used = set()
    outcome = send_simulated_alert_once(
        config=_config(), recipient_number=RECIPIENT,
        route_update=build_simulated_route_update("earlier_departure"),
        alerts_enabled=True, consent_confirmed=True, confirmed=False,
        confirmation_id="cancelled", used_confirmation_ids=used,
        sender=lambda *args: calls.append(args),
    )
    assert outcome.status == "CANCELLED"
    assert calls == []
    assert "cancelled" not in used


@pytest.mark.parametrize("scenario", list(SIMULATED_ALERT_SCENARIOS))
def test_success_uses_exact_approved_template_payload_for_each_scenario(scenario):
    calls = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"messages":[{"id":"wamid.mocked"}]}'

    def opener(request, timeout):
        calls.append((request, timeout))
        return Response()

    config = _config()
    route_update = build_simulated_route_update(scenario)
    sender = WhatsAppCloudSender(config, opener=opener)
    used = set()
    outcome = send_simulated_alert_once(
        config=config, recipient_number=RECIPIENT, route_update=route_update,
        alerts_enabled=True, consent_confirmed=True, confirmed=True,
        confirmation_id="successful-send", used_confirmation_ids=used, sender=sender,
    )

    assert outcome.status == "ACCEPTED"
    assert outcome.http_status == 200
    assert len(calls) == 1
    payload = json.loads(calls[0][0].data.decode("utf-8"))
    assert payload["template"]["name"] == "route_monitoring_update"
    assert payload["template"]["language"]["code"] == "en"
    assert payload["template"]["components"] == [{
        "type": "body",
        "parameters": [{"type": "text", "text": route_update}],
    }]
    assert route_update.strip()
    assert "Your LifePilot route monitoring service has detected an update." not in route_update
    assert "Please open LifePilot to review the latest monitoring results." not in route_update
    assert payload["to"] == "919876543210"
    assert calls[0][0].full_url == (
        "https://graph.facebook.com/v25.0/1234567890/messages"
    )
    assert calls[0][0].get_header("Authorization") == "Bearer dummy-token-for-mocked-test"


@pytest.mark.parametrize(
    "status,category", [(401, "authentication_failed"), (429, "rate_limited"), (500, "provider_http_error")]
)
def test_meta_http_errors_are_reported_without_retry(status, category):
    calls = []

    def opener(request, timeout):
        calls.append(request)
        raise HTTPError(
            request.full_url, status, "mocked", {},
            io.BytesIO(json.dumps({
                "error": {
                    "message": "mocked provider failure",
                    "type": "OAuthException",
                    "code": 190 if status == 401 else 131000,
                    "error_subcode": 463 if status == 401 else None,
                    "error_data": {"details": "mocked safe diagnostic"},
                }
            }).encode("utf-8")),
        )

    config = _config()
    used = set()
    outcome = send_simulated_alert_once(
        config=config, recipient_number=RECIPIENT,
        route_update=build_simulated_route_update("earlier_departure"),
        alerts_enabled=True, consent_confirmed=True, confirmed=True,
        confirmation_id=f"http-{status}", used_confirmation_ids=used,
        sender=WhatsAppCloudSender(config, opener=opener),
    )
    assert outcome.status == "FAILED"
    assert outcome.error_category == category
    assert outcome.http_status == status
    assert len(calls) == 1
    if status == 401:
        assert outcome.meta_error_code == 190
        assert outcome.meta_error_subcode == 463
        assert "session is expired or invalid" in outcome.user_facing_explanation
        assert "mocked safe diagnostic" in outcome.safe_detail


def test_authentication_details_and_expiry_explanation_are_sanitized():
    secret = "dummy-token-for-mocked-test"
    recipient = "919876543210"

    def opener(request, timeout):
        error_body = {
            "error": {
                "message": "OAuth token rejected",
                "type": "OAuthException",
                "code": 190,
                "error_subcode": 463,
                "error_data": {
                    "details": f"Expired token {secret} for recipient {recipient}"
                },
            }
        }
        raise HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            {},
            io.BytesIO(json.dumps(error_body).encode("utf-8")),
        )

    config = _config(access_token=secret)
    outcome = send_simulated_alert_once(
        config=config,
        recipient_number="+" + recipient,
        route_update=build_simulated_route_update("congestion_increase"),
        alerts_enabled=True,
        consent_confirmed=True,
        confirmed=True,
        confirmation_id="sanitized-auth-error",
        used_confirmation_ids=set(),
        sender=WhatsAppCloudSender(config, opener=opener),
    )
    assert outcome.status == "FAILED"
    assert outcome.meta_error_code == 190
    assert outcome.meta_error_subcode == 463
    assert "expired or invalid" in outcome.user_facing_explanation
    assert outcome.safe_detail.count("[redacted]") == 2
    assert secret not in outcome.safe_detail
    assert recipient not in outcome.safe_detail


def test_wrong_template_configuration_blocks_without_request():
    calls = []
    outcome = send_simulated_alert_once(
        config=_config(template_language="en_US"), recipient_number=RECIPIENT,
        route_update=build_simulated_route_update("congestion_increase"),
        alerts_enabled=True, consent_confirmed=True, confirmed=True,
        confirmation_id="wrong-template-locale", used_confirmation_ids=set(),
        sender=lambda *args: calls.append(args),
    )
    assert outcome.status == "BLOCKED"
    assert outcome.error_category == "template_configuration_mismatch"
    assert calls == []


def test_duplicate_confirmation_id_only_sends_once():
    calls = []

    class Sender:
        def send(self, recipient, message):
            calls.append((recipient, message))
            return object()

    used = set()
    kwargs = {
        "config": _config(), "recipient_number": RECIPIENT,
        "route_update": build_simulated_route_update("faster_alternative"),
        "alerts_enabled": True, "consent_confirmed": True, "confirmed": True,
        "confirmation_id": "one-confirmation", "used_confirmation_ids": used,
        "sender": Sender(),
    }
    first = send_simulated_alert_once(**kwargs)
    second = send_simulated_alert_once(**kwargs)
    assert first.status == "ACCEPTED"
    assert second.status == "DUPLICATE_BLOCKED"
    assert len(calls) == 1
    assert calls[0][1] == kwargs["route_update"]
    assert calls[0][1] in build_simulated_alert("faster_alternative")


@pytest.mark.parametrize(
    "error,category",
    [
        (WhatsAppDeliveryError("authentication_failed", 401, provider_error_code=190), "authentication_failed"),
        (WhatsAppDeliveryError("provider_error"), "provider_error"),
    ],
)
def test_mapped_and_unmapped_delivery_errors_never_report_acceptance(error, category):
    class FailingSender:
        def send(self, recipient, message):
            raise error

    outcome = send_simulated_alert_once(
        config=_config(),
        recipient_number=RECIPIENT,
        route_update=build_simulated_route_update("congestion_increase"),
        alerts_enabled=True,
        consent_confirmed=True,
        confirmed=True,
        confirmation_id=f"failed-{category}",
        used_confirmation_ids=set(),
        sender=FailingSender(),
    )
    assert outcome.status == "FAILED"
    assert outcome.status != "ACCEPTED"
    assert outcome.error_category == category


def test_settings_test_ui_requires_preview_confirmation_and_records_status_by_outcome():
    from pathlib import Path

    source = Path("app.py").read_text(encoding="utf-8")
    section = source.split("def _render_whatsapp_alert_settings", 1)[1].split(
        "def _render_whatsapp_test_alerts", 1
    )[0]
    assert "_whatsapp_settings_test_pending" in section
    assert "st.code(pending_test[\"message\"]" in section
    assert "mask_recipient_number(latest_preferences['recipient_number'])" in section
    assert "Confirm and send test message" in section
    assert 'status="SENT"' not in section
    assert 'status="FAILED"' not in section
    assert 'status="DISABLED"' not in section
    assert 'status=status' in section
    assert '"SENT" if outcome.status == "ACCEPTED"' in section
    assert "except WhatsAppDeliveryError" not in section
