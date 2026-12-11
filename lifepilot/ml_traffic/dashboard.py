"""Safe, read-only summary data for the Streamlit ML experiment panel."""

from __future__ import annotations

import math
from datetime import date
from typing import Callable, Dict, Optional, Tuple


UNAVAILABLE_MESSAGE = (
    "The Chennai traffic experiment is unavailable because its saved model or "
    "metadata could not be loaded. Check the models/ml_traffic files and installed dependencies."
)
PREDICTION_UNAVAILABLE_MESSAGE = (
    "Live ML prediction unavailable – compatible vehicle observations are not connected."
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
    split = metadata.get("split", {})
    model_selection = metadata.get("model_selection", {})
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

    def metric_set(table: dict, model_name: str) -> Dict[str, float]:
        try:
            values = table[model_name]
            return {
                key: _finite_metric(values, key)
                for key in ("mae_mps", "rmse_mps", "r2", "mae_kmh", "rmse_kmh")
            }
        except (KeyError, TypeError):
            raise ValueError("The saved model comparison metrics are incomplete") from None

    metrics = {}
    for model_name, model_metrics in (
        (selected_name, selected),
        ("Persistence baseline", baseline),
        ("Random Forest", random_forest),
    ):
        metrics[model_name] = metric_set(metric_table, model_name)

    validation_metrics = {}
    raw_validation_metrics = model_selection.get("validation_metrics", {})
    if isinstance(raw_validation_metrics, dict):
        for model_name in ("Linear Regression", "Random Forest"):
            if model_name in raw_validation_metrics:
                validation_metrics[model_name] = metric_set(raw_validation_metrics, model_name)

    coverage = str(dataset["geographic_coverage"])
    if "saidapet" not in coverage.casefold() or "chennai" not in coverage.casefold():
        raise ValueError("The saved experiment metadata is not the expected Chennai dataset")
    collected = date.fromisoformat(str(dataset["collection_date"])).isoformat()
    source_files = list(dataset["source_files"])
    if not source_files or not all(isinstance(item, str) for item in source_files):
        raise ValueError("The saved source-file list is invalid")

    return {
        "model_name": selected_name,
        "prediction_available": False,
        "location": "Saidapet, Chennai",
        "geographic_coverage": coverage,
        "collection_date": collected,
        "source_observations": source_rows,
        "valid_examples": valid_examples,
        "prediction_horizon_seconds": horizon_seconds,
        "metrics": metrics,
        "source_files": source_files,
        "dataset_source": str(dataset.get("source", "")),
        "dataset_source_url": str(dataset.get("source_url", "")),
        "dataset_description": coverage,
        "dataset_attribution": str(dataset.get("attribution", "")),
        "target_definition": str(metadata.get("target", {}).get("definition", "")),
        "feature_names": list(metadata.get("feature_names", [])),
        "model_version": str(metadata.get("artifact_version", "unknown")),
        "model_created_at": str(metadata.get("created_at_utc", "")),
        "training_rows": int(split.get("train_rows", 0)),
        "test_rows": int(split.get("test_rows", 0)),
        "split_method": str(split.get("method", "")),
        "test_fraction_of_timeline": float(split.get("test_fraction_of_timeline", 0.0)),
        "timeline_start": str(split.get("timeline_start", "")),
        "timeline_end": str(split.get("timeline_end", "")),
        "test_start_boundary": str(split.get("test_start_boundary", "")),
        "train_target_start": str(split.get("train_target_start", "")),
        "train_target_end": str(split.get("train_target_end", "")),
        "test_target_start": str(split.get("test_target_start", "")),
        "test_target_end": str(split.get("test_target_end", "")),
        "selection_method": str(model_selection.get("method", "")),
        "validation_cutoff": str(model_selection.get("validation_cutoff", "")),
        "validation_metrics": validation_metrics,
        "validation_method": str(model_selection.get("method", "")),
        "selection_note": str(evaluation.get("selection_note", "")),
        "selected_model_beats_persistence_mae": bool(
            evaluation.get("selected_model_beats_persistence_mae", False)
        ),
        "selected_model_beats_persistence_rmse": bool(
            evaluation.get("selected_model_beats_persistence_rmse", False)
        ),
        "license": str(dataset.get("license", "")),
        "attribution": str(dataset.get("attribution", "")),
        "processing_caveat": str(dataset.get("processing_caveat", "")),
        "prediction_status_message": PREDICTION_UNAVAILABLE_MESSAGE,
    }


def load_dashboard_summary(
    model_loader: Optional[Callable[[], Tuple[object, dict]]] = None,
    metadata_loader: Optional[Callable[[], dict]] = None,
) -> Dict[str, object]:
    """Load the real artifact and return safe display data or a stable error.

    Imports the prediction module lazily so a missing ML dependency cannot make
    the main Streamlit application fail during import. The UI receives no raw
    exception text or model internals.
    """
    summary = None
    # Load metadata independently so evaluation results remain visible when the
    # optional joblib artifact is absent (for example, in a public source clone).
    try:
        if metadata_loader is not None:
            metadata = metadata_loader()
        elif model_loader is None:
            from lifepilot.ml_traffic.prediction import load_speed_metadata

            metadata = load_speed_metadata()
        else:
            metadata = None
        if metadata is not None:
            summary = build_dashboard_summary(metadata)
    except Exception:
        summary = None

    try:
        if model_loader is None:
            from lifepilot.ml_traffic.prediction import load_speed_model

            model_loader = load_speed_model
        model, model_metadata = model_loader()
        if not callable(getattr(model, "predict", None)):
            raise ValueError("Saved artifact is not a fitted prediction pipeline")
        if summary is None:
            summary = build_dashboard_summary(model_metadata)
        return {
            "available": True,
            "model_available": True,
            "prediction_available": False,
            "summary": summary,
            "message": "",
            "prediction_status_message": PREDICTION_UNAVAILABLE_MESSAGE,
        }
    except Exception:
        return {
            "available": summary is not None,
            "model_available": False,
            "prediction_available": False,
            "summary": summary,
            "message": "" if summary is not None else UNAVAILABLE_MESSAGE,
            "model_status_message": (
                "Saved model artifact unavailable; metadata and held-out evaluation are shown."
                if summary is not None else UNAVAILABLE_MESSAGE
            ),
            "prediction_status_message": PREDICTION_UNAVAILABLE_MESSAGE,
        }
