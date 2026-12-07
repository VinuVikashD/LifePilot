"""Loading and validating the two source Chennai trajectory workbooks."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "raw" / "technion"
LOCAL_TIMEZONE = "Asia/Kolkata"

PERIODS: Tuple[Tuple[str, str, pd.Timestamp], ...] = (
    (
        "2014-02-13_1445",
        "ChennaiTrajectoryData2.45-3.00PM.xlsx",
        pd.Timestamp("2014-02-13 14:45:00", tz=LOCAL_TIMEZONE),
    ),
    (
        "2014-02-13_1500",
        "ChennaiTrajectoryData3.00-3.15PM.xlsx",
        pd.Timestamp("2014-02-13 15:00:00", tz=LOCAL_TIMEZONE),
    ),
)

REQUIRED_COLUMNS: Tuple[str, ...] = (
    "Vehicle Number",
    "Vehicle Type",
    "Time (sec)",
    "Length (m)",
    "Width (m)",
    "Long Distance (m)",
    "Long Speed (m/sec)",
    "Long Acc (m/sec2)",
    "Lat Distance (m)",
    "Lat Speed (m/sec)",
    "Lat Acc (m/sec2)",
    "Flag",
)

NUMERIC_COLUMNS: Tuple[str, ...] = REQUIRED_COLUMNS


def normalize_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize known workbook header differences without changing values."""
    normalized = frame.copy()
    normalized.columns = [str(column).strip() for column in normalized.columns]
    normalized = normalized.rename(columns={"Length": "Length (m)", "Width": "Width (m)"})
    if normalized.columns.duplicated().any():
        duplicates = normalized.columns[normalized.columns.duplicated()].tolist()
        raise ValueError("Duplicate columns after header normalization: " + ", ".join(duplicates))
    missing = [column for column in REQUIRED_COLUMNS if column not in normalized.columns]
    if missing:
        raise ValueError("Workbook is missing required columns: " + ", ".join(missing))
    extra = [column for column in normalized.columns if column not in REQUIRED_COLUMNS]
    if extra:
        raise ValueError("Workbook contains unrecognized columns: " + ", ".join(extra))
    return normalized.loc[:, list(REQUIRED_COLUMNS)]


def load_trajectory_data(data_dir: Optional[Path] = None) -> pd.DataFrame:
    """Read both real workbooks and return period-keyed, time-sorted rows.

    Vehicle IDs restart in each workbook, so ``vehicle_key`` always includes the
    period ID. ``recorded_at`` is reconstructed from the documented local
    recording start plus the workbook's relative seconds.
    """
    directory = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    frames: List[pd.DataFrame] = []
    canonical_columns: Optional[List[str]] = None

    for period_id, filename, period_start in PERIODS:
        path = directory / filename
        if not path.is_file():
            raise FileNotFoundError("Required source workbook not found: " + str(path))
        frame = pd.read_excel(path, sheet_name=0, engine="openpyxl")
        frame = normalize_columns(frame)
        if canonical_columns is None:
            canonical_columns = list(frame.columns)
        elif list(frame.columns) != canonical_columns:
            raise ValueError("Source workbooks do not have compatible normalized schemas")

        for column in NUMERIC_COLUMNS:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if frame[["Vehicle Number", "Vehicle Type", "Time (sec)", "Flag"]].isna().any().any():
            raise ValueError("Workbook contains an invalid vehicle, time, type, or flag value")

        frame["Vehicle Number"] = frame["Vehicle Number"].astype("int64")
        frame["Vehicle Type"] = frame["Vehicle Type"].astype("int64")
        frame["Flag"] = frame["Flag"].astype("int64")
        frame["period_id"] = period_id
        frame["vehicle_key"] = period_id + ":" + frame["Vehicle Number"].astype(str)
        frame["source_workbook"] = filename
        frame["recorded_at"] = period_start + pd.to_timedelta(frame["Time (sec)"], unit="s")
        frames.append(frame)

    result = pd.concat(frames, ignore_index=True)
    return result.sort_values(
        ["period_id", "Vehicle Number", "Time (sec)"], kind="stable"
    ).reset_index(drop=True)


def time_interval_summary(data: pd.DataFrame) -> Dict[str, object]:
    """Summarize per-vehicle observation intervals from the loaded source rows."""
    ordered = data.sort_values(["period_id", "vehicle_key", "Time (sec)"], kind="stable")
    intervals = ordered.groupby("vehicle_key", sort=False)["Time (sec)"].diff().dropna()
    intervals = intervals[intervals > 0]
    if intervals.empty:
        raise ValueError("No positive within-vehicle observation intervals were found")
    rounded = intervals.round(6)
    counts = rounded.value_counts().sort_index()
    return {
        "count": int(intervals.size),
        "min_seconds": float(intervals.min()),
        "median_seconds": float(intervals.median()),
        "mean_seconds": float(intervals.mean()),
        "p95_seconds": float(intervals.quantile(0.95)),
        "max_seconds": float(intervals.max()),
        "exact_half_second_count": int((rounded == 0.5).sum()),
        "greater_than_half_second_count": int((rounded > 0.5).sum()),
        "distinct_interval_counts": {str(float(key)): int(value) for key, value in counts.items()},
    }
