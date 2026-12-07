"""Safe, read-only summary data for the Streamlit ML experiment panel."""

from __future__ import annotations

import math
from datetime import date
from typing import Callable, Dict, Optional, Tuple


UNAVAILABLE_MESSAGE = (
    "The Chennai traffic experiment is unavailable because its saved model or "
    "metadata could not be loaded. Check the models/ml_traffic files and installed dependencies."
)


def _finite_metric(metrics: dict, name: str) -> float:
    value = float(metrics[name])
    if not math.isfinite(value):
        raise ValueError("The saved evaluation contains a non-finite metric")
    return value


def build_dashboard_summary(metadata: dict) -> Dict[str, object]:
    """Extract and validate the display fields from trained model metadata."""
    dataset = metadata["dataset"]
    preprocessing = metadata["preprocessing"]
    evaluation = metadata["evaluation"]
    metric_table = evaluation["metrics"]
    selected_name = str(evaluation["selected_ml_model"])
    if selected_name not in {"Linear Regression", "Random Forest"}:
        raise ValueError("The saved selected-model name is unsupported")
    if str(metadata.get("model_name")) != selected_name:
        raise ValueError("The saved model and evaluation selection do not match")
    selected = metric_table[selected_name]
    baseline = metric_table["Persistence baseline"]
    random_forest = metric_table["Random Forest"]
    horizon = preprocessing["prediction_horizon_seconds_after_feature_availability"]

    source_rows = int(dataset["total_source_observations"])
    valid_examples = int(preprocessing["supervised_row_exclusions"]["retained_supervised_rows"])
    horizon_seconds = _finite_metric(horizon, "median_seconds")
    if source_rows <= 0 or not 0 < valid_examples <= source_rows or horizon_seconds <= 0:
        raise ValueError("The saved dataset summary is invalid")

    metrics = {}
    for model_name, model_metrics in (
        (selected_name, selected),
        ("Persistence baseline", baseline),
        ("Random Forest", random_forest),
    ):
        metrics[model_name] = {
            key: _finite_metric(model_metrics, key)
            for key in ("mae_kmh", "rmse_kmh", "r2")
        }

    coverage = str(dataset["geographic_coverage"])
    if "saidapet" not in coverage.casefold() or "chennai" not in coverage.casefold():
        raise ValueError("The saved experiment metadata is not the expected Chennai dataset")
    collected = date.fromisoformat(str(dataset["collection_date"])).isoformat()
    source_files = list(dataset["source_files"])
    if not source_files or not all(isinstance(item, str) for item in source_files):
        raise ValueError("The saved source-file list is invalid")

    return {
        "model_name": selected_name,
        "location": "Saidapet, Chennai",
        "geographic_coverage": coverage,
        "collection_date": collected,
        "source_observations": source_rows,
        "valid_examples": valid_examples,
        "prediction_horizon_seconds": horizon_seconds,
        "metrics": metrics,
        "source_files": source_files,
    }


def load_dashboard_summary(
    model_loader: Optional[Callable[[], Tuple[object, dict]]] = None,
) -> Dict[str, object]:
    """Load the real artifact and return safe display data or a stable error.

    Imports the prediction module lazily so a missing ML dependency cannot make
    the main Streamlit application fail during import. The UI receives no raw
    exception text or model internals.
    """
    try:
        if model_loader is None:
            from lifepilot.ml_traffic.prediction import load_speed_model

            model_loader = load_speed_model
        model, metadata = model_loader()
        if not callable(getattr(model, "predict", None)):
            raise ValueError("Saved artifact is not a fitted prediction pipeline")
        return {"available": True, "summary": build_dashboard_summary(metadata), "message": ""}
    except Exception:
        return {"available": False, "summary": None, "message": UNAVAILABLE_MESSAGE}
