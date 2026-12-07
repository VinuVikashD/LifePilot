import json
from datetime import date, datetime, time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from lifepilot.weather import OpenMeteoWeatherProvider, WeatherProviderError


class _Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


def _payload(at="2026-11-08T15:00"):
    return {
        "hourly": {
            "time": [at],
            "temperature_2m": [26.5],
            "precipitation_probability": [20],
            "precipitation": [0.0],
            "cloud_cover": [45],
            "weather_code": [2],
            "wind_speed_10m": [12.0],
            "visibility": [9000],
        }
    }


def _provider(opener):
    return OpenMeteoWeatherProvider(
        opener=opener,
        now=lambda: datetime(2026, 11, 6, 9, tzinfo=ZoneInfo("Asia/Kolkata")),
    )


def test_open_meteo_request_uses_documented_endpoint_and_parses_live_hourly_values():
    observed = {}

    def opener(request, *, timeout):
        observed["url"] = request.full_url
        observed["timeout"] = timeout
        return _Response(_payload())

    result = _provider(opener).get_hourly_forecast(
        latitude=13.08,
        longitude=80.27,
        requested_date=date(2026, 11, 8),
        requested_time=time(15, 30),
    )

    parsed = urlsplit(observed["url"])
    params = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "api.open-meteo.com"
    assert parsed.path == "/v1/forecast"
    assert params["latitude"] == ["13.080000"]
    assert params["longitude"] == ["80.270000"]
    assert params["hourly"] == [
        "temperature_2m,precipitation_probability,precipitation,cloud_cover,weather_code,wind_speed_10m,visibility"
    ]
    assert params["timezone"] == ["Asia/Kolkata"]
    assert observed["timeout"] == 8.0
    assert result.forecast_time == datetime(2026, 11, 8, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert result.temperature_c == 26.5
    assert result.precipitation_probability_percent == 20
    assert result.precipitation_mm == 0.0
    assert result.cloud_cover_percent == 45
    assert result.weather_code == 2
    assert result.wind_speed_kmh == 12.0
    assert result.visibility_m == 9000.0
    assert result.provider == "Open-Meteo"


@pytest.mark.parametrize(
    "latitude,longitude",
    [(91, 0), (0, -181), (float("nan"), 0)],
)
def test_open_meteo_rejects_invalid_coordinates_without_request(latitude, longitude):
    def no_request(*args, **kwargs):
        raise AssertionError("Invalid coordinates must not reach the provider")

    with pytest.raises(WeatherProviderError, match="coordinates are invalid"):
        _provider(no_request).get_hourly_forecast(
            latitude=latitude, longitude=longitude,
            requested_date=date(2026, 11, 8), requested_time=time(15),
        )


def test_open_meteo_handles_timeout_http_failure_and_network_failure_safely():
    for opener, expected in (
        (lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError()), "timed out"),
        (lambda *args, **kwargs: (_ for _ in ()).throw(
            HTTPError("https://api.example.invalid/private", 503, "unavailable", {}, None)
        ), "HTTP 503"),
        (lambda *args, **kwargs: (_ for _ in ()).throw(URLError("offline")), "could not be reached"),
    ):
        with pytest.raises(WeatherProviderError, match=expected) as raised:
            _provider(opener).get_hourly_forecast(
                latitude=13, longitude=80,
                requested_date=date(2026, 11, 8), requested_time=time(15),
            )
        assert "private" not in raised.value.user_message
        assert "13" not in raised.value.user_message


def test_open_meteo_handles_missing_hour_malformed_payload_and_out_of_range_date():
    provider = _provider(lambda *args, **kwargs: _Response(_payload("2026-11-08T14:00")))
    with pytest.raises(WeatherProviderError, match="requested hour"):
        provider.get_hourly_forecast(
            latitude=13, longitude=80,
            requested_date=date(2026, 11, 8), requested_time=time(15),
        )

    malformed = _provider(lambda *args, **kwargs: _Response({"hourly": {"time": []}}))
    with pytest.raises(WeatherProviderError, match="incomplete forecast"):
        malformed.get_hourly_forecast(
            latitude=13, longitude=80,
            requested_date=date(2026, 11, 8), requested_time=time(15),
        )

    calls = []
    out_of_range = _provider(lambda *args, **kwargs: calls.append(True))
    with pytest.raises(WeatherProviderError, match="does not provide"):
        out_of_range.get_hourly_forecast(
            latitude=13, longitude=80,
            requested_date=date(2026, 12, 1), requested_time=time(15),
        )
    assert not calls
