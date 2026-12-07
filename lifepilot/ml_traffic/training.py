"""Chronological model comparison and artifact persistence."""

from __future__ import annotations

import json
import math
import platform
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, Tuple

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.ensemble import RandomForestRegressor
from sklearn.preprocessing import OneHotEncoder

from lifepilot.ml_traffic.data import PERIODS, PROJECT_ROOT, load_trajectory_data, time_interval_summary
from lifepilot.ml_traffic.features import (
    CATEGORICAL_FEATURES,
    FEATURE_COLUMNS,
    NUMERIC_FEATURES,
    TARGET_COLUMN,
    TARGET_TIMESTAMP_COLUMN,
    SMOOTHING_FUTURE_OBSERVATIONS,
    build_supervised_frame,
)


DEFAULT_MODEL_DIR = PROJECT_ROOT / "models" / "ml_traffic"
MODEL_FILENAME = "chennai_vehicle_speed_pipeline.joblib"
METADATA_FILENAME = "metadata.json"


@dataclass
class ChronologicalSplit:
    train: pd.DataFrame
    test: pd.DataFrame
    cutoff: pd.Timestamp
    timeline_start: pd.Timestamp
    timeline_end: pd.Timestamp


def chronological_split(
    supervised: pd.DataFrame,
    observation_timestamps: Optional[pd.Series] = None,
    test_fraction: float = 0.20,
) -> ChronologicalSplit:
    """Reserve the latest timeline share for test using target timestamps."""
    if not 0.05 <= test_fraction <= 0.5:
        raise ValueError("test_fraction must be between 0.05 and 0.5")
    if supervised.empty:
        raise ValueError("Cannot split an empty supervised dataset")
    timeline_values = observation_timestamps if observation_timestamps is not None else supervised[TARGET_TIMESTAMP_COLUMN]
    timeline = pd.DatetimeIndex(pd.Series(timeline_values).dropna().unique()).sort_values()
    if len(timeline) < 5:
        raise ValueError("At least five distinct timestamps are required for a chronological split")
    boundary_index = int(math.floor((1.0 - test_fraction) * len(timeline)))
    boundary_index = min(max(boundary_index, 1), len(timeline) - 1)
    cutoff = pd.Timestamp(timeline[boundary_index])

    target_times = supervised[TARGET_TIMESTAMP_COLUMN]
    train_mask = target_times < cutoff
    test_mask = target_times >= cutoff
    train = supervised.loc[train_mask].copy().reset_index(drop=True)
    test = supervised.loc[test_mask].copy().reset_index(drop=True)

    if train.empty or test.empty:
        raise ValueError("Chronological split produced an empty train or test partition")
    if not (train[TARGET_TIMESTAMP_COLUMN] < cutoff).all():
        raise AssertionError("A training target falls inside the held-out test period")
    if not (test[TARGET_TIMESTAMP_COLUMN] >= cutoff).all():
        raise AssertionError("A test target falls before the held-out test boundary")
    return ChronologicalSplit(
        train=train,
        test=test,
        cutoff=cutoff,
        timeline_start=pd.Timestamp(timeline[0]),
        timeline_end=pd.Timestamp(timeline[-1]),
    )


def _make_pipeline(estimator) -> Pipeline:
    numeric_pipe = Pipeline([("impute", SimpleImputer(strategy="median"))])
    categorical_pipe = Pipeline(
        [
            ("impute", SimpleImputer(strategy="most_frequent")),
            ("encode", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
        ]
    )
    preprocess = ColumnTransformer(
        [
            ("numeric", numeric_pipe, NUMERIC_FEATURES),
            ("categorical", categorical_pipe, CATEGORICAL_FEATURES),
        ],
        remainder="drop",
        verbose_feature_names_out=False,
    )
    return Pipeline([("preprocess", preprocess), ("regressor", estimator)])


def _estimators(random_state: int, n_estimators: int) -> Dict[str, object]:
    return {
        "Linear Regression": LinearRegression(),
        "Random Forest": RandomForestRegressor(
            n_estimators=n_estimators,
            min_samples_leaf=2,
            max_features=1.0,
            random_state=random_state,
            n_jobs=-1,
        ),
    }


def _metrics(actual: pd.Series, predicted: np.ndarray) -> Dict[str, float]:
    mae = float(mean_absolute_error(actual, predicted))
    rmse = float(math.sqrt(mean_squared_error(actual, predicted)))
    return {
        "mae_mps": mae,
        "rmse_mps": rmse,
        "r2": float(r2_score(actual, predicted)),
        "mae_kmh": mae * 3.6,
        "rmse_kmh": rmse * 3.6,
    }


def _inner_validation_split(train: pd.DataFrame, validation_fraction: float = 0.20) -> Tuple[pd.DataFrame, pd.DataFrame, pd.Timestamp]:
    timeline = pd.DatetimeIndex(train[TARGET_TIMESTAMP_COLUMN].dropna().unique()).sort_values()
    if len(timeline) < 5:
        raise ValueError("Not enough training timestamps for chronological model selection")
    boundary_index = min(max(int(math.floor((1.0 - validation_fraction) * len(timeline))), 1), len(timeline) - 1)
    cutoff = pd.Timestamp(timeline[boundary_index])
    fit_rows = train.loc[train[TARGET_TIMESTAMP_COLUMN] < cutoff].copy().reset_index(drop=True)
    validation_rows = train.loc[train[TARGET_TIMESTAMP_COLUMN] >= cutoff].copy().reset_index(drop=True)
    if fit_rows.empty or validation_rows.empty:
        raise ValueError("Inner chronological validation produced an empty partition")
    return fit_rows, validation_rows, cutoff


def train_and_evaluate(
    data: Optional[pd.DataFrame] = None,
    output_dir: Optional[Path] = None,
    *,
    random_state: int = 42,
    n_estimators: int = 200,
) -> Dict[str, object]:
    """Train, compare, evaluate, and save the best ML pipeline on real workbooks.

    Algorithm selection is made using a final 20% chronological validation
    slice inside the training period. Reported comparison metrics are then
    computed once on the separate latest 20% chronological test period.
    """
    source = data if data is not None else load_trajectory_data()
    supervised = build_supervised_frame(source)
    timeline = source["recorded_at"]
    split = chronological_split(supervised, observation_timestamps=timeline, test_fraction=0.20)
    selection_train, validation, validation_cutoff = _inner_validation_split(split.train)

    estimator_templates = _estimators(random_state, n_estimators)
    validation_scores: Dict[str, Dict[str, float]] = {}
    for name, estimator in estimator_templates.items():
        candidate = _make_pipeline(estimator)
        candidate.fit(selection_train[FEATURE_COLUMNS], selection_train[TARGET_COLUMN])
        prediction = candidate.predict(validation[FEATURE_COLUMNS])
        validation_scores[name] = _metrics(validation[TARGET_COLUMN], prediction)
    selected_model_name = min(
        validation_scores,
        key=lambda name: (validation_scores[name]["rmse_mps"], validation_scores[name]["mae_mps"]),
    )

    test_rows = split.test
    y_test = test_rows[TARGET_COLUMN]
    comparison: Dict[str, Dict[str, float]] = {
        "Persistence baseline": _metrics(y_test, test_rows["current_speed_mps"].to_numpy(dtype=float))
    }
    fitted_models: Dict[str, Pipeline] = {}
    for name, estimator in _estimators(random_state, n_estimators).items():
        model = _make_pipeline(estimator)
        model.fit(split.train[FEATURE_COLUMNS], split.train[TARGET_COLUMN])
        fitted_models[name] = model
        comparison[name] = _metrics(y_test, model.predict(test_rows[FEATURE_COLUMNS]))

    best_pipeline = fitted_models[selected_model_name]
    target_eval_outcome = comparison[selected_model_name]
    comparison_table = pd.DataFrame.from_dict(comparison, orient="index").rename_axis("model").reset_index()
    comparison_table["beats_persistence_rmse"] = comparison_table["rmse_mps"] < comparison["Persistence baseline"]["rmse_mps"]
    comparison_table["beats_persistence_mae"] = comparison_table["mae_mps"] < comparison["Persistence baseline"]["mae_mps"]

    destination = Path(output_dir) if output_dir is not None else DEFAULT_MODEL_DIR
    destination.mkdir(parents=True, exist_ok=True)
    model_path = destination / MODEL_FILENAME
    metadata_path = destination / METADATA_FILENAME
    joblib.dump(best_pipeline, model_path)

    interval_stats = time_interval_summary(source)
    prediction_horizons = supervised["next_observation_interval_seconds"].astype(float)
    target_horizon_stats = {
        "count": int(prediction_horizons.size),
        "min_seconds": float(prediction_horizons.min()),
        "median_seconds": float(prediction_horizons.median()),
        "mean_seconds": float(prediction_horizons.mean()),
        "p95_seconds": float(prediction_horizons.quantile(0.95)),
        "max_seconds": float(prediction_horizons.max()),
    }
    exclusions = dict(supervised.attrs.get("exclusions", {}))
    exclusions["unique_excluded_rows"] = int(
        exclusions.get("source_rows", len(source)) - exclusions.get("retained_supervised_rows", len(supervised))
    )
    exclusions["exclusion_categories_overlap"] = True
    counts_by_period = {
        str(period_id): {
            "rows": int(len(period_frame)),
            "unique_vehicle_ids": int(period_frame["Vehicle Number"].nunique()),
            "unique_period_vehicle_keys": int(period_frame["vehicle_key"].nunique()),
        }
        for period_id, period_frame in source.groupby("period_id", sort=True)
    }
    metrics_report = {
        name: {key: float(value) for key, value in metrics.items()}
        for name, metrics in comparison.items()
    }
    metadata = {
        "artifact_version": 1,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "model_name": selected_model_name,
        "model_selection": {
            "method": "inner chronological validation within training period; lowest validation RMSE, MAE tie-break",
            "validation_cutoff": validation_cutoff.isoformat(),
            "validation_metrics": validation_scores,
        },
        "dataset": {
            "source": "Technion Chennai mixed-traffic trajectory data",
            "source_url": "https://toledo.net.technion.ac.il/mixed-traffic-trajectory-data/",
            "documentation_url": "https://toledo.net.technion.ac.il/files/2014/10/TrajectoryDataDescription.pdf",
            "source_files": [filename for _, filename, _ in PERIODS],
            "total_source_observations": int(len(source)),
            "periods": counts_by_period,
            "geographic_coverage": "one approximately 245 m northbound section at Maraimalai Adigalar Bridge, Saidapet, Chennai; not city-wide",
            "collection_date": "2014-02-13",
            "license": "No explicit license identified on the source page or data guide; verify reuse terms with authors.",
            "attribution": "Kanagaraj, V., Asaithambi, G., Toledo, T., & Lee, T.-C. (2015). Trajectory data and flow characteristics of mixed traffic. Transportation Research Record 2491, 1-11.",
            "processing_caveat": "The source research describes centered locally weighted regression smoothing with seven observations before and after each point. Inputs centered at row i are treated as available only after the seventh later same-vehicle observation (row i+7). The target is the next recorded speed at row i+8. This explicitly accounts for the published smoother look-ahead; it is a retrospective experiment, not a validated production sensor pipeline.",
        },
        "preprocessing": {
            "normalized_headers": {"Length": "Length (m)", "Width": "Width (m)"},
            "period_specific_vehicle_key": "period_id + ':' + Vehicle Number",
            "timezone": "Asia/Kolkata",
            "time_interval_distribution_seconds": interval_stats,
            "supervised_row_exclusions": exclusions,
            "input_temporality": "Features are centered at row i and include only row i or earlier rows. Because source speed/position/acceleration are centered-smoothed using N=7 observations on either side, features are available at row i+7; target is row i+8. No rows after feature availability are used as inputs.",
            "centered_smoother_future_observations_before_feature_availability": SMOOTHING_FUTURE_OBSERVATIONS,
            "future_workbook_rows_after_feature_availability_used_as_features": False,
            "prediction_horizon_seconds_after_feature_availability": target_horizon_stats,
            "manual_correction_filter": "Exclude an example when its current observation or next-speed target observation has Flag != 0.",
            "missing_lag_features": "Median-imputed from training rows; vehicle type is most-frequent imputed then one-hot encoded.",
        },
        "target": {
            "column": TARGET_COLUMN,
            "definition": "Long Speed (m/sec) at the next recorded observation after all centered-smoothed feature inputs are available for the same period-specific vehicle.",
            "source_label_column": "Long Speed (m/sec)",
            "warning": "This predicts one recorded speed step after feature availability for a vehicle in the two short source periods only; it is not a route, city-wide, or day-ahead prediction.",
        },
        "feature_names": list(FEATURE_COLUMNS),
        "categorical_feature_names": list(CATEGORICAL_FEATURES),
        "split": {
            "method": "chronological; latest 20% of distinct source observation timestamps held out",
            "timeline_start": split.timeline_start.isoformat(),
            "timeline_end": split.timeline_end.isoformat(),
            "test_start_boundary": split.cutoff.isoformat(),
            "train_target_start": split.train[TARGET_TIMESTAMP_COLUMN].min().isoformat(),
            "train_target_end": split.train[TARGET_TIMESTAMP_COLUMN].max().isoformat(),
            "test_target_start": split.test[TARGET_TIMESTAMP_COLUMN].min().isoformat(),
            "test_target_end": split.test[TARGET_TIMESTAMP_COLUMN].max().isoformat(),
            "train_feature_availability_end": split.train["feature_available_timestamp"].max().isoformat(),
            "test_feature_availability_start": split.test["feature_available_timestamp"].min().isoformat(),
            "test_feature_availability_end": split.test["feature_available_timestamp"].max().isoformat(),
            "train_rows": int(len(split.train)),
            "test_rows": int(len(split.test)),
            "test_fraction_of_timeline": 0.20,
        },
        "evaluation": {
            "metrics": metrics_report,
            "selected_ml_model": selected_model_name,
            "selected_model_beats_persistence_rmse": bool(
                target_eval_outcome["rmse_mps"] < comparison["Persistence baseline"]["rmse_mps"]
            ),
            "selected_model_beats_persistence_mae": bool(
                target_eval_outcome["mae_mps"] < comparison["Persistence baseline"]["mae_mps"]
            ),
            "selection_note": "Model selection uses only the inner chronological validation window; final metrics use the untouched chronological test window.",
        },
        "estimator_parameters": {
            "Linear Regression": {},
            "Random Forest": {
                "n_estimators": int(n_estimators),
                "min_samples_leaf": 2,
                "max_features": 1.0,
                "random_state": int(random_state),
            },
        },
        "runtime": {
            "python_version": platform.python_version(),
            "scikit_learn_version": sklearn.__version__,
            "joblib_version": joblib.__version__,
            "pandas_version": pd.__version__,
            "numpy_version": np.__version__,
        },
    }
    metadata_path.write_text(json.dumps(metadata, indent=2, allow_nan=False), encoding="utf-8")
    return {
        "selected_model": selected_model_name,
        "metrics": metrics_report,
        "comparison_table": comparison_table,
        "model_path": model_path,
        "metadata_path": metadata_path,
        "metadata": metadata,
        "train_rows": int(len(split.train)),
        "test_rows": int(len(split.test)),
    }


def main() -> None:
    result = train_and_evaluate()
    print(result["comparison_table"].to_string(index=False, float_format=lambda value: f"{value:.6f}"))
    print("Selected ML model:", result["selected_model"])
    print("Pipeline:", result["model_path"])
    print("Metadata:", result["metadata_path"])


if __name__ == "__main__":
    main()
