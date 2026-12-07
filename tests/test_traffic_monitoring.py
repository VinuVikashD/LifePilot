"""Mocked tests for user-triggered route refresh and assessment."""

from datetime import date, datetime, time, timedelta, timezone

from lifepilot.routing.base import (
    GeocodedLocation,
    RouteAlternative,
    RouteRecommendation,
)
from lifepilot.routing.monitoring import (
    TrafficMonitoringThresholds,
    TomTomTrafficMonitoringService,
    route_monitor_state_key,
)
from lifepilot.routing.tomtom import TomTomServiceError, TomTomTimeoutError
from lifepilot.travel import TravelRouteRequest


_NOW = datetime(2026, 10, 23, 13, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
_ORIGIN = GeocodedLocation(
    formatted_address="Confirmed origin", latitude=13.0067, longitude=80.2572
)
_DESTINATION = GeocodedLocation(
    formatted_address="Confirmed destination", latitude=12.9352, longitude=80.2301,
    location_source="map_pin", user_confirmed=True,
)


def _request(*, time_kind="arrival", requested_time=time(15, 0)):
    return TravelRouteRequest(
        origin="Confirmed origin",
        destination="Confirmed destination",
        requested_time=requested_time,
        requested_date=date(2026, 10, 23),
        time_kind=time_kind,
        transport_mode="driving",
    )


def _recommendation(duration, *, distance=12.5, alternatives=(), provider="TomTom"):
    return RouteRecommendation(
        summary="Confirmed origin to confirmed destination",
        estimated_duration_minutes=duration,
        distance_kilometers=distance,
        traffic_delay_minutes=3,
        traffic_summary="Estimate for requested future arrival time.",
        provider_name=provider,
        alternatives=list(alternatives),
        resolved_origin=_ORIGIN.display_label,
        resolved_destination=_DESTINATION.display_label,
    )


class _MockRoutingProvider:
    def __init__(self, route=None, error=None):
        self.route = route
        self.error = error
        self.calls = []

    def get_route(self, request, *, origin=None, destination=None):
        self.calls.append((request, origin, destination))
        if self.error:
            raise self.error
        return self.route


def _service(provider, *, now=_NOW, thresholds=None):
    return TomTomTrafficMonitoringService(
        provider,
        thresholds=thresholds or TrafficMonitoringThresholds(),
        now=lambda: now,
    )


def test_unchanged_route_remains_suitable_and_reuses_confirmed_coordinates():
    previous = _recommendation(40)
    provider = _MockRoutingProvider(route=_recommendation(40))

    result = _service(provider).refresh(
        _request(),
        origin=_ORIGIN,
        destination=_DESTINATION,
        previous=previous,
        previous_arrival_feasible=True,
    )

    assert result.status == "suitable"
    assert result.message == (
        "Route remains suitable for the requested arrival time if you leave now."
    )
    assert result.duration_change_minutes == 0
    assert result.arrival_feasible is True
    assert provider.calls == [(_request(), _ORIGIN, _DESTINATION)]


def test_materially_increased_duration_recommends_leaving_earlier():
    previous = _recommendation(30)
    provider = _MockRoutingProvider(route=_recommendation(45))

    result = _service(provider).refresh(
        _request(), origin=_ORIGIN, destination=_DESTINATION, previous=previous,
        previous_arrival_feasible=True,
    )

    assert result.status == "replan"
    assert result.duration_change_minutes == 15
    assert result.duration_change_percent == 50.0
    assert result.previous_duration_minutes == 30
    assert result.latest_duration_minutes == 45
    assert result.significant_duration_increase is True
    assert "Leave earlier or consider another route" in result.message


def test_small_percentage_increase_does_not_cross_default_significant_threshold():
    result = _service(_MockRoutingProvider(route=_recommendation(43))).refresh(
        _request(time_kind="departure"),
        origin=_ORIGIN,
        destination=_DESTINATION,
        previous=_recommendation(40),
    )

    assert result.duration_change_minutes == 3
    assert result.duration_change_percent == 7.5
    assert result.significant_duration_increase is False


def test_materially_shorter_primary_estimate_is_reported_as_an_improvement():
    previous = _recommendation(50)
    provider = _MockRoutingProvider(route=_recommendation(35))

    result = _service(provider).refresh(
        _request(), origin=_ORIGIN, destination=_DESTINATION, previous=previous,
        previous_arrival_feasible=True,
    )

    assert result.status == "suitable"
    assert result.duration_change_minutes == -15
    assert "primary route estimate improved by 15 minutes" in result.message


def test_meaningfully_improved_alternative_is_identified():
    previous = _recommendation(
        40,
        alternatives=[
            RouteAlternative(
                label="Alternative 1", estimated_duration_minutes=50,
                distance_kilometers=14,
            )
        ],
    )
    refreshed = _recommendation(
        42,
        alternatives=[
            RouteAlternative(
                label="Alternative 1", estimated_duration_minutes=31,
                distance_kilometers=13.2,
            )
        ],
    )

    result = _service(_MockRoutingProvider(route=refreshed)).refresh(
        _request(), origin=_ORIGIN, destination=_DESTINATION, previous=previous,
        previous_arrival_feasible=True,
    )

    assert result.status == "replan"
    assert result.alternatives_changed is True
    assert result.recommended_alternative == refreshed.alternatives[0]
    assert "Alternative 1 is now a meaningfully faster option" in result.message


def test_arrival_target_that_no_longer_fits_is_flagged():
    previous = _recommendation(20)
    provider = _MockRoutingProvider(route=_recommendation(45))

    result = _service(provider, now=_NOW.replace(hour=14, minute=30)).refresh(
        _request(), origin=_ORIGIN, destination=_DESTINATION, previous=previous,
        previous_arrival_feasible=True,
    )

    assert result.status == "replan"
    assert result.arrival_feasible is False
    assert result.arrival_feasibility_changed is True
    assert "no longer fits the requested arrival time if you leave now" in result.message


def test_provider_failure_preserves_last_successful_route():
    previous = _recommendation(40)
    provider = _MockRoutingProvider(error=TomTomTimeoutError("TomTom route timed out."))

    result = _service(provider).refresh(
        _request(), origin=_ORIGIN, destination=_DESTINATION, previous=previous,
        previous_arrival_feasible=True,
    )

    assert result.status == "unavailable"
    assert result.message.startswith("Unable to refresh traffic data")
    assert result.error_message == "TomTom route timed out."
    assert result.refreshed_recommendation is None
    assert result.previous_recommendation == previous
    assert result.previous_duration_minutes is None
    assert result.latest_duration_minutes is None
    assert result.duration_change_minutes is None
    assert result.significant_duration_increase is False


def test_rate_limit_failure_is_reported_as_unavailable_without_new_estimate():
    previous = _recommendation(40)
    provider = _MockRoutingProvider(
        error=TomTomServiceError("TomTom route request failed (HTTP 429).")
    )

    result = _service(provider).refresh(
        _request(), origin=_ORIGIN, destination=_DESTINATION, previous=previous
    )

    assert result.status == "unavailable"
    assert result.refreshed_recommendation is None
    assert result.previous_recommendation == previous
    assert "429" in result.error_message


def test_departure_request_is_not_mislabeled_as_arrival_feasibility():
    previous = _recommendation(40)
    provider = _MockRoutingProvider(route=_recommendation(40))

    result = _service(provider).refresh(
        _request(time_kind="departure"),
        origin=_ORIGIN,
        destination=_DESTINATION,
        previous=previous,
    )

    assert result.status == "suitable"
    assert result.arrival_feasible is None
    assert "departure time" in result.message


def test_monitor_state_key_changes_when_confirmed_endpoints_or_time_change():
    base = _request()
    base_key = route_monitor_state_key(base, _ORIGIN, _DESTINATION)
    later = base.model_copy(update={"requested_time": time(15, 30)})
    other_destination = _DESTINATION.model_copy(update={"longitude": 80.25})

    assert route_monitor_state_key(later, _ORIGIN, _DESTINATION) != base_key
    assert route_monitor_state_key(base, _ORIGIN, other_destination) != base_key


def test_monitoring_threshold_values_are_configurable():
    thresholds = TrafficMonitoringThresholds(
        duration_increase_minutes=7,
        duration_increase_percent=20,
        alternative_improvement_minutes=3,
        arrival_buffer_minutes=5,
    )
    previous = _recommendation(30)
    provider = _MockRoutingProvider(route=_recommendation(36))

    result = _service(provider, thresholds=thresholds).refresh(
        _request(), origin=_ORIGIN, destination=_DESTINATION, previous=previous
    )

    # A 6-minute rise is material because it exceeds 20% of the prior estimate.
    assert result.status == "replan"
    assert result.duration_change_percent == 20.0
    assert result.significant_duration_increase is True
