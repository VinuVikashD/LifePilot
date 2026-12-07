"""User-triggered route refresh and comparison; no background polling is run here."""

import hashlib
import json
from datetime import datetime
from typing import Callable, Literal, Optional, Protocol

from pydantic import BaseModel, Field

from lifepilot.routing.base import (
    GeocodedLocation,
    RouteAlternative,
    RouteRecommendation,
    RoutingProvider,
)
from lifepilot.routing.tomtom import TomTomRoutingError
from lifepilot.travel import TravelRouteRequest


class TrafficMonitoringThresholds(BaseModel):
    """Configurable tolerances used to decide whether a refresh is material."""

    duration_increase_minutes: int = Field(default=10, ge=0)
    duration_increase_percent: float = Field(default=10.0, ge=0, allow_inf_nan=False)
    alternative_improvement_minutes: int = Field(default=5, ge=0)
    arrival_buffer_minutes: int = Field(default=0, ge=0)


class TrafficCheckResult(BaseModel):
    """Comparison result; previous success remains available if refresh fails."""

    status: Literal["suitable", "replan", "unavailable"]
    message: str
    checked_at: datetime
    previous_recommendation: RouteRecommendation
    refreshed_recommendation: Optional[RouteRecommendation] = None
    error_message: Optional[str] = None
    duration_change_minutes: Optional[int] = None
    duration_change_percent: Optional[float] = None
    duration_increase_significant: bool = False
    previous_duration_minutes: Optional[int] = None
    latest_duration_minutes: Optional[int] = None
    significant_duration_increase: bool = False
    arrival_feasible: Optional[bool] = None
    arrival_feasibility_changed: bool = False
    alternatives_changed: bool = False
    recommended_alternative: Optional[RouteAlternative] = None


class TrafficMonitoringService(Protocol):
    """Interface for explicitly requested route estimate refreshes."""

    def refresh(
        self,
        request: TravelRouteRequest,
        *,
        origin: GeocodedLocation,
        destination: GeocodedLocation,
        previous: RouteRecommendation,
        previous_arrival_feasible: Optional[bool] = None,
    ) -> TrafficCheckResult:
        """Refresh using confirmed endpoints and compare with the last success."""


def route_monitor_state_key(
    request: TravelRouteRequest,
    origin: GeocodedLocation,
    destination: GeocodedLocation,
) -> str:
    """Return a non-sensitive key scoped to these exact request coordinates/settings."""
    payload = {
        "request": request.model_dump(mode="json"),
        "origin": [origin.latitude, origin.longitude],
        "destination": [destination.latitude, destination.longitude],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return "lifepilot_route_monitor_" + hashlib.sha256(encoded.encode()).hexdigest()[:20]


def _arrival_feasible(
    request: TravelRouteRequest,
    duration_minutes: int,
    checked_at: datetime,
    buffer_minutes: int,
) -> Optional[bool]:
    """Assess whether a trip begun at check time fits its requested arrival target."""
    if request.time_kind != "arrival":
        return None
    if checked_at.tzinfo is None:
        checked_at = checked_at.astimezone()
    target = checked_at.replace(
        year=request.requested_date.year,
        month=request.requested_date.month,
        day=request.requested_date.day,
        hour=request.requested_time.hour,
        minute=request.requested_time.minute,
        second=0,
        microsecond=0,
    )
    available_minutes = (target - checked_at).total_seconds() / 60
    return available_minutes >= duration_minutes + buffer_minutes


class TomTomTrafficMonitoringService:
    """Manual monitor backed by the existing TomTom Calculate Route provider."""

    def __init__(
        self,
        provider: RoutingProvider,
        *,
        thresholds: Optional[TrafficMonitoringThresholds] = None,
        now: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.provider = provider
        self.thresholds = thresholds or TrafficMonitoringThresholds()
        self._now = now or (lambda: datetime.now().astimezone())

    def arrival_feasibility(
        self,
        request: TravelRouteRequest,
        duration_minutes: int,
        *,
        checked_at: Optional[datetime] = None,
    ) -> Optional[bool]:
        """Assess whether an estimated drive begun at check time fits an arrival target."""
        return _arrival_feasible(
            request,
            duration_minutes,
            checked_at or self._now(),
            self.thresholds.arrival_buffer_minutes,
        )

    def refresh(
        self,
        request: TravelRouteRequest,
        *,
        origin: GeocodedLocation,
        destination: GeocodedLocation,
        previous: RouteRecommendation,
        previous_arrival_feasible: Optional[bool] = None,
    ) -> TrafficCheckResult:
        """Perform one provider call and compare only successfully returned data."""
        try:
            refreshed = self.provider.get_route(
                request, origin=origin, destination=destination
            )
        except TomTomRoutingError as exc:
            return TrafficCheckResult(
                status="unavailable",
                message=(
                    "Unable to refresh traffic data. The last successful route is still shown."
                ),
                checked_at=self._now(),
                previous_recommendation=previous,
                error_message=exc.user_message,
            )

        checked_at = self._now()
        duration_change = (
            refreshed.estimated_duration_minutes - previous.estimated_duration_minutes
        )
        duration_change_percent = round(
            duration_change / previous.estimated_duration_minutes * 100, 1
        )
        significant_duration_increase = (
            duration_change > 0
            and duration_change
            / previous.estimated_duration_minutes
            * 100
            >= self.thresholds.duration_increase_percent
        )
        arrival_feasible = self.arrival_feasibility(
            request,
            refreshed.estimated_duration_minutes,
            checked_at=checked_at,
        )
        arrival_feasibility_changed = (
            previous_arrival_feasible is not None
            and arrival_feasible is not None
            and previous_arrival_feasible != arrival_feasible
        )
        alternatives_changed = self._alternatives_changed(previous, refreshed)
        recommended_alternative = self._improved_alternative(previous, refreshed)
        duration_change_is_material = (
            abs(duration_change) >= self.thresholds.duration_increase_minutes
            or abs(duration_change_percent)
            >= self.thresholds.duration_increase_percent
        )
        duration_increased_materially = duration_change > 0 and duration_change_is_material
        duration_decreased_materially = duration_change < 0 and duration_change_is_material
        needs_replan = (
            arrival_feasible is False
            or duration_increased_materially
            or recommended_alternative is not None
        )

        if arrival_feasible is False:
            message = (
                "The refreshed estimate no longer fits the requested arrival time "
                "if you leave now. "
                "Leave earlier or consider another route."
            )
            if recommended_alternative is not None:
                message += (
                    f" {recommended_alternative.label} is a faster option to review; "
                    "its arrival still needs to be checked against your schedule."
                )
        elif recommended_alternative is not None:
            message = (
                f"{recommended_alternative.label} is now a meaningfully faster option. "
                "Consider another route."
            )
        elif arrival_feasibility_changed and arrival_feasible is True:
            message = (
                "The requested arrival time is now feasible based on the refreshed estimate."
            )
        elif duration_increased_materially:
            message = (
                f"The estimated duration changed by {duration_change:+d} minutes. "
                "Leave earlier or consider another route."
            )
        elif duration_decreased_materially:
            message = (
                f"The primary route estimate improved by {-duration_change} minutes. "
                "Review the refreshed route options."
            )
        elif arrival_feasible is True:
            message = "Route remains suitable for the requested arrival time if you leave now."
        else:
            message = (
                "No material change to the estimate for your requested departure time. "
                "Review the refreshed route options."
            )

        return TrafficCheckResult(
            status="replan" if needs_replan else "suitable",
            message=message,
            checked_at=checked_at,
            previous_recommendation=previous,
            refreshed_recommendation=refreshed,
            duration_change_minutes=duration_change,
            duration_change_percent=duration_change_percent,
            duration_increase_significant=duration_increased_materially,
            previous_duration_minutes=previous.estimated_duration_minutes,
            latest_duration_minutes=refreshed.estimated_duration_minutes,
            significant_duration_increase=significant_duration_increase,
            arrival_feasible=arrival_feasible,
            arrival_feasibility_changed=arrival_feasibility_changed,
            alternatives_changed=alternatives_changed,
            recommended_alternative=recommended_alternative,
        )

    def _improved_alternative(
        self,
        previous: RouteRecommendation,
        refreshed: RouteRecommendation,
    ) -> Optional[RouteAlternative]:
        candidates = []
        previous_alternatives = {
            route.label: route for route in previous.alternatives
        }
        for route in refreshed.alternatives:
            beats_primary = (
                previous.estimated_duration_minutes
                - route.estimated_duration_minutes
                >= self.thresholds.alternative_improvement_minutes
            )
            old_same_alternative = previous_alternatives.get(route.label)
            improves_existing = (
                old_same_alternative is not None
                and old_same_alternative.estimated_duration_minutes
                - route.estimated_duration_minutes
                >= self.thresholds.alternative_improvement_minutes
            )
            if beats_primary or improves_existing:
                candidates.append(route)
        return min(candidates, key=lambda route: route.estimated_duration_minutes, default=None)

    @staticmethod
    def _alternatives_changed(
        previous: RouteRecommendation,
        refreshed: RouteRecommendation,
    ) -> bool:
        def signature(routes: list[RouteAlternative]) -> tuple[tuple[object, ...], ...]:
            return tuple(
                (
                    route.label,
                    route.estimated_duration_minutes,
                    route.distance_kilometers,
                    route.traffic_delay_minutes,
                )
                for route in routes
            )

        return signature(previous.alternatives) != signature(refreshed.alternatives)
