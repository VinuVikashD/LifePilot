# LifePilot project methodology

## Planning and monitoring

Saved task schedules use a deterministic shared daily-capacity allocator. It orders
active goals by deadline and priority, excludes completed tasks, places incomplete
work backward from saved deadlines, and preserves entered task durations. Route
monitoring compares successful provider estimates with configurable thresholds. It is
a rule-based change detector; the Chennai vehicle-speed model documented in
[`ml_traffic_model.md`](ml_traffic_model.md) is a separate research experiment and
does not supply TomTom route-duration predictions.

Appointment date/time extraction and travel planning operate on user-provided text and
confirmed form inputs. They do not synchronize with Google Calendar or another calendar
service.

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

The Route Monitoring panel reports the metadata's chronological held-out metrics and
shows the Linear Regression, persistence, and Random Forest comparison. Model selection
uses an earlier inner chronological validation window, separate from the final test
period. No retraining occurs while rendering the dashboard. The risk engine can display
a validated vehicle-level speed result when a compatible observation record is supplied;
the application currently has no such live observation feed, so it reports prediction
unavailable. TomTom route estimates, Open-Meteo weather risk, and rule-based appointment
feasibility remain distinct evidence categories. No vehicle-speed result is converted
into route minutes or used to override deadlines or confirmed plans.

The earlier Porto Taxi dataset was a candidate considered before the validated
Technion workbooks were available. It is not used for training this model. No
synthetic training rows are created. The model contributes no live result until
compatible vehicle-level inputs are connected; it does not supply TomTom route-duration
estimates or automatically replan.
