from datetime import date, datetime, time
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from lifepilot.future_travel import FutureTravelAssessment
from lifepilot.routing.base import GeocodedLocation, RouteRecommendation
from lifepilot.sharing import (
    google_maps_directions_url,
    route_share_options,
    travel_summary_message,
    whatsapp_click_to_chat_url,
)
from lifepilot.travel import TravelRouteRequest


ZONE = ZoneInfo("Asia/Kolkata")


def _origin():
    return GeocodedLocation(
        formatted_address="Mylapore, Chennai, Tamil Nadu, India",
        latitude=13.0339,
        longitude=80.2619,
        user_confirmed=True,
    )


def _destination():
    return GeocodedLocation(
        formatted_address="TCS Chennai, Chennai, Tamil Nadu, India",
        latitude=13.0827,
        longitude=80.2707,
        user_confirmed=True,
    )


def _recommendation():
    return RouteRecommendation(
        summary="TomTom result",
        estimated_duration_minutes=48,
        distance_kilometers=27.05,
        provider_name="TomTom Calculate Route",
        resolved_origin="Mylapore, Chennai",
        resolved_destination="TCS Chennai",
        alternatives=[
            {
                "label": "Alternative 1",
                "estimated_duration_minutes": 55,
                "distance_kilometers": 25.3,
            }
        ],
    )


def _future_assessment(weather_risk="moderate"):
    return FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, 0, tzinfo=ZONE),
        checked_at=datetime(2026, 11, 6, 8, 0, tzinfo=ZONE),
        estimated_duration_minutes=48,
        recommended_departure_at=datetime(2026, 11, 7, 7, 52, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk=weather_risk,
        weather_summary="Mock forecast details.",
        recommendation="Mock recommendation.",
    )


def test_google_maps_url_encodes_addresses_and_sets_driving_mode():
    url = google_maps_directions_url(_origin(), _destination())
    parsed = urlsplit(url)
    params = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "www.google.com"
    assert parsed.path == "/maps/dir/"
    assert params == {
        "api": ["1"],
        "origin": ["Mylapore, Chennai, Tamil Nadu, India"],
        "destination": ["TCS Chennai, Chennai, Tamil Nadu, India"],
        "travelmode": ["driving"],
    }
    assert "Mylapore%2C+Chennai" in url


def test_google_maps_uses_confirmed_coordinates_for_map_pins_and_gps():
    map_pin = GeocodedLocation(
        formatted_address="Map-selected destination (13.100000, 80.200000)",
        latitude=13.1,
        longitude=80.2,
        location_source="map_pin",
        user_confirmed=True,
    )
    gps = GeocodedLocation(
        formatted_address="Current location (13.000000, 80.000000)",
        latitude=13.0,
        longitude=80.0,
        user_confirmed=True,
    )
    params = parse_qs(urlsplit(google_maps_directions_url(gps, map_pin)).query)
    assert params["origin"] == ["13.000000,80.000000"]
    assert params["destination"] == ["13.100000,80.200000"]


def test_missing_route_endpoints_rejected_for_navigation_and_summary():
    with pytest.raises(ValueError, match="origin and destination"):
        google_maps_directions_url(None, _destination())
    with pytest.raises(ValueError, match="origin and destination"):
        travel_summary_message(
            origin=_origin(),
            destination=None,
            selected_route=route_share_options(_recommendation())[0],
            maps_url="https://example.invalid",
        )


def test_alternative_selection_uses_its_own_duration_distance_and_name():
    recommendation = _recommendation()
    selected = next(
        option for option in route_share_options(recommendation)
        if option.label == "Alternative 1"
    )
    maps_url = google_maps_directions_url(_origin(), _destination())
    summary = travel_summary_message(
        origin=_origin(), destination=_destination(),
        selected_route=selected, maps_url=maps_url,
    )
    assert "Selected route: Alternative 1" in summary
    assert "Estimated duration: 55 minutes" in summary
    assert "Distance: 25.30 km" in summary
    assert "Estimated duration: 48 minutes" not in summary


def test_future_appointment_share_uses_selected_route_departure_and_arrival():
    request = TravelRouteRequest(
        origin="Mylapore", destination="TCS Chennai",
        requested_date=date(2026, 11, 7), requested_time=time(9),
        time_kind="arrival", timezone="Asia/Kolkata",
    )
    selected = next(
        option for option in route_share_options(_recommendation())
        if option.label == "Alternative 1"
    )
    summary = travel_summary_message(
        origin=_origin(), destination=_destination(), selected_route=selected,
        maps_url=google_maps_directions_url(_origin(), _destination()),
        request=request, future_assessment=_future_assessment(),
    )
    assert "Appointment date: Saturday, 07 November 2026" in summary
    assert "Arrival deadline: 9:00 AM IST" in summary
    assert "Recommended departure: 7:45 AM IST" in summary
    assert "Projected arrival from this route estimate: 8:40 AM IST" in summary
    assert "Weather risk: MODERATE" in summary
    assert "Google Maps may choose a different route" in summary


def test_missing_weather_is_omitted_from_share_message():
    summary = travel_summary_message(
        origin=_origin(), destination=_destination(),
        selected_route=route_share_options(_recommendation())[0],
        maps_url=google_maps_directions_url(_origin(), _destination()),
        future_assessment=_future_assessment("unavailable"),
    )
    assert "Weather risk:" not in summary


def test_whatsapp_url_prefills_message_without_sending():
    message = "My LifePilot Travel Plan\nFrom: A\nTo: B"
    url = whatsapp_click_to_chat_url(message)
    parsed = urlsplit(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "wa.me"
    assert parse_qs(parsed.query) == {"text": [message]}


def test_route_monitoring_ui_renders_selection_whatsapp_and_copy_options():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    assert "def _render_route_sharing(" in source
    assert 'st.selectbox(\n        "Select a route (or click a line or map legend)"' in source
    assert '"Send selected route to my WhatsApp"' in source
    assert '"Confirm and send selected route"' in source
    assert '"Share Route on WhatsApp"' not in source
    assert "Copy Navigation Link" in source
    assert "Copy Travel Summary" in source
    assert "_render_route_map_and_select(monitor_state, route_monitor_key)" in source
    assert "_render_route_sharing(monitor_state, route_monitor_key, selected_route)" in source
    assert "route_share_config_missing_fields" in source
    assert "invalidate_route_share_confirmation" in source
