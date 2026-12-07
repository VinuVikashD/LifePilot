"""Safe browser map payload construction from confirmed locations and TomTom geometry."""

from __future__ import annotations

from typing import Any

from lifepilot.routing.base import GeocodedLocation, RouteRecommendation


ROUTE_COLORS = ("#e85d5d", "#2676c7", "#8a55c2", "#169878", "#dd8b27", "#44546a")


def build_route_map_payload(
    recommendation: RouteRecommendation,
    *,
    origin: GeocodedLocation,
    destination: GeocodedLocation,
    selected_route_label: str,
) -> dict[str, Any]:
    """Return only confirmed marker data and actual provider polyline points."""
    route_data = [{
        "label": "Primary Route",
        "duration_minutes": recommendation.estimated_duration_minutes,
        "distance_kilometers": recommendation.distance_kilometers,
        "geometry": recommendation.geometry,
    }]
    route_data.extend({
        "label": item.label,
        "duration_minutes": item.estimated_duration_minutes,
        "distance_kilometers": item.distance_kilometers,
        "geometry": item.geometry,
    } for item in recommendation.alternatives)

    routes = []
    for index, item in enumerate(route_data):
        points = [
            [point.latitude, point.longitude]
            for point in item["geometry"]
        ]
        if len(points) < 2:
            continue
        routes.append({
            **{key: item[key] for key in (
                "label", "duration_minutes", "distance_kilometers"
            )},
            "points": points,
            "color": ROUTE_COLORS[index % len(ROUTE_COLORS)],
            "selected": item["label"] == selected_route_label,
        })
    has_primary = any(route["label"] == "Primary Route" for route in routes)
    return {
        "available": bool(routes) and has_primary,
        "selected_route_label": selected_route_label,
        "origin": {
            "latitude": origin.latitude,
            "longitude": origin.longitude,
            "label": origin.display_label,
        },
        "destination": {
            "latitude": destination.latitude,
            "longitude": destination.longitude,
            "label": destination.display_label,
        },
        "routes": routes,
        "unavailable_route_labels": [
            item["label"] for item in route_data
            if item["label"] not in {route["label"] for route in routes}
        ],
    }
