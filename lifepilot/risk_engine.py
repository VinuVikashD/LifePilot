"""Decision-support risk assessment over separate provider/model evidence.

TomTom route estimates, Open-Meteo forecasts, and Chennai vehicle-speed model
outputs remain independent signals. Vehicle-speed evidence never becomes route
duration and never changes a persisted plan or departure time automatically.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Mapping, Optional

from pydantic import BaseModel, Field

from lifepilot.future_travel import FutureTravelAssessment
from lifepilot.future_travel import _risk_for_forecasts
from lifepilot.routing.base import RouteRecommendation
from lifepilot.weather import HourlyWeatherForecast

if TYPE_CHECKING:
    from lifepilot.ml_traffic.service import (
        ChennaiVehicleSpeedPredictionService,
        SpeedPredictionResult,
    )


class RouteRiskEvidence(BaseModel):
    provider: str
    estimated_duration_minutes: int = Field(gt=0)
    traffic_delay_minutes: Optional[int] = Field(default=None, ge=0)
    explanation: str


class WeatherRiskEvidence(BaseModel):
    status: Literal["available", "unavailable"]
    provider: str = "Open-Meteo"
    risk_level: Literal["low", "moderate", "high", "unavailable"]
    explanation: str


class VehicleSpeedRiskEvidence(BaseModel):
    status: Literal["available", "fallback", "unavailable"]
    observed_speed_mps: Optional[float] = None
    predicted_speed_mps: Optional[float] = None
    predicted_speed_change_percent: Optional[float] = None
    model_name: Optional[str] = None
    model_version: Optional[str] = None
    prediction_timestamp: Optional[datetime] = None
    significant_slowdown: bool = False
    explanation: str


class SchedulingRiskEvidence(BaseModel):
    """Rule-based appointment feasibility, kept separate from ML/providers."""

    status: Literal["available", "not_assessed"]
    feasibility: Literal["feasible", "infeasible", "not_assessed"]
    appointment_at: Optional[datetime] = None
    recommended_departure_at: Optional[datetime] = None
    estimated_duration_minutes: Optional[int] = None
    safety_buffer_minutes: Optional[int] = None
    explanation: str


class TravelRiskAssessment(BaseModel):
    tomtom: Optional[RouteRiskEvidence]
    weather: WeatherRiskEvidence
    ml_vehicle_speed: VehicleSpeedRiskEvidence
    scheduling: SchedulingRiskEvidence
    recommended_departure_at: Optional[datetime] = None
    departure_is_feasible: Optional[bool] = None
    departure_recommendation: str
    departure_time_changed_by_ml: bool = False


def _weather_evidence(
    assessment: Optional[FutureTravelAssessment],
    forecast: Optional[HourlyWeatherForecast],
    thresholds: Optional[Mapping[str, object]],
) -> WeatherRiskEvidence:
    if forecast is not None:
        defaults = {
            "rain_risk_percent": 40,
            "wind_risk_kmh": 40.0,
            "visibility_risk_meters": 3000,
            "high_rain_risk_percent": 70,
            "precipitation_risk_mm": 1.0,
            "high_precipitation_risk_mm": 5.0,
        }
        if thresholds:
            defaults.update(thresholds)
        risk, explanation = _risk_for_forecasts(None, forecast, **defaults)
        return WeatherRiskEvidence(
            status="available" if risk != "unavailable" else "unavailable",
            risk_level=risk,
            explanation=explanation,
        )
    if assessment is None:
        return WeatherRiskEvidence(
            status="unavailable",
            risk_level="unavailable",
            explanation=(
                "No Open-Meteo travel-risk assessment is available for this request. "
                "No forecast was inferred."
            ),
        )
    summary = assessment.weather_summary.strip() or "Open-Meteo returned no weather summary."
    available = assessment.weather_risk != "unavailable"
    return WeatherRiskEvidence(
        status="available" if available else "unavailable",
        risk_level=assessment.weather_risk,
        explanation=summary,
    )


def _ml_evidence(
    result: Optional["SpeedPredictionResult"],
    *,
    slowdown_threshold_percent: float,
) -> VehicleSpeedRiskEvidence:
    if result is None:
        return VehicleSpeedRiskEvidence(
            status="unavailable",
            explanation=(
                "No compatible individual-vehicle feature record is available. "
                "TomTom route duration and traffic fields are not used as ML inputs."
            ),
        )
    try:
        # Load ML dependencies only when a real prediction result is supplied.
        from lifepilot.ml_traffic.service import SpeedPredictionResult

        # Revalidate a plain mapping so model_copy(update=...) or deserialized
        # results cannot bypass the result contract.
        validated = SpeedPredictionResult.model_validate(
            result.model_dump() if isinstance(result, SpeedPredictionResult) else result
        )
    except Exception:
        return VehicleSpeedRiskEvidence(
            status="unavailable",
            explanation="The ML prediction result failed validation and was not used.",
        )

    if validated.input_validation_status == "INVALID":
        return VehicleSpeedRiskEvidence(
            status="unavailable",
            explanation="The ML prediction input was invalid and was excluded from risk assessment.",
        )
    if validated.status == "FALLBACK":
        if validated.observed_speed_mps is None or validated.predicted_speed_mps is None:
            return VehicleSpeedRiskEvidence(
                status="unavailable",
                explanation="The persistence fallback did not include a valid observed speed.",
            )
        return VehicleSpeedRiskEvidence(
            status="fallback",
            observed_speed_mps=validated.observed_speed_mps,
            predicted_speed_mps=validated.predicted_speed_mps,
            model_name=validated.model_name,
            model_version=validated.model_version,
            prediction_timestamp=validated.prediction_timestamp,
            explanation=(
                "The model was unavailable; this is the deterministic persistence "
                "baseline using the observed speed, not an ML forecast. It does not "
                "create a predictive risk finding."
            ),
        )

    if (
        validated.status != "PREDICTED"
        or validated.input_validation_status not in {"VALID", "VALID_WITH_IMPUTATION"}
        or validated.predicted_speed_mps is None
        or validated.observed_speed_mps is None
        or validated.prediction_timestamp.tzinfo is None
        or not validated.model_name.strip()
        or not validated.model_version.strip()
    ):
        return VehicleSpeedRiskEvidence(
            status="unavailable",
            explanation=(
                "No valid model prediction and observed vehicle speed were available; "
                "the result was excluded from risk assessment."
            ),
        )

    observed = validated.observed_speed_mps
    predicted = validated.predicted_speed_mps
    if observed <= 0:
        return VehicleSpeedRiskEvidence(
            status="unavailable",
            model_name=validated.model_name,
            model_version=validated.model_version,
            prediction_timestamp=validated.prediction_timestamp,
            explanation=(
                "The observed vehicle speed is zero, so a relative slowdown cannot be "
                "calculated. The prediction was not used as a risk finding."
            ),
        )
    change_percent = (predicted - observed) / observed * 100.0
    if not math.isfinite(change_percent):
        return VehicleSpeedRiskEvidence(
            status="unavailable",
            explanation="The model comparison was non-finite and was excluded.",
        )
    slowdown = change_percent <= -slowdown_threshold_percent
    if slowdown:
        explanation = (
            f"{validated.model_name} v{validated.model_version} predicts the next "
            f"recorded speed for this individual vehicle at {predicted:.2f} m/s, "
            f"versus {observed:.2f} m/s observed ({change_percent:+.1f}%). This is "
            "a vehicle-level indicator, not a route-duration estimate."
        )
    else:
        explanation = (
            f"{validated.model_name} v{validated.model_version} predicts the next "
            f"recorded speed for this individual vehicle at {predicted:.2f} m/s, "
            f"versus {observed:.2f} m/s observed ({change_percent:+.1f}%). The "
            f"change does not meet the {slowdown_threshold_percent:.1f}% slowdown "
            "indicator threshold; this is not route-level evidence."
        )
    return VehicleSpeedRiskEvidence(
        status="available",
        observed_speed_mps=observed,
        predicted_speed_mps=predicted,
        predicted_speed_change_percent=round(change_percent, 2),
        model_name=validated.model_name,
        model_version=validated.model_version,
        prediction_timestamp=validated.prediction_timestamp,
        significant_slowdown=slowdown,
        explanation=explanation,
    )


def assess_travel_risk(
    *,
    route: Optional[RouteRecommendation],
    weather_assessment: Optional[FutureTravelAssessment] = None,
    weather_forecast: Optional[HourlyWeatherForecast] = None,
    weather_thresholds: Optional[Mapping[str, object]] = None,
    ml_prediction: Optional["SpeedPredictionResult"] = None,
    ml_features: Optional[Mapping[str, object]] = None,
    ml_service: Optional["ChennaiVehicleSpeedPredictionService"] = None,
    slowdown_threshold_percent: float = 20.0,
) -> TravelRiskAssessment:
    """Combine available evidence without conflating units or changing a plan.

    The departure time remains the existing TomTom-plus-buffer result. A
    qualifying ML signal may suggest that the user review that time, but it
    cannot translate speed into travel minutes or mutate the appointment.
    """
    if not math.isfinite(slowdown_threshold_percent) or not 0 < slowdown_threshold_percent <= 100:
        raise ValueError("slowdown_threshold_percent must be in (0, 100]")

    tomtom = None
    if route is not None:
        route = RouteRecommendation.model_validate(route)
        provider = route.provider_name
        tomtom = RouteRiskEvidence(
            provider=provider,
            estimated_duration_minutes=route.estimated_duration_minutes,
            traffic_delay_minutes=route.traffic_delay_minutes,
            explanation=(
                f"{provider} supplied a {route.estimated_duration_minutes}-minute route "
                "estimate for the requested trip. This remains separate from individual "
                "vehicle-speed model output."
                + (
                    f" Provider-reported traffic delay: {route.traffic_delay_minutes} minutes."
                    if route.traffic_delay_minutes is not None else ""
                )
            ),
        )

    weather = _weather_evidence(weather_assessment, weather_forecast, weather_thresholds)
    prediction_service_failed = False
    if ml_prediction is None and ml_features is not None:
        try:
            if ml_service is None:
                # Keep scikit-learn/joblib optional for the rest of the Streamlit app.
                from lifepilot.ml_traffic.service import ChennaiVehicleSpeedPredictionService

                ml_service = ChennaiVehicleSpeedPredictionService()
            ml_prediction = ml_service.predict(ml_features)
        except Exception:
            # The risk page remains usable if optional ML packages/artifacts are missing.
            prediction_service_failed = True
    if prediction_service_failed:
        ml = VehicleSpeedRiskEvidence(
            status="unavailable",
            explanation=(
                "The ML service or model artifact could not be loaded. No vehicle-speed "
                "prediction was included in the risk assessment."
            ),
        )
    else:
        ml = _ml_evidence(
            ml_prediction,
            slowdown_threshold_percent=slowdown_threshold_percent,
        )
    departure_at = (
        weather_assessment.recommended_departure_at
        if weather_assessment is not None else None
    )
    departure_is_feasible = (
        weather_assessment.departure_is_feasible
        if weather_assessment is not None else None
    )
    if weather_assessment is None:
        scheduling = SchedulingRiskEvidence(
            status="not_assessed",
            feasibility="not_assessed",
            explanation=(
                "No appointment feasibility assessment is available. No deadline risk was inferred."
            ),
        )
    else:
        feasible = bool(weather_assessment.departure_is_feasible)
        scheduling = SchedulingRiskEvidence(
            status="available",
            feasibility="feasible" if feasible else "infeasible",
            appointment_at=weather_assessment.appointment_at,
            recommended_departure_at=weather_assessment.recommended_departure_at,
            estimated_duration_minutes=weather_assessment.estimated_duration_minutes,
            safety_buffer_minutes=weather_assessment.safety_buffer_minutes,
            explanation=(
                "Rule-based check: the provider-estimated journey plus configured safety buffer "
                + ("fits before" if feasible else "does not fit before")
                + f" the requested appointment time ({weather_assessment.estimated_duration_minutes} min "
                + f"route estimate + {weather_assessment.safety_buffer_minutes} min buffer)."
            ),
        )
    if weather_assessment is None:
        departure_recommendation = (
            "No appointment departure time is calculated. Use the provider route estimate "
            "and any separately requested forecast as context."
        )
    else:
        departure_recommendation = weather_assessment.recommendation
    if ml.significant_slowdown:
        departure_recommendation += (
            " A separate individual-vehicle speed indicator suggests reviewing this "
            "departure plan and checking the route again. It does not calculate a route "
            "duration or change the recommended departure time."
        )
    return TravelRiskAssessment(
        tomtom=tomtom,
        weather=weather,
        ml_vehicle_speed=ml,
        scheduling=scheduling,
        recommended_departure_at=departure_at,
        departure_is_feasible=departure_is_feasible,
        departure_recommendation=departure_recommendation,
        departure_time_changed_by_ml=False,
    )


__all__ = ["TravelRiskAssessment", "assess_travel_risk"]
