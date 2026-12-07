"""Future appointment travel analysis using real Open-Meteo and TomTom responses.

Weather risk and route duration are deliberately reported as separate signals.
This module contains no learned or synthetic traffic prediction.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from lifepilot.routing.notifications import NotificationEvent
from lifepilot.routing.tomtom import RouteRecommendation
from lifepilot.travel import TravelRouteRequest, parse_time
from lifepilot.weather import (
    HourlyWeatherForecast,
    OpenMeteoWeatherProvider,
    WeatherProviderError,
)


DEFAULT_TIMEZONE = "Asia/Kolkata"
_TIME_PATTERN = re.compile(
    r"(?<!\w)(?:[01]?\d|2[0-3])(?::[0-5]\d)?\s*(?:a\.?m\.?|p\.?m\.?)?(?!\w)",
    re.IGNORECASE,
)
_APPOINTMENT_WORDS = re.compile(
    r"\b(interview|appointment|meeting|exam|event|class|conference|consultation)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AppointmentIntent:
    detected: bool
    requested_date: Optional[date] = None
    requested_time: Optional[time] = None
    destination: Optional[str] = None


def parse_future_appointment(
    text: str, *, today: Optional[date] = None
) -> AppointmentIntent:
    """Extract only explicit appointment date/time/location details; never infer them."""
    if not _APPOINTMENT_WORDS.search(text or ""):
        return AppointmentIntent(False)
    base_date = today or datetime.now(ZoneInfo(DEFAULT_TIMEZONE)).date()
    lowered = text.casefold()
    requested_date = None
    if re.search(r"\btomorrow\b", lowered):
        requested_date = base_date + timedelta(days=1)
    elif re.search(r"\btoday\b", lowered):
        requested_date = base_date
    else:
        explicit = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
        if explicit:
            try:
                requested_date = date.fromisoformat(explicit.group(1))
            except ValueError:
                requested_date = None
        else:
            explicit = re.search(
                r"\b(\d{1,2}[/-]\d{1,2}[/-]20\d{2})\b", text
            )
            if explicit:
                for fmt in ("%d/%m/%Y", "%d-%m-%Y"):
                    try:
                        requested_date = datetime.strptime(explicit.group(1), fmt).date()
                        break
                    except ValueError:
                        continue
            else:
                explicit = re.search(
                    r"\b(\d{1,2}\s+[A-Za-z]+\s+20\d{2}|[A-Za-z]+\s+\d{1,2},?\s+20\d{2})\b",
                    text,
                )
                if explicit:
                    for fmt in ("%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y"):
                        try:
                            requested_date = datetime.strptime(
                                explicit.group(1).replace(",", ""), fmt
                            ).date()
                            break
                        except ValueError:
                            continue

    requested_time = None
    for time_match in _TIME_PATTERN.finditer(text):
        requested_time = parse_time(time_match.group(0))
        if requested_time is not None:
            break

    destination = None
    # The final non-time "at" clause is the most reliable compact form for
    # statements such as "interview tomorrow at 9 AM at TCS Chennai".
    at_clauses = list(re.finditer(r"\bat\s+", text, flags=re.IGNORECASE))
    for match in reversed(at_clauses):
        tail = text[match.end():].strip()
        if _TIME_PATTERN.match(tail):
            continue
        candidate = re.split(r"\s+(?:tomorrow|today)\b|[;.!?]", tail,
                             maxsplit=1, flags=re.IGNORECASE)[0]
        candidate = re.split(
            r"\s+(?:is\s+)?on\s+(?:(?:20\d{2}-\d{2}-\d{2})|"
            r"(?:\d{1,2}[/-]\d{1,2}[/-]20\d{2})|"
            r"(?:\d{1,2}\s+[A-Za-z]+\s+20\d{2})|"
            r"(?:[A-Za-z]+\s+\d{1,2},?\s+20\d{2}))\b",
            candidate,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        candidate = re.split(
            r"\s+(?:at|by|before)\s+"
            r"(?:[01]?\d|2[0-3])(?::[0-5]\d)?\s*"
            r"(?:a\.?m\.?|p\.?m\.?)?\b",
            candidate,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(" ,:-")
        if candidate:
            destination = candidate[:200]
            break
    return AppointmentIntent(True, requested_date, requested_time, destination)


class FutureTravelAssessment(BaseModel):
    """Persistable result derived only from successful provider responses."""

    appointment_at: datetime
    checked_at: datetime
    estimated_duration_minutes: int = Field(ge=1)
    recommended_departure_at: datetime
    safety_buffer_minutes: int = Field(ge=0)
    departure_is_feasible: bool
    route_provider: str = "TomTom Calculate Route"
    weather_provider: str = "Open-Meteo"
    future_departure_route_available: bool = True
    weather_risk: Literal["low", "moderate", "high", "unavailable"]
    origin_weather: Optional[HourlyWeatherForecast] = None
    destination_weather: Optional[HourlyWeatherForecast] = None
    weather_summary: str
    recommendation: str


class FutureTravelAssessmentError(RuntimeError):
    """Sanitized provider failure suitable for display or fixed-category persistence."""

    def __init__(self, user_message: str, category: str = "provider_error") -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.category = category


def _routing_error_category(message: str) -> str:
    normalized = message.casefold()
    if "timeout" in normalized or "timed out" in normalized:
        return "timeout"
    if "429" in normalized or "rate limit" in normalized or "quota" in normalized:
        return "rate_limit"
    if "api key" in normalized or "api_key" in normalized:
        return "missing_api_key"
    return "provider_error"


def _risk_for_forecasts(
    origin: Optional[HourlyWeatherForecast],
    destination: Optional[HourlyWeatherForecast],
    *,
    rain_risk_percent: int,
    wind_risk_kmh: float = 40.0,
    visibility_risk_meters: int = 3000,
    high_rain_risk_percent: int = 70,
    precipitation_risk_mm: float = 1.0,
    high_precipitation_risk_mm: float = 5.0,
) -> tuple[Literal["low", "moderate", "high", "unavailable"], str]:
    forecasts = [item for item in (origin, destination) if item is not None]
    if not forecasts:
        return "unavailable", "Weather forecast data was unavailable."
    probabilities = [
        item.precipitation_probability_percent
        for item in forecasts
        if item.precipitation_probability_percent is not None
    ]
    rain_codes = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
    has_rain_code = any(item.weather_code in rain_codes for item in forecasts)
    max_probability = max(probabilities) if probabilities else None
    precipitation_values = [
        item.precipitation_mm for item in forecasts if item.precipitation_mm is not None
    ]
    winds = [item.wind_speed_kmh for item in forecasts if item.wind_speed_kmh is not None]
    visibilities = [item.visibility_m for item in forecasts if item.visibility_m is not None]
    evidence = []
    if max_probability is not None:
        evidence.append(f"rain probability reaches {max_probability}%")
    if precipitation_values:
        evidence.append(f"precipitation reaches {max(precipitation_values):g} mm")
    if winds:
        evidence.append(f"wind reaches {max(winds):g} km/h")
    if visibilities:
        evidence.append(f"visibility falls to {min(visibilities):g} m")
    severe = (
        (max_probability is not None and max_probability >= high_rain_risk_percent)
        or (precipitation_values and max(precipitation_values) >= high_precipitation_risk_mm)
        or (winds and max(winds) >= wind_risk_kmh * 1.5)
        or (visibilities and min(visibilities) <= 1000)
    )
    moderate = (
        (max_probability is not None and max_probability >= rain_risk_percent)
        or has_rain_code
        or (precipitation_values and max(precipitation_values) >= precipitation_risk_mm)
        or (winds and max(winds) >= wind_risk_kmh)
        or (visibilities and min(visibilities) <= visibility_risk_meters)
    )
    if severe:
        return "high", "Forecast hazard indicators: " + "; ".join(evidence) + "."
    if moderate:
        if not evidence and has_rain_code:
            evidence.append("the weather code indicates precipitation")
        return "moderate", "Forecast hazard indicators: " + "; ".join(evidence) + "."
    if (
        max_probability is None
        and not any(item.weather_code is not None for item in forecasts)
        and not precipitation_values
        and not winds
        and not visibilities
    ):
        return "unavailable", "Open-Meteo did not provide usable weather risk fields."
    return "low", "The available hourly forecast does not indicate elevated weather risk."


def _weather_line(forecast: Optional[HourlyWeatherForecast], label: str) -> str:
    if forecast is None:
        return f"{label}: unavailable"
    parts = [label, forecast.forecast_time.strftime("%d %b %Y, %I:%M %p")]
    if forecast.precipitation_probability_percent is not None:
        parts.append(f"rain chance {forecast.precipitation_probability_percent}%")
    if forecast.precipitation_mm is not None:
        parts.append(f"precipitation {forecast.precipitation_mm:g} mm")
    if forecast.wind_speed_kmh is not None:
        parts.append(f"wind {forecast.wind_speed_kmh:g} km/h")
    if forecast.visibility_m is not None:
        parts.append(f"visibility {forecast.visibility_m:g} m")
    if forecast.temperature_c is not None:
        parts.append(f"{forecast.temperature_c:g}°C")
    return ": ".join(parts[:1]) + " — " + ", ".join(parts[1:])


class FutureTravelService:
    """Combine future-time route estimates with hourly origin/destination forecasts."""

    def __init__(
        self,
        weather_provider: Optional[OpenMeteoWeatherProvider] = None,
        *,
        now=None,
        safety_buffer_minutes: int = 20,
        rain_risk_percent: int = 40,
        wind_risk_kmh: float = 40.0,
        visibility_risk_meters: int = 3000,
        high_rain_risk_percent: int = 70,
        precipitation_risk_mm: float = 1.0,
        high_precipitation_risk_mm: float = 5.0,
    ) -> None:
        if safety_buffer_minutes < 0:
            raise ValueError("Safety buffer must be zero or greater.")
        self.weather_provider = weather_provider or OpenMeteoWeatherProvider()
        self._now = now or (lambda: datetime.now(ZoneInfo(DEFAULT_TIMEZONE)))
        self.safety_buffer_minutes = safety_buffer_minutes
        self.rain_risk_percent = rain_risk_percent
        self.wind_risk_kmh = wind_risk_kmh
        self.visibility_risk_meters = visibility_risk_meters
        self.high_rain_risk_percent = high_rain_risk_percent
        self.precipitation_risk_mm = precipitation_risk_mm
        self.high_precipitation_risk_mm = high_precipitation_risk_mm

    @staticmethod
    def _appointment_at(request: TravelRouteRequest) -> datetime:
        zone = ZoneInfo(request.timezone)
        return datetime.combine(request.requested_date, request.requested_time, tzinfo=zone)

    def analyze(
        self,
        request: TravelRouteRequest,
        *,
        origin,
        destination,
        routing_provider,
        initial_route: Optional[RouteRecommendation] = None,
    ) -> tuple[RouteRecommendation, FutureTravelAssessment]:
        """Perform an initial arrival estimate, then a departure-time estimate."""
        appointment = self._appointment_at(request)
        if appointment <= self._now().astimezone(appointment.tzinfo):
            raise FutureTravelAssessmentError(
                "Choose an appointment date and time in the future.", "invalid_request"
            )
        try:
            arrival_request = request.model_copy(update={"time_kind": "arrival"})
            route_at_arrival = initial_route or routing_provider.get_route(
                arrival_request, origin=origin, destination=destination
            )
            tentative_departure = appointment - timedelta(
                minutes=route_at_arrival.estimated_duration_minutes
                + self.safety_buffer_minutes
            )
            departure_request = arrival_request.model_copy(update={
                "requested_date": tentative_departure.date(),
                "requested_time": tentative_departure.timetz().replace(tzinfo=None),
                "time_kind": "departure",
            })
            now = self._now().astimezone(appointment.tzinfo)
            departure_route = (
                routing_provider.get_route(
                    departure_request, origin=origin, destination=destination
                )
                if tentative_departure > now
                else route_at_arrival
            )
        except Exception as exc:
            if hasattr(exc, "user_message"):
                raise FutureTravelAssessmentError(
                    exc.user_message, _routing_error_category(exc.user_message)
                ) from None
            raise FutureTravelAssessmentError(
                "TomTom could not provide a future route estimate. Try again later."
            ) from None
        assessment = self._assessment(
            request,
            route=departure_route,
            origin=origin,
            destination=destination,
            checked_at=self._now().astimezone(appointment.tzinfo),
        )
        if tentative_departure <= self._now().astimezone(appointment.tzinfo):
            assessment = assessment.model_copy(update={"future_departure_route_available": False})
        return departure_route, assessment

    def refresh(
        self,
        request: TravelRouteRequest,
        *,
        origin,
        destination,
        routing_provider,
        previous: FutureTravelAssessment,
    ) -> tuple[RouteRecommendation, FutureTravelAssessment]:
        """Refresh with one future-departure route request and two hourly forecasts."""
        appointment = self._appointment_at(request)
        now = self._now().astimezone(appointment.tzinfo)
        departure = max(
            previous.recommended_departure_at.astimezone(appointment.tzinfo),
            now + timedelta(minutes=1),
        )
        departure_request = request.model_copy(update={
            "requested_date": departure.date(),
            "requested_time": departure.timetz().replace(tzinfo=None),
            "time_kind": "departure",
        })
        try:
            route = routing_provider.get_route(
                departure_request, origin=origin, destination=destination
            )
        except Exception as exc:
            if hasattr(exc, "user_message"):
                raise FutureTravelAssessmentError(
                    exc.user_message, _routing_error_category(exc.user_message)
                ) from None
            raise FutureTravelAssessmentError(
                "TomTom could not refresh the future route estimate."
            ) from None
        return route, self._assessment(
            request,
            route=route,
            origin=origin,
            destination=destination,
            checked_at=now,
        )

    def _assessment(
        self,
        request: TravelRouteRequest,
        *,
        route: RouteRecommendation,
        origin,
        destination,
        checked_at: datetime,
    ) -> FutureTravelAssessment:
        appointment = self._appointment_at(request)
        zone = appointment.tzinfo
        recommended_departure = appointment - timedelta(
            minutes=route.estimated_duration_minutes + self.safety_buffer_minutes
        )
        now = checked_at.astimezone(zone)
        feasible = recommended_departure > now
        origin_forecast = destination_forecast = None
        weather_errors = []
        for label, location, forecast_date, forecast_time in (
            ("origin", origin, recommended_departure.date(), recommended_departure.time()),
            ("destination", destination, appointment.date(), appointment.time()),
        ):
            try:
                forecast = self.weather_provider.get_hourly_forecast(
                    latitude=location.latitude,
                    longitude=location.longitude,
                    requested_date=forecast_date,
                    requested_time=forecast_time,
                    timezone_name=request.timezone,
                )
            except WeatherProviderError as exc:
                forecast = None
                weather_errors.append(f"{label}: {exc.user_message}")
            except Exception:
                forecast = None
                weather_errors.append(f"{label}: provider unavailable")
            if label == "origin":
                origin_forecast = forecast
            else:
                destination_forecast = forecast
        risk, evidence = _risk_for_forecasts(
            origin_forecast,
            destination_forecast,
            rain_risk_percent=self.rain_risk_percent,
            wind_risk_kmh=self.wind_risk_kmh,
            visibility_risk_meters=self.visibility_risk_meters,
            high_rain_risk_percent=self.high_rain_risk_percent,
            precipitation_risk_mm=self.precipitation_risk_mm,
            high_precipitation_risk_mm=self.high_precipitation_risk_mm,
        )
        if weather_errors:
            risk = "unavailable"
            evidence = "Hourly forecast unavailable — " + "; ".join(weather_errors)
        weather_summary = "\n".join((
            _weather_line(origin_forecast, "Departure-area forecast"),
            _weather_line(destination_forecast, "Arrival-area forecast"),
            f"Weather risk: {risk.upper()} — {evidence}",
        ))
        if feasible:
            recommendation = (
                f"For the {appointment.strftime('%I:%M %p').lstrip('0')} appointment, "
                f"the TomTom estimate is {route.estimated_duration_minutes} minutes. "
                f"A departure around {recommended_departure.strftime('%I:%M %p').lstrip('0')} "
                f"includes the configured {self.safety_buffer_minutes}-minute safety buffer."
            )
            if risk in ("moderate", "high"):
                recommendation += " The forecast indicates weather risk; consider leaving earlier."
            elif risk == "unavailable":
                recommendation += " Weather risk could not be assessed from available forecast data."
        else:
            recommendation = (
                "The estimated travel duration plus the configured safety buffer leaves no "
                "future departure time before the appointment. Review the appointment time "
                "or route estimate."
            )
        return FutureTravelAssessment(
            appointment_at=appointment,
            checked_at=checked_at,
            estimated_duration_minutes=route.estimated_duration_minutes,
            recommended_departure_at=recommended_departure,
            safety_buffer_minutes=self.safety_buffer_minutes,
            departure_is_feasible=feasible,
            weather_risk=risk,
            origin_weather=origin_forecast,
            destination_weather=destination_forecast,
            weather_summary=weather_summary,
            recommendation=recommendation,
        )


def future_travel_notification(
    previous: FutureTravelAssessment,
    current: FutureTravelAssessment,
    *,
    departure_change_threshold_minutes: int = 10,
) -> Optional[NotificationEvent]:
    """Return a generic, deduplicable event only for evidenced worsening conditions."""
    severity = {"unavailable": -1, "low": 0, "moderate": 1, "high": 2}
    risk_worsened = current.weather_risk in {"moderate", "high"} and (
        previous.weather_risk == "unavailable"
        or severity[current.weather_risk] > severity[previous.weather_risk]
    )
    feasibility_lost = previous.departure_is_feasible and not current.departure_is_feasible
    departure_shift = int(
        (previous.recommended_departure_at - current.recommended_departure_at).total_seconds()
        // 60
    )
    departure_moved_earlier = departure_shift >= departure_change_threshold_minutes
    if not risk_worsened and not departure_moved_earlier and not feasibility_lost:
        return None
    reasons = []
    if risk_worsened:
        reasons.append("weather risk increased")
    if departure_moved_earlier:
        reasons.append("recommended departure moved earlier")
    if feasibility_lost:
        reasons.append("the appointment may no longer be reachable by the requested time")
    signature = (
        f"future-travel:{current.appointment_at.isoformat()}:{current.weather_risk}:"
        f"{departure_moved_earlier}:{feasibility_lost}"
    )
    return NotificationEvent(
        signature=signature,
        title="LifePilot appointment travel update",
        message="Conditions changed for an upcoming appointment: " + " and ".join(reasons) + ". Open LifePilot to review the updated estimate.",
    )
