from datetime import datetime, timezone

import numpy as np
import pytest

from lifepilot.ml_traffic.features import FEATURE_COLUMNS
from lifepilot.ml_traffic.service import ChennaiVehicleSpeedPredictionService


def _features():
    return {
        "current_speed_mps": 4.2,
        "previous_speed_mps": 4.0,
        "speed_two_observations_ago_mps": 3.9,
        "current_acceleration_mps2": 0.2,
        "previous_acceleration_mps2": 0.1,
        "current_longitudinal_position_m": 18.5,
        "vehicle_type": "1",
        "vehicle_length_m": 4.2,
        "vehicle_width_m": 1.8,
        "relative_time_seconds": 42.0,
        "time_since_previous_seconds": 0.5,
    }


def _metadata():
    return {
        "artifact_version": 1,
        "model_name": "Linear Regression",
        "feature_names": FEATURE_COLUMNS,
        "evaluation": {
            "selected_ml_model": "Linear Regression",
            "metrics": {
                "Linear Regression": {
                    "mae_mps": 0.6944,
                    "rmse_mps": 0.9511,
                    "r2": 0.4367,
                    "mae_kmh": 2.4999,
                    "rmse_kmh": 3.4238,
                },
                "Persistence baseline": {
                    "mae_mps": 0.9507,
                    "rmse_mps": 1.2879,
                    "r2": -0.0329,
                    "mae_kmh": 3.4225,
                    "rmse_kmh": 4.6363,
                },
            },
        },
    }


class _Model:
    feature_names_in_ = np.asarray(FEATURE_COLUMNS)

    def predict(self, frame):
        assert list(frame.columns) == FEATURE_COLUMNS
        return np.asarray([5.25])


def test_service_returns_structured_prediction_and_real_evaluation_metrics():
    fixed_time = datetime(2026, 12, 11, 10, 30, tzinfo=timezone.utc)
    service = ChennaiVehicleSpeedPredictionService(
        model_loader=lambda: (_Model(), _metadata()), clock=lambda: fixed_time
    )

    result = service.predict(_features())

    assert result.status == "PREDICTED"
    assert result.predicted_speed_mps == 5.25
    assert result.predicted_speed_kmh == pytest.approx(18.9)
    assert result.prediction_timestamp == fixed_time
    assert result.model_name == "Linear Regression"
    assert result.model_version == "1"
    assert result.input_validation_status == "VALID"
    assert result.evaluation_metrics["mae_kmh"] == 2.4999
    assert "Saidapet, Chennai" in result.scope


def test_service_marks_training_pipeline_imputed_lag_features():
    features = _features()
    features["previous_speed_mps"] = None
    features.pop("speed_two_observations_ago_mps")
    service = ChennaiVehicleSpeedPredictionService(
        model_loader=lambda: (_Model(), _metadata())
    )

    result = service.predict(features)

    assert result.status == "PREDICTED"
    assert result.input_validation_status == "VALID_WITH_IMPUTATION"


def test_service_rejects_missing_non_imputable_and_incompatible_features():
    service = ChennaiVehicleSpeedPredictionService(
        model_loader=lambda: (_Model(), _metadata())
    )

    missing = service.predict({key: value for key, value in _features().items() if key != "vehicle_type"})
    assert missing.status == "INVALID_INPUT"
    assert missing.input_validation_status == "INVALID"
    assert "vehicle_type" in missing.error_message

    incompatible = service.predict(dict(_features(), tomtom_duration_minutes=45))
    assert incompatible.status == "INVALID_INPUT"
    assert "tomtom_duration_minutes" in incompatible.error_message

    invalid_number = service.predict(dict(_features(), current_speed_mps=float("inf")))
    assert invalid_number.status == "INVALID_INPUT"
    assert "current_speed_mps" in invalid_number.error_message


def test_missing_model_uses_deterministic_persistence_fallback(caplog):
    def missing_model():
        raise FileNotFoundError("private local path should not be logged")

    service = ChennaiVehicleSpeedPredictionService(
        model_loader=missing_model, metadata_loader=_metadata
    )
    result = service.predict(_features())

    assert result.status == "FALLBACK"
    assert result.predicted_speed_mps == 4.2
    assert result.predicted_speed_kmh == 4.2 * 3.6
    assert result.model_name == "Persistence baseline (current observed speed)"
    assert result.model_version == "deterministic-v1"
    assert result.fallback_reason == "model_unavailable"
    assert result.evaluation_metrics["mae_kmh"] == 3.4225
    assert "private local path" not in caplog.text
    assert "4.2" not in caplog.text


def test_incompatible_model_uses_fallback_and_default_artifact_predicts():
    service = ChennaiVehicleSpeedPredictionService(
        model_loader=lambda: (_Model(), dict(_metadata(), feature_names=["wrong_schema"])),
        metadata_loader=_metadata,
    )
    fallback = service.predict(_features())
    assert fallback.status == "FALLBACK"
    assert fallback.fallback_reason == "model_incompatible_or_failed"

    actual = ChennaiVehicleSpeedPredictionService().predict(_features())
    assert actual.status == "PREDICTED"
    assert actual.model_name == "Linear Regression"
    assert np.isfinite([actual.predicted_speed_mps, actual.predicted_speed_kmh]).all()
