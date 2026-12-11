"""Mocked tests for the route map payload and Meta WhatsApp alert path."""

import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from lifepilot.config import Settings
from lifepilot.future_travel import FutureTravelAssessment
from lifepilot.routing.base import (
    GeocodedLocation,
    RouteAlternative,
    RoutePoint,
    RouteRecommendation,
)
from lifepilot.routing.job_store import SQLiteMonitoringJobStore
from lifepilot.routing.monitoring import TrafficCheckResult
from lifepilot.routing.route_map import build_route_map_payload
from lifepilot.routing.whatsapp import (
    WhatsAppCloudConfig,
    WhatsAppCloudSender,
    WhatsAppDeliveryError,
    format_traffic_alert,
    format_weather_alert,
    validate_recipient_number,
    whatsapp_config_from_settings,
)
from lifepilot.routing.worker import _deliver_whatsapp_alert


NOW = datetime(2026, 11, 6, 9, 0, tzinfo=timezone.utc)
ORIGIN = GeocodedLocation(
    formatted_address="Confirmed origin", latitude=13.01, longitude=80.21,
    user_confirmed=True,
)
DESTINATION = GeocodedLocation(
    formatted_address="Confirmed destination", latitude=13.08, longitude=80.27,
    user_confirmed=True,
)


def _recommendation(with_geometry=True):
    geometry = [
        RoutePoint(latitude=13.01, longitude=80.21),
        RoutePoint(latitude=13.04, longitude=80.24),
        RoutePoint(latitude=13.08, longitude=80.27),
    ] if with_geometry else []
    return RouteRecommendation(
        summary="Confirmed trip", estimated_duration_minutes=40,
        distance_kilometers=20.5, provider_name="TomTom Calculate Route",
        resolved_origin=ORIGIN.display_label,
        resolved_destination=DESTINATION.display_label,
        geometry=geometry,
        alternatives=[RouteAlternative(
            label="Alternative 1", estimated_duration_minutes=45,
            distance_kilometers=22.1, geometry=geometry,
        )],
    )


def test_route_map_uses_actual_geometries_and_highlights_selected_alternative():
    payload = build_route_map_payload(
        _recommendation(), origin=ORIGIN, destination=DESTINATION,
        selected_route_label="Alternative 1",
    )
    assert payload["available"] is True
    assert len(payload["routes"]) == 2
    assert payload["routes"][0]["selected"] is False
    assert payload["routes"][1]["selected"] is True
    assert payload["routes"][1]["points"][1] == [13.04, 80.24]
    assert payload["routes"][0]["color"] != payload["routes"][1]["color"]
    assert payload["origin"]["latitude"] == 13.01
    assert payload["destination"]["longitude"] == 80.27


def test_route_map_refuses_to_draw_lines_when_geometry_is_missing():
    payload = build_route_map_payload(
        _recommendation(with_geometry=False), origin=ORIGIN,
        destination=DESTINATION, selected_route_label="Primary Route",
    )
    assert payload["available"] is False
    assert payload["routes"] == []
    assert payload["unavailable_route_labels"] == ["Primary Route", "Alternative 1"]


def test_map_is_unavailable_if_primary_geometry_is_missing_even_when_alternative_exists():
    recommendation = _recommendation()
    recommendation.geometry = []
    payload = build_route_map_payload(
        recommendation, origin=ORIGIN, destination=DESTINATION,
        selected_route_label="Alternative 1",
    )
    assert payload["available"] is False


def test_map_component_and_route_page_are_wired_for_click_selection():
    from pathlib import Path

    source = Path("lifepilot/routing/route_map_component.py").read_text(encoding="utf-8")
    app_source = Path("app.py").read_text(encoding="utf-8")
    assert "L.polyline(route.points" in source
    assert 'setTriggerValue("selected_route", route.label)' in source
    assert "weight:route.selected?8:5" in source
    assert "_render_route_map_and_select" in app_source
    assert "build_route_map_payload" in app_source


def test_config_keeps_credentials_out_of_repr_and_handles_missing_values():
    config = WhatsAppCloudConfig(
        access_token="sensitive-token", phone_number_id="12345",
        api_version="v25.0", template_name="lifepilot_alert",
    )
    assert config.is_configured
    assert "sensitive-token" not in repr(config)
    assert "12345" not in repr(config)
    missing = whatsapp_config_from_settings(Settings(openai_api_key=None, openai_model=None))
    assert not missing.is_configured
    assert "WHATSAPP_ACCESS_TOKEN" in missing.missing_fields
    assert "WHATSAPP_ALERT_TEMPLATE_NAME" in missing.missing_fields

    parameterless_settings = Settings(
        openai_api_key=None,
        openai_model=None,
        whatsapp_access_token="mock-token",
        whatsapp_phone_number_id="12345",
        whatsapp_api_version="v25.0",
        whatsapp_alert_template_name="hello_world",
        whatsapp_template_language="en_US",
        whatsapp_template_has_body_parameter=False,
    )
    parameterless_config = whatsapp_config_from_settings(parameterless_settings)
    assert parameterless_config.is_configured
    assert parameterless_config.template_name == "hello_world"
    assert parameterless_config.template_has_body_parameter is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("+919876543210", "919876543210"), ("+1 (202) 555-0100", "12025550100")],
)
def test_recipient_number_is_validated_and_normalized(raw, expected):
    assert validate_recipient_number(raw) == expected


@pytest.mark.parametrize("raw", ["", "123", "+0123456789", "+91 123 ABC", "++919876543210"])
def test_recipient_number_rejects_invalid_values(raw):
    with pytest.raises(ValueError):
        validate_recipient_number(raw)


class _Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


def _config():
    return WhatsAppCloudConfig(
        access_token="mock-secret-token", phone_number_id="123456",
        api_version="v25.0", template_name="lifepilot_alert",
    )


def test_cloud_sender_posts_approved_template_and_records_provider_acceptance():
    calls = []

    def opener(request, timeout):
        calls.append((request, timeout))
        return _Response({"messaging_product": "whatsapp", "messages": [{"id": "wamid.mock"}]})

    result = WhatsAppCloudSender(_config(), opener=opener).send(
        "+919876543210", "LifePilot test alert"
    )
    request, timeout = calls[0]
    body = json.loads(request.data)
    assert request.full_url == "https://graph.facebook.com/v25.0/123456/messages"
    assert request.get_header("Authorization") == "Bearer mock-secret-token"
    assert body["to"] == "919876543210"
    assert body["type"] == "template"
    assert body["template"]["name"] == "lifepilot_alert"
    assert body["template"]["components"][0]["parameters"][0]["text"] == "LifePilot test alert"
    assert timeout == 10.0
    assert result.status == "SENT"
    assert result.provider_message_id == "wamid.mock"
    assert result.provider_status_code == 200


def test_cloud_sender_omits_components_for_parameterless_template():
    calls = []

    def opener(request, timeout):
        calls.append((request, timeout))
        return _Response({"messaging_product": "whatsapp", "messages": [{"id": "wamid.test"}]})

    config = WhatsAppCloudConfig(
        access_token="mock-secret-token",
        phone_number_id="123456",
        api_version="v25.0",
        template_name="hello_world",
        template_language="en_US",
        template_has_body_parameter=False,
    )
    result = WhatsAppCloudSender(config, opener=opener).send(
        "+919876543210", "This text is not inserted into a parameterless template."
    )

    request, _ = calls[0]
    body = json.loads(request.data)
    assert body["template"] == {
        "name": "hello_world",
        "language": {"code": "en_US"},
    }
    assert "components" not in body["template"]
    assert result.status == "SENT"


@pytest.mark.parametrize(
    ("template_name", "template_language", "template_has_body_parameter", "missing_field"),
    [
        ("bad template name", "en_US", True, "WHATSAPP_ALERT_TEMPLATE_NAME"),
        ("hello_world", "not a locale", False, "WHATSAPP_TEMPLATE_LANGUAGE"),
        ("hello_world", "en_US", "false", "WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER"),
    ],
)
def test_invalid_template_configuration_is_rejected_without_request(
    template_name, template_language, template_has_body_parameter, missing_field
):
    config = WhatsAppCloudConfig(
        access_token="mock-secret-token",
        phone_number_id="123456",
        api_version="v25.0",
        template_name=template_name,
        template_language=template_language,
        template_has_body_parameter=template_has_body_parameter,
    )
    assert not config.is_configured
    assert missing_field in config.missing_fields

    def unexpected_request(*args, **kwargs):
        raise AssertionError("Invalid template configuration must not send a request")

    with pytest.raises(WhatsAppDeliveryError, match="not_configured"):
        WhatsAppCloudSender(config, opener=unexpected_request).send(
            "+919876543210", "test"
        )


@pytest.mark.parametrize(
    ("status", "expected"), [
        (401, "authentication_failed"),
        (403, "permissions_error"),
        (429, "rate_limited"),
    ]
)
def test_cloud_sender_sanitizes_authentication_and_rate_limit_errors(status, expected):
    def opener(request, timeout):
        raise HTTPError(request.full_url, status, "contains secret", {}, io.BytesIO(b'{"error":"private"}'))

    with pytest.raises(WhatsAppDeliveryError) as exc_info:
        WhatsAppCloudSender(_config(), opener=opener).send(
            "+919876543210", "alert"
        )
    assert exc_info.value.category == expected
    assert "mock-secret-token" not in str(exc_info.value)
    assert "private" not in str(exc_info.value)


def test_authentication_error_preserves_sanitized_meta_code_and_expiry_detail():
    def opener(request, timeout):
        response = {
            "error": {
                "message": (
                    "Error validating access token: session expired; "
                    "token=mock-secret-token recipient=+919876543210 "
                    "phone=123456 text=Private alert detail "
                    "url=https://graph.facebook.com/private"
                ),
                "type": "OAuthException",
                "code": 190,
                "error_subcode": 463,
                "fbtrace_id": "trace-do-not-display",
            }
        }
        raise HTTPError(
            request.full_url, 401, "Unauthorized", {},
            io.BytesIO(json.dumps(response).encode("utf-8")),
        )

    with pytest.raises(WhatsAppDeliveryError) as exc_info:
        WhatsAppCloudSender(_config(), opener=opener).send(
            "+919876543210", "Private alert detail"
        )
    error = exc_info.value
    assert error.category == "authentication_failed"
    assert error.status_code == 401
    assert error.provider_error_code == 190
    assert error.provider_error_subcode == 463
    assert error.provider_error_type == "OAuthException"
    assert "session expired" in error.safe_detail
    assert "mock-secret-token" not in error.safe_detail
    assert "919876543210" not in error.safe_detail
    assert "123456" not in error.safe_detail
    assert "Private alert detail" not in error.safe_detail
    assert "graph.facebook.com" not in error.safe_detail
    assert "trace-do-not-display" not in error.safe_detail


def test_authentication_error_without_json_body_remains_safely_classified():
    def opener(request, timeout):
        raise HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b"not-json"))

    with pytest.raises(WhatsAppDeliveryError) as exc_info:
        WhatsAppCloudSender(_config(), opener=opener).send(
            "+919876543210", "alert"
        )
    assert exc_info.value.category == "authentication_failed"
    assert exc_info.value.safe_detail is None


def test_cloud_sender_handles_timeouts_and_missing_credentials_without_request():
    def timeout(request, timeout):
        raise TimeoutError()

    with pytest.raises(WhatsAppDeliveryError, match="network_or_timeout"):
        WhatsAppCloudSender(_config(), opener=timeout).send("+919876543210", "alert")
    with pytest.raises(WhatsAppDeliveryError, match="not_configured"):
        WhatsAppCloudSender(WhatsAppCloudConfig()).send("+919876543210", "alert")


def _assessment(risk, *, precip_probability=10, precip_mm=0.0, wind=None, visibility=None):
    from lifepilot.weather import HourlyWeatherForecast

    forecast = HourlyWeatherForecast(
        forecast_time=NOW,
        temperature_c=30,
        precipitation_probability_percent=precip_probability,
        weather_code=61 if risk in {"moderate", "high"} else 0,
        precipitation_mm=precip_mm,
        wind_speed_kmh=wind,
        visibility_m=visibility,
    )
    return FutureTravelAssessment(
        appointment_at=NOW + timedelta(days=1), checked_at=NOW,
        estimated_duration_minutes=45,
        recommended_departure_at=NOW + timedelta(days=1, minutes=-65),
        safety_buffer_minutes=20, departure_is_feasible=True,
        weather_risk=risk, origin_weather=forecast, destination_weather=forecast,
        weather_summary="Provider forecast summary", recommendation="Review departure.",
    )


def test_weather_alert_requires_risk_increase_and_actual_forecast_evidence():
    alert = format_weather_alert(
        _assessment("low", precip_probability=10),
        _assessment("high", precip_probability=80, precip_mm=4.5, wind=45, visibility=2200),
    )
    assert alert is not None
    assert alert.category == "weather"
    assert "80%" in alert.message
    assert "wind 45 km/h" in alert.message
    assert "visibility 2200 m" in alert.message
    assert format_weather_alert(_assessment("moderate"), _assessment("low")) is None
    assert format_weather_alert(
        _assessment("low"), _assessment("unavailable", precip_probability=None, precip_mm=None)
    ) is None

    same_band_previous = _assessment("moderate", precip_probability=40)
    same_band_current = _assessment("moderate", precip_probability=65)
    worsened = format_weather_alert(same_band_previous, same_band_current)
    assert worsened is not None
    assert "increased from 40% to 65%" in worsened.message


def test_traffic_alert_uses_measured_duration_change_and_appointment_departure():
    result = TrafficCheckResult(
        status="replan", message="Route duration increased", checked_at=NOW,
        previous_recommendation=_recommendation(), previous_duration_minutes=70,
        latest_duration_minutes=95, significant_duration_increase=True,
    )
    previous = _assessment("low")
    current = _assessment("low")
    current = current.model_copy(update={
        "recommended_departure_at": previous.recommended_departure_at - timedelta(minutes=20)
    })
    alert = format_traffic_alert(result, previous=previous, current=current)
    assert alert is not None
    assert "95 minutes, up from 70 minutes" in alert.message
    assert "Recommended departure changed" in alert.message
    assert format_traffic_alert(result.model_copy(update={"significant_duration_increase": False})) is None

    departure_only = format_traffic_alert(
        result.model_copy(update={"significant_duration_increase": False}),
        previous=previous,
        current=current,
        departure_change_threshold_minutes=10,
    )
    assert departure_only is not None
    assert "Recommended departure changed" in departure_only.message


def test_traffic_alert_includes_significant_alternative_route_context():
    alternative = RouteAlternative(
        label="Alternative 1", estimated_duration_minutes=35,
        distance_kilometers=18.2,
    )
    alert = format_traffic_alert(
        TrafficCheckResult(
            status="replan", message="Alternative is faster", checked_at=NOW,
            previous_recommendation=_recommendation(),
            recommended_alternative=alternative,
        )
    )
    assert alert is not None
    assert alert.category == "traffic"
    assert "Alternative 1" in alert.message
    assert "35 minutes" in alert.message
    assert "18.2 km" in alert.message


def test_sqlite_preferences_consent_event_status_and_dedup_cooldown(tmp_path):
    store = SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")
    assert store.get_whatsapp_preferences()["enabled"] is False
    with pytest.raises(ValueError, match="consent"):
        store.save_whatsapp_preferences(
            recipient_number="+919876543210", enabled=True,
            consent_confirmed=False, weather_enabled=True, traffic_enabled=True,
            appointments_enabled=True,
        )
    store.save_whatsapp_preferences(
        recipient_number="+919876543210", enabled=True,
        consent_confirmed=True, weather_enabled=True, traffic_enabled=True,
        appointments_enabled=True, cooldown_minutes=30, now=NOW,
    )
    assert store.get_whatsapp_preferences()["recipient_number"] == "919876543210"
    assert store.whatsapp_alert_permitted("job", "weather", "low->high", now=NOW, cooldown_minutes=30)
    store.record_whatsapp_notification(
        "job", "weather", "low->high", status="SENT", now=NOW,
        provider_message_id="wamid.mock",
    )
    assert not store.whatsapp_alert_permitted(
        "job", "weather", "low->high", now=NOW + timedelta(minutes=1), cooldown_minutes=30
    )
    assert store.latest_whatsapp_notification("job")["status"] == "SENT"
    store.clear_whatsapp_alert_condition("job", "weather")
    assert not store.whatsapp_alert_permitted(
        "job", "weather", "low->high", now=NOW + timedelta(minutes=1), cooldown_minutes=30
    )
    assert store.whatsapp_alert_permitted(
        "job", "weather", "low->high", now=NOW + timedelta(minutes=31), cooldown_minutes=30
    )


def test_worker_respects_opt_in_and_deduplicates_successful_alerts(tmp_path):
    store = SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")
    store.save_whatsapp_preferences(
        recipient_number="+919876543210", enabled=True, consent_confirmed=True,
        weather_enabled=False, traffic_enabled=True, appointments_enabled=True,
        now=NOW,
    )
    job = SimpleNamespace(job_id="job-1", job_kind="future_appointment")

    class FakeSender:
        config = SimpleNamespace(is_configured=True, recipient_number=None)

        def __init__(self):
            self.calls = []

        def send(self, recipient, message):
            self.calls.append((recipient, message))
            return SimpleNamespace(provider_message_id="wamid.mock")

    sender = FakeSender()
    alert = format_traffic_alert(
        TrafficCheckResult(
            status="replan", message="increased", checked_at=NOW,
            previous_recommendation=_recommendation(), previous_duration_minutes=60,
            latest_duration_minutes=90, significant_duration_increase=True,
        )
    )
    assert _deliver_whatsapp_alert(
        store, job, alert, sender=sender, now=NOW, cooldown_minutes=30
    ) == (0, 0)
    assert not sender.calls
    assert store.latest_whatsapp_notification(job.job_id)["error_category"] == "recipient_not_verified"
    store.save_whatsapp_preferences(
        recipient_number="+919876543210", enabled=True, consent_confirmed=True,
        recipient_verified=True, weather_enabled=False, traffic_enabled=True,
        appointments_enabled=True, now=NOW + timedelta(minutes=1),
    )
    assert _deliver_whatsapp_alert(
        store, job, alert, sender=sender,
        now=NOW + timedelta(minutes=1), cooldown_minutes=30
    ) == (1, 0)
    assert sender.calls[0][0] == "919876543210"
    assert _deliver_whatsapp_alert(
        store, job, alert, sender=sender, now=NOW + timedelta(minutes=2), cooldown_minutes=30
    ) == (0, 0)
    assert len(sender.calls) == 1

    store.save_whatsapp_preferences(
        recipient_number="+919876543210", enabled=False, consent_confirmed=False,
        recipient_verified=False, weather_enabled=False, traffic_enabled=True, appointments_enabled=True,
        now=NOW + timedelta(minutes=70),
    )
    store.clear_whatsapp_alert_condition(job.job_id, "traffic")
    new_alert = alert.__class__(category="traffic", signature="traffic:90->130", message="alert")
    assert _deliver_whatsapp_alert(
        store, job, new_alert, sender=sender,
        now=NOW + timedelta(minutes=70), cooldown_minutes=30,
    ) == (0, 0)
    assert len(sender.calls) == 1
    assert store.latest_whatsapp_notification(job.job_id)["status"] == "DISABLED"


def test_worker_uses_saved_sixty_minute_cooldown_for_changed_traffic_condition(tmp_path):
    store = SQLiteMonitoringJobStore(tmp_path / "cooldown.sqlite3")
    store.save_whatsapp_preferences(
        recipient_number="+919876543210", enabled=True, consent_confirmed=True,
        recipient_verified=True, weather_enabled=False, traffic_enabled=True,
        appointments_enabled=True, cooldown_minutes=60, now=NOW,
    )
    job = SimpleNamespace(job_id="cooldown-job", job_kind="route")

    class FakeSender:
        config = SimpleNamespace(is_configured=True, recipient_number=None)

        def __init__(self):
            self.calls = []

        def send(self, recipient, message):
            self.calls.append((recipient, message))
            return SimpleNamespace(provider_message_id="wamid.mock")

    sender = FakeSender()

    def alert(duration):
        return format_traffic_alert(
            TrafficCheckResult(
                status="replan", message="increased", checked_at=NOW,
                previous_recommendation=_recommendation(),
                previous_duration_minutes=60, latest_duration_minutes=duration,
                significant_duration_increase=True,
            )
        )

    assert _deliver_whatsapp_alert(
        store, job, alert(75), sender=sender, now=NOW, cooldown_minutes=5
    ) == (1, 0)
    assert _deliver_whatsapp_alert(
        store, job, alert(85), sender=sender,
        now=NOW + timedelta(minutes=30), cooldown_minutes=5,
    ) == (0, 0)
    assert len(sender.calls) == 1


def test_worker_records_missing_configuration_and_delivery_failure_safely(tmp_path):
    store = SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")
    store.save_whatsapp_preferences(
        recipient_number="+919876543210", enabled=True, consent_confirmed=True,
        recipient_verified=True, weather_enabled=False, traffic_enabled=True, appointments_enabled=True,
        now=NOW,
    )
    job = SimpleNamespace(job_id="job-2", job_kind="future_appointment")
    alert = format_traffic_alert(
        TrafficCheckResult(
            status="replan", message="increased", checked_at=NOW,
            previous_recommendation=_recommendation(), previous_duration_minutes=50,
            latest_duration_minutes=85, significant_duration_increase=True,
        )
    )
    unconfigured = WhatsAppCloudSender(WhatsAppCloudConfig())
    assert _deliver_whatsapp_alert(
        store, job, alert, sender=unconfigured, now=NOW, cooldown_minutes=30
    ) == (0, 0)
    assert store.latest_whatsapp_notification(job.job_id)["status"] == "DISABLED"
    assert store.latest_whatsapp_notification(job.job_id)["error_category"] == "configuration_missing"

    store.clear_whatsapp_alert_condition(job.job_id, "traffic")
    failing = SimpleNamespace(
        config=SimpleNamespace(is_configured=True, recipient_number=None),
        send=lambda *args: (_ for _ in ()).throw(WhatsAppDeliveryError("rate_limited", 429)),
    )
    assert _deliver_whatsapp_alert(
        store, job, alert, sender=failing,
        now=NOW + timedelta(minutes=40), cooldown_minutes=30,
    ) == (0, 1)
    latest = store.latest_whatsapp_notification(job.job_id)
    assert latest["status"] == "FAILED"
    assert latest["error_category"] == "rate_limited"
    assert latest["provider_status_code"] == 429


def test_route_monitoring_page_contains_separate_whatsapp_settings_and_test_action():
    from pathlib import Path

    app_source = Path("app.py").read_text(encoding="utf-8")
    assert "WhatsApp alert settings" in app_source
    assert "Save WhatsApp alert settings" in app_source
    assert "Send a test WhatsApp notification" in app_source
    assert "I received the LifePilot test message" in app_source
    assert "Save Route on WhatsApp" not in app_source
    assert "latest.get(\"provider_error_code\")" in app_source
    assert "outcome.meta_error_code" in app_source
    assert "outcome.safe_detail" in app_source
    test_action = app_source.split(
        'if st.button("Send a test WhatsApp notification"', 1
    )[1].split("def _render_future_travel_assessment", 1)[0]
    assert "st.rerun()" not in test_action
