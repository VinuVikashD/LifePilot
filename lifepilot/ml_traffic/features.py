"""Availability-aligned features and next-observation speed target construction."""

from __future__ import annotations

from typing import Dict, List

import numpy as np
import pandas as pd


TARGET_COLUMN = "target_next_speed_mps"
# The published processing method uses a centered locally weighted regression
# with seven observations on either side of each recorded point. A row's
# smoothed speed/position/acceleration is therefore not available until the
# seventh later observation has been collected.
SMOOTHING_FUTURE_OBSERVATIONS = 7
FEATURE_COLUMNS: List[str] = [
    "current_speed_mps",
    "previous_speed_mps",
    "speed_two_observations_ago_mps",
    "current_acceleration_mps2",
    "previous_acceleration_mps2",
    "current_longitudinal_position_m",
    "vehicle_type",
    "vehicle_length_m",
    "vehicle_width_m",
    "relative_time_seconds",
    "time_since_previous_seconds",
]
CATEGORICAL_FEATURES: List[str] = ["vehicle_type"]
NUMERIC_FEATURES: List[str] = [column for column in FEATURE_COLUMNS if column not in CATEGORICAL_FEATURES]
TARGET_TIMESTAMP_COLUMN = "target_timestamp"


def _finite(series: pd.Series) -> pd.Series:
    return series.notna() & np.isfinite(pd.to_numeric(series, errors="coerce"))


def build_supervised_frame(
    data: pd.DataFrame, *, drop_invalid_targets: bool = True
) -> pd.DataFrame:
    """Build examples whose next-speed label follows feature availability.

    The source's centered smoother uses seven later observations. Thus the
    smoothed fields centered at row *i* become available after row *i+7*;
    the target is the next recorded speed at row *i+8*. This aligns prediction
    time with when all input measurements could actually be known. All shifts
    stay inside a period-specific vehicle group. Rows with manual correction
    flags on the feature-center or target observation are excluded by default.
    """
    required = {
        "period_id", "vehicle_key", "Vehicle Number", "Vehicle Type", "Time (sec)",
        "Long Distance (m)", "Long Speed (m/sec)", "Long Acc (m/sec2)",
        "Length (m)", "Width (m)", "Flag", "recorded_at",
    }
    missing = sorted(required.difference(data.columns))
    if missing:
        raise ValueError("Dataset is missing feature source columns: " + ", ".join(missing))

    ordered = data.sort_values(["period_id", "Vehicle Number", "Time (sec)"], kind="stable").copy()
    groups = ordered.groupby("vehicle_key", sort=False)
    previous_time = groups["Time (sec)"].shift(1)
    elapsed = ordered["Time (sec)"] - previous_time
    previous_flag = groups["Flag"].shift(1)
    two_observations_ago_flag = groups["Flag"].shift(2)
    previous_speed = groups["Long Speed (m/sec)"].shift(1).where(previous_flag == 0)
    speed_two_ago = groups["Long Speed (m/sec)"].shift(2).where(two_observations_ago_flag == 0)
    previous_acceleration = groups["Long Acc (m/sec2)"].shift(1).where(previous_flag == 0)

    availability_offset = SMOOTHING_FUTURE_OBSERVATIONS
    feature_available_time = groups["Time (sec)"].shift(-availability_offset)
    feature_available_at = groups["recorded_at"].shift(-availability_offset)
    target_offset = availability_offset + 1
    next_speed = groups["Long Speed (m/sec)"].shift(-target_offset)
    next_time = groups["Time (sec)"].shift(-target_offset)
    next_recorded_at = groups["recorded_at"].shift(-target_offset)
    next_flag = groups["Flag"].shift(-target_offset)
    next_elapsed = next_time - feature_available_time

    features = pd.DataFrame(
        {
            "current_speed_mps": ordered["Long Speed (m/sec)"],
            "previous_speed_mps": previous_speed,
            "speed_two_observations_ago_mps": speed_two_ago,
            "current_acceleration_mps2": ordered["Long Acc (m/sec2)"],
            "previous_acceleration_mps2": previous_acceleration,
            "current_longitudinal_position_m": ordered["Long Distance (m)"],
            "vehicle_type": ordered["Vehicle Type"].astype("string"),
            "vehicle_length_m": ordered["Length (m)"],
            "vehicle_width_m": ordered["Width (m)"],
            "relative_time_seconds": ordered["Time (sec)"],
            "time_since_previous_seconds": elapsed,
            TARGET_COLUMN: next_speed,
            "period_id": ordered["period_id"],
            "vehicle_key": ordered["vehicle_key"],
            "vehicle_number": ordered["Vehicle Number"],
            "current_timestamp": ordered["recorded_at"],
            "feature_available_relative_time_seconds": feature_available_time,
            "feature_available_timestamp": feature_available_at,
            TARGET_TIMESTAMP_COLUMN: next_recorded_at,
            "next_observation_interval_seconds": next_elapsed,
            "current_flag": ordered["Flag"],
            "target_flag": next_flag,
        },
        index=ordered.index,
    ).reset_index(drop=True)

    target_valid = _finite(features[TARGET_COLUMN])
    target_time_valid = (
        features[TARGET_TIMESTAMP_COLUMN].notna()
        & features["feature_available_timestamp"].notna()
    )
    interval_valid = _finite(features["next_observation_interval_seconds"]) & (
        features["next_observation_interval_seconds"] > 0
    )
    clean_current_and_target = (features["current_flag"] == 0) & (features["target_flag"] == 0)
    current_speed_valid = _finite(features["current_speed_mps"])
    valid = target_valid & target_time_valid & interval_valid & clean_current_and_target & current_speed_valid

    exclusions: Dict[str, int] = {
        "source_rows": int(len(features)),
        "missing_next_observation_or_target": int((~target_valid | ~target_time_valid).sum()),
        "invalid_next_observation_interval": int((~interval_valid).sum()),
        "current_or_target_manual_correction_flag": int((~clean_current_and_target).sum()),
        "invalid_current_observed_speed": int((~current_speed_valid).sum()),
        "retained_supervised_rows": int(valid.sum()),
    }
    features.attrs["exclusions"] = exclusions
    features.attrs["target_definition"] = (
        "Long Speed (m/sec) at the next recorded observation after the centered "
        "seven-observation smoother's feature-availability time"
    )
    features.attrs["feature_availability"] = (
        "The source smoother uses seven same-vehicle observations after each "
        "feature-center row; labels follow the seventh later observation."
    )
    features.attrs["causal_at_feature_availability"] = True
    if drop_invalid_targets:
        features = features.loc[valid].reset_index(drop=True)
        features.attrs["exclusions"] = exclusions
        features.attrs["target_definition"] = (
            "Long Speed (m/sec) at the next recorded observation after the centered "
            "seven-observation smoother's feature-availability time"
        )
        features.attrs["feature_availability"] = (
            "The source smoother uses seven same-vehicle observations after each "
            "feature-center row; labels follow the seventh later observation."
        )
        features.attrs["causal_at_feature_availability"] = True
    return features
