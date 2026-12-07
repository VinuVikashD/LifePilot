# Chennai vehicle-speed prediction experiment

## Scope

This is a short-horizon, vehicle-level speed prediction experiment. It predicts a
vehicle's **next recorded longitudinal speed after the source smoothed inputs become
available**. It uses about 30 minutes of observations collected on February 13, 2014,
at one northbound road section in Saidapet, Chennai. It is not a city-wide Chennai,
route-level, traffic-volume, congestion, or day-ahead model. It is not connected to
TomTom route-duration estimates or LifePilot's route replanning.

## Dataset and attribution

The model uses the two real workbooks under `data/raw/technion/`:

- `ChennaiTrajectoryData2.45-3.00PM.xlsx`
- `ChennaiTrajectoryData3.00-3.15PM.xlsx`

Together they contain **112,659 source observations**: 57,494 in the first recording
and 55,165 in the second. Workbook vehicle IDs restart between periods, so the loader
creates `vehicle_key = period_id + ':' + Vehicle Number`; a repeated number is never
assumed to identify the same vehicle across workbooks. The two period-specific keys
represent 3,005 trajectories.

The model loader normalizes the `Length` and `Width` headers in the second workbook to
the first workbook's `Length (m)` and `Width (m)` names, validates the schema, adds
period-local timestamps in `Asia/Kolkata`, and sorts by period, vehicle, and relative
time. Within-vehicle consecutive intervals were all 0.5 seconds in the inspected
workbooks (109,654 intervals; minimum, median, mean, 95th percentile, and maximum all
0.5 seconds).

The geographic coverage is the approximately 245 m northbound section at Maraimalai
Adigalar Bridge, Saidapet, Chennai described by the [source research paper](https://toledo.net.technion.ac.il/files/2016/01/TRR_KanagarajEtAl_15.pdf).
The [Technion dataset page](https://toledo.net.technion.ac.il/mixed-traffic-trajectory-data/)
and [data description](https://toledo.net.technion.ac.il/files/2014/10/TrajectoryDataDescription.pdf)
request citation of Kanagaraj, V., Asaithambi, G., Toledo, T., & Lee, T.-C. (2015),
“Trajectory data and flow characteristics of mixed traffic,” *Transportation Research
Record* 2491, 1–11. The page and guide do not state an explicit data licence; confirm
reuse and redistribution terms with the authors. The source workbooks are not
modified by training.

## Preprocessing and target

Rows are grouped by the period-specific vehicle key and ordered by relative time.
Speed/acceleration lags are shifted only within those groups. A target never crosses
a vehicle or workbook boundary.

The target is `Long Speed (m/sec)` at the next recorded observation **after feature
availability**. The paper documents a centered locally weighted regression smoother
with `N = 7` observations before and after each point to derive smoothed position,
speed, and acceleration. Therefore, the measurements centered at row *i* are not
available until row *i+7*. The experiment aligns feature availability to that seventh
later same-vehicle observation and assigns the target to row *i+8*, the next recorded
observation. The resulting target horizon after feature availability is 0.5 seconds
(min/median/mean/p95/max: 0.5 seconds). This accounts for the smoother's look-ahead
instead of pretending a centered-smoothed value is available at its center timestamp.

Inputs are the requested past-state fields centered at row *i*: current speed,
previous speed, speed two observations earlier, current and previous longitudinal
acceleration, current longitudinal position, vehicle type, length, width, relative
time, and elapsed time since the previous observation. These are not route or weather
features. No workbook row after the feature-availability observation is used as an
input. The target itself is a later label, as required for supervised learning.

Rows without a target/availability interval, with a non-positive interval, invalid
current speed, or a manual-correction flag (`Flag != 0`) on the feature-center or
target observation are excluded. The source has 112,659 rows; **83,336 supervised
examples were retained** and 29,323 unique examples excluded. Exclusion category
counts overlap: the missing-target/interval count is 24,040 and the current/target
correction-flag count is 29,323. Missing lag values are imputed from training rows
only. Vehicle type is most-frequent imputed then one-hot encoded. Numeric columns are
median-imputed. There is no scaling or feature selection that uses held-out data.

## Models and validation

The comparison includes:

1. **Persistence baseline:** predict the target using the latest available observed
   speed, `current_speed_mps`.
2. **Linear Regression.**
3. **Random Forest Regressor:** 200 trees, `min_samples_leaf=2`, `max_features=1.0`,
   `random_state=42`.

Rows are split by the target's recorded timestamp, not randomly. The latest 20% of
distinct source observation timestamps is the final test period. The remaining earlier
examples are divided chronologically again: the final 20% of that earlier portion is
used only to select between Linear Regression and Random Forest by RMSE (MAE breaks a
tie). Imputers and encoders are fit only on their corresponding training partition.
The final comparison metrics below are measured on the same untouched chronological
test rows.

| Model | MAE (m/s) | RMSE (m/s) | R² | MAE (km/h) | RMSE (km/h) |
|---|---:|---:|---:|---:|---:|
| Persistence baseline | 0.950707 | 1.287863 | -0.032936 | 3.422546 | 4.636308 |
| Linear Regression | **0.694406** | **0.951057** | **0.436690** | **2.499863** | **3.423807** |
| Random Forest | 0.695146 | 0.952109 | 0.435443 | 2.502527 | 3.427594 |

Linear Regression was selected using only the inner chronological validation window.
It slightly outperformed Random Forest on the final test set as well. Both ML models
beat the persistence baseline on test MAE and RMSE; the persistence baseline has a
negative R² on this later interval. This is evidence for this split and dataset only,
not a general performance guarantee.

**Final split boundaries (Asia/Kolkata):** source timeline 2014-02-13 14:45:03 through
15:15:08.5; test boundary 15:09:07.5. Training labels span 14:45:07 through 15:09:07
(67,094 rows); test labels span 15:09:07.5 through 15:15:08.5 (16,242 rows). The
latest training feature availability is 15:09:06.5 and the earliest test feature
availability is 15:09:07, so the training inputs do not cross into the held-out label
period. The inner validation cutoff is 15:04:20.

## Artifacts and reproduction

The selected fitted preprocessing/model pipeline is saved with joblib at
`models/ml_traffic/chennai_vehicle_speed_pipeline.joblib`. Its schema, feature names,
target, dataset source/scope, processing caveat, boundaries, metrics, parameters, and
runtime versions are in `models/ml_traffic/metadata.json`. The artifact was trained
with Python 3.13.15, scikit-learn 1.9.1, joblib 1.6.0, pandas 3.0.6, and NumPy 2.5.4.

From the project directory, run:

```powershell
.venv\Scripts\python.exe -m lifepilot.ml_traffic.training
.venv\Scripts\python.exe -m pytest -q tests\test_ml_traffic.py
```

`lifepilot.ml_traffic.prediction.load_speed_model()` loads the saved pipeline and
rejects a feature-schema mismatch. `predict_next_speed()` validates required inputs
and returns m/s and km/h. This prediction helper is not wired into the Streamlit UI.

## Limitations

- Only one road section, direction, date, and short afternoon period are represented.
- The study's vehicle trajectory smoothing uses future observations. This experiment
  explicitly delays feature availability to the seventh later observation and predicts
  the next record after that; it is not a zero-latency prediction at the center time.
- The reported holdout is a later slice of the same session, not an independent day,
  road, or season. Generalization cannot be established from this split.
- The dataset contains no weather fields. No Chennai weather API values are joined to
  this historical traffic sample.
- These metrics do not predict traffic volume, congestion labels, route duration, or
  arrival feasibility. Do not use them to modify TomTom estimates or replan routes.
- The provider's page and guide do not identify a data licence. Confirm reuse terms
  before redistributing the workbooks or artifacts.
