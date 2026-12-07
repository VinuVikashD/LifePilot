"""Environment-backed configuration for future service integrations."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    """Application settings; provider configuration comes from the environment."""

    openai_api_key: Optional[str]
    openai_model: Optional[str]
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:4b"
    ollama_timeout_seconds: float = 120.0
    ollama_num_ctx: int = 4096
    tomtom_api_key: Optional[str] = field(default=None, repr=False)
    tomtom_location_bias_lat: float = 13.0827
    tomtom_location_bias_lon: float = 80.2707
    tomtom_location_bias_label: str = "Chennai"
    traffic_duration_increase_minutes: int = 10
    traffic_duration_increase_percent: float = 10.0
    traffic_alternative_improvement_minutes: int = 5
    traffic_arrival_buffer_minutes: int = 0
    traffic_notification_cooldown_minutes: int = 30
    monitoring_ui_refresh_seconds: int = 30
    monitoring_scheduler_interval_seconds: int = 60
    future_travel_safety_buffer_minutes: int = 20
    future_appointment_check_interval_seconds: int = 900
    future_travel_rain_risk_percent: int = 40
    future_travel_departure_alert_minutes: int = 10
    future_travel_wind_risk_kmh: float = 40.0
    future_travel_visibility_risk_meters: int = 3000
    future_travel_high_rain_risk_percent: int = 70
    future_travel_precipitation_risk_mm: float = 1.0
    future_travel_high_precipitation_risk_mm: float = 5.0
    whatsapp_access_token: Optional[str] = field(default=None, repr=False)
    whatsapp_phone_number_id: Optional[str] = field(default=None, repr=False)
    whatsapp_recipient_number: Optional[str] = field(default=None, repr=False)
    whatsapp_business_account_id: Optional[str] = field(default=None, repr=False)
    whatsapp_api_version: Optional[str] = None
    whatsapp_alert_template_name: Optional[str] = None
    whatsapp_template_language: str = "en_US"
    whatsapp_template_has_body_parameter: Optional[bool] = True
    whatsapp_alert_cooldown_minutes: int = 60


def load_settings() -> Settings:
    """Load optional settings without requiring credentials in demo mode."""
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(dotenv_path=project_root / ".env", override=False)
    template_parameter_raw = os.getenv("WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER")
    if template_parameter_raw is None or not template_parameter_raw.strip():
        whatsapp_template_has_body_parameter = True
    elif template_parameter_raw.strip().casefold() in {"true", "1", "yes", "on"}:
        whatsapp_template_has_body_parameter = True
    elif template_parameter_raw.strip().casefold() in {"false", "0", "no", "off"}:
        whatsapp_template_has_body_parameter = False
    else:
        # Keep an invalid optional WhatsApp setting from taking down the app;
        # WhatsAppCloudConfig reports it as incomplete and refuses to send.
        whatsapp_template_has_body_parameter = None
    monitoring_ui_refresh_seconds = int(
        os.getenv("MONITORING_UI_REFRESH_SECONDS", "30")
    )
    if not 5 <= monitoring_ui_refresh_seconds <= 300:
        raise ValueError("MONITORING_UI_REFRESH_SECONDS must be between 5 and 300.")
    monitoring_scheduler_interval_seconds = int(
        os.getenv("MONITORING_SCHEDULER_INTERVAL_SECONDS", "60")
    )
    if not 5 <= monitoring_scheduler_interval_seconds <= 3600:
        raise ValueError(
            "MONITORING_SCHEDULER_INTERVAL_SECONDS must be between 5 and 3600."
        )
    future_travel_safety_buffer_minutes = int(
        os.getenv("FUTURE_TRAVEL_SAFETY_BUFFER_MINUTES", "20")
    )
    future_appointment_check_interval_seconds = int(
        os.getenv("FUTURE_APPOINTMENT_CHECK_INTERVAL_SECONDS", "900")
    )
    future_travel_rain_risk_percent = int(
        os.getenv("FUTURE_TRAVEL_RAIN_RISK_PERCENT", "40")
    )
    future_travel_departure_alert_minutes = int(
        os.getenv("FUTURE_TRAVEL_DEPARTURE_ALERT_MINUTES", "10")
    )
    future_travel_wind_risk_kmh = float(
        os.getenv("FUTURE_TRAVEL_WIND_RISK_KMH", "40")
    )
    future_travel_visibility_risk_meters = int(
        os.getenv("FUTURE_TRAVEL_VISIBILITY_RISK_METERS", "3000")
    )
    future_travel_high_rain_risk_percent = int(
        os.getenv("FUTURE_TRAVEL_HIGH_RAIN_RISK_PERCENT", "70")
    )
    future_travel_precipitation_risk_mm = float(
        os.getenv("FUTURE_TRAVEL_PRECIPITATION_RISK_MM", "1")
    )
    future_travel_high_precipitation_risk_mm = float(
        os.getenv("FUTURE_TRAVEL_HIGH_PRECIPITATION_RISK_MM", "5")
    )
    whatsapp_alert_cooldown_minutes = int(
        os.getenv("WHATSAPP_ALERT_COOLDOWN_MINUTES", "60")
    )
    if not 0 <= future_travel_safety_buffer_minutes <= 180:
        raise ValueError("FUTURE_TRAVEL_SAFETY_BUFFER_MINUTES must be between 0 and 180.")
    if not 300 <= future_appointment_check_interval_seconds <= 86400:
        raise ValueError("FUTURE_APPOINTMENT_CHECK_INTERVAL_SECONDS must be between 300 and 86400.")
    if not 1 <= future_travel_rain_risk_percent <= 100:
        raise ValueError("FUTURE_TRAVEL_RAIN_RISK_PERCENT must be between 1 and 100.")
    if not 1 <= future_travel_departure_alert_minutes <= 180:
        raise ValueError("FUTURE_TRAVEL_DEPARTURE_ALERT_MINUTES must be between 1 and 180.")
    if not 1 <= future_travel_wind_risk_kmh <= 200:
        raise ValueError("FUTURE_TRAVEL_WIND_RISK_KMH must be between 1 and 200.")
    if not 100 <= future_travel_visibility_risk_meters <= 20000:
        raise ValueError(
            "FUTURE_TRAVEL_VISIBILITY_RISK_METERS must be between 100 and 20000."
        )
    if not 1 <= future_travel_high_rain_risk_percent <= 100:
        raise ValueError("FUTURE_TRAVEL_HIGH_RAIN_RISK_PERCENT must be between 1 and 100.")
    if not 0 < future_travel_precipitation_risk_mm <= 100:
        raise ValueError("FUTURE_TRAVEL_PRECIPITATION_RISK_MM must be between 0 and 100.")
    if not 0 < future_travel_high_precipitation_risk_mm <= 200:
        raise ValueError(
            "FUTURE_TRAVEL_HIGH_PRECIPITATION_RISK_MM must be between 0 and 200."
        )
    if future_travel_high_rain_risk_percent < future_travel_rain_risk_percent:
        raise ValueError(
            "FUTURE_TRAVEL_HIGH_RAIN_RISK_PERCENT must be at least the moderate rain threshold."
        )
    if future_travel_high_precipitation_risk_mm < future_travel_precipitation_risk_mm:
        raise ValueError(
            "FUTURE_TRAVEL_HIGH_PRECIPITATION_RISK_MM must be at least the moderate precipitation threshold."
        )
    if not 1 <= whatsapp_alert_cooldown_minutes <= 1440:
        raise ValueError("WHATSAPP_ALERT_COOLDOWN_MINUTES must be between 1 and 1440.")
    return Settings(
        openai_api_key=os.getenv("OPENAI_API_KEY") or None,
        openai_model=os.getenv("OPENAI_MODEL") or None,
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "qwen3:4b"),
        ollama_timeout_seconds=float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "120")),
        ollama_num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "4096")),
        tomtom_api_key=os.getenv("TOMTOM_API_KEY") or None,
        tomtom_location_bias_lat=float(
            os.getenv("TOMTOM_LOCATION_BIAS_LAT", "13.0827")
        ),
        tomtom_location_bias_lon=float(
            os.getenv("TOMTOM_LOCATION_BIAS_LON", "80.2707")
        ),
        tomtom_location_bias_label=os.getenv("TOMTOM_LOCATION_BIAS_LABEL", "Chennai"),
        traffic_duration_increase_minutes=int(
            os.getenv("TRAFFIC_DURATION_INCREASE_MINUTES", "10")
        ),
        traffic_duration_increase_percent=float(
            os.getenv("TRAFFIC_DURATION_INCREASE_PERCENT", "10")
        ),
        traffic_alternative_improvement_minutes=int(
            os.getenv("TRAFFIC_ALTERNATIVE_IMPROVEMENT_MINUTES", "5")
        ),
        traffic_arrival_buffer_minutes=int(
            os.getenv("TRAFFIC_ARRIVAL_BUFFER_MINUTES", "0")
        ),
        traffic_notification_cooldown_minutes=int(
            os.getenv("TRAFFIC_NOTIFICATION_COOLDOWN_MINUTES", "30")
        ),
        monitoring_ui_refresh_seconds=monitoring_ui_refresh_seconds,
        monitoring_scheduler_interval_seconds=monitoring_scheduler_interval_seconds,
        future_travel_safety_buffer_minutes=future_travel_safety_buffer_minutes,
        future_appointment_check_interval_seconds=future_appointment_check_interval_seconds,
        future_travel_rain_risk_percent=future_travel_rain_risk_percent,
        future_travel_departure_alert_minutes=future_travel_departure_alert_minutes,
        future_travel_wind_risk_kmh=future_travel_wind_risk_kmh,
        future_travel_visibility_risk_meters=future_travel_visibility_risk_meters,
        future_travel_high_rain_risk_percent=future_travel_high_rain_risk_percent,
        future_travel_precipitation_risk_mm=future_travel_precipitation_risk_mm,
        future_travel_high_precipitation_risk_mm=future_travel_high_precipitation_risk_mm,
        whatsapp_access_token=os.getenv("WHATSAPP_ACCESS_TOKEN") or None,
        whatsapp_phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID") or None,
        whatsapp_recipient_number=os.getenv("WHATSAPP_RECIPIENT_NUMBER") or None,
        whatsapp_business_account_id=os.getenv("WHATSAPP_BUSINESS_ACCOUNT_ID") or None,
        whatsapp_api_version=os.getenv("WHATSAPP_API_VERSION") or None,
        whatsapp_alert_template_name=os.getenv("WHATSAPP_ALERT_TEMPLATE_NAME") or None,
        whatsapp_template_language=os.getenv("WHATSAPP_TEMPLATE_LANGUAGE", "en_US"),
        whatsapp_template_has_body_parameter=whatsapp_template_has_body_parameter,
        whatsapp_alert_cooldown_minutes=whatsapp_alert_cooldown_minutes,
    )
