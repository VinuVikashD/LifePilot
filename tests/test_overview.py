from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

from lifepilot.goal_understanding import understand_goal
from lifepilot.overview import build_lifepilot_overview
from lifepilot.planning import create_plan, plan_task_items, with_route_estimate
from lifepilot.routing.base import RouteRecommendation
from lifepilot.travel import TravelRouteRequest


NOW = datetime(2026, 11, 4, 9, 0, tzinfo=timezone.utc)


def _plan():
    goal = with_route_estimate(
        understand_goal("I need to travel to my appointment by 3 PM"), 30
    )
    return create_plan(goal, time_available_minutes=120)


def _job(job_id, *, plan=None, next_check=NOW, status="active", **updates):
    goal = with_route_estimate(
        understand_goal("Travel to the appointment"), 30
    )
    request = TravelRouteRequest(
        origin="Origin",
        destination="Destination",
        requested_time=time(15),
        requested_date=date(2026, 11, 4),
        time_kind="arrival",
        transport_mode="driving",
    )
    values = {
        "job_id": job_id,
        "status": status,
        "request": request,
        "original_goal_understanding": goal if plan is not None else None,
        "original_plan": plan,
        "active_plan_version": "original" if plan is not None else None,
        "last_checked_at": NOW - timedelta(minutes=5),
        "last_check_status": "suitable",
        "latest_duration_minutes": 42,
        "duration_change_minutes": 4,
        "duration_change_percent": 10.5,
        "last_successful_route": RouteRecommendation(
            summary="Test route",
            estimated_duration_minutes=42,
            distance_kilometers=12,
            provider_name="Mock",
            resolved_origin="Origin",
            resolved_destination="Destination",
        ),
        "next_check_at": next_check,
    }
    values.update(updates)
    return SimpleNamespace(**values)


class ReadOnlyStore:
    def __init__(self, jobs=(), suggestions=None, completed=None):
        self.jobs = list(jobs)
        self.suggestions = suggestions or {}
        self.completed = completed or {}
        self.read_calls = []
        self.mutations = []

    def list_jobs(self, *, include_cancelled=True, status=None):
        self.read_calls.append(("list_jobs", include_cancelled, status))
        jobs = list(self.jobs)
        if status is not None:
            jobs = [job for job in jobs if getattr(job, "status", None) == status]
        return jobs

    def list_replan_suggestions(self, job_id):
        self.read_calls.append(("list_replan_suggestions", job_id))
        return list(self.suggestions.get(job_id, []))

    def get_completed_task_ids(self, job_id, plan_version_id):
        self.read_calls.append(("get_completed_task_ids", job_id, plan_version_id))
        return set(self.completed.get((job_id, plan_version_id), set()))

    def get_route(self, *args, **kwargs):
        raise AssertionError("The overview must not query a route provider.")

    def set_task_completed(self, *args, **kwargs):
        self.mutations.append("set_task_completed")
        raise AssertionError("The overview must not change progress.")

    def reset_plan_progress(self, *args, **kwargs):
        self.mutations.append("reset_plan_progress")
        raise AssertionError("The overview must not reset progress.")

    def create_replan_suggestion(self, *args, **kwargs):
        self.mutations.append("create_replan_suggestion")
        raise AssertionError("The overview must not create suggestions.")


def test_overview_summary_uses_active_jobs_pending_reviews_and_active_plan_progress():
    plan = _plan()
    active = _job(
        "active",
        plan=plan,
        next_check=NOW + timedelta(minutes=10),
        active_plan_version="accepted-1",
    )
    revised_plan = create_plan(
        with_route_estimate(active.original_goal_understanding, 45),
        time_available_minutes=plan.available_minutes,
    )
    legacy = _job(
        "legacy",
        plan=None,
        next_check=NOW + timedelta(minutes=5),
        latest_duration_minutes=None,
        duration_change_minutes=None,
        duration_change_percent=None,
        original_goal_understanding=None,
        original_plan=None,
        active_plan_version=None,
    )
    paused = _job("paused", plan=plan, status="paused")
    accepted = SimpleNamespace(
        suggestion_id="accepted-1", status="accepted", revised_plan=revised_plan
    )
    pending = SimpleNamespace(
        suggestion_id="pending-1", status="pending", revised_plan=None
    )
    completed_ids = {task_id for task_id, _, _ in plan_task_items(revised_plan)[:2]}
    store = ReadOnlyStore(
        [active, legacy, paused],
        suggestions={"active": [accepted, pending]},
        completed={("active", "accepted-1"): completed_ids},
    )

    overview = build_lifepilot_overview(store)

    assert overview.active_monitoring_jobs == 2
    assert overview.plans_pending_replan == 1
    assert overview.tasks_completed == 2
    assert overview.tasks_total == len(revised_plan.tasks) + len(revised_plan.deferred_tasks)
    assert overview.next_scheduled_check == NOW + timedelta(minutes=5)
    assert overview.has_saved_plans is True
    assert overview.jobs[0].pending_replan is True
    assert overview.jobs[0].latest_duration_minutes == 42
    assert overview.jobs[0].duration_change_percent == 10.5


def test_overview_handles_no_jobs_and_no_saved_plans():
    empty = build_lifepilot_overview(ReadOnlyStore())
    assert empty.active_monitoring_jobs == 0
    assert empty.plans_pending_replan == 0
    assert empty.tasks_completed == empty.tasks_total == 0
    assert empty.next_scheduled_check is None
    assert empty.has_saved_plans is False
    assert empty.jobs == ()

    legacy_record = SimpleNamespace(
        job_id="legacy",
        status="active",
        request=TravelRouteRequest(
            origin="Origin",
            destination="Destination",
            requested_time=time(15),
            requested_date=date(2026, 11, 4),
            time_kind="arrival",
            transport_mode="driving",
        ),
        next_check_at=None,
        last_checked_at=None,
        last_check_status=None,
    )
    only_legacy = build_lifepilot_overview(ReadOnlyStore([legacy_record]))
    assert only_legacy.active_monitoring_jobs == 1
    assert only_legacy.has_saved_plans is False
    assert only_legacy.jobs[0].name == "Origin → Destination"
    assert only_legacy.jobs[0].tasks_total == 0
    assert only_legacy.jobs[0].latest_duration_minutes is None
    assert only_legacy.jobs[0].last_check_result == "Not checked yet"


def test_overview_reads_without_route_checks_or_progress_mutation():
    plan = _plan()
    job = _job("read-only", plan=plan)
    completed_before = {("read-only", "original"): {"planned:0"}}
    store = ReadOnlyStore([job], completed=completed_before)

    overview = build_lifepilot_overview(store)

    assert overview.active_monitoring_jobs == 1
    assert store.mutations == []
    assert completed_before == {("read-only", "original"): {"planned:0"}}
    assert ("list_jobs", False, "active") in store.read_calls
    assert ("get_completed_task_ids", "read-only", "original") in store.read_calls


def test_overview_ui_has_empty_states_navigation_and_read_only_rendering():
    from pathlib import Path

    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )
    renderer = app_source.split("def _render_lifepilot_overview() -> None:", 1)[1].split(
        "\ndef _save_task_completion", 1
    )[0]

    assert 'st.header("LifePilot Overview")' in renderer
    assert "No active monitoring jobs yet" in renderer
    assert "do not have saved plan versions yet" in renderer
    assert "Go to detailed route monitoring" in renderer
    assert "build_lifepilot_overview(_monitoring_job_store())" in renderer
    assert "st.table(table_rows)" in renderer
    assert "get_route(" not in renderer
    assert "set_task_completed(" not in renderer
    assert "reset_plan_progress(" not in renderer
    assert "run_due_jobs(" not in renderer
    assert app_source.index("_render_lifepilot_overview()\n") < app_source.index(
        "_render_persistent_monitoring_jobs()\n"
    )
