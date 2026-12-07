"""Read-only summary data for the Streamlit LifePilot overview."""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from lifepilot.planning import plan_progress_summary


@dataclass(frozen=True)
class OverviewJob:
    job_id: str
    name: str
    status: str
    last_checked_at: Optional[datetime]
    last_check_result: str
    latest_duration_minutes: Optional[int]
    duration_change_minutes: Optional[int]
    duration_change_percent: Optional[float]
    tasks_completed: int
    tasks_total: int
    pending_replan: bool
    next_check_at: Optional[datetime]


@dataclass(frozen=True)
class LifePilotOverview:
    active_monitoring_jobs: int
    plans_pending_replan: int
    tasks_completed: int
    tasks_total: int
    next_scheduled_check: Optional[datetime]
    has_saved_plans: bool
    jobs: tuple[OverviewJob, ...]


_CHECK_RESULT_LABELS = {
    "suitable": "Suitable",
    "replan": "Review route",
    "unavailable": "Unavailable",
}


def _active_plan(job, suggestions):
    """Resolve the job's saved active version; tolerate pre-versioned records."""
    version = getattr(job, "active_plan_version", None) or "original"
    if version == "original":
        return getattr(job, "original_plan", None), "original"
    for suggestion in suggestions:
        if (
            getattr(suggestion, "suggestion_id", None) == version
            and getattr(suggestion, "status", None) == "accepted"
            and getattr(suggestion, "revised_plan", None) is not None
        ):
            return suggestion.revised_plan, version
    return None, version


def _job_name(job) -> str:
    understanding = getattr(job, "original_goal_understanding", None)
    goal = getattr(understanding, "goal", None)
    if goal:
        return goal
    request = getattr(job, "request", None)
    origin = getattr(request, "origin", None)
    destination = getattr(request, "destination", None)
    if origin and destination:
        return f"{origin} → {destination}"
    return "Route monitoring job"


def _check_result(job) -> str:
    status = getattr(job, "last_check_status", None)
    if status in _CHECK_RESULT_LABELS:
        return _CHECK_RESULT_LABELS[status]
    return "Not checked yet"


def _datetime_order(value: datetime) -> float:
    try:
        return value.timestamp()
    except (OverflowError, OSError, ValueError):
        return float("inf")


def build_lifepilot_overview(store) -> LifePilotOverview:
    """Read active jobs, saved plan progress, and pending reviews from SQLite.

    This function intentionally calls only existing read methods. It never invokes
    the route provider, the scheduler, progress setters, or suggestion lifecycle APIs.
    """
    active_jobs = store.list_jobs(include_cancelled=False, status="active")
    rows: list[OverviewJob] = []
    total_completed = 0
    total_tasks = 0
    pending_plan_count = 0
    next_checks: list[datetime] = []
    has_plans = False

    for job in active_jobs:
        suggestions = store.list_replan_suggestions(job.job_id)
        pending = any(
            getattr(suggestion, "status", None) == "pending"
            for suggestion in suggestions
        )
        plan, plan_version = _active_plan(job, suggestions)
        completed_count = task_count = 0
        if plan is not None:
            has_plans = True
            try:
                completed = store.get_completed_task_ids(job.job_id, plan_version)
            except (AttributeError, KeyError, ValueError):
                # Older database rows may not have progress for the saved version yet.
                completed = set()
            progress = plan_progress_summary(plan, completed)
            completed_count = progress.completed_count
            task_count = progress.total_count

        if pending:
            pending_plan_count += 1
        total_completed += completed_count
        total_tasks += task_count

        next_check = getattr(job, "next_check_at", None)
        if isinstance(next_check, datetime):
            next_checks.append(next_check)
        route = getattr(job, "last_successful_route", None)
        latest_duration = getattr(job, "latest_duration_minutes", None)
        if latest_duration is None and route is not None:
            latest_duration = getattr(route, "estimated_duration_minutes", None)

        rows.append(
            OverviewJob(
                job_id=job.job_id,
                name=_job_name(job),
                status="Active",
                last_checked_at=getattr(job, "last_checked_at", None),
                last_check_result=_check_result(job),
                latest_duration_minutes=latest_duration,
                duration_change_minutes=getattr(job, "duration_change_minutes", None),
                duration_change_percent=getattr(job, "duration_change_percent", None),
                tasks_completed=completed_count,
                tasks_total=task_count,
                pending_replan=pending,
                next_check_at=next_check if isinstance(next_check, datetime) else None,
            )
        )

    return LifePilotOverview(
        active_monitoring_jobs=len(active_jobs),
        plans_pending_replan=pending_plan_count,
        tasks_completed=total_completed,
        tasks_total=total_tasks,
        next_scheduled_check=(
            min(next_checks, key=_datetime_order) if next_checks else None
        ),
        has_saved_plans=has_plans,
        jobs=tuple(rows),
    )
