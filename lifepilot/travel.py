"""Parse travel intents and validate the user-provided details needed for routing."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator


TravelTimeKind = Literal["arrival", "departure"]
TransportMode = Literal[
    "unspecified", "driving", "public_transit", "walking", "cycling"
]

_NAVIGATION_PATTERN = re.compile(
    r"\b(?:travel|drive|commute|navigate)\s+(?:me\s+)?to\b|"
    r"\b(?:travel|route|directions)\s+from\b|"
    r"\barrange\s+(?:a\s+)?(?:trip|journey)\s+to\b|"
    r"\b(?:find|suggest|plan|calculate|compare|select|show)\s+(?:the\s+)?"
    r"(?:fastest\s+)?(?:a\s+)?route\s+to\b|"
    r"\b(?:route|directions|navigation)\s+to\b|"
    r"\b(?:traffic|travel time|driving time)\b|"
    r"\b(?:i|we)\s+need\s+to\s+reach\s+.+?\s+(?:by|before)\s+\d",
    re.IGNORECASE,
)
_DESTINATION_PATTERN = re.compile(
    r"\b(?:go|travel|drive|ride|head|commute|navigate|get|route|directions)\s+"
    r"(?:me\s+)?to\s+(?P<destination>[^?.;!]+)|"
    r"\bvisit\s+(?P<visit_destination>[^?.;!]+)|"
    r"\barrange\s+(?:a\s+)?trip\s+to\s+(?P<trip_destination>[^?.;!]+)|"
    r"\b(?:find|suggest|plan|calculate|compare|select|show)\s+(?:the\s+)?"
    r"(?:fastest\s+)?(?:a\s+)?route\s+to\s+(?P<route_destination>[^?.;!]+)|"
    r"\b(?:calculate|check|estimate)\s+(?:the\s+)?(?:travel|driving)\s+time\s+to\s+(?P<time_destination>[^?.;!]+)|"
    r"\breach\s+(?P<reach_destination>[^?.;!]+)",
    re.IGNORECASE,
)
_ORIGIN_PATTERN = re.compile(
    r"\bfrom\s+(?P<origin>.+?)\s+to\b", re.IGNORECASE
)
_FROM_TO_DESTINATION_PATTERN = re.compile(
    r"\bfrom\s+.+?\s+to\s+(?P<destination>[^?.;!]+)", re.IGNORECASE
)
_TIME_PATTERN = re.compile(
    r"\b(?:at|by|around|for|before|after)\s+(?P<time>(?:\d{1,2}(?::\d{2})?\s*"
    r"(?:a\.?m\.?|p\.?m\.?)|\d{1,2}:\d{2}))\b",
    re.IGNORECASE,
)
_TIME_KIND_ARRIVAL = re.compile(r"\b(arrive|reach|be there)\b", re.IGNORECASE)
_TIME_KIND_DEPARTURE = re.compile(
    r"\b(leave|depart|set off|start from)\b", re.IGNORECASE
)
_AMBIGUOUS_MOVEMENT = re.compile(r"\b(?:go|head|visit)\s+(?:to\s+)?([\w'-]+)", re.I)
_ACTIVITY_DESTINATIONS = re.compile(
    r"\b(badminton|gym|shopping|shop|appointment|class|practice|workout|study|studying)\b",
    re.I,
)
_DESTINATION_CLAUSE_BOUNDARIES = re.compile(
    r"\s+(?=(?:"
    r"(?:i|we|you)\s+(?:need|want|have|should|must|would like)\s+to\s+"
    r"(?:reach|arrive|get|be|leave|depart|travel|go)\b|"
    r"(?:arrive|reach|be there|leave|depart|set off)\b|"
    r"(?:at|by|around|for|before|after)\s+"
    r"(?:\d{1,2}\b|today\b|tomorrow\b|tonight\b)|"
    r"(?:today|tomorrow|tonight|day after tomorrow)\b|"
    r"(?:which|that|with|avoiding)\b"
    r"))",
    re.IGNORECASE,
)
_RELATIVE_DATE_PATTERN = re.compile(
    r"\b(?P<relative>day\s+after\s+tomorrow|tomorrow|today)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TravelIntent:
    """Travel details that can be safely extracted from the user's wording."""

    is_navigation_goal: bool
    is_ambiguous: bool = False
    destination: Optional[str] = None
    origin: Optional[str] = None
    requested_time: Optional[time] = None
    requested_date: Optional[date] = None
    time_kind: Optional[TravelTimeKind] = None


class TravelRouteRequest(BaseModel):
    """Validated user inputs required by a future routing provider."""

    origin: str = Field(min_length=1, max_length=200)
    destination: str = Field(min_length=1, max_length=200)
    requested_time: time
    requested_date: date = Field(default_factory=date.today)
    time_kind: TravelTimeKind
    transport_mode: TransportMode = "unspecified"
    timezone: str = "Asia/Kolkata"

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Timezone must be a valid IANA timezone name.") from None
        return value

    @field_validator("origin", "destination")
    @classmethod
    def strip_location(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Location cannot be blank.")
        return value


def parse_time(value: str) -> Optional[time]:
    """Parse common 12-hour or 24-hour time text without guessing missing values."""
    cleaned = re.sub(r"\s+", " ", value.strip().upper())
    cleaned = re.sub(r"(A|P)\.?M\.?", r"\1M", cleaned)
    for fmt in ("%I:%M %p", "%I %p", "%H:%M"):
        try:
            return datetime.strptime(cleaned, fmt).time()
        except ValueError:
            continue
    return None


def _normalize_extracted_destination(value: str) -> str:
    """Normalize common casing and the known SSPD Alpha City locality format."""
    value = value.strip(" \t,;:.!?\n")
    value = re.sub(
        r"\b(alpha\s+city)\s+(navalur)\b",
        r"\1, \2",
        value,
        flags=re.IGNORECASE,
    )
    normalized = value.title()
    return re.sub(r"\bSspd\b", "SSPD", normalized)


def parse_travel_intent(text: str, *, today: Optional[date] = None) -> TravelIntent:
    """Detect a navigation goal and extract only explicit destination/time data."""
    if not _NAVIGATION_PATTERN.search(text):
        movement = _AMBIGUOUS_MOVEMENT.search(text)
        ambiguous = bool(movement and not _ACTIVITY_DESTINATIONS.search(text))
        return TravelIntent(is_navigation_goal=False, is_ambiguous=ambiguous)

    destination_match = _FROM_TO_DESTINATION_PATTERN.search(text)
    if destination_match is None:
        destination_match = _DESTINATION_PATTERN.search(text)
    destination: Optional[str] = None
    if destination_match:
        groups = destination_match.groupdict()
        destination = (
            groups.get("destination")
            or groups.get("visit_destination")
            or groups.get("trip_destination")
            or groups.get("route_destination")
            or groups.get("time_destination")
            or groups.get("reach_destination")
            or ""
        )
        boundary = _DESTINATION_CLAUSE_BOUNDARIES.search(destination)
        if boundary:
            destination = destination[: boundary.start()]
        destination = _normalize_extracted_destination(destination)
        destination = destination or None

    origin_match = _ORIGIN_PATTERN.search(text)
    origin = origin_match.group("origin").strip(" ,") if origin_match else None

    time_match = _TIME_PATTERN.search(text)
    requested_time = parse_time(time_match.group("time")) if time_match else None
    local_today = today or datetime.now().astimezone().date()
    relative_date_match = _RELATIVE_DATE_PATTERN.search(text)
    requested_date = None
    if relative_date_match:
        relative = relative_date_match.group("relative").casefold()
        offset = (
            2 if relative.startswith("day") else 1 if relative == "tomorrow" else 0
        )
        requested_date = local_today + timedelta(days=offset)
    if _TIME_KIND_DEPARTURE.search(text):
        time_kind = "departure"
    elif _TIME_KIND_ARRIVAL.search(text) or (
        time_match
        and re.search(
            r"\b(?:by|for|before)\s+", time_match.group(0), re.IGNORECASE
        )
    ):
        time_kind = "arrival"
    else:
        # "At 3 PM" gives a time but does not say whether it is arrival or departure.
        time_kind = None

    return TravelIntent(
        is_navigation_goal=True,
        destination=destination,
        origin=origin,
        requested_time=requested_time,
        requested_date=requested_date,
        time_kind=time_kind,
    )


def missing_travel_details(
    *,
    origin: str,
    destination: str,
    requested_time: Optional[time],
    time_kind: Optional[str],
) -> list[str]:
    """List required routing inputs that the user has not supplied."""
    missing = []
    if not origin.strip():
        missing.append("starting location")
    if not destination.strip():
        missing.append("destination")
    if requested_time is None:
        missing.append("arrival or departure time")
    if time_kind not in ("arrival", "departure"):
        missing.append("whether the time is arrival or departure")
    return missing
