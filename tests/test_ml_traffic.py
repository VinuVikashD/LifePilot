from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from lifepilot.ml_traffic.data import load_trajectory_data, time_interval_summary
from lifepilot.ml_traffic.dashboard import load_dashboard_summary
from lifepilot.ml_traffic.features import (
    FEATURE_COLUMNS,
    SMOOTHING_FUTURE_OBSERVATIONS,
    TARGET_COLUMN,
    build_supervised_frame,
)
from lifepilot.ml_traffic.prediction import load_speed_metadata, load_speed_model, predict_next_speed
from lifepilot.ml_traffic.training import chronological_split, train_and_evaluate


@pytest.fixture(scope="module")
def source_data():
    return load_trajectory_data()


@pytest.fixture(scope="module")
def supervised(source_data):
    return build_supervised_frame(source_data)


def test_dataset_loading_normalizes_schema_and_keeps_period_vehicle_ids_separate(source_data):
    assert len(source_data) == 112_659
    assert source_data.groupby("period_id").size().to_dict() == {
        "2014-02-13_1445": 57_494,
        "2014-02-13_1500": 55_165,
    }
    assert source_data["vehicle_key"].nunique() == 3_005
    assert source_data["recorded_at"].dt.tz is not None
    assert "Length (m)" in source_data.columns
    assert "Width (m)" in source_data.columns

    id = 1
    keys = source_data.loc[source_data["Vehicle Number"] == id, "vehicle_key"].unique()
    assert len(keys) == 2
    assert keys[0] != keys[1]


def test_feature_engineering_targets_next_observation_in_same_vehicle(supervised, source_data):
    found = None
    for _, group in source_data.groupby("vehicle_key", sort=False):
        group = group.sort_values("Time (sec)").reset_index(drop=True)
        target_offset = SMOOTHING_FUTURE_OBSERVATIONS + 1
        for index in range(1, len(group) - target_offset):
            if group.loc[[index - 1, index, index + target_offset], "Flag"].eq(0).all():
                found = (group, index)
                break
        if found:
            break
    assert found is not None
    group, index = found
    current = group.iloc[index]
    available_index = index + SMOOTHING_FUTURE_OBSERVATIONS
    target_index = available_index + 1
    expected = float(group.iloc[target_index]["Long Speed (m/sec)"])
    row = supervised.loc[
        (supervised["vehicle_key"] == current["vehicle_key"])
        & (supervised["current_timestamp"] == current["recorded_at"])
    ].iloc[0]
    assert row[TARGET_COLUMN] == pytest.approx(expected)
    assert row["feature_available_timestamp"] == group.iloc[available_index]["recorded_at"]
    assert row["target_timestamp"] == group.iloc[target_index]["recorded_at"]
    assert row["target_timestamp"] > row["feature_available_timestamp"]


def test_period_boundaries_do_not_shift_targets_between_overlapping_vehicle_numbers(source_data):
    raw = build_supervised_frame(source_data, drop_invalid_targets=False)
    first_period = source_data.loc[source_data["period_id"] == "2014-02-13_1445"]
    selected_id = int(first_period["Vehicle Number"].iloc[0])
    last_first_period = first_period.loc[first_period["Vehicle Number"] == selected_id].sort_values("Time (sec)").iloc[-1]
    row = raw.loc[
        (raw["period_id"] == "2014-02-13_1445")
        & (raw["vehicle_number"] == selected_id)
        & (raw["current_timestamp"] == last_first_period["recorded_at"])
    ].iloc[0]
    assert pd.isna(row[TARGET_COLUMN])
    assert pd.isna(row["target_timestamp"])


def test_features_do_not_read_rows_after_smoothing_availability(source_data):
    vehicle_key = source_data.loc[source_data["period_id"] == "2014-02-13_1445", "vehicle_key"].iloc[0]
    group = source_data.loc[source_data["vehicle_key"] == vehicle_key].sort_values("Time (sec)").reset_index()
    current = group.iloc[4]
    original = build_supervised_frame(source_data, drop_invalid_targets=False)
    original_row = original.loc[
        (original["vehicle_key"] == vehicle_key)
        & (original["current_timestamp"] == current["recorded_at"])
    ].iloc[0]
    assert original.attrs["causal_at_feature_availability"] is True

    changed = source_data.copy()
    available_index = 4 + SMOOTHING_FUTURE_OBSERVATIONS
    availability_time = group.iloc[available_index]["recorded_at"]
    future_mask = (changed["vehicle_key"] == vehicle_key) & (changed["recorded_at"] > availability_time)
    changed.loc[future_mask, "Long Distance (m)"] += 10_000
    changed.loc[future_mask, "Long Speed (m/sec)"] += 10_000
    changed.loc[future_mask, "Long Acc (m/sec2)"] += 10_000
    rebuilt = build_supervised_frame(changed, drop_invalid_targets=False)
    rebuilt_row = rebuilt.loc[
        (rebuilt["vehicle_key"] == vehicle_key)
        & (rebuilt["current_timestamp"] == current["recorded_at"])
    ].iloc[0]

    for column in FEATURE_COLUMNS:
        left, right = original_row[column], rebuilt_row[column]
        if pd.isna(left):
            assert pd.isna(right)
        else:
            assert right == pytest.approx(left)


def test_corrected_historical_observation_is_not_used_as_speed_or_acceleration_lag(source_data):
    chosen = None
    for _, group in source_data.groupby("vehicle_key", sort=False):
        group = group.sort_values("Time (sec)").reset_index(drop=True)
        for index in range(1, len(group) - 1):
            if group.loc[index - 1, "Flag"] != 0 and group.loc[index, "Flag"] == 0:
                chosen = (group, index)
                break
        if chosen:
            break
    assert chosen is not None
    group, index = chosen
    current = group.iloc[index]
    frame = build_supervised_frame(source_data, drop_invalid_targets=False)
    row = frame.loc[
        (frame["vehicle_key"] == current["vehicle_key"])
        & (frame["current_timestamp"] == current["recorded_at"])
    ].iloc[0]
    assert pd.isna(row["previous_speed_mps"])
    assert pd.isna(row["previous_acceleration_mps2"])


def test_observation_interval_distribution_is_reported(source_data):
    summary = time_interval_summary(source_data)
    assert summary["count"] > 0
    assert summary["min_seconds"] == pytest.approx(0.5)
    assert summary["median_seconds"] == pytest.approx(0.5)
    assert summary["exact_half_second_count"] > 0
    assert summary["greater_than_half_second_count"] >= 0
    assert sum(summary["distinct_interval_counts"].values()) == summary["count"]


def test_chronological_split_reserves_latest_window(supervised, source_data):
    split = chronological_split(supervised, source_data["recorded_at"], test_fraction=0.20)
    assert split.train["target_timestamp"].max() < split.cutoff
    assert split.test["target_timestamp"].min() >= split.cutoff
    assert split.test["target_timestamp"].max() <= split.timeline_end
    assert (split.train["feature_available_timestamp"] < split.train["target_timestamp"]).all()
    assert (split.test["feature_available_timestamp"] < split.test["target_timestamp"]).all()


def test_real_data_model_training_artifact_loading_and_prediction(tmp_path, source_data):
    result = train_and_evaluate(source_data, tmp_path, n_estimators=5)
    assert result["selected_model"] in {"Linear Regression", "Random Forest"}
    assert result["model_path"].is_file()
    assert result["metadata_path"].is_file()
    assert set(result["metrics"]) == {"Persistence baseline", "Linear Regression", "Random Forest"}
    assert result["train_rows"] > result["test_rows"]
    for metrics in result["metrics"].values():
        assert set(metrics) == {"mae_mps", "rmse_mps", "r2", "mae_kmh", "rmse_kmh"}
        assert np.isfinite(list(metrics.values())).all()

    model, metadata = load_speed_model(result["model_path"], result["metadata_path"])
    assert metadata["feature_names"] == FEATURE_COLUMNS
    example = source_data.iloc[10]
    features = {
        "current_speed_mps": 5.0,
        "previous_speed_mps": 4.8,
        "speed_two_observations_ago_mps": None,
        "current_acceleration_mps2": 0.4,
        "previous_acceleration_mps2": None,
        "current_longitudinal_position_m": float(example["Long Distance (m)"]),
        "vehicle_type": str(int(example["Vehicle Type"])),
        "vehicle_length_m": float(example["Length (m)"]),
        "vehicle_width_m": float(example["Width (m)"]),
        "relative_time_seconds": float(example["Time (sec)"]),
        "time_since_previous_seconds": 0.5,
    }
    prediction = predict_next_speed(model, features)
    assert set(prediction) == {"predicted_speed_mps", "predicted_speed_kmh"}
    assert prediction["predicted_speed_kmh"] == pytest.approx(prediction["predicted_speed_mps"] * 3.6)
    assert np.isfinite(list(prediction.values())).all()

    with pytest.raises(ValueError, match="Missing required prediction inputs"):
        predict_next_speed(model, {key: value for key, value in features.items() if key != "vehicle_type"})
    invalid = dict(features, current_speed_mps=float("inf"))
    with pytest.raises(ValueError, match="must be finite"):
        predict_next_speed(model, invalid)
    invalid_optional = dict(features, previous_speed_mps="not-a-number")
    with pytest.raises(ValueError, match="must be numeric"):
        predict_next_speed(model, invalid_optional)


def test_dashboard_summary_loads_saved_model_and_reports_real_metadata():
    result = load_dashboard_summary()
    assert result["available"] is True
    assert result["message"] == ""
    summary = result["summary"]
    assert summary["model_name"] == "Linear Regression"
    assert summary["location"] == "Saidapet, Chennai"
    assert summary["source_observations"] == 112_659
    assert summary["valid_examples"] == 83_336
    assert summary["prediction_horizon_seconds"] == pytest.approx(0.5)
    assert summary["metrics"]["Linear Regression"]["mae_kmh"] == pytest.approx(2.499863)
    assert summary["metrics"]["Persistence baseline"]["mae_kmh"] == pytest.approx(3.422546)
    assert summary["training_rows"] == 67_094
    assert summary["test_rows"] == 16_242
    assert summary["split_method"].startswith("chronological")
    assert summary["metrics"]["Random Forest"]["r2"] == pytest.approx(0.435443)
    assert summary["validation_metrics"]["Linear Regression"]["rmse_kmh"] == pytest.approx(2.526602)
    assert summary["prediction_available"] is False
    assert summary["prediction_status_message"] == (
        "Live ML prediction unavailable – compatible vehicle observations are not connected."
    )


def test_dashboard_keeps_saved_evaluation_visible_if_model_artifact_is_missing():
    result = load_dashboard_summary(
        model_loader=lambda: (_ for _ in ()).throw(FileNotFoundError("hidden local path")),
        metadata_loader=lambda: load_speed_metadata(),
    )
    assert result["available"] is True
    assert result["model_available"] is False
    assert result["prediction_available"] is False
    assert result["summary"]["metrics"]["Linear Regression"]["mae_kmh"] == pytest.approx(2.499863)
    assert "hidden local path" not in result["model_status_message"]


def test_dashboard_summary_handles_missing_model_without_exposing_exception():
    def missing_model():
        raise FileNotFoundError("private file path should not be shown")

    result = load_dashboard_summary(model_loader=missing_model)
    assert result["available"] is False
    assert result["summary"] is None
    assert "could not be loaded" in result["message"]
    assert "private file path" not in result["message"]
