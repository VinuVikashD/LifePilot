"""Safe, user-initiated route sharing link and summary builders."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from lifepilot.future_travel import FutureTravelAssessment
from lifepilot.routing.base import GeocodedLocation, RouteRecommendation
from lifepilot.travel import TravelRouteRequest


@dataclass(frozen=True)
class ShareRouteOption:
    label: str
    duration_minutes: int
    distance_kilometers: float
    traffic_delay_minutes: Optional[int] = None


def route_share_options(recommendation: RouteRecommendation) -> list[ShareRouteOption]:
    """Return shareable primary and alternative routes with their own metrics."""
    recommendation = RouteRecommendation.model_validate(recommendation)
    return [
        ShareRouteOption(
            "Primary Route",
            recommendation.estimated_duration_minutes,
            recommendation.distance_kilometers,
            recommendation.traffic_delay_minutes,
        ),
        *[
            ShareRouteOption(
                alternative.label,
                alternative.estimated_duration_minutes,
                alternative.distance_kilometers,
                alternative.traffic_delay_minutes,
            )
            for alternative in recommendation.alternatives
        ],
    ]


def _location_query(location: GeocodedLocation) -> str:
    location = GeocodedLocation.model_validate(location)
    address = location.formatted_address.strip()
    # Browser GPS locations are represented with coordinates in the display string;
    # pass their validated coordinates to Maps rather than treating that string as an address.
    if location.location_source == "map_pin" or address.casefold().startswith("current location ("):
        return f"{location.latitude:.6f},{location.longitude:.6f}"
    if not address:
        raise ValueError("A confirmed origin and destination are required to share a route.")
    return location.display_label


def _location_label(location: GeocodedLocation) -> str:
    location = GeocodedLocation.model_validate(location)
    address = location.formatted_address.strip()
    if address.casefold().startswith("current location ("):
        return "Current location"
    if location.location_source == "map_pin":
        return "Selected map point"
    return location.display_label


def google_maps_directions_url(
    origin: Optional[GeocodedLocation],
    destination: Optional[GeocodedLocation],
) -> str:
    """Build a driving directions URL from confirmed addresses/points."""
    if origin is None or destination is None:
        raise ValueError("Confirm both an origin and destination before sharing a route.")
    origin_query = _location_query(origin)
    destination_query = _location_query(destination)
    if not origin_query.strip() or not destination_query.strip():
        raise ValueError("Confirm both an origin and destination before sharing a route.")
    return "https://www.google.com/maps/dir/?" + urlencode({
        "api": "1",
        "origin": origin_query,
        "destination": destination_query,
        "travelmode": "driving",
    })


def _format_datetime(value: datetime) -> str:
    return value.strftime("%A, %d %B %Y at %I:%M %p %Z").replace(" 0", " ")


def travel_summary_message(
    *,
    origin: Optional[GeocodedLocation],
    destination: Optional[GeocodedLocation],
    selected_route: ShareRouteOption,
    maps_url: str,
    request: Optional[TravelRouteRequest] = None,
    future_assessment: Optional[FutureTravelAssessment] = None,
) -> str:
    """Build a summary using the currently selected provider route and available data."""
    if origin is None or destination is None:
        raise ValueError("Confirm both an origin and destination before sharing a route.")
    if selected_route.duration_minutes <= 0 or selected_route.distance_kilometers < 0:
        raise ValueError("The selected route has invalid estimates.")

    origin_label = _location_label(origin)
    destination_label = _location_label(destination)
    lines = [
        "My LifePilot Travel Plan",
        "",
        f"From: {origin_label}",
        f"To: {destination_label}",
        "",
        f"Selected route: {selected_route.label}",
        f"Estimated duration: {selected_route.duration_minutes} minutes",
        f"Distance: {selected_route.distance_kilometers:.2f} km",
    ]
    departure: Optional[datetime] = None
    estimated_arrival: Optional[datetime] = None
    if future_assessment is not None:
        assessment = FutureTravelAssessment.model_validate(future_assessment)
        appointment = assessment.appointment_at
        if appointment.tzinfo is None:
            raise ValueError("Appointment details must include a timezone.")
        lines.extend((
            f"Appointment date: {appointment.strftime('%A, %d %B %Y')}",
            f"Arrival deadline: {appointment.strftime('%I:%M %p %Z').lstrip('0')}",
        ))
        if assessment.departure_is_feasible:
            departure = appointment - timedelta(
                minutes=selected_route.duration_minutes + assessment.safety_buffer_minutes
            )
            estimated_arrival = departure + timedelta(minutes=selected_route.duration_minutes)
            lines.extend((
                f"Recommended departure: {departure.strftime('%I:%M %p %Z').lstrip('0')}",
                "Projected arrival from this route estimate: "
                + estimated_arrival.strftime("%I:%M %p %Z").lstrip("0"),
                f"Safety buffer: {assessment.safety_buffer_minutes} minutes",
            ))
        else:
            lines.append("Departure status: Current estimate does not leave a feasible departure window.")
        if assessment.weather_risk in {"low", "moderate", "high"}:
            lines.append(f"Weather risk: {assessment.weather_risk.upper()}")
    elif request is not None:
        route_request = TravelRouteRequest.model_validate(request)
        if route_request.time_kind == "departure":
            departure = datetime.combine(
                route_request.requested_date,
                route_request.requested_time,
                tzinfo=ZoneInfo(route_request.timezone),
            )
            estimated_arrival = departure + timedelta(minutes=selected_route.duration_minutes)
            lines.extend((
                "Departure: " + departure.strftime("%I:%M %p %Z").lstrip("0"),
                "Projected arrival from this route estimate: "
                + estimated_arrival.strftime("%I:%M %p %Z").lstrip("0"),
            ))
        else:
            appointment = datetime.combine(
                route_request.requested_date,
                route_request.requested_time,
                tzinfo=ZoneInfo(route_request.timezone),
            )
            lines.append(f"Arrival deadline: {_format_datetime(appointment)}")
    if selected_route.traffic_delay_minutes is not None:
        lines.append(f"TomTom traffic delay: {selected_route.traffic_delay_minutes} minutes")
    lines.extend((
        "",
        "Open Google Maps for navigation:",
        maps_url,
        "",
        "Google Maps may choose a different route than the one selected in LifePilot.",
    ))
    return "\n".join(lines)


def whatsapp_click_to_chat_url(message: str) -> str:
    """Build a WhatsApp click-to-chat URL; it prefills text but sends nothing."""
    if not isinstance(message, str) or not message.strip():
        raise ValueError("A non-empty travel summary is required.")
    return "https://wa.me/?" + urlencode({"text": message})
