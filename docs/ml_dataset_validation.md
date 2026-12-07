# Technion Chennai Mixed-Traffic Dataset Validation

**Inspection date:** 2026-11-06
**Scope:** Read-only inspection of the two source workbooks. No model was trained and no synthetic observations were created.

## Source files and method

The academic [download page](https://toledo.net.technion.ac.il/mixed-traffic-trajectory-data/) links these files:

- `ChennaiTrajectoryData2.45-3.00PM.xlsx` — 2:45–3:00 PM
- `ChennaiTrajectoryData3.00-3.15PM.xlsx` — 3:00–3:15 PM

Both files are present under `data/raw/technion/`. The page text calls them CSV files, but the actual links and files are `.xlsx` workbooks. Each workbook contains one worksheet named `Sheet1`.

`openpyxl` 3.1.5 was installed in the project virtual environment, with its required `et-xmlfile` 2.0.0 dependency. The initial package-index request failed because the terminal could not resolve `pypi.org`; a later approved retry succeeded. Existing versions were preserved: pandas 3.0.6 and NumPy 2.5.4. Both workbooks were read using `pandas.read_excel(..., engine="openpyxl")`.

## Workbook shape, schema, and quality

| Workbook period | Rows | Columns | Unique vehicle IDs | ID range | Missing cells | Exact duplicate rows | Duplicate `(Vehicle Number, Time (sec))` pairs |
|---|---:|---:|---:|---|---:|---:|---:|
| 2:45–3:00 PM | 57,494 | 12 | 1,514 | 1–1,514 | 0 | 0 | 0 |
| 3:00–3:15 PM | 55,165 | 12 | 1,491 | 1–1,491 | 0 | 0 | 0 |
| **Combined in memory** | **112,659** | **12** | — | — | **0** | **0** | — |

Exact source headers are below. The second workbook calls the two dimensions `Length` and `Width`, while the first says `Length (m)` and `Width (m)`. The data guide defines both as metres, so those two second-workbook headers were normalized to the explicit metre names for compatibility. No observations or source workbooks were changed.

| Field (normalized name) | 2:45–3:00 PM dtype | 3:00–3:15 PM dtype |
|---|---|---|
| `Vehicle Number` | int64 | int64 |
| `Vehicle Type` | int64 | int64 |
| `Time (sec)` | float64 | float64 |
| `Length (m)` | float64 | float64 |
| `Width (m)` | float64 | float64 |
| `Long Distance (m)` | float64 | float64 |
| `Long Speed (m/sec)` | float64 | float64 |
| `Long Acc (m/sec2)` | float64 | float64 |
| `Lat Distance (m)` | float64 | float64 |
| `Lat Speed (m/sec)` | float64 | float64 |
| `Lat Acc (m/sec2)` | float64 | float64 |
| `Flag` | int64 | int64 |

The source documentation defines vehicle classes as 1 motorcycle, 2 car, 3 bus, 4 truck, 5 light commercial vehicle, and 6 auto-rickshaw. All six codes occur in both files. `Flag=0` denotes no manual correction; values 1–7 denote corrected overlap records. Counts by flag were 55,042/1,701/513/77/33/49/50/29 for flags 0–7 in the first period and 53,419/980/479/35/42/100/101/9 in the second.

## Repeated observations and time

| Period | Relative `Time (sec)` range | Observations per vehicle: min / median / mean / max |
|---|---|---|
| 2:45–3:00 PM | 3.0–901.5 seconds | 18 / 37 / 37.975 / 81 |
| 3:00–3:15 PM | 2.0–908.5 seconds | 9 / 36 / 36.999 / 90 |

Within each workbook, the observed time differences are 0.5 seconds (some vehicles are absent from a particular frame, so differences can be larger). The data guide says time resets to zero for each recording; vehicle numbers are not matched between files. The numeric IDs overlap heavily (all 1,491 IDs from the second period are also numbers in the first), but this is **not evidence of vehicle continuity**. Treat identifiers as `(period, Vehicle Number)` and never join the same numeric ID across the periods as one vehicle.

The periods can be combined after normalizing the dimension headers and adding a period identifier. For chronological sorting, the documented recording starts were anchored to 2014-02-13 14:45 and 15:00 respectively, then the relative seconds were added. This yields 112,659 chronologically sorted rows from 14:45:03 through 15:15:08.5 local time. The latest relative times extend 1.5 seconds and 8.5 seconds beyond the nominal ends of the respective 15-minute windows; preserve and flag this when defining cutoffs rather than silently clipping rows.

## Observed speed and acceleration distributions

Values are in the workbook units. The table reports mean, standard deviation, minimum, median, and maximum.

| Period | Measure | Mean | Std. dev. | Min | Median | Max |
|---|---|---:|---:|---:|---:|---:|
| 2:45–3:00 | Longitudinal speed (m/s) | 5.9032 | 1.4695 | 0.0152 | 5.8361 | 15.2231 |
| 2:45–3:00 | Longitudinal acceleration (m/s²) | 0.0283 | 1.1382 | -4.4941 | -0.0166 | 4.7340 |
| 2:45–3:00 | Lateral speed (m/s) | -0.0019 | 0.1450 | -1.4577 | 0.0000 | 1.0098 |
| 2:45–3:00 | Lateral acceleration (m/s²) | 0.0077 | 0.1342 | -0.6388 | 0.0065 | 0.6482 |
| 3:00–3:15 | Longitudinal speed (m/s) | 5.8382 | 1.3304 | -0.0000 | 5.7801 | 13.9632 |
| 3:00–3:15 | Longitudinal acceleration (m/s²) | 0.0167 | 0.9180 | -4.3667 | -0.0254 | 4.2539 |
| 3:00–3:15 | Lateral speed (m/s) | 0.0034 | 0.1424 | -1.0672 | 0.0019 | 1.2147 |
| 3:00–3:15 | Lateral acceleration (m/s²) | 0.0090 | 0.1161 | -0.6518 | 0.0066 | 0.6388 |

Repeated within-period vehicle observations make **short-horizon vehicle-speed modelling feasible to investigate**. A defensible first target is the next observation's `Long Speed (m/sec)`, using only prior observations for the same period-specific vehicle and a chronological holdout. Avoid random row splitting, which would leak near-adjacent observations. The available sample is only about 30 minutes from one Chennai road location on one date, so model results would not justify day-ahead, city-wide, seasonal, or route-level prediction claims.

## Derived traffic measures and recommended target

- **Traffic flow estimation:** possible as a derived target by counting distinct trajectories that cross a fixed longitudinal position per fixed time interval, optionally by vehicle class. Define the virtual detector position, interval, direction, and handling of missing/flagged observations before computing it. It is not a supplied flow column.
- **Congestion classification:** possible only as a derived proxy (for example, pre-declared speed bands or a speed/flow rule). The dataset supplies no ground-truth congestion labels. Report thresholds and call them derived labels, not observed classes.
- **Recommended MSc target:** short-horizon **longitudinal vehicle speed prediction** at the next recorded time step. Speed is measured directly; flow requires a documented aggregation and congestion labels require an additional definition. The scope and single-session limitation must be explicit.

The position fields are longitudinal and lateral distances in metres, not per-row latitude/longitude. The research describes the data as Chennai mixed traffic; it does not provide city-wide coverage.

## Attribution and licence

The data guide requests this citation: Kanagaraj, V., Asaithambi, G., Toledo, T., & Lee, T.-C. (2015), “Trajectory data and flow characteristics of mixed traffic,” *Transportation Research Record* 2491, pp. 1–11. The download page and guide do not state an explicit data licence. The data are downloadable, but redistribution and reuse terms beyond the requested research citation remain unverified; confirm with the authors before redistributing the files.

Sources: [academic dataset page](https://toledo.net.technion.ac.il/mixed-traffic-trajectory-data/) · [data description PDF](https://toledo.net.technion.ac.il/files/2014/10/TrajectoryDataDescription.pdf)
