# LifePilot project methodology

## Planning and monitoring

Saved task schedules use a deterministic shared daily-capacity allocator. It orders
active goals by deadline and priority, excludes completed tasks, places incomplete
work backward from saved deadlines, and preserves entered task durations. Route
monitoring compares successful provider estimates with configurable thresholds. It is
a rule-based change detector; the Chennai vehicle-speed model documented in
[`ml_traffic_model.md`](ml_traffic_model.md) is a separate research experiment and
does not supply TomTom route-duration predictions.

## Chennai vehicle-speed experiment

The project now trains and evaluates a real-data short-horizon model from the two
Technion Chennai mixed-traffic trajectory workbooks. It predicts a vehicle's next
recorded longitudinal speed after the source's centered measurement-smoothing window
has become available. The model is scoped to the 30-minute February 13, 2014 sample
from one approximately 245 m northbound road section in Saidapet, Chennai. It is not
a city-wide, route-level, or day-ahead traffic model.

The reported comparison uses a chronological held-out period and selects between
Linear Regression and Random Forest using a separate chronological validation slice.
The saved pipeline and full metrics are in `models/ml_traffic/`; exact data handling,
results, attribution, and limitations are recorded in
[`ml_traffic_model.md`](ml_traffic_model.md).

The earlier Porto Taxi dataset was a candidate considered before the validated
Technion workbooks were available. It is not used for training this model. No
synthetic training rows are created, and the model is not connected to the route
monitoring or replanning workflow.
