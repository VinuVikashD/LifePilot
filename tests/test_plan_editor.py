from datetime import date, datetime, time
import pytest

from lifepilot.goal_understanding import understand_goal
from lifepilot.plan_editor import (
    evaluate_plan_edits,
    initial_plan_editor_entries,
)
from lifepilot.planning import create_plan, with_route_estimate
from lifepilot.routing.base import GeocodedLocation, RouteRecommendation
from lifepilot.routing.job_store import SQLiteMonitoringJobStore
from lifepilot.routing.monitoring import TrafficMonitoringThresholds
from lifepilot.routing.worker import run_due_jobs
from lifepilot.travel import TravelRouteRequest


def _plan(available=120):
    goal = understand_goal("Prepare for a Python interview")
    return create_plan(goal, time_available_minutes=available)


def test_editing_task_fields_rebuilds_plan_and_recalculates_time():
    base = _plan()
    entries = initial_plan_editor_entries(base)
    entries[0].update(
        title="Review Python syntax",
        estimated_minutes=12,
        priority="low",
    )

    result = evaluate_plan_edits(base, entries)

    assert result.can_save
    assert result.plan.tasks[0].title == "Review Python syntax"
    assert result.plan.tasks[0].estimated_minutes == 12
    assert result.plan.tasks[0].priority == "low"
    assert result.plan.tasks[0].task_id == base.tasks[0].task_id
    assert result.planned_minutes == sum(
        entry["estimated_minutes"] for entry in entries if not entry["deferred"]
    )
    assert result.remaining_minutes == result.available_minutes - result.planned_minutes
    assert result.plan.total_estimated_minutes == result.planned_minutes


def test_custom_task_is_added_and_removed_tasks_are_not_in_result():
    base = _plan()
    entries = initial_plan_editor_entries(base)
    removed_title = entries[0]["title"]
    entries = entries[1:]
    entries.append(
        {
            "task_id": "custom-1",
            "title": "Ask a colleague for a mock interview",
            "estimated_minutes": 15,
            "priority": "medium",
            "rationale": "Added by the user.",
            "deferred": False,
        }
    )

    result = evaluate_plan_edits(base, entries)

    assert result.can_save
    assert all(task.title != removed_title for task in result.plan.goal.tasks)
    assert result.plan.tasks[-1].title == "Ask a colleague for a mock interview"
    assert result.plan.tasks[-1].rationale == "Added by the user."


@pytest.mark.parametrize("minutes", [0, 481])
def test_duration_validation_rejects_nonpositive_or_unsupported_values(minutes):
    base = _plan()
    entries = initial_plan_editor_entries(base)
    entries[0]["estimated_minutes"] = minutes

    result = evaluate_plan_edits(base, entries)

    assert result.plan is None
    assert any("duration must be between 1 and 480" in error for error in result.errors)


def test_priority_validation_accepts_only_supported_values():
    base = _plan()
    entries = initial_plan_editor_entries(base)
    entries[0]["priority"] = "urgent"

    result = evaluate_plan_edits(base, entries)

    assert result.plan is None
    assert any("choose high, medium, or low" in error for error in result.errors)


def test_blank_task_title_requires_correction():
    base = _plan()
    entries = initial_plan_editor_entries(base)
    entries[0]["title"] = "   "

    result = evaluate_plan_edits(base, entries)

    assert result.plan is None
    assert any("enter a title" in error for error in result.errors)


def test_over_budget_edits_are_preserved_and_never_truncated():
    base = _plan(available=45)
    entries = initial_plan_editor_entries(base)
    for entry in entries:
        if not entry["deferred"]:
            entry["estimated_minutes"] = 50

    result = evaluate_plan_edits(base, entries)
    expected = sum(
        entry["estimated_minutes"] for entry in entries if not entry["deferred"]
    )

    assert result.plan is None
    assert result.exceeds_budget
    assert result.planned_minutes == expected
    assert result.remaining_minutes == 45 - expected
    assert all(
        entry["estimated_minutes"] == 50
        for entry in entries
        if not entry["deferred"]
    )


def test_duration_reduction_can_restore_feasible_budget():
    base = _plan(available=45)
    entries = initial_plan_editor_entries(base)
    for entry in entries:
        if not entry["deferred"]:
            entry["estimated_minutes"] = 10

    result = evaluate_plan_edits(base, entries)

    assert result.can_save
    assert result.plan.total_estimated_minutes == result.planned_minutes
    assert result.plan.unused_minutes == result.remaining_minutes


class _RouteProvider:
    def get_route(self, request, *, origin=None, destination=None):
        return RouteRecommendation(
            summary="Mock route",
            estimated_duration_minutes=45,
            distance_kilometers=13,
            provider_name="Mock provider",
            resolved_origin=origin.formatted_address,
            resolved_destination=destination.formatted_address,
        )


def test_edited_original_and_revised_plans_persist_as_separate_versions(tmp_path):
    now = datetime.now().astimezone()
    zone = now.tzinfo
    request = TravelRouteRequest(
        origin="Starting point",
        destination="Destination",
        requested_time=time(23, 0),
        requested_date=date.fromordinal(now.date().toordinal() + 1),
        time_kind="arrival",
        transport_mode="driving",
    )
    origin = GeocodedLocation(
        formatted_address="Starting point",
        latitude=13.01,
        longitude=80.25,
        user_confirmed=True,
    )
    destination = GeocodedLocation(
        formatted_address="Destination",
        latitude=12.93,
        longitude=80.23,
        user_confirmed=True,
    )
    initial_route = RouteRecommendation(
        summary="Initial route",
        estimated_duration_minutes=30,
        distance_kilometers=12,
        provider_name="Mock provider",
        resolved_origin="Starting point",
        resolved_destination="Destination",
    )
    generated = create_plan(
        with_route_estimate(understand_goal("Travel to the appointment"), 30),
        time_available_minutes=120,
    )
    initial_entries = initial_plan_editor_entries(generated)
    initial_entries[0]["title"] = "User-edited original task"
    edited_original = evaluate_plan_edits(generated, initial_entries).plan
    assert edited_original is not None

    database = tmp_path / "monitoring.sqlite3"
    store = SQLiteMonitoringJobStore(database)
    job = store.create_job(
        opted_in=True,
        origin_confirmed=True,
        destination_confirmed=True,
        request=request,
        origin=origin,
        destination=destination,
        thresholds=TrafficMonitoringThresholds(),
        initial_recommendation=initial_route,
        trip_key="edited-plan-persistence",
        cutoff_at=datetime.combine(request.requested_date, request.requested_time).replace(
            tzinfo=zone
        ),
        next_check_at=now,
        original_goal_understanding=edited_original.goal,
        original_plan=edited_original,
        now=now,
    )
    run_due_jobs(store, _RouteProvider(), now=lambda: now)
    suggestion = store.list_replan_suggestions(job.job_id)[0]
    revised_base = create_plan(
        with_route_estimate(job.original_goal_understanding, 45),
        time_available_minutes=edited_original.available_minutes,
    )
    revised_entries = initial_plan_editor_entries(revised_base)
    revised_entries[0]["title"] = "User-edited revised task"
    edited_revision = evaluate_plan_edits(revised_base, revised_entries).plan
    assert edited_revision is not None

    assert store.accept_replan_suggestion(
        job.job_id, suggestion.suggestion_id, edited_revision, now=now
    )
    reopened = SQLiteMonitoringJobStore(database)
    persisted_job = reopened.get_job(job.job_id)
    persisted_revision = reopened.list_replan_suggestions(job.job_id)[0]

    assert persisted_job.original_plan == edited_original
    assert persisted_revision.revised_plan == edited_revision
    assert persisted_job.original_plan.tasks[0].title == "User-edited original task"
    assert persisted_revision.revised_plan.tasks[0].title == "User-edited revised task"
    assert persisted_job.active_plan_version == suggestion.suggestion_id


def test_streamlit_uses_editor_output_for_monitoring_and_replan_saves():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )

    assert "def _render_editable_plan(" in app_source
    assert "evaluate_plan_edits(base_plan, current_entries)" in app_source
    assert 'original_plan=edited_trip_plan' in app_source
    assert "edited_trip_plan.goal if edited_trip_plan is not None else None" in app_source
    assert "revised_plan = revised_evaluation.plan" in app_source
    assert "store.accept_replan_suggestion(" in app_source
