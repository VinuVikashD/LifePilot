"""Small on-demand Open-Meteo forecast client with safe errors and no credentials."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


_ENDPOINT = "https://api.open-meteo.com/v1/forecast"
_TIMEOUT_SECONDS = 8.0


class WeatherProviderError(RuntimeError):
    """Safe user-facing provider failure without request URLs or coordinates."""

    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message


@dataclass(frozen=True)
class HourlyWeatherForecast:
    forecast_time: datetime
    temperature_c: Optional[float]
    precipitation_probability_percent: Optional[int]
    weather_code: Optional[int]
    precipitation_mm: Optional[float] = None
    cloud_cover_percent: Optional[int] = None
    wind_speed_kmh: Optional[float] = None
    visibility_m: Optional[float] = None
    provider: str = "Open-Meteo"


class OpenMeteoWeatherProvider:
    """Request a single hourly forecast for confirmed destination coordinates."""

    def __init__(
        self,
        *,
        timeout_seconds: float = _TIMEOUT_SECONDS,
        opener: Optional[Callable[..., object]] = None,
        now: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self._opener = opener or urlopen
        self._now = now or (lambda: datetime.now().astimezone())

    def get_hourly_forecast(
        self,
        *,
        latitude: float,
        longitude: float,
        requested_date: date,
        requested_time: time,
        timezone_name: str = "Asia/Kolkata",
    ) -> HourlyWeatherForecast:
        if (
            not math.isfinite(latitude) or not -90 <= latitude <= 90
            or not math.isfinite(longitude) or not -180 <= longitude <= 180
        ):
            raise WeatherProviderError("The confirmed destination coordinates are invalid.")

        try:
            requested_timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            raise WeatherProviderError("The requested travel timezone is invalid.") from None
        local_now = self._now().astimezone(requested_timezone)
        if requested_date < local_now.date() or (requested_date - local_now.date()).days > 15:
            raise WeatherProviderError(
                "Open-Meteo does not provide an hourly forecast for that travel date."
            )

        query = urlencode({
            "latitude": f"{latitude:.6f}",
            "longitude": f"{longitude:.6f}",
            "hourly": (
                "temperature_2m,precipitation_probability,precipitation,"
                "cloud_cover,weather_code,wind_speed_10m,visibility"
            ),
            "forecast_days": "16",
            "timezone": timezone_name,
        })
        request = Request(f"{_ENDPOINT}?{query}", headers={"Accept": "application/json"})
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise WeatherProviderError(
                f"Open-Meteo returned HTTP {exc.code}. Try again later."
            ) from None
        except TimeoutError:
            raise WeatherProviderError("Open-Meteo forecast request timed out. Try again.") from None
        except URLError:
            raise WeatherProviderError(
                "Open-Meteo could not be reached. Check the connection and retry."
            ) from None
        except OSError:
            raise WeatherProviderError(
                "Open-Meteo could not be reached. Check the connection and retry."
            ) from None
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
            raise WeatherProviderError("Open-Meteo returned an unreadable forecast.") from None
        except Exception:
            raise WeatherProviderError("Open-Meteo forecast is temporarily unavailable.") from None

        hourly = payload.get("hourly") if isinstance(payload, dict) else None
        if (
            not isinstance(hourly, dict)
            or not isinstance(hourly.get("time"), list)
            or not hourly.get("time")
        ):
            raise WeatherProviderError("Open-Meteo returned an incomplete forecast.")
        times = hourly["time"]
        temperatures = hourly.get("temperature_2m", [])
        precipitation = hourly.get("precipitation_probability", [])
        precipitation_mm = hourly.get("precipitation", [None] * len(times))
        cloud_cover = hourly.get("cloud_cover", [None] * len(times))
        weather_codes = hourly.get("weather_code", [])
        wind_speeds = hourly.get("wind_speed_10m", [None] * len(times))
        visibilities = hourly.get("visibility", [None] * len(times))
        if any(not isinstance(values, list) or len(values) != len(times)
               for values in (temperatures, precipitation, precipitation_mm,
                              cloud_cover, weather_codes, wind_speeds, visibilities)):
            raise WeatherProviderError("Open-Meteo returned an incomplete forecast.")

        # The API is hourly. Use the requested local hour and state it as an estimate.
        target_hour = requested_time.hour
        target = f"{requested_date.isoformat()}T{target_hour:02d}:00"
        try:
            index = times.index(target)
        except ValueError:
            raise WeatherProviderError(
                "Open-Meteo did not return a forecast for the requested hour."
            ) from None

        try:
            forecast_time = datetime.fromisoformat(times[index])
            temperature = temperatures[index]
            precipitation_probability = precipitation[index]
            amount = precipitation_mm[index]
            clouds = cloud_cover[index]
            weather_code = weather_codes[index]
            wind_speed = wind_speeds[index]
            visibility = visibilities[index]
            naive_forecast = datetime.fromisoformat(times[index])
            if naive_forecast.tzinfo is None:
                forecast_time = naive_forecast.replace(tzinfo=requested_timezone)
            else:
                forecast_time = naive_forecast.astimezone(requested_timezone)
            return HourlyWeatherForecast(
                forecast_time=forecast_time,
                temperature_c=float(temperature) if temperature is not None else None,
                precipitation_probability_percent=(
                    int(precipitation_probability)
                    if precipitation_probability is not None else None
                ),
                weather_code=int(weather_code) if weather_code is not None else None,
                precipitation_mm=float(amount) if amount is not None else None,
                cloud_cover_percent=int(clouds) if clouds is not None else None,
                wind_speed_kmh=float(wind_speed) if wind_speed is not None else None,
                visibility_m=float(visibility) if visibility is not None else None,
            )
        except (TypeError, ValueError, OverflowError):
            raise WeatherProviderError("Open-Meteo returned an invalid forecast value.") from None
