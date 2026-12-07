"""Opt-in Meta WhatsApp Cloud API sender and evidence-based alert messages."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from lifepilot.config import Settings, load_settings
from lifepilot.future_travel import FutureTravelAssessment
from lifepilot.routing.monitoring import TrafficCheckResult


_E164 = re.compile(r"^\+?[1-9]\d{7,14}$")
_API_VERSION = re.compile(r"^v\d+\.\d+$")
_PHONE_NUMBER_ID = re.compile(r"^\d+$")
_TEMPLATE_NAME = re.compile(r"^[a-zA-Z0-9_]{1,512}$")
_LANGUAGE_CODE = re.compile(r"^[a-zA-Z]{2,3}(?:_[a-zA-Z0-9]{2,8})*$")
_TIMEOUT_SECONDS = 10.0


def validate_recipient_number(value: str) -> str:
    """Validate an international WhatsApp recipient and return digits only."""
    normalized = re.sub(r"[\s().-]", "", value or "")
    if not _E164.fullmatch(normalized):
        raise ValueError("Enter a valid international number with country code.")
    return normalized.lstrip("+")


@dataclass(frozen=True)
class WhatsAppCloudConfig:
    access_token: Optional[str] = field(default=None, repr=False)
    phone_number_id: Optional[str] = field(default=None, repr=False)
    api_version: Optional[str] = None
    business_account_id: Optional[str] = field(default=None, repr=False)
    recipient_number: Optional[str] = field(default=None, repr=False)
    template_name: Optional[str] = None
    template_language: str = "en_US"
    template_has_body_parameter: Optional[bool] = True

    @property
    def missing_fields(self) -> tuple[str, ...]:
        missing = []
        if not self.access_token or "\r" in self.access_token or "\n" in self.access_token:
            missing.append("WHATSAPP_ACCESS_TOKEN")
        if not self.phone_number_id or not _PHONE_NUMBER_ID.fullmatch(self.phone_number_id):
            missing.append("WHATSAPP_PHONE_NUMBER_ID")
        if not self.api_version or not _API_VERSION.fullmatch(self.api_version):
            missing.append("WHATSAPP_API_VERSION")
        if not self.template_name or not _TEMPLATE_NAME.fullmatch(self.template_name):
            missing.append("WHATSAPP_ALERT_TEMPLATE_NAME")
        if not _LANGUAGE_CODE.fullmatch(self.template_language):
            missing.append("WHATSAPP_TEMPLATE_LANGUAGE")
        if not isinstance(self.template_has_body_parameter, bool):
            missing.append("WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER")
        return tuple(missing)

    @property
    def is_configured(self) -> bool:
        return not self.missing_fields


def whatsapp_config_from_settings(settings: Optional[Settings] = None) -> WhatsAppCloudConfig:
    settings = settings or load_settings()
    def clean(value):
        return value.strip() if isinstance(value, str) and value.strip() else None

    return WhatsAppCloudConfig(
        access_token=clean(getattr(settings, "whatsapp_access_token", None)),
        phone_number_id=clean(getattr(settings, "whatsapp_phone_number_id", None)),
        api_version=clean(getattr(settings, "whatsapp_api_version", None)),
        business_account_id=clean(getattr(settings, "whatsapp_business_account_id", None)),
        recipient_number=clean(getattr(settings, "whatsapp_recipient_number", None)),
        template_name=clean(getattr(settings, "whatsapp_alert_template_name", None)),
        template_language=getattr(settings, "whatsapp_template_language", None) or "en_US",
        template_has_body_parameter=getattr(
            settings, "whatsapp_template_has_body_parameter", True
        ),
    )


@dataclass(frozen=True)
class WhatsAppAlert:
    category: str
    signature: str
    message: str


@dataclass(frozen=True)
class WhatsAppSendResult:
    status: str
    provider_message_id: Optional[str] = None
    error_category: Optional[str] = None
    provider_status_code: Optional[int] = None


class WhatsAppDeliveryError(RuntimeError):
    """Sanitized send failure containing no response text or request data."""

    def __init__(self, category: str, status_code: Optional[int] = None):
        super().__init__(category)
        self.category = category
        self.status_code = status_code


class WhatsAppCloudSender:
    """Submit approved template messages through Meta's official Graph endpoint."""

    def __init__(
        self,
        config: WhatsAppCloudConfig,
        *,
        opener: Optional[Callable] = None,
        timeout_seconds: float = _TIMEOUT_SECONDS,
    ) -> None:
        self.config = config
        self._opener = opener or urlopen
        self.timeout_seconds = timeout_seconds

    def send(self, recipient_number: str, message: str) -> WhatsAppSendResult:
        if not self.config.is_configured:
            raise WhatsAppDeliveryError("not_configured")
        recipient = validate_recipient_number(recipient_number)
        if not message.strip():
            raise WhatsAppDeliveryError("invalid_message")
        endpoint = (
            f"https://graph.facebook.com/{self.config.api_version}/"
            f"{self.config.phone_number_id}/messages"
        )
        template = {
            "name": self.config.template_name,
            "language": {"code": self.config.template_language},
        }
        if self.config.template_has_body_parameter:
            template["components"] = [{
                "type": "body",
                "parameters": [{"type": "text", "text": message[:900]}],
            }]
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": recipient,
            "type": "template",
            "template": template,
        }
        request = Request(
            endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.config.access_token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
                response_status = getattr(response, "status", None)
        except HTTPError as exc:
            if exc.code == 401 or exc.code == 403:
                category = "authentication_failed"
            elif exc.code == 429:
                category = "rate_limited"
            else:
                category = "provider_http_error"
            raise WhatsAppDeliveryError(category, exc.code) from None
        except (TimeoutError, URLError, OSError):
            raise WhatsAppDeliveryError("network_or_timeout") from None
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
            raise WhatsAppDeliveryError("invalid_provider_response") from None
        except Exception:
            raise WhatsAppDeliveryError("provider_error") from None
        messages = payload.get("messages") if isinstance(payload, dict) else None
        message_id = messages[0].get("id") if isinstance(messages, list) and messages else None
        if not isinstance(message_id, str) or not message_id:
            raise WhatsAppDeliveryError("provider_did_not_accept_message")
        # Meta acceptance is the most this synchronous endpoint proves; it is not
        # a delivery/read receipt.
        return WhatsAppSendResult(
            status="SENT", provider_message_id=message_id,
            provider_status_code=response_status,
        )


def _appointment_label(assessment: FutureTravelAssessment) -> str:
    return assessment.appointment_at.strftime("%A, %d %B at %I:%M %p %Z").replace(" 0", " ")


def format_weather_alert(
    previous: FutureTravelAssessment, current: FutureTravelAssessment
) -> Optional[WhatsAppAlert]:
    severity = {"unavailable": -1, "low": 0, "moderate": 1, "high": 2}
    if current.weather_risk == "unavailable":
        return None
    forecast = current.destination_weather or current.origin_weather
    previous_forecast = previous.destination_weather or previous.origin_weather
    evidence = []
    if forecast is not None:
        if forecast.precipitation_probability_percent is not None:
            evidence.append(f"rain probability {forecast.precipitation_probability_percent}%")
        if forecast.precipitation_mm is not None:
            evidence.append(f"precipitation {forecast.precipitation_mm:g} mm")
        if forecast.wind_speed_kmh is not None:
            evidence.append(f"wind {forecast.wind_speed_kmh:g} km/h")
        if forecast.visibility_m is not None:
            evidence.append(f"visibility {forecast.visibility_m:g} m")
    worsening = []
    if forecast is not None and previous_forecast is not None:
        if (
            forecast.precipitation_probability_percent is not None
            and previous_forecast.precipitation_probability_percent is not None
            and forecast.precipitation_probability_percent
            - previous_forecast.precipitation_probability_percent >= 20
        ):
            worsening.append(
                "rain probability increased from "
                f"{previous_forecast.precipitation_probability_percent}% to "
                f"{forecast.precipitation_probability_percent}%"
            )
        if (
            forecast.precipitation_mm is not None
            and previous_forecast.precipitation_mm is not None
            and forecast.precipitation_mm - previous_forecast.precipitation_mm >= 1.0
        ):
            worsening.append(
                "precipitation increased from "
                f"{previous_forecast.precipitation_mm:g} to {forecast.precipitation_mm:g} mm"
            )
        if (
            forecast.wind_speed_kmh is not None
            and previous_forecast.wind_speed_kmh is not None
            and forecast.wind_speed_kmh - previous_forecast.wind_speed_kmh >= 15
        ):
            worsening.append(
                f"wind increased from {previous_forecast.wind_speed_kmh:g} to "
                f"{forecast.wind_speed_kmh:g} km/h"
            )
        if (
            forecast.visibility_m is not None
            and previous_forecast.visibility_m is not None
            and previous_forecast.visibility_m - forecast.visibility_m >= 1000
        ):
            worsening.append(
                f"visibility decreased from {previous_forecast.visibility_m:g} to "
                f"{forecast.visibility_m:g} m"
            )
    risk_worsened = severity[current.weather_risk] > severity[previous.weather_risk]
    if not evidence or (not risk_worsened and not worsening):
        return None
    reason = (
        f"Forecast risk increased from {previous.weather_risk.upper()} to "
        f"{current.weather_risk.upper()}"
        if risk_worsened else "Forecast conditions worsened"
    )
    if worsening:
        reason += ": " + "; ".join(worsening)
    else:
        reason += ". Indicators: " + "; ".join(evidence)
    message = (
        "LifePilot Weather Alert\n\n"
        f"Your appointment is {_appointment_label(current)}.\n\n"
        f"{reason}. Current forecast indicators: {'; '.join(evidence)}.\n"
        "Please review your updated departure recommendation in LifePilot."
    )
    signature_suffix = ":" + ",".join(worsening) if worsening else ""
    return WhatsAppAlert(
        category="weather",
        signature=f"weather:{previous.weather_risk}->{current.weather_risk}{signature_suffix}",
        message=message,
    )


def format_traffic_alert(
    result: TrafficCheckResult,
    *,
    previous: Optional[FutureTravelAssessment] = None,
    current: Optional[FutureTravelAssessment] = None,
    departure_change_threshold_minutes: int = 10,
) -> Optional[WhatsAppAlert]:
    old_minutes = result.previous_duration_minutes
    new_minutes = result.latest_duration_minutes
    duration_increase = bool(
        result.significant_duration_increase
        and old_minutes is not None and new_minutes is not None
        and new_minutes > old_minutes
    )
    departure_shift = 0
    feasibility_lost = False
    if previous is not None and current is not None:
        departure_shift = int(
            (previous.recommended_departure_at - current.recommended_departure_at)
            .total_seconds() // 60
        )
        feasibility_lost = previous.departure_is_feasible and not current.departure_is_feasible
    departure_moved_earlier = departure_shift >= departure_change_threshold_minutes
    if not duration_increase and not departure_moved_earlier and not feasibility_lost:
        return None
    lines = [
        "LifePilot Traffic Alert",
        "",
    ]
    signature_parts = ["traffic"]
    if duration_increase:
        lines.append(
            f"The latest provider estimate is {new_minutes} minutes, up from {old_minutes} minutes."
        )
        signature_parts.append(f"duration:{old_minutes}->{new_minutes}")
    if previous is not None and current is not None:
        if current.appointment_at.tzinfo is None or current.recommended_departure_at.tzinfo is None:
            return None
        lines.append(f"Appointment: {_appointment_label(current)}.")
        if departure_moved_earlier:
            lines.append(
                "Recommended departure changed from "
                f"{previous.recommended_departure_at.strftime('%I:%M %p %Z').lstrip('0')} to "
                f"{current.recommended_departure_at.strftime('%I:%M %p %Z').lstrip('0')} earlier."
            )
            signature_parts.append(f"departure:{current.recommended_departure_at.isoformat()}")
        if feasibility_lost:
            lines.append("The appointment may no longer be feasible with the latest estimate.")
            signature_parts.append("feasibility:lost")
    lines.append("Please open LifePilot to review the updated route and departure estimate.")
    return WhatsAppAlert(
        category="traffic", signature=":".join(signature_parts), message="\n".join(lines)
    )
