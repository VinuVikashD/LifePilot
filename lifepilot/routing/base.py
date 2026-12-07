"""Interface for a future traffic-aware routing integration."""

from typing import Literal, Optional, Protocol

from pydantic import BaseModel, Field

from lifepilot.travel import TravelRouteRequest


class GeocodedLocation(BaseModel):
    """A place candidate resolved by a geocoding provider."""

    formatted_address: str = Field(min_length=1)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    municipality: Optional[str] = None
    country_subdivision: Optional[str] = None
    country_code: Optional[str] = None
    provider_score: Optional[float] = None
    place_name: Optional[str] = None
    name_match: Optional[bool] = None
    locality_match: Optional[bool] = None
    unmatched_localities: list[str] = Field(default_factory=list)
    location_source: Literal["provider", "map_pin"] = "provider"
    user_confirmed: bool = False

    @property
    def display_label(self) -> str:
        address = self.formatted_address
        if self.place_name and self.place_name.casefold() not in address.casefold():
            address = f"{self.place_name}, {address}"
        details = [
            value
            for value in (self.municipality, self.country_subdivision, self.country_code)
            if value and value.casefold() not in self.formatted_address.casefold()
        ]
        return ", ".join([address, *details])


class UserCoordinates(BaseModel):
    """Validated coordinates explicitly supplied by the user's browser."""

    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


def location_from_coordinates(coordinates: UserCoordinates) -> GeocodedLocation:
    """Represent browser coordinates directly, without sending them to geocoding."""
    return GeocodedLocation(
        formatted_address=(
            f"Current location ({coordinates.latitude:.6f}, "
            f"{coordinates.longitude:.6f})"
        ),
        latitude=coordinates.latitude,
        longitude=coordinates.longitude,
    )


def location_from_map_coordinates(
    coordinates: object, *, confirmed: bool
) -> GeocodedLocation:
    """Build a destination from an explicitly selected and confirmed map point."""
    if coordinates is None:
        raise ValueError("Select a destination point on the map first.")
    try:
        point = UserCoordinates.model_validate(coordinates)
    except (TypeError, ValueError):
        raise ValueError("The selected destination point has invalid coordinates.") from None
    if not confirmed:
        raise ValueError("Confirm the selected destination point before routing.")
    return GeocodedLocation(
        formatted_address=(
            f"Map-selected destination ({point.latitude:.6f}, "
            f"{point.longitude:.6f})"
        ),
        latitude=point.latitude,
        longitude=point.longitude,
        location_source="map_pin",
        user_confirmed=True,
    )


class RoutePoint(BaseModel):
    """One validated point in a provider-supplied route polyline."""

    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)


class RouteAlternative(BaseModel):
    """One additional route option returned by the routing service."""

    label: str = Field(min_length=1)
    estimated_duration_minutes: int = Field(gt=0)
    distance_kilometers: float = Field(ge=0)
    traffic_delay_minutes: Optional[int] = Field(default=None, ge=0)
    geometry: list[RoutePoint] = Field(default_factory=list)


class RouteRecommendation(BaseModel):
    """Result contract for a configured routing provider."""

    summary: str = Field(min_length=1)
    estimated_duration_minutes: int = Field(gt=0)
    distance_kilometers: float = Field(ge=0)
    traffic_delay_minutes: Optional[int] = Field(default=None, ge=0)
    traffic_summary: Optional[str] = None
    provider_name: str = Field(min_length=1)
    geometry: list[RoutePoint] = Field(default_factory=list)
    alternatives: list[RouteAlternative] = Field(default_factory=list, max_length=5)
    resolved_origin: str = Field(min_length=1)
    resolved_destination: str = Field(min_length=1)


class RoutingProvider(Protocol):
    """Interface for obtaining routes from an actual routing data provider."""

    def resolve_locations(
        self, request: TravelRouteRequest
    ) -> tuple[list[GeocodedLocation], list[GeocodedLocation]]:
        """Return ranked location candidates for the user to confirm."""

    def resolve_destination(self, request: TravelRouteRequest) -> list[GeocodedLocation]:
        """Resolve only the destination when the origin is already coordinates."""

    def resolve_origin(self, request: TravelRouteRequest) -> list[GeocodedLocation]:
        """Resolve only the origin when a destination is already a confirmed map pin."""

    def get_route(
        self,
        request: TravelRouteRequest,
        *,
        origin: Optional[GeocodedLocation] = None,
        destination: Optional[GeocodedLocation] = None,
    ) -> RouteRecommendation:
        """Return a route based on provider data, not a locally fabricated estimate."""
