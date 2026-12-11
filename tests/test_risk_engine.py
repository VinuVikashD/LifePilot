from datetime import datetime, timezone

from lifepilot.future_travel import FutureTravelAssessment
from lifepilot.ml_traffic.service import SpeedPredictionResult
from lifepilot.risk_engine import assess_travel_risk
from lifepilot.routing.base import RouteRecommendation
from lifepilot.weather import HourlyWeatherForecast


NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def _route():
    return RouteRecommendation(
        summary="provider estimate",
        estimated_duration_minutes=52,
        distance_kilometers=24.1,
        traffic_delay_minutes=8,
        traffic_summary="Provider-reported delay",
        provider_name="TomTom Calculate Route",
        resolved_origin="confirmed origin",
        resolved_destination="confirmed destination",
    )


def _weather():
    return FutureTravelAssessment(
        appointment_at=datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc),
        checked_at=NOW,
        estimated_duration_minutes=52,
        recommended_departure_at=datetime(2026, 12, 12, 7, 48, tzinfo=timezone.utc),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="moderate",
        weather_summary="Open-Meteo: rain probability reaches 60%.",
        recommendation="Leave at 7:48 with the configured buffer; consider rain.",
    )


def _ml(*, observed=10.0, predicted=7.5, status="PREDICTED"):
    return SpeedPredictionResult(
        status=status,
        predicted_speed_mps=predicted,
        predicted_speed_kmh=predicted * 3.6,
        observed_speed_mps=observed,
        prediction_timestamp=NOW,
        model_name=("Linear Regression" if status == "PREDICTED" else "Persistence baseline"),
        model_version="1" if status == "PREDICTED" else "deterministic-v1",
        input_validation_status="VALID",
        evaluation_metrics=None,
        fallback_reason="model_unavailable" if status == "FALLBACK" else None,
        scope="Historical short-horizon vehicle-level speed experiment at one Saidapet, Chennai road section",
    )


def test_valid_vehicle_prediction_creates_explained_ml_risk_finding():
    result = assess_travel_risk(route=_route(), ml_prediction=_ml())
    evidence = result.ml_vehicle_speed
    assert evidence.status == "available"
    assert evidence.significant_slowdown
    assert evidence.observed_speed_mps == 10.0
    assert evidence.predicted_speed_mps == 7.5
    assert evidence.predicted_speed_change_percent == -25.0
    assert evidence.model_name == "Linear Regression"
    assert evidence.model_version == "1"
    assert evidence.prediction_timestamp == NOW
    assert "individual vehicle" in evidence.explanation
    assert "not a route-duration estimate" in evidence.explanation


def test_risk_engine_invokes_prediction_service_only_with_vehicle_feature_inputs():
    class MockPredictionService:
        def __init__(self):
            self.calls = []

        def predict(self, features):
            self.calls.append(dict(features))
            return _ml()

    service = MockPredictionService()
    vehicle_features = {
        "current_speed_mps": 10.0,
        "previous_speed_mps": 10.2,
        "speed_two_observations_ago_mps": 10.1,
        "current_acceleration_mps2": 0.0,
        "previous_acceleration_mps2": 0.1,
        "current_longitudinal_position_m": 25.0,
        "vehicle_type": "1",
        "vehicle_length_m": 4.0,
        "vehicle_width_m": 1.8,
        "relative_time_seconds": 60.0,
        "time_since_previous_seconds": 0.5,
    }
    with_input = assess_travel_risk(
        route=_route(), ml_features=vehicle_features, ml_service=service
    )
    without_input = assess_travel_risk(route=_route(), ml_service=service)

    assert len(service.calls) == 1
    assert service.calls[0] == vehicle_features
    assert "estimated_duration_minutes" not in service.calls[0]
    assert with_input.ml_vehicle_speed.significant_slowdown
    assert without_input.ml_vehicle_speed.status == "unavailable"


def test_missing_ml_inputs_are_reported_unavailable_without_inventing_a_prediction():
    result = assess_travel_risk(route=_route())
    assert result.ml_vehicle_speed.status == "unavailable"
    assert result.ml_vehicle_speed.predicted_speed_mps is None
    assert "No compatible individual-vehicle feature record" in result.ml_vehicle_speed.explanation
    assert "not used as ML inputs" in result.ml_vehicle_speed.explanation


def test_risk_assessment_without_vehicle_inputs_does_not_load_optional_ml_stack(monkeypatch):
    import builtins

    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.startswith("lifepilot.ml_traffic.service") or name in {"sklearn", "joblib"}:
            raise AssertionError("ML dependencies should remain lazy without vehicle inputs")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    result = assess_travel_risk(route=_route())
    assert result.ml_vehicle_speed.status == "unavailable"


def test_invalid_prediction_result_is_excluded_from_risk_assessment():
    invalid = _ml().model_copy(update={"predicted_speed_mps": float("inf")})
    result = assess_travel_risk(route=_route(), ml_prediction=invalid)
    assert result.ml_vehicle_speed.status == "unavailable"
    assert not result.ml_vehicle_speed.significant_slowdown
    assert "failed validation" in result.ml_vehicle_speed.explanation


def test_persistence_fallback_is_labeled_and_never_creates_predictive_finding():
    result = assess_travel_risk(
        route=_route(), ml_prediction=_ml(observed=10, predicted=10, status="FALLBACK")
    )
    assert result.ml_vehicle_speed.status == "fallback"
    assert not result.ml_vehicle_speed.significant_slowdown
    assert "not an ML forecast" in result.ml_vehicle_speed.explanation


def test_tomtom_route_and_ml_vehicle_evidence_remain_separate_units_and_sources():
    result = assess_travel_risk(route=_route(), ml_prediction=_ml())
    assert result.tomtom.provider == "TomTom Calculate Route"
    assert result.tomtom.estimated_duration_minutes == 52
    assert result.tomtom.traffic_delay_minutes == 8
    assert result.ml_vehicle_speed.predicted_speed_mps == 7.5
    assert "route estimate" in result.tomtom.explanation
    assert "individual vehicle-speed" in result.tomtom.explanation
    assert not hasattr(result.ml_vehicle_speed, "estimated_duration_minutes")


def test_weather_and_ml_evidence_are_distinct_and_departure_is_not_overridden():
    weather = _weather()
    before = weather.recommended_departure_at
    result = assess_travel_risk(
        route=_route(), weather_assessment=weather, ml_prediction=_ml()
    )
    assert result.weather.provider == "Open-Meteo"
    assert result.weather.risk_level == "moderate"
    assert "rain probability reaches 60%" in result.weather.explanation
    assert result.ml_vehicle_speed.status == "available"
    assert result.recommended_departure_at == before
    assert result.departure_time_changed_by_ml is False
    assert result.scheduling.feasibility == "feasible"
    assert result.scheduling.appointment_at == weather.appointment_at
    assert "Rule-based check" in result.scheduling.explanation
    assert "reviewing this departure plan" in result.departure_recommendation
    assert weather.recommended_departure_at == before


def test_on_demand_open_meteo_forecast_is_assessed_separately_from_ml():
    forecast = HourlyWeatherForecast(
        forecast_time=datetime(2026, 12, 12, 8, tzinfo=timezone.utc),
        temperature_c=27.0,
        precipitation_probability_percent=60,
        weather_code=61,
        precipitation_mm=1.2,
    )
    result = assess_travel_risk(route=_route(), weather_forecast=forecast)
    assert result.weather.status == "available"
    assert result.weather.risk_level == "moderate"
    assert "rain probability reaches 60%" in result.weather.explanation
    assert result.ml_vehicle_speed.status == "unavailable"
    assert result.weather.provider == "Open-Meteo"


def test_small_speed_change_does_not_trigger_departure_advisory():
    result = assess_travel_risk(
        route=_route(), weather_assessment=_weather(),
        ml_prediction=_ml(observed=10, predicted=9.5),
    )
    assert result.ml_vehicle_speed.status == "available"
    assert not result.ml_vehicle_speed.significant_slowdown
    assert result.recommended_departure_at == _weather().recommended_departure_at
    assert "reviewing this departure plan" not in result.departure_recommendation


def test_calendar_appointment_and_deadline_are_not_changed_by_ml_evidence():
    weather = _weather()
    appointment = weather.appointment_at
    departure = weather.recommended_departure_at
    result = assess_travel_risk(
        route=_route(), weather_assessment=weather, ml_prediction=_ml()
    )
    assert weather.appointment_at == appointment
    assert result.recommended_departure_at == departure
    assert result.departure_time_changed_by_ml is False
    assert "does not calculate a route duration" in result.departure_recommendation


def test_rule_based_scheduling_risk_reports_infeasible_and_unassessed_separately():
    infeasible = _weather().model_copy(update={"departure_is_feasible": False})
    result = assess_travel_risk(route=_route(), weather_assessment=infeasible)
    assert result.scheduling.status == "available"
    assert result.scheduling.feasibility == "infeasible"
    assert "does not fit before" in result.scheduling.explanation

    no_appointment = assess_travel_risk(route=_route())
    assert no_appointment.scheduling.status == "not_assessed"
    assert no_appointment.scheduling.feasibility == "not_assessed"
    assert "No deadline risk was inferred" in no_appointment.scheduling.explanation


def test_route_monitoring_ui_integrates_evidence_without_fabricated_ml_inputs():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    assert "assess_travel_risk(" in app_source
    assert "ml_prediction=None" in app_source
    assert "ML prediction unavailable" in app_source
    assert "No compatible individual-vehicle feature record is available." in (
        Path(__file__).resolve().parents[1] / "lifepilot" / "risk_engine.py"
    ).read_text(encoding="utf-8")


def test_ml_threshold_must_be_valid():
    import pytest

    with pytest.raises(ValueError, match="slowdown_threshold_percent"):
        assess_travel_risk(route=_route(), slowdown_threshold_percent=0)
