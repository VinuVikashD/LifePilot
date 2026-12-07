from datetime import date, datetime, time, timedelta
from dataclasses import replace
from zoneinfo import ZoneInfo

from lifepilot.future_travel import (
    FutureTravelAssessment,
    FutureTravelService,
    future_travel_notification,
    parse_future_appointment,
    _risk_for_forecasts,
)
from lifepilot.routing.base import GeocodedLocation, RouteRecommendation
from lifepilot.routing.job_store import SQLiteMonitoringJobStore
from lifepilot.routing.monitoring import TrafficCheckResult, TrafficMonitoringThresholds
from lifepilot.routing.worker import run_due_jobs
from lifepilot.routing.scheduler import InAppMonitoringScheduler
from lifepilot.travel import TravelRouteRequest
from lifepilot.weather import HourlyWeatherForecast


ZONE = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 6, 8, 0, tzinfo=ZONE)
ORIGIN = GeocodedLocation(
    formatted_address="Private start", latitude=13.01, longitude=80.25,
    user_confirmed=True,
)
DESTINATION = GeocodedLocation(
    formatted_address="Private destination", latitude=13.05, longitude=80.20,
    user_confirmed=True,
)


def _request():
    return TravelRouteRequest(
        origin="Private start",
        destination="Private destination",
        requested_date=date(2026, 11, 7),
        requested_time=time(9, 0),
        time_kind="arrival",
        transport_mode="driving",
        timezone="Asia/Kolkata",
    )


def _route(minutes):
    return RouteRecommendation(
        summary="Provider route",
        estimated_duration_minutes=minutes,
        distance_kilometers=18.0,
        provider_name="Mock TomTom",
        resolved_origin="Confirmed start",
        resolved_destination="Confirmed destination",
    )


class RouteMock:
    def __init__(self, durations):
        self.durations = list(durations)
        self.requests = []

    def get_route(self, request, *, origin, destination):
        self.requests.append(request)
        return _route(self.durations.pop(0))


class WeatherMock:
    def __init__(self, probability):
        self.probability = probability
        self.requests = []

    def get_hourly_forecast(self, **kwargs):
        self.requests.append(kwargs)
        return HourlyWeatherForecast(
            forecast_time=datetime.combine(
                kwargs["requested_date"], kwargs["requested_time"].replace(minute=0),
                tzinfo=ZONE,
            ),
            temperature_c=24.0,
            precipitation_probability_percent=self.probability,
            weather_code=61 if self.probability >= 40 else 2,
            precipitation_mm=0.5 if self.probability >= 40 else 0.0,
            cloud_cover_percent=75,
        )


def test_appointment_parser_extracts_date_time_and_destination_in_local_timezone():
    intent = parse_future_appointment(
        "I have an interview tomorrow at 9 AM at TCS Chennai.",
        today=date(2026, 11, 6),
    )
    assert intent.detected
    assert intent.requested_date == date(2026, 11, 7)
    assert intent.requested_time == time(9, 0)
    assert intent.destination == "TCS Chennai"


def test_appointment_parser_does_not_invent_missing_details():
    intent = parse_future_appointment("I have an interview at TCS Chennai", today=date(2026, 11, 6))
    assert intent.detected
    assert intent.requested_date is None
    assert intent.requested_time is None
    assert intent.destination == "TCS Chennai"


def test_appointment_parser_accepts_explicit_indian_date_and_24_hour_time():
    intent = parse_future_appointment(
        "My interview at TCS Chennai is on 7 November 2026 at 09:30",
        today=date(2026, 11, 6),
    )
    assert intent.requested_date == date(2026, 11, 7)
    assert intent.requested_time == time(9, 30)
    assert intent.destination == "TCS Chennai"


def test_streamlit_route_monitoring_exposes_future_appointment_flow_and_explicit_opt_in():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    assert "appointment_intent = parse_future_appointment(goal_text)" in app_source
    assert "route_form_requested = travel_intent.is_navigation_goal or appointment_intent.detected" in app_source
    assert "selected_page == PAGE_ROUTE_MONITORING\n    and route_form_requested" in app_source
    assert "FutureTravelService(" in app_source
    assert "_render_future_travel_assessment" in app_source
    assert "I explicitly opt in to automatic future appointment checks and alerts." in app_source
    assert 'job_kind=(\n                        "future_appointment"' in app_source
    assert "appointment_check_interval = (" in app_source
    assert "check_interval_seconds=appointment_check_interval" in app_source
    assert "notifications_enabled=notification_consent" in app_source
    assert "appointment_intent.detected and travel_date is None" in app_source
    assert '"Mark appointment complete"' in app_source
    assert "store.mark_job_completed(job.job_id)" in app_source


def test_future_analysis_uses_arrival_then_future_departure_route_and_hourly_forecasts():
    route_provider = RouteMock([45, 40])
    weather_provider = WeatherMock(55)
    route, assessment = FutureTravelService(
        weather_provider,
        now=lambda: NOW,
        safety_buffer_minutes=20,
        rain_risk_percent=40,
    ).analyze(
        _request(), origin=ORIGIN, destination=DESTINATION,
        routing_provider=route_provider,
    )
    assert [request.time_kind for request in route_provider.requests] == ["arrival", "departure"]
    assert route_provider.requests[0].timezone == "Asia/Kolkata"
    assert route_provider.requests[1].requested_date == date(2026, 11, 7)
    assert route_provider.requests[1].requested_time == time(7, 55)
    assert route.estimated_duration_minutes == 40
    assert len(weather_provider.requests) == 2
    assert {item["timezone_name"] for item in weather_provider.requests} == {"Asia/Kolkata"}
    assert assessment.recommended_departure_at == datetime(2026, 11, 7, 8, 0, tzinfo=ZONE)
    assert assessment.weather_risk == "moderate"
    assert assessment.departure_is_feasible
    assert "traffic volume" not in assessment.weather_summary.casefold()


def test_weather_risk_uses_wind_visibility_and_configurable_precipitation_cutoffs():
    base = HourlyWeatherForecast(
        forecast_time=NOW, temperature_c=25,
        precipitation_probability_percent=5, weather_code=0,
        precipitation_mm=0.0, wind_speed_kmh=45, visibility_m=2500,
    )
    risk, evidence = _risk_for_forecasts(
        None, base, rain_risk_percent=40, wind_risk_kmh=40,
        visibility_risk_meters=3000,
    )
    assert risk == "moderate"
    assert "wind reaches 45" in evidence
    assert "visibility falls to 2500" in evidence

    severe = replace(base, wind_speed_kmh=65, visibility_m=900)
    risk, _ = _risk_for_forecasts(
        None, severe, rain_risk_percent=40, wind_risk_kmh=40,
        visibility_risk_meters=3000,
    )
    assert risk == "high"


def test_future_weather_risk_is_unavailable_when_forecasts_fail():
    class UnavailableWeather:
        def get_hourly_forecast(self, **kwargs):
            raise RuntimeError("network issue")

    route_provider = RouteMock([45, 40])
    _, assessment = FutureTravelService(
        UnavailableWeather(), now=lambda: NOW
    ).analyze(
        _request(), origin=ORIGIN, destination=DESTINATION,
        routing_provider=route_provider,
    )
    assert assessment.weather_risk == "unavailable"
    assert "unavailable" in assessment.weather_summary.casefold()


def test_duration_and_buffer_can_make_appointment_departure_infeasible():
    request = _request().model_copy(update={
        "requested_date": date(2026, 11, 6),
        "requested_time": time(8, 30),
    })
    _, assessment = FutureTravelService(
        WeatherMock(10), now=lambda: NOW, safety_buffer_minutes=20
    ).analyze(
        request, origin=ORIGIN, destination=DESTINATION,
        routing_provider=RouteMock([60, 60]),
    )
    assert not assessment.departure_is_feasible
    assert "no future departure time" in assessment.recommendation


def test_short_lead_time_does_not_request_a_past_departure_route():
    request = _request().model_copy(update={
        "requested_date": date(2026, 11, 6),
        "requested_time": time(8, 30),
    })
    provider = RouteMock([60])
    route, assessment = FutureTravelService(
        WeatherMock(10), now=lambda: NOW, safety_buffer_minutes=20
    ).analyze(
        request, origin=ORIGIN, destination=DESTINATION, routing_provider=provider
    )
    assert len(provider.requests) == 1
    assert provider.requests[0].time_kind == "arrival"
    assert route.estimated_duration_minutes == 60
    assert not assessment.future_departure_route_available
    assert not assessment.departure_is_feasible


def test_assessment_persists_with_opted_in_appointment_monitoring_job(tmp_path):
    route = _route(40)
    assessment = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Forecast details from providers.",
        recommendation="Leave around 8 AM.",
    )
    store = SQLiteMonitoringJobStore(tmp_path / "monitor.sqlite3")
    job = store.create_job(
        opted_in=True,
        origin_confirmed=True,
        destination_confirmed=True,
        request=_request(),
        origin=ORIGIN,
        destination=DESTINATION,
        initial_recommendation=route,
        initial_future_assessment=assessment,
        job_kind="future_appointment",
        trip_key="future-test-trip",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        next_check_at=NOW + timedelta(minutes=15),
        check_interval_seconds=900,
        now=NOW,
    )
    reloaded = SQLiteMonitoringJobStore(tmp_path / "monitor.sqlite3").get_job(job.job_id)
    assert reloaded is not None
    assert reloaded.job_kind == "future_appointment"
    assert reloaded.latest_future_assessment == assessment
    assert reloaded.request.requested_date == date(2026, 11, 7)
    assert reloaded.destination.latitude == DESTINATION.latitude
    duplicate = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=route, initial_future_assessment=assessment,
        job_kind="future_appointment", trip_key="future-test-trip",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        now=NOW + timedelta(minutes=1),
    )
    assert duplicate.job_id == job.job_id


def test_completed_appointment_job_is_no_longer_claimable(tmp_path):
    assessment = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Dry forecast.",
        recommendation="Leave around 8 AM.",
    )
    store = SQLiteMonitoringJobStore(tmp_path / "completed.sqlite3")
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=_route(40), initial_future_assessment=assessment,
        job_kind="future_appointment", trip_key="completed-trip",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE), next_check_at=NOW,
        now=NOW,
    )
    assert store.mark_job_completed(job.job_id, now=NOW + timedelta(minutes=1))
    assert store.get_job(job.job_id).status == "completed"
    assert store.claim_due_jobs(now=NOW + timedelta(hours=1)) == []


def test_worker_success_persists_latest_and_previous_future_assessment(tmp_path):
    initial = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Dry forecast.",
        recommendation="Leave around 8 AM.",
    )
    updated = initial.model_copy(update={
        "checked_at": NOW + timedelta(minutes=15),
        "weather_risk": "moderate",
    })
    store = SQLiteMonitoringJobStore(tmp_path / "record-success.sqlite3")
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=_route(40), initial_future_assessment=initial,
        job_kind="future_appointment", trip_key="record-success",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE), next_check_at=NOW,
        now=NOW,
    )
    (claimed_job, token), = store.claim_due_jobs(now=NOW)
    result = TrafficCheckResult(
        status="suitable", message="Updated estimate.", checked_at=updated.checked_at,
        previous_recommendation=_route(40), refreshed_recommendation=_route(45),
        arrival_feasible=True, previous_duration_minutes=40,
        latest_duration_minutes=45,
    )
    assert store.record_success(
        claimed_job.job_id, token, result=result,
        next_check_at=NOW + timedelta(minutes=15), future_assessment=updated,
    )
    reloaded = store.get_job(job.job_id)
    assert reloaded.previous_future_assessment == initial
    assert reloaded.latest_future_assessment == updated


def test_future_assessment_alert_requires_worsening_and_is_deduplicable(tmp_path):
    previous = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Dry forecast.",
        recommendation="Leave at 8 AM.",
    )
    same = previous.model_copy(update={"checked_at": NOW + timedelta(minutes=15)})
    changed = previous.model_copy(update={
        "checked_at": NOW + timedelta(minutes=15),
        "weather_risk": "high",
        "recommended_departure_at": datetime(2026, 11, 7, 7, 40, tzinfo=ZONE),
    })
    assert future_travel_notification(previous, same) is None
    event = future_travel_notification(previous, changed)
    assert event is not None
    assert "Private" not in event.message
    assert future_travel_notification(changed, changed.model_copy(update={"checked_at": NOW + timedelta(hours=1)})) is None
    restored = previous.model_copy(update={"weather_risk": "unavailable"})
    dry_after_unknown = previous.model_copy(update={"weather_risk": "low"})
    assert future_travel_notification(restored, dry_after_unknown) is None

    store = SQLiteMonitoringJobStore(tmp_path / "notify.sqlite3")
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=_route(40), initial_future_assessment=previous,
        job_kind="future_appointment", trip_key="notification-dedup",
        notifications_enabled=True,
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE), now=NOW,
    )
    assert store.notification_permitted(job.job_id, event.signature, now=NOW, cooldown_minutes=30)
    assert store.record_notification_sent(job.job_id, event.signature, now=NOW)
    assert not store.notification_permitted(
        job.job_id, event.signature, now=NOW + timedelta(minutes=15), cooldown_minutes=30
    )


def test_worker_refreshes_appointment_route_and_sends_opted_in_alert_once(tmp_path, caplog):
    assessment = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Dry forecast.",
        recommendation="Leave around 8 AM.",
    )
    store = SQLiteMonitoringJobStore(tmp_path / "worker.sqlite3")
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=_route(40), initial_future_assessment=assessment,
        job_kind="future_appointment", trip_key="worker-appointment",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE), next_check_at=NOW,
        check_interval_seconds=900, notifications_enabled=True, now=NOW,
    )

    class Notifier:
        def __init__(self):
            self.events = []

        def send(self, event):
            self.events.append(event)

    notifier = Notifier()
    summary = run_due_jobs(
        store,
        RouteMock([60]),
        now=lambda: NOW,
        notifier=notifier,
        weather_provider=WeatherMock(85),
        future_safety_buffer_minutes=20,
        future_departure_alert_minutes=10,
    )
    saved = store.get_job(job.job_id)
    assert summary.succeeded == 1, (saved.error_category, caplog.text)
    assert summary.notifications_submitted == 1
    assert len(notifier.events) == 1
    assert saved.latest_future_assessment.weather_risk == "high"
    assert saved.previous_future_assessment == assessment


def test_worker_keeps_appointment_estimate_on_route_failure(tmp_path):
    assessment = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Dry forecast.",
        recommendation="Leave around 8 AM.",
    )
    store = SQLiteMonitoringJobStore(tmp_path / "failure.sqlite3")
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=_route(40), initial_future_assessment=assessment,
        job_kind="future_appointment", trip_key="failure-trip",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE), next_check_at=NOW,
        now=NOW,
    )

    class BrokenRoute:
        def get_route(self, *args, **kwargs):
            raise RuntimeError("private request details")

    summary = run_due_jobs(store, BrokenRoute(), now=lambda: NOW, weather_provider=WeatherMock(10))
    saved = store.get_job(job.job_id)
    assert summary.failed == 1
    assert saved.last_successful_route == _route(40)
    assert saved.latest_future_assessment == assessment
    assert saved.error_category == "provider_error"


def test_appointment_monitoring_can_run_without_notification_consent(tmp_path):
    assessment = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Dry forecast.",
        recommendation="Leave around 8 AM.",
    )
    store = SQLiteMonitoringJobStore(tmp_path / "no-notify.sqlite3")
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=_route(40), initial_future_assessment=assessment,
        job_kind="future_appointment", trip_key="without-toast-consent",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE), next_check_at=NOW,
        now=NOW,
    )

    class Notifier:
        def send(self, event):
            raise AssertionError("notifications must remain disabled")

    summary = run_due_jobs(
        store,
        RouteMock([60]),
        now=lambda: NOW,
        notifier=Notifier(),
        weather_provider=WeatherMock(85),
    )
    assert summary.succeeded == 1
    assert summary.notifications_submitted == 0
    assert store.get_job(job.job_id).latest_future_assessment.weather_risk == "high"


def test_in_app_scheduler_runs_persisted_future_appointment_job(tmp_path):
    assessment = FutureTravelAssessment(
        appointment_at=datetime(2026, 11, 7, 9, tzinfo=ZONE),
        checked_at=NOW,
        estimated_duration_minutes=40,
        recommended_departure_at=datetime(2026, 11, 7, 8, tzinfo=ZONE),
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="Dry forecast.",
        recommendation="Leave around 8 AM.",
    )
    store = SQLiteMonitoringJobStore(tmp_path / "scheduler.sqlite3")
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=_request(), origin=ORIGIN, destination=DESTINATION,
        initial_recommendation=_route(40), initial_future_assessment=assessment,
        job_kind="future_appointment", trip_key="scheduler-trip",
        cutoff_at=datetime(2026, 11, 7, 9, tzinfo=ZONE), next_check_at=NOW,
        check_interval_seconds=900, now=NOW,
    )
    settings = type("Settings", (), {
        "tomtom_api_key": "configured",
        "traffic_notification_cooldown_minutes": 30,
        "future_travel_safety_buffer_minutes": 20,
        "future_travel_rain_risk_percent": 40,
        "future_travel_departure_alert_minutes": 10,
    })()
    scheduler = InAppMonitoringScheduler(
        store,
        settings_loader=lambda: settings,
        provider_factory=lambda: RouteMock([60]),
        weather_provider_factory=lambda: WeatherMock(85),
        notifier_factory=lambda: None,
        clock=lambda: NOW,
    )
    summary = scheduler.run_once()
    assert summary.succeeded == 1
    assert store.get_job(job.job_id).latest_future_assessment.estimated_duration_minutes == 60
