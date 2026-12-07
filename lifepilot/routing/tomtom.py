"""TomTom Geocoding and Calculate Route API implementation."""

import json
import math
import re
import socket
from datetime import date, datetime, time
from typing import Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from lifepilot.routing.base import (
    GeocodedLocation,
    RouteAlternative,
    RoutePoint,
    RouteRecommendation,
)
from lifepilot.travel import TravelRouteRequest


class TomTomRoutingError(RuntimeError):
    """Safe routing failure messages intended for display in the UI."""

    @property
    def user_message(self) -> str:
        return str(self)


class TomTomMissingApiKeyError(TomTomRoutingError):
    """No TomTom API key is configured."""


class TomTomAddressError(TomTomRoutingError):
    """TomTom could not resolve one of the supplied addresses."""


class TomTomLocationConfirmationRequired(TomTomRoutingError):
    """The geocoder returned multiple candidates that need user confirmation."""


class TomTomTimeoutError(TomTomRoutingError):
    """A TomTom API request exceeded its timeout."""


class TomTomServiceError(TomTomRoutingError):
    """TomTom rejected a request or returned an unusable response."""


_BASE_URL = "https://api.tomtom.com"
_TIMEOUT_SECONDS = 12.0
_MAX_ALTERNATIVES = 2
_MODE_MAP = {
    "unspecified": "car",
    "driving": "car",
    "walking": "pedestrian",
    "cycling": "bicycle",
}
_MAX_DIAGNOSTIC_LENGTH = 180
_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)
_PRECISE_COORDINATE_PATTERN = re.compile(
    r"(?<![\w.])-?\d{1,3}\.\d{4,}(?![\w.])"
)


class TomTomRoutingProvider:
    """Resolve addresses and request traffic-aware routes using TomTom APIs."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        timeout_seconds: float = _TIMEOUT_SECONDS,
        location_bias_lat: float = 13.0827,
        location_bias_lon: float = 80.2707,
        location_bias_label: str = "Chennai",
        opener: Optional[Callable[..., object]] = None,
        now: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._api_key = api_key.strip() if api_key else ""
        self.timeout_seconds = timeout_seconds
        self.location_bias_lat = location_bias_lat
        self.location_bias_lon = location_bias_lon
        self.location_bias_label = location_bias_label.strip()
        self._opener = opener or urlopen
        self._now = now or (lambda: datetime.now().astimezone())
        self._last_http_status: Optional[int] = None
        # Opt-in diagnostic script reads this safe summary; never contains keys or coords.
        self.last_search_diagnostics: list[dict[str, object]] = []

    def resolve_locations(
        self, request: TravelRouteRequest
    ) -> tuple[list[GeocodedLocation], list[GeocodedLocation]]:
        """Return candidates from both address lookups for the user to confirm."""
        if not self._api_key:
            raise TomTomMissingApiKeyError(
                "TomTom routing is not configured. Add TOMTOM_API_KEY to the project "
                "root .env file, then submit the travel request again."
            )
        return (
            self._geocode(request.origin, location_name="starting location"),
            self.resolve_destination(request),
        )

    def resolve_destination(
        self, request: TravelRouteRequest
    ) -> list[GeocodedLocation]:
        """Resolve only the destination when an origin is already a coordinate."""
        if not self._api_key:
            raise TomTomMissingApiKeyError(
                "TomTom routing is not configured. Add TOMTOM_API_KEY to the project "
                "root .env file, then submit the travel request again."
            )
        return self._geocode(request.destination, location_name="destination")

    def resolve_origin(
        self, request: TravelRouteRequest
    ) -> list[GeocodedLocation]:
        """Resolve only a manually entered origin for a map-pin destination."""
        if not self._api_key:
            raise TomTomMissingApiKeyError(
                "TomTom routing is not configured. Add TOMTOM_API_KEY to the project "
                "root .env file, then submit the travel request again."
            )
        return self._geocode(request.origin, location_name="starting location")

    def get_route(
        self,
        request: TravelRouteRequest,
        *,
        origin: Optional[GeocodedLocation] = None,
        destination: Optional[GeocodedLocation] = None,
    ) -> RouteRecommendation:
        """Request a route only with confirmed resolved locations."""
        if not self._api_key:
            raise TomTomMissingApiKeyError(
                "TomTom routing is not configured. Add TOMTOM_API_KEY to the project "
                "root .env file, then submit the travel request again."
            )
        if request.transport_mode == "public_transit":
            raise TomTomServiceError(
                "TomTom Calculate Route does not provide public-transit schedules. "
                "Choose driving, walking, or cycling for this route request."
            )

        if origin is not None:
            try:
                origin = GeocodedLocation.model_validate(origin)
            except ValidationError:
                raise TomTomAddressError(
                    "The supplied starting location has invalid coordinates. "
                    "Detect it again or enter the location manually."
                ) from None
        if destination is not None:
            try:
                destination = GeocodedLocation.model_validate(destination)
            except ValidationError:
                raise TomTomAddressError(
                    "The supplied destination has invalid coordinates. "
                    "Select a valid destination match and try again."
                ) from None

        if destination is not None and destination.location_source == "map_pin":
            if not destination.user_confirmed:
                raise TomTomAddressError(
                    "Confirm the selected destination map point before routing."
                )
        elif destination is not None:
            self._validate_destination_match(request.destination, destination)

        departure_or_arrival = self._request_datetime(
            request.requested_time, request.requested_date, request.timezone
        )
        if origin is None:
            origin_candidates = self._geocode(
                request.origin, location_name="starting location"
            )
            if len(origin_candidates) != 1:
                raise TomTomLocationConfirmationRequired(
                    "TomTom found multiple possible starting locations. Select and "
                    "confirm the correct origin before routing."
                )
            origin = origin_candidates[0]
        if destination is None:
            destination_candidates = self.resolve_destination(request)
            if len(destination_candidates) != 1:
                raise TomTomLocationConfirmationRequired(
                    "TomTom found multiple possible destinations. Select and "
                    "confirm the correct destination before routing."
                )
            destination = destination_candidates[0]
        if destination.location_source == "map_pin":
            if not destination.user_confirmed:
                raise TomTomAddressError(
                    "Confirm the selected destination map point before routing."
                )
        else:
            self._validate_destination_match(request.destination, destination)
        travel_mode = _MODE_MAP.get(request.transport_mode)
        if travel_mode is None:
            raise TomTomServiceError("The selected transport mode is not supported.")

        route_url = self._route_url(
            (origin.latitude, origin.longitude),
            (destination.latitude, destination.longitude),
            travel_mode,
            request,
            departure_or_arrival,
        )
        data = self._request_json(route_url, service="route")
        routes = data.get("routes") if isinstance(data, dict) else None
        if not isinstance(routes, list) or not routes:
            raise TomTomServiceError(
                "TomTom could not calculate a route for these confirmed locations and "
                "settings. Check the destination or choose another transport mode."
            )

        primary = self._parse_route(routes[0])
        if primary is None:
            raise TomTomServiceError(
                "TomTom returned a primary route without usable travel time or distance. "
                "Please try again."
            )

        alternatives = []
        for route_number, raw_route in enumerate(
            routes[1 : _MAX_ALTERNATIVES + 1], start=1
        ):
            option = self._parse_route(raw_route)
            if option is not None:
                alternatives.append(
                    option.model_copy(update={"label": f"Alternative {route_number}"})
                )

        return RouteRecommendation(
            summary=f"{origin.display_label} → {destination.display_label}",
            estimated_duration_minutes=primary.estimated_duration_minutes,
            distance_kilometers=primary.distance_kilometers,
            traffic_delay_minutes=primary.traffic_delay_minutes,
            traffic_summary=(
                "Traffic-aware TomTom estimate for the requested "
                f"{request.time_kind or 'travel'} time of "
                f"{departure_or_arrival.strftime('%I:%M %p').lstrip('0')} "
                f"local time on {departure_or_arrival.date().isoformat()}. "
                "This is a future-time estimate, not a guarantee of future conditions or a "
                "like-for-like comparison with current Google Maps results."
            ),
            provider_name="TomTom Calculate Route",
            resolved_origin=origin.display_label,
            resolved_destination=destination.display_label,
            geometry=primary.geometry,
            alternatives=alternatives,
        )

    def _request_datetime(
        self, requested_time: time, requested_date: date, timezone_name: str = "Asia/Kolkata"
    ) -> datetime:
        try:
            timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            raise TomTomServiceError("The requested travel timezone is invalid.") from None
        now = self._now()
        if now.tzinfo is None:
            now = now.astimezone(timezone)
        else:
            now = now.astimezone(timezone)
        target = datetime.combine(requested_date, requested_time, tzinfo=timezone)
        if target <= now:
            raise TomTomServiceError(
                "The requested travel time has passed in your computer's local "
                "timezone; choose a future date or time."
            )
        return target

    def _geocode(
        self, query: str, *, location_name: str
    ) -> list[GeocodedLocation]:
        self.last_search_diagnostics = []
        candidates: list[GeocodedLocation] = []
        counts: list[str] = []
        for index, (service_kind, search_query) in enumerate(
            [("geocode", query)]
            + [
                ("search", item)
                for item in self._fallback_queries(query, self.location_bias_label)
            ]
        ):
            endpoint = "geocode" if service_kind == "geocode" else "search"
            encoded_query = quote(search_query, safe="")
            url = self._url(
                f"/search/2/{endpoint}/{encoded_query}.json",
                {
                    "limit": 5,
                    "lat": str(self.location_bias_lat),
                    "lon": str(self.location_bias_lon),
                },
            )
            endpoint_name = (
                "Geocode v2" if service_kind == "geocode" else "Search v2 Fuzzy Search"
            )
            try:
                data = self._request_json(
                    url,
                    service=(
                        f"{location_name} geocoding"
                        if service_kind == "geocode"
                        else f"{location_name} search"
                    ),
                    sensitive_values=(query, search_query),
                )
            except TomTomRoutingError:
                self.last_search_diagnostics.append(
                    {
                        "endpoint": endpoint_name,
                        "http_status": self._last_http_status,
                        "result_count": None,
                        "candidates": [],
                    }
                )
                raise
            results = data.get("results") if isinstance(data, dict) else None
            if not isinstance(results, list):
                self.last_search_diagnostics.append(
                    {
                        "endpoint": endpoint_name,
                        "http_status": self._last_http_status,
                        "result_count": None,
                        "candidates": [],
                    }
                )
                raise TomTomServiceError(
                    f"TomTom {location_name} {service_kind} returned HTTP 200 with a "
                    "malformed response (error code unavailable; result count unavailable). "
                    "Check the destination and retry."
                )
            counts.append(f"{service_kind} {len(results)}")
            response_candidates = self._parse_location_results(results)
            self.last_search_diagnostics.append(
                {
                    "endpoint": endpoint_name,
                    "http_status": self._last_http_status,
                    "result_count": len(results),
                    "candidates": [
                        {
                            "name": self._safe_candidate_diagnostic(item.place_name),
                            "address": self._safe_candidate_diagnostic(
                                item.formatted_address
                            ),
                        }
                        for item in response_candidates
                    ],
                }
            )
            candidates.extend(response_candidates)
            candidates = self._annotate_matches(query, candidates)
            if any(item.name_match and item.locality_match for item in candidates):
                break
            # Avoid making fallback requests after the last strategy.
            if index == len(self._fallback_queries(query, self.location_bias_label)):
                break

        unique: dict[tuple[float, float, str], GeocodedLocation] = {}
        for candidate in candidates:
            unique.setdefault(
                (
                    candidate.latitude,
                    candidate.longitude,
                    candidate.formatted_address.casefold(),
                ),
                candidate,
            )
        candidates = list(unique.values())
        if not candidates:
            next_step = (
                "Add a fuller street address or provide a destination map pin/coordinates"
                if location_name == "destination"
                else "Enter a fuller starting address"
            )
            if all(count.endswith(" 0") for count in counts):
                detail = ", ".join(counts)
                raise TomTomAddressError(
                    f"TomTom returned 0 geocoding results and no Search candidates for "
                    f"the {location_name} ({detail}; HTTP 200; error code none). "
                    f"{next_step}, then retry. No location "
                    "was selected."
                )
            raise TomTomAddressError(
                f"TomTom returned {', '.join(counts)} for the {location_name}, but none "
                f"had usable coordinates. {next_step}, then retry. No location was selected."
            )
        return sorted(
            candidates,
            key=lambda item: self._relevance_key(query, item),
            reverse=True,
        )

    @staticmethod
    def _fallback_queries(query: str, bias_label: str = "Chennai") -> list[str]:
        """Build bounded Search v2 variants with business and city context."""
        parts = [part.strip() for part in query.split(",") if part.strip()]
        place = parts[0] if parts else query.strip()
        locality = parts[1] if len(parts) > 1 else ""
        bias_label = bias_label.strip()
        normalized_context = TomTomRoutingProvider._normalize(locality)
        normalized_bias = TomTomRoutingProvider._normalize(bias_label)
        full_context = " ".join(part for part in (locality, bias_label) if part)
        if normalized_bias and normalized_bias in normalized_context:
            full_context = locality
        variants = [
            " ".join(part for part in (place, full_context) if part),
            " ".join(part for part in (place, bias_label) if part),
        ]
        if not bias_label:
            variants = [" ".join(parts) if parts else query.strip(), place]
        deduplicated = []
        original = query.strip().casefold()
        for variant in variants:
            if variant and variant.casefold() != original and variant.casefold() not in {
                item.casefold() for item in deduplicated
            }:
                deduplicated.append(variant)
        return deduplicated[:2]

    @staticmethod
    def _parse_location_results(results: list[object]) -> list[GeocodedLocation]:
        candidates = []
        for result in results:
            if not isinstance(result, dict):
                continue
            position = result.get("position")
            address = result.get("address")
            if not isinstance(position, dict) or not isinstance(address, dict):
                continue
            try:
                latitude = float(position["lat"])
                longitude = float(position["lon"])
                formatted_address = address.get("freeformAddress")
                poi = result.get("poi")
                place_name = poi.get("name") if isinstance(poi, dict) else None
                if not formatted_address or not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                    continue
                candidates.append(
                    GeocodedLocation(
                        formatted_address=formatted_address,
                        latitude=latitude,
                        longitude=longitude,
                        municipality=(address.get("municipality") or address.get("localName") or address.get("municipalitySubdivision")),
                        country_subdivision=address.get("countrySubdivisionName"),
                        country_code=address.get("countryCode"),
                        provider_score=float(result["score"]) if result.get("score") is not None else None,
                        place_name=place_name,
                    )
                )
            except (KeyError, TypeError, ValueError, ValidationError):
                continue
        return candidates

    @classmethod
    def _annotate_matches(
        cls, query: str, candidates: list[GeocodedLocation]
    ) -> list[GeocodedLocation]:
        annotated = []
        for candidate in candidates:
            unmatched = cls._unmatched_explicit_localities(query, candidate)
            name_match = cls._place_name_matches(query, candidate)
            annotated.append(
                candidate.model_copy(
                    update={
                        "name_match": name_match,
                        "locality_match": not bool(unmatched),
                        "unmatched_localities": unmatched,
                    }
                )
            )
        return annotated

    @classmethod
    def _place_name_matches(cls, query: str, candidate: GeocodedLocation) -> bool:
        place_name = query.split(",", 1)[0].strip()
        expected_tokens = {
            token for token in cls._normalize(place_name).split() if len(token) > 2
        }
        candidate_text = " ".join(
            value or ""
            for value in (candidate.place_name, candidate.formatted_address)
        )
        actual_tokens = set(cls._normalize(candidate_text).split())
        return bool(expected_tokens) and expected_tokens.issubset(actual_tokens)

    @staticmethod
    def _normalize(value: str) -> str:
        return re.sub(r"[^\w]+", " ", value.casefold()).strip()

    @classmethod
    def _validate_destination_match(
        cls, query: str, destination: GeocodedLocation
    ) -> None:
        unmatched = cls._unmatched_explicit_localities(query, destination)
        if unmatched:
            raise TomTomAddressError(
                "The selected destination does not match the requested locality "
                f"({', '.join(unmatched)}). Choose a matching candidate or edit the "
                "destination and retry; no route was requested."
            )
        if not cls._place_name_matches(query, destination):
            raise TomTomAddressError(
                "The selected destination does not match the requested place name. "
                "Choose a matching candidate or provide a fuller address or map pin; "
                "no route was requested."
            )

    @staticmethod
    def _explicit_localities(query: str) -> list[str]:
        """Return comma-delimited locality/address components after the place name."""
        parts = [part.strip() for part in query.split(",") if part.strip()]
        if len(parts) < 2:
            return []
        broad_country_names = {"india", "in"}
        return [part for part in parts[1:] if part.casefold() not in broad_country_names]

    @classmethod
    def _unmatched_explicit_localities(
        cls, query: str, candidate: GeocodedLocation
    ) -> list[str]:
        expected = cls._explicit_localities(query)
        address_text = " ".join(
            part or ""
            for part in (
                candidate.formatted_address,
                candidate.municipality,
                candidate.country_subdivision,
                candidate.country_code,
            )
        ).casefold()
        normalized_address = re.sub(r"[^\w]+", " ", address_text)
        return [
            locality
            for locality in expected
            if re.sub(r"[^\w]+", " ", locality.casefold()).strip()
            not in normalized_address
        ]

    @classmethod
    def _relevance_key(
        cls, query: str, candidate: GeocodedLocation
    ) -> tuple[int, int, int, int, float]:
        """Rank place and locality matches ahead of textual overlap and provider score."""
        query_parts = [part.strip().casefold() for part in query.split(",") if part.strip()]
        name_match = int(candidate.name_match is not False)
        locality_match = int(candidate.locality_match is not False)
        address_text = " ".join(
            part or ""
            for part in (
                candidate.formatted_address,
                candidate.municipality,
                candidate.country_subdivision,
                candidate.country_code,
            )
        ).casefold()
        locality_text = " ".join(
            part or ""
            for part in (candidate.municipality, candidate.country_subdivision)
        ).casefold()
        locality_score = sum(part in locality_text for part in query_parts)
        tokens = {token for token in query.casefold().replace(",", " ").split() if len(token) > 2}
        overlap = sum(token in address_text for token in tokens)
        return (
            name_match,
            locality_match,
            locality_score,
            overlap,
            candidate.provider_score or 0.0,
        )

    def _route_url(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        travel_mode: str,
        request: TravelRouteRequest,
        requested_datetime: datetime,
    ) -> str:
        locations = (
            f"{origin[0]},{origin[1]}:{destination[0]},{destination[1]}"
        )
        params = {
            "traffic": "true",
            "computeTravelTimeFor": "all",
            "routeType": "fastest",
            "travelMode": travel_mode,
            "maxAlternatives": str(_MAX_ALTERNATIVES),
            "alternativeType": "anyRoute",
            "routeRepresentation": "polyline",
            "key": self._api_key,
        }
        params["arriveAt" if request.time_kind == "arrival" else "departAt"] = (
            requested_datetime.isoformat(timespec="seconds")
        )
        return self._url(
            f"/routing/1/calculateRoute/{locations}/json", params
        )

    def _url(self, path: str, params: dict[str, str]) -> str:
        params = {**params, "key": self._api_key}
        return f"{_BASE_URL}{path}?{urlencode(params)}"

    def _request_json(
        self,
        url: str,
        *,
        service: str,
        sensitive_values: tuple[str, ...] = (),
    ) -> dict:
        request = Request(url, headers={"Accept": "application/json"})
        self._last_http_status = None
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                raw = response.read()
                self._last_http_status = getattr(response, "status", None) or 200
        except HTTPError as exc:
            status = exc.code
            self._last_http_status = status
            try:
                error_body = json.loads(exc.read(8192).decode("utf-8"))
            except (AttributeError, UnicodeDecodeError, json.JSONDecodeError, OSError):
                error_body = None
            code, provider_message = self._provider_error_details(error_body)
            safe_message = self._sanitize_diagnostic(
                provider_message, url=url, sensitive_values=sensitive_values
            )
            safe_code = self._sanitize_error_code(code)
            if status in (401, 403):
                category = "authentication/authorization failure"
            elif status == 429:
                category = "rate-limit or quota failure"
            elif status == 400:
                category = "malformed-request failure"
            elif status in (404, 596):
                category = "endpoint or request-path failure"
            else:
                category = "TomTom service failure"
            details = [f"HTTP {status}", f"error code {safe_code or 'unavailable'}"]
            if safe_message:
                details.append(f"TomTom message: {safe_message}")
            if service != "route":
                details.append(f"{service} result count unavailable")
            prefix = (
                f"TomTom {service} {category}"
                if service != "route"
                else "TomTom route request failed"
            )
            raise TomTomServiceError(
                f"{prefix} ({'; '.join(details)}). "
                "Check the configuration or try again."
            ) from None
        except (TimeoutError, socket.timeout):
            raise TomTomTimeoutError(
                f"TomTom {service} request timed out. Please try again."
            ) from None
        except (URLError, ConnectionError, OSError):
            raise TomTomServiceError(
                f"Could not connect to TomTom {service}. Check your internet connection "
                "and try again."
            ) from None

        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TomTomServiceError(
                f"TomTom returned an unreadable {service} response (HTTP 200; error "
                "code unavailable; result count unavailable). Please try again."
            ) from None
        if not isinstance(data, dict):
            raise TomTomServiceError(
                f"TomTom returned an unexpected {service} response (HTTP 200; error "
                "code unavailable; result count unavailable). Please try again."
            )
        return data

    @staticmethod
    def _provider_error_details(payload: object) -> tuple[Optional[str], Optional[str]]:
        if not isinstance(payload, dict):
            return None, None
        details = payload.get("detailedError")
        details = details if isinstance(details, dict) else {}
        code = details.get("code") or payload.get("code") or payload.get("errorCode")
        message = (
            details.get("message")
            or payload.get("errorText")
            or payload.get("error")
            or payload.get("message")
        )
        return (
            str(code)[:80] if code is not None else None,
            str(message) if message is not None else None,
        )

    @staticmethod
    def _sanitize_error_code(value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        code = re.sub(r"[^A-Za-z0-9_.:-]", "", value)[:60]
        return code or None

    def _safe_candidate_diagnostic(self, value: Optional[str]) -> Optional[str]:
        """Sanitize a candidate label for the local diagnostic summary."""
        if not value:
            return None
        safe = value
        if self._api_key:
            safe = safe.replace(self._api_key, "[redacted]")
            safe = safe.replace(quote(self._api_key, safe=""), "[redacted]")
        safe = _URL_PATTERN.sub("[URL redacted]", safe)
        safe = _PRECISE_COORDINATE_PATTERN.sub("[coordinates redacted]", safe)
        safe = re.sub(r"[\x00-\x1f\x7f]+", " ", safe)
        return safe[:180]

    def _sanitize_diagnostic(
        self,
        value: Optional[str],
        *,
        url: str,
        sensitive_values: tuple[str, ...] = (),
    ) -> Optional[str]:
        if not value:
            return None
        safe = value
        # Provider messages can echo user input or request details. Keep only a short,
        # readable diagnostic after removing credentials, URLs, coordinates, and query.
        if self._api_key:
            safe = safe.replace(self._api_key, "[redacted]")
            safe = safe.replace(quote(self._api_key, safe=""), "[redacted]")
        for sensitive_value in sensitive_values:
            if sensitive_value:
                safe = re.sub(
                    re.escape(sensitive_value),
                    "[query redacted]",
                    safe,
                    flags=re.IGNORECASE,
                )
        safe = re.sub(
            re.escape(url), "[request redacted]", safe, flags=re.IGNORECASE
        )
        safe = _URL_PATTERN.sub("[URL redacted]", safe)
        safe = _PRECISE_COORDINATE_PATTERN.sub("[coordinates redacted]", safe)
        safe = re.sub(r"[\x00-\x1f\x7f]+", " ", safe)
        safe = re.sub(r"\s+", " ", safe).strip()
        if len(safe) > _MAX_DIAGNOSTIC_LENGTH:
            safe = safe[: _MAX_DIAGNOSTIC_LENGTH - 1].rstrip() + "…"
        return safe or None

    @staticmethod
    def _parse_route(raw_route: object) -> Optional[RouteAlternative]:
        if not isinstance(raw_route, dict):
            return None
        summary = raw_route.get("summary")
        if not isinstance(summary, dict):
            return None
        try:
            seconds = float(summary["travelTimeInSeconds"])
            meters = float(summary["lengthInMeters"])
        except (KeyError, TypeError, ValueError):
            return None
        if not math.isfinite(seconds) or not math.isfinite(meters) or seconds <= 0 or meters < 0:
            return None
        delay = summary.get("trafficDelayInSeconds")
        try:
            delay_minutes = max(0, math.ceil(float(delay) / 60)) if delay is not None else None
        except (TypeError, ValueError):
            delay_minutes = None
        geometry = TomTomRoutingProvider._route_geometry(raw_route)
        return RouteAlternative(
            label="Primary route",
            estimated_duration_minutes=max(1, math.ceil(seconds / 60)),
            distance_kilometers=round(meters / 1000, 2),
            traffic_delay_minutes=delay_minutes,
            geometry=geometry,
        )

    @staticmethod
    def _route_geometry(raw_route: dict) -> list[RoutePoint]:
        """Parse actual TomTom per-leg polyline points; omit malformed geometry."""
        legs = raw_route.get("legs")
        if not isinstance(legs, list) or not legs:
            return []
        points: list[RoutePoint] = []
        try:
            for leg in legs:
                if not isinstance(leg, dict) or not isinstance(leg.get("points"), list):
                    return []
                for raw_point in leg["points"]:
                    if not isinstance(raw_point, dict):
                        return []
                    point = RoutePoint(
                        latitude=raw_point["latitude"],
                        longitude=raw_point["longitude"],
                    )
                    if not points or (
                        points[-1].latitude != point.latitude
                        or points[-1].longitude != point.longitude
                    ):
                        points.append(point)
                    if len(points) > 50000:
                        return []
        except (KeyError, TypeError, ValueError, OverflowError):
            return []
        return points if len(points) >= 2 else []
