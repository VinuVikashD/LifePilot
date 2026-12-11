"""Loading and validating predictions from the saved Chennai speed pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Mapping, Tuple

import joblib
import numpy as np
import pandas as pd

from lifepilot.ml_traffic.features import FEATURE_COLUMNS
from lifepilot.ml_traffic.training import DEFAULT_MODEL_DIR, METADATA_FILENAME, MODEL_FILENAME


REQUIRED_PREDICTION_FEATURES = {
    "current_speed_mps",
    "current_longitudinal_position_m",
    "vehicle_type",
    "vehicle_length_m",
    "vehicle_width_m",
    "relative_time_seconds",
    "time_since_previous_seconds",
}


def load_speed_metadata(
    model_path: Path = None, metadata_path: Path = None
) -> Dict[str, object]:
    """Load metadata and reject artifacts from an incompatible feature schema."""
    model_file = Path(model_path) if model_path is not None else DEFAULT_MODEL_DIR / MODEL_FILENAME
    metadata_file = Path(metadata_path) if metadata_path is not None else model_file.with_name(METADATA_FILENAME)
    if not metadata_file.is_file():
        raise FileNotFoundError("Speed model metadata not found: " + str(metadata_file))
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    if metadata.get("feature_names") != FEATURE_COLUMNS:
        raise ValueError("Saved model feature schema does not match this application version")
    model_name = metadata.get("model_name")
    evaluation = metadata.get("evaluation")
    selected_model = evaluation.get("selected_ml_model") if isinstance(evaluation, dict) else None
    if not isinstance(model_name, str) or model_name != selected_model:
        raise ValueError("Saved model metadata has an inconsistent model selection")
    return metadata


def load_speed_model(model_path: Path = None, metadata_path: Path = None) -> Tuple[object, Dict[str, object]]:
    """Load the fitted pipeline and metadata; reject schema-mismatched artifacts."""
    model_file = Path(model_path) if model_path is not None else DEFAULT_MODEL_DIR / MODEL_FILENAME
    if not model_file.is_file():
        raise FileNotFoundError("Trained speed model artifact not found: " + str(model_file))
    metadata = load_speed_metadata(model_file, metadata_path)
    model = joblib.load(model_file)
    if not callable(getattr(model, "predict", None)):
        raise ValueError("Saved artifact is not a fitted prediction pipeline")
    model_features = getattr(model, "feature_names_in_", None)
    if model_features is not None and list(model_features) != FEATURE_COLUMNS:
        raise ValueError("Saved model feature schema does not match this application version")
    return model, metadata


def predict_next_speed(model: object, features: Mapping[str, object]) -> Dict[str, float]:
    """Validate one past-only feature record and return predicted speed units."""
    missing = sorted(REQUIRED_PREDICTION_FEATURES.difference(features.keys()))
    if missing:
        raise ValueError("Missing required prediction inputs: " + ", ".join(missing))
    unexpected = sorted(set(features.keys()).difference(FEATURE_COLUMNS))
    if unexpected:
        raise ValueError("Unexpected prediction inputs: " + ", ".join(unexpected))

    row = {column: features.get(column, np.nan) for column in FEATURE_COLUMNS}
    if row["vehicle_type"] is None or pd.isna(row["vehicle_type"]):
        raise ValueError("vehicle_type must be provided")
    row["vehicle_type"] = str(row["vehicle_type"])
    for column in FEATURE_COLUMNS:
        if column == "vehicle_type":
            continue
        value = row[column]
        if value is None or (isinstance(value, str) and not value.strip()):
            row[column] = np.nan
            continue
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("Prediction input must be numeric: " + column) from exc
        if not np.isfinite(numeric):
            if column in REQUIRED_PREDICTION_FEATURES:
                raise ValueError("Required prediction input must be finite: " + column)
            row[column] = np.nan
        else:
            row[column] = numeric
    prediction = float(model.predict(pd.DataFrame([row], columns=FEATURE_COLUMNS))[0])
    if not np.isfinite(prediction):
        raise ValueError("The model returned a non-finite speed prediction")
    return {"predicted_speed_mps": prediction, "predicted_speed_kmh": prediction * 3.6}
