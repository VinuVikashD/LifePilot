from datetime import date, time
import re

import pytest

from lifepilot.goal_understanding import understand_goal
from lifepilot.planning import create_plan
from lifepilot.routing import get_routing_provider
from lifepilot.travel import (
    TravelRouteRequest,
    missing_travel_details,
    parse_travel_intent,
)


_REPRODUCIBLE_GOAL = "Please arrange a trip to Vadapalani for 3:00 PM"


def test_reproducible_arrange_trip_goal_is_classified_and_extracted():
    intent = parse_travel_intent(_REPRODUCIBLE_GOAL)
    understanding = understand_goal(_REPRODUCIBLE_GOAL)

    assert intent.is_navigation_goal
    assert intent.destination == "Vadapalani"
    assert intent.requested_time == time(15, 0)
    assert intent.time_kind == "arrival"
    assert understanding.category == "travel"


def test_missing_origin_ui_gate_precedes_generic_planning_flow():
    # Streamlit AppTest hangs under the current Windows sandbox, so inspect the
    # actual entry-point wiring while exercising the gate itself below.
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    travel_branch = app_source.index(
        "elif selected_page == PAGE_ROUTE_MONITORING and route_form_requested:"
    )
    generic_branch = app_source.index("else:\n        provider = DemoProvider()")

    assert '"Where are you starting from?"' in app_source
    assert "value=travel_intent.destination or appointment_intent.destination" in app_source
    assert "value=initial_time" in app_source
    assert '"Travel date"' in app_source
    assert "requested_date=travel_date" in app_source
    assert "hashlib.sha256(goal_text.encode(\"utf-8\"))" in app_source
    assert app_source.index("travel_intent = parse_travel_intent(goal_text)") < travel_branch
    assert travel_branch < generic_branch
    assert "st.warning(\"Please provide: \" + ", app_source
    assert "st.stop()" in app_source[travel_branch:generic_branch]

    missing = missing_travel_details(
        origin="",
        destination="Vadapalani",
        requested_time=time(15, 0),
        time_kind="arrival",
    )
    assert missing == ["starting location"]


def test_travel_ui_requires_location_confirmation_before_routing():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    confirmation_gate = app_source.index("if not locations_confirmed:")
    route_call = app_source.index("recommendation = routing_provider.get_route(")

    assert "Resolved starting location" in app_source
    assert "Resolved destination" in app_source
    assert "locality mismatch:" in app_source
    assert "TomTom could not verify this destination as entered" in app_source
    assert "disabled=not destination_matches_request" in app_source
    assert "cannot be routed" in app_source
    assert "I confirm these are the intended starting location and destination." in app_source
    assert "routing_provider.resolve_locations(route_request)" in app_source
    assert confirmation_gate < route_call
    assert "st.stop()" in app_source[confirmation_gate:route_call]


def test_gps_origin_text_destination_assigns_selected_candidate_after_confirmation():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    submit_flow = app_source[app_source.index("if plan_clicked:"):]
    gps_text_start = submit_flow.index(
        "if current_location_mode:\n                origin_candidate = location_from_coordinates(coordinates)"
    )
    map_branch = submit_flow.index("elif use_map_destination:", gps_text_start)
    gps_text_branch = submit_flow[gps_text_start:map_branch]
    confirmation_gate = gps_text_branch.index("if not locations_confirmed:")
    destination_assignment = gps_text_branch.index(
        'destination_candidate = GeocodedLocation.model_validate(\n'
        '                        travel_resolution["destination_candidates"]'
    )
    route_call = submit_flow.index("recommendation = routing_provider.get_route(")

    assert confirmation_gate < destination_assignment
    assert "selected_destination_index" in gps_text_branch[destination_assignment:]
    assert "destination_candidate.name_match is False" in gps_text_branch
    assert "destination_candidate.locality_match is False" in gps_text_branch
    assert submit_flow.index("st.stop()", confirmation_gate) < route_call
    assert destination_assignment < route_call


def test_route_results_are_presented_as_a_corresponding_provider_comparison():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )

    assert '"Route": "Primary route"' in app_source
    assert '"Estimated duration"' in app_source
    assert '"Distance"' in app_source
    assert '"TomTom traffic delay"' in app_source
    assert "st.table(route_rows)" in app_source
    assert "Each duration and " in app_source


def test_traffic_refresh_is_opt_in_and_user_triggered_without_background_loop():
    from pathlib import Path

    project = Path(__file__).resolve().parents[1]
    app_source = (project / "app.py").read_text(encoding="utf-8")
    monitor_source = (
        project / "lifepilot" / "routing" / "monitoring.py"
    ).read_text(encoding="utf-8")

    assert '"Allow me to refresh this confirmed route manually"' in app_source
    assert '"Refresh route estimates now"' in app_source
    assert "value=False" in app_source
    assert "_traffic_monitoring_service(provider).refresh(" in app_source
    assert "The last successful route is still shown" in app_source
    assert "while " not in monitor_source
    assert "confirmed endpoints and compare" in monitor_source
    assert '"Route remains suitable for the requested arrival time if you leave now."' in monitor_source
    assert '"Unable to refresh traffic data.' in monitor_source


def test_persistent_monitoring_ui_requires_consent_and_reuses_job_store_lifecycle():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )

    assert "def _monitoring_job_store()" in app_source
    assert "SQLiteMonitoringJobStore(default_monitoring_database_path())" in app_source
    assert "@st.cache_resource" in app_source
    assert '"I explicitly opt in to saving a persistent monitoring job for this trip."' in app_source
    assert '"Create persistent monitoring job"' in app_source
    assert "not persistent_consent" in app_source
    assert "or not cutoff_valid" in app_source
    assert "edited_trip_plan is None" in app_source
    assert "origin_confirmed=bool(monitor_origin_confirmed)" in app_source
    assert "destination_confirmed=bool(monitor_destination_confirmed)" in app_source
    assert "trip_key=route_monitor_key" in app_source
    assert "find_job_for_trip(" in app_source
    assert "store.pause_job(job.job_id)" in app_source
    assert "store.resume_job(job.job_id)" in app_source
    assert "store.cancel_job(job.job_id)" in app_source
    assert "cutoff cannot be after the trip" in app_source
    assert '"Also allow Windows desktop notifications for significant route changes."' in app_source
    assert 'notifications_enabled=notification_consent' in app_source
    assert "set_notifications_enabled(" in app_source
    assert "in-app scheduler" in app_source
    assert "_in_app_monitoring_scheduler()" in app_source
    # The established manual refresh remains available independently.
    assert '"Allow me to refresh this confirmed route manually"' in app_source
    assert '"Refresh route estimates now"' in app_source


def test_persistent_jobs_render_after_session_state_reset_without_location_details():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    helper = app_source.split("def _render_persistent_monitoring_jobs() -> None:", 1)[1].split(
        "\nst.set_page_config", 1
    )[0]

    # The database-backed list render happens on every rerun, before the route UI's
    # session-state guard, so clearing session state does not hide saved jobs.
    assert "_render_persistent_monitoring_jobs()" in app_source
    assert app_source.index("_render_persistent_monitoring_jobs()") < app_source.index(
        "if (\n    selected_page == PAGE_ROUTE_MONITORING"
    )
    assert "store.list_jobs(include_cancelled=False)" in helper
    assert 'job.status in ("active", "paused")' in helper
    assert 'Job status: {job.status.title()}' in helper
    assert 'f"Last check status: {last_status}"' in helper
    assert "@st.fragment(run_every=load_settings().monitoring_ui_refresh_seconds)" in app_source
    assert "default_monitoring_database_path()" in helper
    progress_renderer = app_source.split(
        "def _render_action_plan_progress(", 1
    )[1].split("\n@st.fragment", 1)[0]
    assert "store.get_completed_task_ids(job_id, plan_version_id)" in progress_renderer
    assert "store.set_task_completed(" in app_source
    assert "store.reset_plan_progress(job_id, plan_version_id)" in progress_renderer
    assert "get_route(" not in helper
    assert "refresh(" not in helper
    assert "store.pause_job(job.job_id)" in helper
    assert "store.resume_job(job.job_id)" in helper
    assert "store.cancel_job(job.job_id)" in helper
    assert re.search(r"\bjob\.origin\b", helper) is None
    assert re.search(r"\bjob\.destination\b", helper) is None
    assert "latitude" not in helper
    assert "longitude" not in helper


def test_persisted_plan_progress_ui_is_versioned_and_reset_requires_confirmation():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    renderer = app_source.split("def _render_action_plan_progress(", 1)[1].split(
        "\n@st.fragment", 1
    )[0]

    assert "store.get_completed_task_ids(job_id, plan_version_id)" in renderer
    assert "store.set_task_completed(" in app_source
    assert "task_completion_widget_key(job_id, plan_version_id, task_id)" in renderer
    assert "{summary.completed_count} of {summary.total_count} tasks completed" in renderer
    assert "st.progress(summary.progress_fraction)" in renderer
    assert 'f"Remaining estimated time: {summary.remaining_minutes} min"' in renderer
    assert 'st.button("Reset progress"' in renderer
    assert '"Confirm reset"' in renderer
    assert '"Keep progress"' in renderer
    assert 'active_version = job.active_plan_version or "original"' in app_source
    assert 'suggestion.suggestion_id,' in app_source


def test_in_app_scheduler_starts_once_and_ui_refresh_only_reads_persisted_state():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    assert "@st.cache_resource\ndef _in_app_monitoring_scheduler()" in app_source
    assert "interval_seconds=settings.monitoring_scheduler_interval_seconds" in app_source
    assert "_in_app_monitoring_scheduler()\n\nst.title(" in app_source
    renderer = app_source.split(
        "def _render_persistent_monitoring_jobs() -> None:", 1
    )[1].split("\nst.set_page_config", 1)[0]
    assert "store.list_jobs(" in renderer
    assert "get_route(" not in renderer
    assert "run_due_jobs(" not in renderer
    assert "Task Scheduler" not in app_source


def test_current_location_choice_is_manual_by_default_and_click_to_detect():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    component_source = (
        Path(__file__).resolve().parents[1] / "lifepilot" / "location_component.py"
    ).read_text(encoding="utf-8")

    assert '"How would you like to set your starting location?"' in app_source
    assert '["Use my current location", "Enter location manually"]' in app_source
    assert "index=1" in app_source
    assert '"Where are you starting from?"' in app_source
    assert 'id="detect-location"' in component_source
    assert "detectButton.onclick = () => {" in component_source
    assert component_source.index("detectButton.onclick = () => {") < component_source.index(
        "navigator.geolocation.getCurrentPosition("
    )
    assert 'setTriggerValue("route_request", coordinates)' in component_source
    assert 'setStateValue("coordinates"' not in component_source
    assert "sessionStorage" not in component_source
    assert "console.log" not in component_source
    assert "permission was denied" in component_source
    assert "timed out" in component_source
    assert "current location is unavailable" in component_source
    assert "TOMTOM_API_KEY" not in component_source


def test_gps_origin_is_saved_before_destination_geocoding_for_retry():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    save_origin = app_source.index(
        "st.session_state[current_location_state_key] = coordinates.model_dump()"
    )
    geocode_destination = app_source.index(
        "destination_candidates = routing_provider.resolve_destination("
    )

    assert save_origin < geocode_destination
    assert "Retain the explicitly confirmed GPS origin" in app_source


def test_browser_coordinates_are_validated_and_kept_as_exact_route_origin():
    from pydantic import ValidationError

    from lifepilot.routing.base import UserCoordinates, location_from_coordinates

    coordinates = UserCoordinates.model_validate(
        {"latitude": 13.082701234, "longitude": 80.270709876}
    )
    origin = location_from_coordinates(coordinates)

    assert origin.latitude == 13.082701234
    assert origin.longitude == 80.270709876
    assert origin.display_label == "Current location (13.082701, 80.270710)"
    try:
        UserCoordinates.model_validate({"latitude": 91, "longitude": 0})
    except ValidationError:
        pass
    else:
        raise AssertionError("Out-of-range browser coordinates must be rejected.")
    try:
        UserCoordinates.model_validate({"latitude": float("nan"), "longitude": 0})
    except ValidationError:
        pass
    else:
        raise AssertionError("Non-finite browser coordinates must be rejected.")
    try:
        UserCoordinates.model_validate({"latitude": 13, "longitude": "unknown"})
    except ValidationError:
        pass
    else:
        raise AssertionError("Malformed browser coordinates must be rejected.")


def test_map_destination_coordinates_require_valid_point_and_explicit_confirmation():
    from lifepilot.routing.base import location_from_map_coordinates

    with pytest.raises(ValueError, match="Select a destination point"):
        location_from_map_coordinates(None, confirmed=True)
    with pytest.raises(ValueError, match="invalid coordinates"):
        location_from_map_coordinates(
            {"latitude": 91, "longitude": 80}, confirmed=True
        )
    with pytest.raises(ValueError, match="Confirm the selected destination"):
        location_from_map_coordinates(
            {"latitude": 13.04, "longitude": 80.23}, confirmed=False
        )

    selected = location_from_map_coordinates(
        {"latitude": 13.041234, "longitude": 80.231234}, confirmed=True
    )
    assert selected.location_source == "map_pin"
    assert selected.user_confirmed is True
    assert selected.latitude == 13.041234
    assert selected.longitude == 80.231234
    assert "13.041234, 80.231234" in selected.display_label


def test_map_destination_ui_preserves_text_search_and_requires_confirmation():
    from pathlib import Path

    project = Path(__file__).resolve().parents[1]
    app_source = (project / "app.py").read_text(encoding="utf-8")
    component_source = (
        project / "lifepilot" / "destination_map_component.py"
    ).read_text(encoding="utf-8")

    assert '"TomTom text search", "Select on map"' in app_source
    assert '"I confirm this map point is the intended destination."' in app_source
    assert "location_from_map_coordinates(" in app_source
    assert "routing_provider.resolve_origin(route_request)" in app_source
    assert "destination_candidates = routing_provider.resolve_destination" in app_source
    assert "https://tile.openstreetmap.org/{z}/{x}/{y}.png" in component_source
    assert 'setTriggerValue("destination_point", point)' in component_source
    assert "TOMTOM_API_KEY" not in component_source


def test_destination_map_has_fixed_overflow_safe_layout_and_visibility_resize():
    from pathlib import Path

    component_source = (
        Path(__file__).resolve().parents[1]
        / "lifepilot"
        / "destination_map_component.py"
    ).read_text(encoding="utf-8")

    assert "height: 380px" in component_source
    assert "height=460" in component_source
    assert "max-width: 100%" in component_source
    assert "overflow: hidden" in component_source
    assert "link.onload = resolve" in component_source
    assert "new ResizeObserver(refreshMapSize)" in component_source
    assert "new IntersectionObserver" in component_source
    assert "map.invalidateSize({ pan: false" in component_source


def test_destination_map_uses_self_contained_default_leaflet_marker_assets():
    from pathlib import Path

    component_source = (
        Path(__file__).resolve().parents[1]
        / "lifepilot"
        / "destination_map_component.py"
    ).read_text(encoding="utf-8")

    assert "L.Icon.Default.mergeOptions({" in component_source
    assert "data:image/svg+xml;charset=UTF-8," in component_source
    assert "iconUrl: markerImage" in component_source
    assert "iconRetinaUrl: markerImage" in component_source
    assert "shadowUrl: null" in component_source
    assert "iconAnchor: [16, 42]" in component_source
    # Markers still use Leaflet's normal creation path, which picks up the
    # configured default icon for both clicked and preselected points.
    assert "L.marker(event.latlng).addTo(map)" in component_source
    assert "L.marker(point).addTo(map)" in component_source


def test_navigation_goal_extracts_destination_and_explicit_time():
    intent = parse_travel_intent("Find a route to Vadapalani at 3 PM.")

    assert intent.is_navigation_goal
    assert intent.destination == "Vadapalani"
    assert intent.requested_time == time(15, 0)
    # "At 3 PM" does not establish whether that is arrival or departure.
    assert intent.time_kind is None
    assert understand_goal("Find a route to Vadapalani at 3 PM.").category == "travel"


def test_navigation_goal_reuses_explicit_origin_and_arrival_time():
    intent = parse_travel_intent("Travel from Adyar to Vadapalani, arrive by 3 PM")

    assert intent.is_navigation_goal
    assert intent.origin == "Adyar"
    assert intent.destination == "Vadapalani"
    assert intent.requested_time == time(15, 0)
    assert intent.time_kind == "arrival"


@pytest.mark.parametrize(
    "goal",
    [
        "I want to go to badminton tomorrow",
        "I want to play badminton tomorrow",
        "I need to prepare for an interview",
    ],
)
def test_activity_and_interview_phrases_do_not_open_route_flow(goal):
    assert not parse_travel_intent(goal).is_navigation_goal


@pytest.mark.parametrize(
    "goal",
    [
        "Plan a route to the badminton court tomorrow",
        "Find the fastest route to the airport",
    ],
)
def test_explicit_route_phrases_open_route_flow(goal):
    assert parse_travel_intent(goal).is_navigation_goal


def test_unqualified_place_movement_requests_clarification():
    intent = parse_travel_intent("I want to go to Vadapalani tomorrow")
    assert not intent.is_navigation_goal
    assert intent.is_ambiguous


def test_navigation_goal_keeps_destination_separate_from_traffic_preference():
    intent = parse_travel_intent(
        "Select a route to Thiruvanmiyur which has less traffic at 3:00 PM"
    )

    assert intent.destination == "Thiruvanmiyur"
    assert intent.requested_time == time(15, 0)
    assert intent.time_kind is None


@pytest.mark.parametrize(
    ("goal", "expected_destination", "expected_time", "expected_date", "kind"),
    [
        ("Find a route to Vadapalani at 3 PM", "Vadapalani", time(15), None, None),
        (
            "Suggest a route to SSPD Alpha City Navalur; I need to reach there by 10 AM tomorrow",
            "SSPD Alpha City, Navalur",
            time(10),
            date(2026, 10, 23),
            "arrival",
        ),
        (
            "Find the fastest route to Chennai Airport before 7 PM",
            "Chennai Airport",
            time(19),
            None,
            "arrival",
        ),
        (
            "I need to reach Tidel Park by 9:30 AM tomorrow morning",
            "Tidel Park",
            time(9, 30),
            date(2026, 10, 23),
            "arrival",
        ),
    ],
)
def test_travel_goal_extracts_destination_time_and_relative_date(
    goal, expected_destination, expected_time, expected_date, kind
):
    intent = parse_travel_intent(goal, today=date(2026, 10, 22))

    assert intent.is_navigation_goal
    assert intent.destination == expected_destination
    assert intent.requested_time == expected_time
    assert intent.requested_date == expected_date
    assert intent.time_kind == kind
    assert understand_goal(goal).category == "travel"


@pytest.mark.parametrize(
    ("goal", "expected_destination"),
    [
        (
            "suggest route to sspd alpha city navalur i need to reach there by 10 am tomorrow",
            "SSPD Alpha City, Navalur",
        ),
        (
            "SUGGEST ROUTE TO SSPD ALPHA CITY, NAVALUR; I NEED TO REACH THERE BY 10 A.M. TOMORROW!",
            "SSPD Alpha City, Navalur",
        ),
    ],
)
def test_destination_extraction_stops_before_arrival_clause_and_keeps_commas(
    goal, expected_destination
):
    intent = parse_travel_intent(goal, today=date(2026, 10, 22))

    assert intent.destination == expected_destination
    assert intent.requested_time == time(10)
    assert intent.requested_date == date(2026, 10, 23)
    assert intent.time_kind == "arrival"


def test_relative_dates_use_local_today_and_support_today_and_tomorrow_morning():
    local_today = date(2026, 10, 22)

    assert parse_travel_intent(
        "Plan a route to Tidel Park at 9 AM today", today=local_today
    ).requested_date == local_today
    tomorrow = parse_travel_intent(
        "Plan a route to Tidel Park at 9 AM tomorrow morning", today=local_today
    )
    assert tomorrow.requested_date == date(2026, 10, 23)
    assert tomorrow.requested_time == time(9)


def test_missing_origin_is_reported_before_routing_request_can_be_built():
    missing = missing_travel_details(
        origin="",
        destination="Vadapalani",
        requested_time=time(15, 0),
        time_kind="departure",
    )

    assert missing == ["starting location"]


def test_supplied_origin_completes_validated_travel_request():
    missing = missing_travel_details(
        origin="Adyar",
        destination="Vadapalani",
        requested_time=time(15, 0),
        time_kind="departure",
    )
    request = TravelRouteRequest(
        origin="Adyar",
        destination="Vadapalani",
        requested_time=time(15, 0),
        time_kind="departure",
        transport_mode="public_transit",
    )

    assert missing == []
    assert request.origin == "Adyar"
    assert request.destination == "Vadapalani"
    assert request.transport_mode == "public_transit"


def test_no_routing_provider_is_configured_and_trip_planning_still_works(monkeypatch):
    monkeypatch.setenv("TOMTOM_API_KEY", "")
    assert get_routing_provider() is None

    trip_goal = understand_goal("Plan a trip to Kyoto")
    plan = create_plan(trip_goal, time_available_minutes=90)

    assert trip_goal.category == "travel"
    assert plan.tasks
    assert any("booking" in task.title.lower() for task in plan.tasks)
