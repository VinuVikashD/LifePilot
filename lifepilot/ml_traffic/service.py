"""Validated service for the isolated Chennai vehicle-speed experiment.

This service predicts the next recorded speed of an individual vehicle from
dataset-compatible trajectory features. It does not accept route estimates and
is not used by LifePilot's TomTom routing or monitoring flows.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Callable, Dict, Literal, Mapping, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from lifepilot.ml_traffic.features import FEATURE_COLUMNS
from lifepilot.ml_traffic.prediction import (
    load_speed_metadata,
    load_speed_model,
    predict_next_speed,
)

LOGGER = logging.getLogger(__name__)


class SpeedPredictionInput(BaseModel):
    """Training-schema inputs; only historical lag features may be imputed."""

    model_config = ConfigDict(extra="forbid")

    current_speed_mps: float = Field(ge=0, allow_inf_nan=False)
    previous_speed_mps: Optional[float] = Field(default=None, allow_inf_nan=False)
    speed_two_observations_ago_mps: Optional[float] = Field(default=None, allow_inf_nan=False)
    current_acceleration_mps2: Optional[float] = Field(default=None, allow_inf_nan=False)
    previous_acceleration_mps2: Optional[float] = Field(default=None, allow_inf_nan=False)
    current_longitudinal_position_m: float = Field(allow_inf_nan=False)
    vehicle_type: str = Field(min_length=1)
    vehicle_length_m: float = Field(gt=0, allow_inf_nan=False)
    vehicle_width_m: float = Field(gt=0, allow_inf_nan=False)
    relative_time_seconds: float = Field(ge=0, allow_inf_nan=False)
    time_since_previous_seconds: float = Field(gt=0, allow_inf_nan=False)

    @field_validator("vehicle_type", mode="before")
    @classmethod
    def normalize_vehicle_type(cls, value: object) -> str:
        if isinstance(value, bool) or value is None:
            raise ValueError("vehicle_type must be a non-empty category")
        normalized = str(value).strip()
        if not normalized:
            raise ValueError("vehicle_type must be a non-empty category")
        return normalized


class SpeedPredictionResult(BaseModel):
    """Structured prediction outcome with provenance and validation status."""

    status: Literal["PREDICTED", "FALLBACK", "INVALID_INPUT"]
    predicted_speed_mps: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    predicted_speed_kmh: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    observed_speed_mps: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    prediction_timestamp: datetime
    model_name: str
    model_version: str
    input_validation_status: Literal["VALID", "VALID_WITH_IMPUTATION", "INVALID"]
    evaluation_metrics: Optional[Dict[str, float]] = None
    fallback_reason: Optional[str] = None
    error_message: Optional[str] = None
    scope: str = (
        "Historical short-horizon vehicle-level speed experiment at one "
        "Saidapet, Chennai road section"
    )


def _safe_metrics(metadata: Optional[dict], model_name: str) -> Optional[Dict[str, float]]:
    if not isinstance(metadata, dict) or metadata.get("feature_names") != FEATURE_COLUMNS:
        return None
    evaluation = metadata.get("evaluation")
    if not isinstance(evaluation, dict) or metadata.get("model_name") != evaluation.get("selected_ml_model"):
        return None
    try:
        raw = evaluation["metrics"][model_name]
    except (KeyError, TypeError):
        return None
    metrics: Dict[str, float] = {}
    for name in ("mae_mps", "rmse_mps", "r2", "mae_kmh", "rmse_kmh"):
        try:
            value = float(raw[name])
        except (KeyError, TypeError, ValueError):
            return None
        if not math.isfinite(value):
            return None
        metrics[name] = value
    return metrics


def _model_vehicle_categories(model: object) -> Optional[set]:
    """Read fitted OneHotEncoder categories when available for strict validation."""
    try:
        preprocessor = model.named_steps["preprocess"]
        categorical = preprocessor.named_transformers_["categorical"]
        encoder = categorical.named_steps["encode"]
        return {str(value) for value in encoder.categories_[0]}
    except (AttributeError, KeyError, IndexError, TypeError):
        return None


def _validate_model_bundle(model: object, metadata: dict) -> None:
    if not callable(getattr(model, "predict", None)):
        raise ValueError("Prediction pipeline is unavailable")
    if not isinstance(metadata, dict) or metadata.get("feature_names") != FEATURE_COLUMNS:
        raise ValueError("Model feature schema is incompatible")
    model_name = metadata.get("model_name")
    if model_name != metadata.get("evaluation", {}).get("selected_ml_model"):
        raise ValueError("Model metadata is incompatible")
    model_features = getattr(model, "feature_names_in_", None)
    if model_features is not None and list(model_features) != FEATURE_COLUMNS:
        raise ValueError("Fitted model feature schema is incompatible")


class ChennaiVehicleSpeedPredictionService:
    """Predict using the saved pipeline, with a deterministic persistence fallback."""

    def __init__(
        self,
        *,
        model_loader: Optional[Callable[[], Tuple[object, dict]]] = None,
        metadata_loader: Optional[Callable[[], dict]] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._model_loader = model_loader or load_speed_model
        self._metadata_loader = metadata_loader or load_speed_metadata
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def predict(self, features: Mapping[str, object]) -> SpeedPredictionResult:
        """Validate a complete feature record and return ML or persistence output."""
        timestamp = self._clock()
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        try:
            if not isinstance(features, Mapping):
                raise TypeError("Input must be a feature mapping")
            validated = SpeedPredictionInput.model_validate(dict(features))
        except (ValidationError, TypeError) as exc:
            fields = set()
            if isinstance(exc, ValidationError):
                for error in exc.errors():
                    location = error.get("loc", ())
                    if location:
                        fields.add(str(location[0]))
            message = (
                "Input validation failed for: " + ", ".join(sorted(fields))
                if fields else "Input must be a valid feature mapping."
            )
            LOGGER.warning("Chennai speed prediction rejected invalid input fields=%s", ",".join(sorted(fields)))
            return SpeedPredictionResult(
                status="INVALID_INPUT",
                prediction_timestamp=timestamp,
                model_name="Unavailable",
                model_version="unknown",
                input_validation_status="INVALID",
                error_message=message,
            )

        row = validated.model_dump()
        imputed = any(
            row.get(name) is None
            for name in (
                "previous_speed_mps",
                "speed_two_observations_ago_mps",
                "current_acceleration_mps2",
                "previous_acceleration_mps2",
            )
        )
        validation_status = "VALID_WITH_IMPUTATION" if imputed else "VALID"

        metadata: Optional[dict] = None
        try:
            model, metadata = self._model_loader()
            _validate_model_bundle(model, metadata)
            known_categories = _model_vehicle_categories(model)
            if known_categories is not None and row["vehicle_type"] not in known_categories:
                LOGGER.warning("Chennai speed prediction rejected unsupported vehicle category")
                return SpeedPredictionResult(
                    status="INVALID_INPUT",
                    prediction_timestamp=timestamp,
                    model_name=str(metadata.get("model_name", "Unavailable")),
                    model_version=str(metadata.get("artifact_version", "unknown")),
                    input_validation_status="INVALID",
                    error_message="Input validation failed for: vehicle_type",
                )
            prediction = predict_next_speed(model, row)
            model_name = str(metadata["model_name"])
            result = SpeedPredictionResult(
                status="PREDICTED",
                predicted_speed_mps=prediction["predicted_speed_mps"],
                predicted_speed_kmh=prediction["predicted_speed_kmh"],
                observed_speed_mps=row["current_speed_mps"],
                prediction_timestamp=timestamp,
                model_name=model_name,
                model_version=str(metadata.get("artifact_version", "unknown")),
                input_validation_status=validation_status,
                evaluation_metrics=_safe_metrics(metadata, model_name),
            )
            LOGGER.info(
                "Chennai speed prediction completed status=%s model=%s input_validation=%s",
                result.status, result.model_name, result.input_validation_status,
            )
            return result
        except Exception as exc:
            # Do not log exception text: joblib and OS exceptions can contain local paths.
            fallback_reason = "model_unavailable" if isinstance(exc, FileNotFoundError) else "model_incompatible_or_failed"
            try:
                if metadata is None:
                    metadata = self._metadata_loader()
            except Exception:
                metadata = None
            speed = float(row["current_speed_mps"])
            result = SpeedPredictionResult(
                status="FALLBACK",
                predicted_speed_mps=speed,
                predicted_speed_kmh=speed * 3.6,
                observed_speed_mps=speed,
                prediction_timestamp=timestamp,
                model_name="Persistence baseline (current observed speed)",
                model_version="deterministic-v1",
                input_validation_status=validation_status,
                evaluation_metrics=_safe_metrics(metadata, "Persistence baseline"),
                fallback_reason=fallback_reason,
            )
            LOGGER.warning(
                "Chennai speed prediction used deterministic fallback reason=%s",
                fallback_reason,
            )
            return result


__all__ = [
    "ChennaiVehicleSpeedPredictionService",
    "SpeedPredictionInput",
    "SpeedPredictionResult",
]
