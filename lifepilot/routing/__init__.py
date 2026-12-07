"""Configured routing provider hooks."""

from typing import Optional

from lifepilot.config import load_settings
from lifepilot.routing.base import (
    GeocodedLocation,
    RouteAlternative,
    RouteRecommendation,
    RoutingProvider,
)


def get_routing_provider() -> Optional[RoutingProvider]:
    """Return TomTom only when a key is configured; otherwise leave routing disabled."""
    settings = load_settings()
    if not settings.tomtom_api_key:
        return None

    from lifepilot.routing.tomtom import TomTomRoutingProvider

    return TomTomRoutingProvider(
        api_key=settings.tomtom_api_key,
        location_bias_lat=settings.tomtom_location_bias_lat,
        location_bias_lon=settings.tomtom_location_bias_lon,
        location_bias_label=settings.tomtom_location_bias_label,
    )


__all__ = [
    "RouteAlternative",
    "GeocodedLocation",
    "RouteRecommendation",
    "RoutingProvider",
    "get_routing_provider",
]
