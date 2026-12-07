"""Mocked tests for TomTom geocoding and routing; no requests reach TomTom."""

import io
import json
from datetime import date, datetime, time, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from lifepilot.routing.tomtom import (
    TomTomAddressError,
    TomTomLocationConfirmationRequired,
    TomTomMissingApiKeyError,
    TomTomRoutingProvider,
    TomTomServiceError,
    TomTomTimeoutError,
)
from lifepilot.routing.base import GeocodedLocation, location_from_map_coordinates
from lifepilot.travel import TravelRouteRequest


_TEST_KEY = "mock-key-do-not-use"
_NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))


class _Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def _route_data(routes=None):
    routes = routes or [
        {
            "summary": {
                "lengthInMeters": 12345,
                "travelTimeInSeconds": 1801,
                "trafficDelayInSeconds": 420,
            }
        },
        {
            "summary": {
                "lengthInMeters": 14000,
                "travelTimeInSeconds": 2100,
                "trafficDelayInSeconds": 180,
            }
        },
    ]
    return {"routes": routes}


def _geo_data(latitude, longitude, address):
    return {
        "results": [
            {
                "position": {"lat": latitude, "lon": longitude},
                "address": {"freeformAddress": address},
            }
        ]
    }


def _geo_result(latitude, longitude, address, municipality, subdivision="Tamil Nadu", score=1):
    return {
        "position": {"lat": latitude, "lon": longitude},
        "address": {
            "freeformAddress": address,
            "municipality": municipality,
            "countrySubdivisionName": subdivision,
            "countryCode": "IN",
        },
        "score": score,
    }


def _provider(opener, *, api_key=_TEST_KEY):
    return TomTomRoutingProvider(
        api_key=api_key,
        timeout_seconds=7,
        opener=opener,
        now=lambda: _NOW,
    )


def _request(*, time_kind="arrival", transport_mode="driving", requested_time=time(15)):
    return TravelRouteRequest(
        origin="Adyar, Chennai",
        destination="Vadapalani, Chennai",
        requested_time=requested_time,
        requested_date=date(2026, 10, 22),
        time_kind=time_kind,
        transport_mode=transport_mode,
    )


def test_calculate_route_uses_geocoding_traffic_and_returns_actual_alternatives():
    calls = []

    def opener(request, timeout):
        calls.append((request, timeout))
        url = request.full_url
        if "/geocode/" in url:
            query = unquote(urlsplit(url).path.rsplit("/", 1)[1].removesuffix(".json"))
            if query.startswith("Adyar"):
                return _Response(_geo_data(13.0067, 80.2572, "Adyar, Chennai"))
            return _Response(_geo_data(13.0500, 80.2121, "Vadapalani, Chennai"))
        return _Response(
            {
                "routes": [
                    {
                        "summary": {
                            "lengthInMeters": 12345,
                            "travelTimeInSeconds": 1801,
                            "trafficDelayInSeconds": 420,
                        },
                        "legs": [{"points": [
                            {"latitude": 13.0067, "longitude": 80.2572},
                            {"latitude": 13.02, "longitude": 80.24},
                            {"latitude": 13.05, "longitude": 80.2121},
                        ]}],
                    },
                    {
                        "summary": {
                            "lengthInMeters": 14000,
                            "travelTimeInSeconds": 2100,
                            "trafficDelayInSeconds": 180,
                        },
                        "legs": [{"points": [
                            {"latitude": 13.0067, "longitude": 80.2572},
                            {"latitude": 13.03, "longitude": 80.23},
                            {"latitude": 13.05, "longitude": 80.2121},
                        ]}],
                    },
                    {
                        "summary": {
                            "lengthInMeters": 16100,
                            "travelTimeInSeconds": 3300,
                        }
                    },
                ]
            }
        )

    recommendation = _provider(opener).get_route(_request())

    assert recommendation.summary == "Adyar, Chennai → Vadapalani, Chennai"
    assert recommendation.estimated_duration_minutes == 31
    assert recommendation.distance_kilometers == 12.35
    assert recommendation.traffic_delay_minutes == 7
    assert len(recommendation.alternatives) == 2
    assert recommendation.alternatives[0].label == "Alternative 1"
    assert recommendation.alternatives[0].estimated_duration_minutes == 35
    assert recommendation.alternatives[0].distance_kilometers == 14.0
    assert recommendation.alternatives[0].traffic_delay_minutes == 3
    assert recommendation.alternatives[1].label == "Alternative 2"
    assert recommendation.alternatives[1].estimated_duration_minutes == 55
    assert recommendation.alternatives[1].distance_kilometers == 16.1
    assert recommendation.alternatives[1].traffic_delay_minutes is None
    assert len(recommendation.geometry) == 3
    assert len(recommendation.alternatives[0].geometry) == 3
    assert "not a guarantee of future conditions" in recommendation.traffic_summary
    assert "future-time estimate" in recommendation.traffic_summary
    assert "like-for-like comparison with current Google Maps results" in recommendation.traffic_summary
    assert recommendation.provider_name == "TomTom Calculate Route"
    assert len(calls) == 3
    assert all(timeout == 7 for _, timeout in calls)

    geo_url = urlsplit(calls[0][0].full_url)
    geo_query = parse_qs(geo_url.query)
    assert geo_url.path.startswith("/search/2/geocode/")
    assert geo_query["limit"] == ["5"]
    assert geo_query["lat"] == ["13.0827"]
    assert geo_query["lon"] == ["80.2707"]
    assert geo_query["key"] == [_TEST_KEY]

    route_query = parse_qs(urlsplit(calls[-1][0].full_url).query)
    route_path = urlsplit(calls[-1][0].full_url).path
    assert route_path.endswith("13.0067,80.2572:13.05,80.2121/json")
    assert route_query["traffic"] == ["true"]
    assert route_query["computeTravelTimeFor"] == ["all"]
    assert route_query["arriveAt"] == ["2026-10-22T15:00:00+05:30"]
    assert route_query["travelMode"] == ["car"]
    assert route_query["maxAlternatives"] == ["2"]
    assert route_query["routeRepresentation"] == ["polyline"]
    assert route_query["alternativeType"] == ["anyRoute"]
    assert route_query["routeType"] == ["fastest"]
    assert route_query["key"] == [_TEST_KEY]


@pytest.mark.parametrize(
    ("time_kind", "transport_mode", "expected_time_field", "expected_mode"),
    [
        ("departure", "walking", "departAt", "pedestrian"),
        ("arrival", "cycling", "arriveAt", "bicycle"),
    ],
)
def test_selected_time_kind_and_transport_mode_are_sent_to_tomtom(
    time_kind, transport_mode, expected_time_field, expected_mode
):
    route_requests = []

    def opener(request, timeout):
        if "/calculateRoute/" in request.full_url:
            route_requests.append(request)
            return _Response(_route_data(routes=[_route_data()["routes"][0]]))
        if "Adyar" in unquote(request.full_url):
            return _Response(_geo_data(13.0067, 80.2572, "Adyar, Chennai"))
        return _Response(_geo_data(13.05, 80.2121, "Vadapalani, Chennai"))

    _provider(opener).get_route(
        _request(time_kind=time_kind, transport_mode=transport_mode)
    )

    query = parse_qs(urlsplit(route_requests[0].full_url).query)
    assert query[expected_time_field] == ["2026-10-22T15:00:00+05:30"]
    assert query["travelMode"] == [expected_mode]


def test_requested_tomorrow_date_is_sent_to_tomtom_without_becoming_today():
    route_requests = []

    def opener(request, timeout):
        if "/calculateRoute/" in request.full_url:
            route_requests.append(request)
            return _Response(_route_data(routes=[_route_data()["routes"][0]]))
        if "Adyar" in unquote(request.full_url):
            return _Response(_geo_data(13.0067, 80.2572, "Adyar, Chennai"))
        return _Response(_geo_data(13.05, 80.2121, "Vadapalani, Chennai"))

    _provider(opener).get_route(
        _request().model_copy(update={"requested_date": date(2026, 10, 23)})
    )

    query = parse_qs(urlsplit(route_requests[0].full_url).query)
    assert query["arriveAt"] == ["2026-10-23T15:00:00+05:30"]


def test_alternative_keeps_original_tomtom_route_number_when_prior_alternative_is_malformed():
    def opener(request, timeout):
        if "/calculateRoute/" in request.full_url:
            return _Response(
                {
                    "routes": [
                        {
                            "summary": {
                                "lengthInMeters": 1000,
                                "travelTimeInSeconds": 600,
                            }
                        },
                        {"summary": {"lengthInMeters": "bad"}},
                        {
                            "summary": {
                                "lengthInMeters": 2500,
                                "travelTimeInSeconds": 900,
                                "trafficDelayInSeconds": 60,
                            }
                        },
                    ]
                }
            )
        if "Adyar" in unquote(request.full_url):
            return _Response(_geo_data(13.0067, 80.2572, "Adyar, Chennai"))
        return _Response(_geo_data(13.05, 80.2121, "Vadapalani, Chennai"))

    recommendation = _provider(opener).get_route(_request())

    assert len(recommendation.alternatives) == 1
    assert recommendation.alternatives[0].label == "Alternative 2"
    assert recommendation.alternatives[0].estimated_duration_minutes == 15
    assert recommendation.alternatives[0].distance_kilometers == 2.5
    assert recommendation.alternatives[0].traffic_delay_minutes == 1


def test_unusable_primary_route_fails_instead_of_promoting_an_alternative():
    def opener(request, timeout):
        if "/calculateRoute/" in request.full_url:
            return _Response(
                {
                    "routes": [
                        {"summary": {"lengthInMeters": 1000}},
                        {
                            "summary": {
                                "lengthInMeters": 2500,
                                "travelTimeInSeconds": 900,
                            }
                        },
                    ]
                }
            )
        if "Adyar" in unquote(request.full_url):
            return _Response(_geo_data(13.0067, 80.2572, "Adyar, Chennai"))
        return _Response(_geo_data(13.05, 80.2121, "Vadapalani, Chennai"))

    with pytest.raises(TomTomServiceError, match="primary route"):
        _provider(opener).get_route(_request())


def test_public_transit_is_rejected_without_fabricating_a_transit_route():
    provider = _provider(lambda *args, **kwargs: pytest.fail("unexpected HTTP request"))

    with pytest.raises(TomTomServiceError, match="does not provide public-transit"):
        provider.get_route(_request(transport_mode="public_transit"))


def test_missing_api_key_is_reported_without_making_http_requests():
    provider = _provider(
        lambda *args, **kwargs: pytest.fail("unexpected HTTP request"), api_key=None
    )

    with pytest.raises(TomTomMissingApiKeyError, match="TOMTOM_API_KEY"):
        provider.get_route(_request())


def test_api_http_errors_are_sanitized_for_display():
    def opener(request, timeout):
        error = HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"error":"denied"}'),
        )
        raise error

    with pytest.raises(TomTomServiceError) as raised:
        _provider(opener).get_route(_request())

    assert "authentication/authorization failure" in raised.value.user_message
    assert _TEST_KEY not in raised.value.user_message
    assert "HTTP 403" in raised.value.user_message
    assert "TomTom message: denied" in raised.value.user_message


@pytest.mark.parametrize(
    ("status", "provider_code", "provider_message", "expected_category"),
    [
        (403, "Forbidden", "API key is not authorized", "authentication/authorization"),
        (429, "QuotaExceeded", "Request quota exceeded", "quota"),
        (400, "BadRequest", "Invalid geocode request", "malformed-request"),
    ],
)
def test_geocoding_http_errors_include_safe_tomtom_diagnostics(
    status, provider_code, provider_message, expected_category
):
    destination = "Sspdl Alpha City, Navalur"

    def opener(request, timeout):
        body = {
            "errorText": provider_message + f": {destination} {_TEST_KEY} 13.123456, 80.123456",
            "detailedError": {
                "code": provider_code,
                "message": (
                    provider_message
                    + f": {destination} {_TEST_KEY} 13.123456, 80.123456"
                ),
            },
        }
        raise HTTPError(
            request.full_url,
            status,
            "Request failed",
            {},
            io.BytesIO(json.dumps(body).encode("utf-8")),
        )

    with pytest.raises(TomTomServiceError) as raised:
        _provider(opener).resolve_destination(
            _request().model_copy(update={"destination": destination})
        )

    message = raised.value.user_message
    assert f"HTTP {status}" in message
    assert provider_code in message
    assert provider_message in message
    assert expected_category in message
    assert "geocoding result count unavailable" in message
    assert destination.casefold() not in message.casefold()
    assert _TEST_KEY not in message
    assert "13.123456" not in message
    assert "80.123456" not in message


def test_geocoding_network_failure_is_distinct_from_zero_results():
    from urllib.error import URLError

    def opener(request, timeout):
        raise URLError("connection refused")

    with pytest.raises(TomTomServiceError) as raised:
        _provider(opener).resolve_destination(_request())

    assert "Could not connect to TomTom destination geocoding" in raised.value.user_message
    assert "HTTP" not in raised.value.user_message
    assert _TEST_KEY not in raised.value.user_message


def test_timeout_is_reported_without_exposing_request_url():
    def opener(request, timeout):
        raise TimeoutError(request.full_url)

    with pytest.raises(TomTomTimeoutError) as raised:
        _provider(opener).get_route(_request())

    assert "timed out" in raised.value.user_message
    assert _TEST_KEY not in raised.value.user_message


def test_invalid_geocoding_result_stops_before_route_request():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return _Response({"results": []})

    with pytest.raises(TomTomAddressError, match="0 geocoding results") as raised:
        _provider(opener).get_route(_request())

    assert "HTTP 200" in raised.value.user_message
    assert "returned 0 geocoding results" in raised.value.user_message
    assert "Enter a fuller starting address" in raised.value.user_message

    assert len(calls) == 2
    assert "/calculateRoute/" not in calls[0]


def test_empty_route_result_is_reported_without_a_recommendation():
    route_called = False

    def opener(request, timeout):
        nonlocal route_called
        if "/geocode/" in request.full_url:
            if "Adyar" in unquote(request.full_url):
                return _Response(_geo_data(13.0067, 80.2572, "Adyar, Chennai"))
            return _Response(_geo_data(13.05, 80.2121, "Vadapalani, Chennai"))
        route_called = True
        return _Response({"routes": []})

    with pytest.raises(TomTomServiceError, match="could not calculate a route"):
        _provider(opener).get_route(_request())

    assert route_called


def test_ambiguous_geocoding_prioritizes_the_user_specified_chennai_locality():
    def opener(request, timeout):
        query = unquote(urlsplit(request.full_url).path.rsplit("/", 1)[1].removesuffix(".json"))
        if query == "Adyar, Chennai":
            return _Response(
                {
                    "results": [
                        _geo_result(
                            23.02,
                            72.57,
                            "Adyar, Ahmedabad, Gujarat, India",
                            "Ahmedabad",
                            "Gujarat",
                            9.0,
                        ),
                        _geo_result(
                            13.0067,
                            80.2572,
                            "Adyar, Chennai, Tamil Nadu, India",
                            "Chennai",
                            "Tamil Nadu",
                            1.0,
                        ),
                    ]
                }
            )
        return _Response(
            {"results": [_geo_result(13.05, 80.2121, "Vadapalani, Chennai", "Chennai")]}
        )

    origins, destinations = _provider(opener).resolve_locations(
        _request().model_copy(update={"origin": "Adyar, Chennai", "destination": "Vadapalani, Chennai"})
    )

    assert len(origins) == 2
    assert origins[0].formatted_address == "Adyar, Chennai, Tamil Nadu, India"
    assert origins[0].municipality == "Chennai"
    assert len(destinations) == 1


def test_navalur_query_keeps_but_marks_george_town_candidate_and_blocks_routing():
    calls = []
    destination_query = "SSPDL Alpha City, Navalur, Chennai, Tamil Nadu, India"

    def opener(request, timeout):
        calls.append(request.full_url)
        return _Response(
            {
                "results": [
                    _geo_result(
                        13.09,
                        80.28,
                        "Peddanickenpet, George Town, Chennai, Tamil Nadu, India",
                        "Chennai",
                        "Tamil Nadu",
                        9.0,
                    ),
                    _geo_result(
                        12.84,
                        80.23,
                        "SSPDL Alpha City, Navalur, Chennai, Tamil Nadu, India",
                        "Chennai",
                        "Tamil Nadu",
                        0.5,
                    ),
                ]
            }
        )

    provider = _provider(opener)
    request = _request().model_copy(update={"destination": destination_query})
    candidates = provider.resolve_destination(request)

    assert len(candidates) == 2
    assert candidates[0].locality_match is True
    assert "Navalur" in candidates[0].formatted_address
    assert "George Town" in candidates[1].formatted_address
    assert candidates[1].locality_match is False
    assert "Navalur" in candidates[1].unmatched_localities
    with pytest.raises(TomTomAddressError, match="does not match the requested locality"):
        provider.get_route(
            request,
            origin=GeocodedLocation(
                formatted_address="Adyar, Chennai",
                latitude=13.0067,
                longitude=80.2572,
            ),
            destination=candidates[1],
        )
    assert len(calls) == 1
    assert all("calculateRoute" not in call for call in calls)


def test_valid_navalur_candidate_is_marked_as_locality_match():
    destination_query = "SSPDL Alpha City, Navalur, Chennai, Tamil Nadu, India"

    def opener(request, timeout):
        return _Response(
            {
                "results": [
                    _geo_result(
                        12.84,
                        80.23,
                        "SSPDL Alpha City, Navalur, Chennai, Tamil Nadu, India",
                        "Chennai",
                        "Tamil Nadu",
                        0.5,
                    )
                ]
            }
        )

    candidates = _provider(opener).resolve_destination(
        _request().model_copy(update={"destination": destination_query})
    )

    assert len(candidates) == 1
    assert candidates[0].locality_match is True
    assert candidates[0].name_match is True
    assert candidates[0].unmatched_localities == []


def test_business_name_falls_back_to_search_v2_poi_and_retains_locality():
    calls = []
    query = "SSPD Alpha City, Navalur, Chennai, Tamil Nadu, India"

    def opener(request, timeout):
        calls.append(request)
        path = urlsplit(request.full_url).path
        if "/geocode/" in path:
            return _Response({"results": []})
        assert path == "/search/2/search/SSPD%20Alpha%20City%20Navalur%20Chennai.json"
        return _Response(
            {
                "results": [
                    {
                        "type": "POI",
                        "poi": {"name": "SSPD Alpha City"},
                        "position": {"lat": 12.84, "lon": 80.23},
                        "address": {
                            "freeformAddress": "Navalur, Chennai, Tamil Nadu, India",
                            "municipality": "Chennai",
                            "countrySubdivisionName": "Tamil Nadu",
                            "countryCode": "IN",
                        },
                        "score": 0.91,
                    }
                ]
            }
        )

    provider = _provider(opener)
    candidates = provider.resolve_destination(
        _request().model_copy(update={"destination": query})
    )

    assert len(calls) == 2
    assert candidates[0].place_name == "SSPD Alpha City"
    assert candidates[0].name_match is True
    assert candidates[0].locality_match is True
    assert "SSPD Alpha City" in candidates[0].display_label
    assert "Navalur" in candidates[0].display_label
    diagnostic = provider.last_search_diagnostics[1]
    assert diagnostic["endpoint"] == "Search v2 Fuzzy Search"
    assert diagnostic["http_status"] == 200
    assert diagnostic["result_count"] == 1
    assert diagnostic["candidates"] == [
        {
            "name": "SSPD Alpha City",
            "address": "Navalur, Chennai, Tamil Nadu, India",
        }
    ]
    assert _TEST_KEY not in repr(provider.last_search_diagnostics)
    assert "latitude" not in repr(provider.last_search_diagnostics)
    assert "longitude" not in repr(provider.last_search_diagnostics)
    search_url = urlsplit(calls[1].full_url)
    params = parse_qs(search_url.query)
    assert search_url.path == "/search/2/search/SSPD%20Alpha%20City%20Navalur%20Chennai.json"
    assert params["lat"] == ["13.0827"]
    assert params["lon"] == ["80.2707"]
    assert "radius" not in params
    assert "countrySet" not in params


def test_locality_fallback_keeps_requested_place_and_locality_as_match_constraints():
    calls = []
    query = "SSPD Alpha City, Navalur, Chennai, Tamil Nadu, India"

    def opener(request, timeout):
        calls.append(urlsplit(request.full_url))
        path = calls[-1].path
        if "/geocode/" in path:
            return _Response({"results": []})
        if path.endswith("/SSPD%20Alpha%20City%20Navalur%20Chennai.json"):
            return _Response(
                {
                    "results": [
                        _geo_result(
                            13.09,
                            80.28,
                            "Peddanickenpet, George Town, Chennai, Tamil Nadu, India",
                            "Chennai",
                            "Tamil Nadu",
                            9.0,
                        )
                    ]
                }
            )
        assert path.endswith("/SSPD%20Alpha%20City%20Chennai.json")
        return _Response(
            {
                "results": [
                    {
                        "type": "POI",
                        "poi": {"name": "SSPD Alpha City"},
                        "position": {"lat": 12.84, "lon": 80.23},
                        "address": {
                            "freeformAddress": "Navalur, Chennai, Tamil Nadu, India",
                            "municipality": "Chennai",
                            "countrySubdivisionName": "Tamil Nadu",
                            "countryCode": "IN",
                        },
                        "score": 0.6,
                    }
                ]
            }
        )

    candidates = _provider(opener).resolve_destination(
        _request().model_copy(update={"destination": query})
    )

    assert [item.path for item in calls] == [
        "/search/2/geocode/SSPD%20Alpha%20City%2C%20Navalur%2C%20Chennai%2C%20Tamil%20Nadu%2C%20India.json",
        "/search/2/search/SSPD%20Alpha%20City%20Navalur%20Chennai.json",
        "/search/2/search/SSPD%20Alpha%20City%20Chennai.json",
    ]
    assert len(candidates) == 2
    assert candidates[0].name_match is True
    assert candidates[0].locality_match is True
    assert candidates[1].locality_match is False


def test_george_town_search_candidate_is_preserved_but_not_routeable_for_navalur():
    calls = []
    query = "SSPD Alpha City, Navalur, Chennai, Tamil Nadu, India"

    def opener(request, timeout):
        calls.append(request.full_url)
        path = urlsplit(request.full_url).path
        if "/geocode/" in path:
            return _Response(
                {
                    "results": [
                        _geo_result(
                            13.09,
                            80.28,
                            "Peddanickenpet, George Town, Chennai, Tamil Nadu, India",
                            "Chennai",
                            "Tamil Nadu",
                            9.0,
                        )
                    ]
                }
            )
        return _Response({"results": []})

    provider = _provider(opener)
    request = _request().model_copy(update={"destination": query})
    candidates = provider.resolve_destination(request)
    assert len(calls) == 3
    assert len(candidates) == 1
    assert candidates[0].locality_match is False
    assert candidates[0].name_match is False
    assert "Navalur" in candidates[0].unmatched_localities
    with pytest.raises(TomTomAddressError, match="does not match the requested locality"):
        provider.get_route(
            request,
            origin=GeocodedLocation(
                formatted_address="Adyar, Chennai", latitude=13.0067, longitude=80.2572
            ),
            destination=candidates[0],
        )
    assert not any("calculateRoute" in call for call in calls)


def test_all_zero_geocode_and_search_results_request_fuller_address_or_map_pin():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return _Response({"results": []})

    with pytest.raises(TomTomAddressError) as raised:
        _provider(opener).resolve_destination(
            _request().model_copy(
                update={"destination": "SSPD Alpha City, Navalur, Chennai"}
            )
        )

    assert len(calls) == 3
    assert "0 geocoding results" in raised.value.user_message
    assert "map pin/coordinates" in raised.value.user_message
    assert _TEST_KEY not in raised.value.user_message


def test_search_fallback_http_error_is_reported_as_search_error_without_key():
    def opener(request, timeout):
        if "/geocode/" in urlsplit(request.full_url).path:
            return _Response({"results": []})
        raise HTTPError(
            request.full_url,
            429,
            "Quota exceeded",
            {},
            io.BytesIO(b'{"error":"quota exceeded"}'),
        )

    provider = _provider(opener)
    with pytest.raises(TomTomServiceError) as raised:
        provider.resolve_destination(
            _request().model_copy(
                update={"destination": "SSPD Alpha City, Navalur, Chennai"}
            )
        )

    assert "destination search rate-limit or quota failure" in raised.value.user_message
    assert "HTTP 429" in raised.value.user_message
    assert "TomTom message: quota exceeded" in raised.value.user_message
    assert _TEST_KEY not in raised.value.user_message
    assert provider.last_search_diagnostics[-1] == {
        "endpoint": "Search v2 Fuzzy Search",
        "http_status": 429,
        "result_count": None,
        "candidates": [],
    }


def test_chennai_location_bias_is_sent_without_restricting_results_to_chennai():
    requests = []

    def opener(request, timeout):
        requests.append(request.full_url)
        query = unquote(urlsplit(request.full_url).path.rsplit("/", 1)[1].removesuffix(".json"))
        city = "Bengaluru, Karnataka, India" if query.startswith("Bengaluru") else "Chennai, Tamil Nadu, India"
        coords = (12.9716, 77.5946) if query.startswith("Bengaluru") else (13.0827, 80.2707)
        return _Response(
            {"results": [_geo_result(*coords, city, city.split(",")[0], city.split(",")[1].strip())]}
        )

    origins, destinations = _provider(opener).resolve_locations(
        _request().model_copy(update={"origin": "Bengaluru", "destination": "Chennai"})
    )

    for url in requests:
        query = parse_qs(urlsplit(url).query)
        assert query["lat"] == ["13.0827"]
        assert query["lon"] == ["80.2707"]
        assert "radius" not in query
        assert "countrySet" not in query
    assert origins[0].formatted_address.startswith("Bengaluru")
    assert destinations[0].formatted_address.startswith("Chennai")


def test_ambiguous_locations_are_not_routed_without_user_confirmation():
    route_called = False

    def opener(request, timeout):
        nonlocal route_called
        query = unquote(urlsplit(request.full_url).path.rsplit("/", 1)[1].removesuffix(".json"))
        if "/calculateRoute/" in request.full_url:
            route_called = True
            return _Response(_route_data())
        if query.startswith("Adyar"):
            return _Response(
                {
                    "results": [
                        _geo_result(13.0067, 80.2572, "Adyar, Chennai", "Chennai"),
                        _geo_result(23.02, 72.57, "Adyar, Ahmedabad", "Ahmedabad", "Gujarat"),
                    ]
                }
            )
        return _Response(_geo_data(13.05, 80.2121, "Vadapalani"))

    with pytest.raises(TomTomLocationConfirmationRequired):
        _provider(opener).get_route(_request())

    assert not route_called


def test_browser_coordinate_origin_is_used_directly_without_origin_geocoding():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        if "/calculateRoute/" in request.full_url:
            return _Response(_route_data(routes=[_route_data()["routes"][0]]))
        return _Response(
            {"results": [_geo_result(13.05, 80.2121, "Vadapalani, Chennai", "Chennai")]}
        )

    provider = _provider(opener)
    request = TravelRouteRequest(
        origin="Current location",
        destination="Vadapalani",
        requested_time=time(15),
        time_kind="arrival",
        transport_mode="driving",
    )
    browser_origin = GeocodedLocation(
        formatted_address="Current location (12.345678, 76.543210)",
        latitude=12.345678,
        longitude=76.543210,
    )
    destination = GeocodedLocation(
        formatted_address="Vadapalani, Chennai",
        latitude=13.05,
        longitude=80.2121,
    )

    recommendation = provider.get_route(
        request, origin=browser_origin, destination=destination
    )

    assert len(calls) == 1
    assert "/calculateRoute/12.345678,76.54321:13.05,80.2121/json" in calls[0]
    assert recommendation.resolved_origin == "Current location (12.345678, 76.543210)"


def test_gps_origin_with_unresolved_destination_never_geocodes_the_origin():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        if "/geocode/" in request.full_url:
            assert "/geocode/Vadapalani.json" in request.full_url
            return _Response(
                {"results": [_geo_result(13.05, 80.2121, "Vadapalani, Chennai", "Chennai")]}
            )
        return _Response(_route_data(routes=[_route_data()["routes"][0]]))

    request = TravelRouteRequest(
        origin="Current location",
        destination="Vadapalani",
        requested_time=time(15),
        time_kind="arrival",
        transport_mode="driving",
    )
    browser_origin = GeocodedLocation(
        formatted_address="Current location (12.345678, 76.543210)",
        latitude=12.345678,
        longitude=76.543210,
    )

    recommendation = _provider(opener).get_route(request, origin=browser_origin)

    assert len(calls) == 2
    assert "/geocode/" in calls[0]
    assert "Current%20location" not in calls[0]
    assert "/calculateRoute/12.345678,76.54321:13.05,80.2121/json" in calls[1]
    assert recommendation.resolved_origin == "Current location (12.345678, 76.543210)"


def test_destination_only_resolution_does_not_geocode_current_origin():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return _Response(
            {"results": [_geo_result(13.05, 80.2121, "Vadapalani, Chennai", "Chennai")]}
        )

    request = TravelRouteRequest(
        origin="Current location",
        destination="Vadapalani",
        requested_time=time(15),
        time_kind="arrival",
    )
    candidates = _provider(opener).resolve_destination(request)

    assert candidates[0].formatted_address == "Vadapalani, Chennai"
    assert len(calls) == 1
    assert "Vadapalani" in unquote(calls[0])
    assert "Current%20location" not in calls[0]


def test_destination_geocoding_failure_names_destination_and_stops_before_routing():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return _Response({"results": []})

    with pytest.raises(TomTomAddressError) as raised:
        _provider(opener).resolve_destination(
            TravelRouteRequest(
                origin="Current location",
                destination="Unknown destination",
                requested_time=time(15),
                time_kind="arrival",
            )
        )

    assert "destination" in raised.value.user_message.lower()
    assert "starting location" not in raised.value.user_message.lower()
    assert len(calls) == 2
    assert "/calculateRoute/" not in calls[0]
    assert "0 geocoding results" in raised.value.user_message
    assert "HTTP 200" in raised.value.user_message


def test_malformed_geocoding_results_are_not_reported_as_zero_matches():
    def opener(request, timeout):
        return _Response({"results": "unexpected"})

    with pytest.raises(TomTomServiceError) as raised:
        _provider(opener).resolve_destination(_request())

    assert "HTTP 200" in raised.value.user_message
    assert "malformed response" in raised.value.user_message
    assert "result count unavailable" in raised.value.user_message


def test_route_api_failure_is_distinct_from_geocoding_failure():
    def opener(request, timeout):
        raise HTTPError(request.full_url, 500, "Server Error", {}, io.BytesIO(b"{}"))

    with pytest.raises(TomTomServiceError) as raised:
        _provider(opener).get_route(
            TravelRouteRequest(
                origin="Current location",
                destination="Vadapalani",
                requested_time=time(15),
                time_kind="arrival",
            ),
            origin=GeocodedLocation(
                formatted_address="Current location (12.345678, 76.543210)",
                latitude=12.345678,
                longitude=76.543210,
            ),
            destination=GeocodedLocation(
                formatted_address="Vadapalani, Chennai",
                latitude=13.05,
                longitude=80.2121,
            ),
        )

    assert "route request failed (HTTP 500" in raised.value.user_message
    assert "geocod" not in raised.value.user_message.lower()
    assert _TEST_KEY not in raised.value.user_message


def test_malformed_gps_origin_is_rejected_without_logging_or_http_requests():
    with pytest.raises(TomTomAddressError) as raised:
        _provider(
            lambda *args, **kwargs: pytest.fail("invalid coordinates must not make a request")
        ).get_route(
            TravelRouteRequest(
                origin="Current location",
                destination="Vadapalani",
                requested_time=time(15),
                time_kind="arrival",
            ),
            origin={
                "formatted_address": "Current location",
                "latitude": 91,
                "longitude": 80,
            },
            destination=GeocodedLocation(
                formatted_address="Vadapalani, Chennai",
                latitude=13.05,
                longitude=80.2121,
            ),
        )

    assert "starting location has invalid coordinates" in raised.value.user_message
    assert "91" not in raised.value.user_message
    assert _TEST_KEY not in raised.value.user_message


def test_manual_origin_still_uses_geocoding_candidates_and_routes_from_selection():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        if "/geocode/" in request.full_url:
            query = unquote(urlsplit(request.full_url).path.rsplit("/", 1)[1]).removesuffix(
                ".json"
            )
            if query.startswith("Adyar"):
                return _Response(_geo_data(13.0067, 80.2572, "Adyar, Chennai"))
            return _Response(_geo_data(13.05, 80.2121, "Vadapalani, Chennai"))
        return _Response(_route_data(routes=[_route_data()["routes"][0]]))

    provider = _provider(opener)
    request = _request()
    origins, destinations = provider.resolve_locations(request)
    result = provider.get_route(
        request, origin=origins[0], destination=destinations[0]
    )

    assert len(calls) == 3
    assert "Adyar" in unquote(calls[0])
    assert "Vadapalani" in unquote(calls[1])
    assert "/calculateRoute/13.0067,80.2572:13.05,80.2121/json" in calls[2]
    assert result.resolved_origin == "Adyar, Chennai"


def test_confirmed_map_destination_routes_exact_coordinates_without_geocoding():
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return _Response(_route_data(routes=[_route_data()["routes"][0]]))

    request = _request()
    destination = location_from_map_coordinates(
        {"latitude": 12.9352, "longitude": 80.2301}, confirmed=True
    )
    origin = GeocodedLocation(
        formatted_address="Adyar, Chennai",
        latitude=13.0067,
        longitude=80.2572,
    )

    recommendation = _provider(opener).get_route(
        request, origin=origin, destination=destination
    )

    assert len(calls) == 1
    assert "/calculateRoute/13.0067,80.2572:12.9352,80.2301/json" in calls[0]
    assert "/geocode/" not in calls[0]
    assert recommendation.resolved_destination == (
        "Map-selected destination (12.935200, 80.230100)"
    )


def test_unconfirmed_map_destination_is_rejected_before_routing():
    calls = []
    destination = GeocodedLocation(
        formatted_address="Map point",
        latitude=12.9,
        longitude=80.2,
        location_source="map_pin",
        user_confirmed=False,
    )

    with pytest.raises(TomTomAddressError, match="Confirm the selected destination"):
        _provider(lambda request, timeout: calls.append(request.full_url)).get_route(
            _request(),
            origin=GeocodedLocation(
                formatted_address="Adyar", latitude=13.0, longitude=80.2
            ),
            destination=destination,
        )

    assert calls == []
