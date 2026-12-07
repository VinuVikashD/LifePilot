"""Deterministic backward schedule and priority allocation for saved goals."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional, Sequence

from lifepilot.goal_store import PersistedGoal
from lifepilot.planning import plan_task_items


@dataclass(frozen=True)
class ScheduledTask:
    goal_id: str
    task_id: str
    title: str
    planned_date: date
    start_time: time
    duration_minutes: int
    deadline: Optional[datetime]
    placement_horizon: datetime
    status: str
    reason: str


@dataclass(frozen=True)
class GoalSchedule:
    goal_id: str
    infeasible: bool
    remaining_minutes: int
    available_minutes: int
    entries: tuple[ScheduledTask, ...]
    explanation: str


def _placement_horizon(goal: PersistedGoal, today: date) -> datetime:
    # Date-only deadlines use 11:59 PM local time; scheduler placement dates for
    # undated goals remain a separate, non-deadline horizon.
    zone = datetime.now().astimezone().tzinfo
    # Undated ongoing goals receive a two-week planning horizon, not an invented
    # due date; the horizon is only used to place work in the shared capacity grid.
    target = goal.target_date or (today + timedelta(days=14))
    cutoff = goal.target_time or time(23, 59) if goal.target_date is not None else time(23, 59)
    return datetime.combine(target, cutoff, tzinfo=zone)


def _day_capacity(
    current: date, *, minutes_per_day: int, day_start: time,
    horizon: datetime, today: date, now: Optional[datetime],
) -> int:
    """Return usable minutes in the local planning window without crossing midnight."""
    zone = horizon.tzinfo
    start = datetime.combine(current, day_start, tzinfo=zone)
    if current == today and now is not None:
        local_now = now.astimezone(zone)
        if local_now.date() == current and local_now > start:
            start = local_now
    cutoff_time = horizon.time() if current == horizon.date() else time(23, 59)
    cutoff = datetime.combine(current, cutoff_time, tzinfo=zone)
    available_by_clock = max(0, int((cutoff - start).total_seconds() // 60))
    return min(minutes_per_day, available_by_clock)


def schedule_goals(
    goals: Sequence[PersistedGoal], *, today: date, minutes_per_day: int = 120,
    day_start: time = time(9, 0), now: Optional[datetime] = None,
) -> tuple[GoalSchedule, ...]:
    """Place incomplete tasks backward from local date/time deadlines.

    When only a date is saved its cutoff is 11:59 PM local time. Placement uses a
    9:00 AM local day start by default and never spills a task over midnight.
    """
    if minutes_per_day <= 0:
        raise ValueError("Daily planning capacity must be positive.")
    active = [goal for goal in goals if goal.status == "active"]
    ordered = sorted(
        active,
        key=lambda goal: (
            _placement_horizon(goal, today),
            ("urgent", "high", "medium", "low").index(goal.priority),
            0 if goal.category == "interview" else 1,
        ),
    )
    # Schedule into daily capacity buckets from each deadline backwards. Earlier
    # deadlines reserve their slots first; priority breaks equal-deadline ties.
    used: dict[date, int] = {}
    results = []
    for goal in ordered:
        placement_horizon = _placement_horizon(goal, today)
        goal_deadline = placement_horizon if goal.target_date is not None else None
        remaining_tasks = [
            (task_id, task) for task_id, task, _ in plan_task_items(goal.plan)
            if task_id not in goal.completed_task_ids
        ]
        remaining = sum(task.estimated_minutes for _, task in remaining_tasks)
        entries = []
        infeasible = False
        unplaced_minutes = 0
        capacity_at_start = 0
        if placement_horizon.date() >= today:
            cursor = today
            while cursor <= placement_horizon.date():
                capacity_at_start += max(
                    0,
                    _day_capacity(
                        cursor, minutes_per_day=minutes_per_day, day_start=day_start,
                        horizon=placement_horizon, today=today, now=now,
                    ) - used.get(cursor, 0),
                )
                cursor += timedelta(days=1)
        for task_id, task in reversed(remaining_tasks):
            current = placement_horizon.date()
            placed = False
            while current >= today:
                day_capacity = _day_capacity(
                    current, minutes_per_day=minutes_per_day, day_start=day_start,
                    horizon=placement_horizon, today=today, now=now,
                )
                free = day_capacity - used.get(current, 0)
                if task.estimated_minutes <= free:
                    offset = used.get(current, 0)
                    start_base = datetime.combine(current, day_start, tzinfo=placement_horizon.tzinfo)
                    if current == today and now is not None and now.astimezone(placement_horizon.tzinfo) > start_base:
                        start_base = now.astimezone(placement_horizon.tzinfo)
                    start = (start_base + timedelta(minutes=offset)).time()
                    used[current] = offset + task.estimated_minutes
                    reason = (
                        f"Allocated backward from the {goal.priority} priority goal deadline; "
                        "task duration preserved."
                        if goal_deadline is not None else
                        "Placed within the 14-day scheduler fallback horizon; this is not a goal deadline."
                    )
                    entries.append(ScheduledTask(
                        goal.goal_id, task_id, task.title, current, start,
                        task.estimated_minutes, goal_deadline, placement_horizon,
                        "scheduled", reason,
                    ))
                    placed = True
                    break
                current -= timedelta(days=1)
            if not placed:
                infeasible = True
                unplaced_minutes += task.estimated_minutes
                entries.append(ScheduledTask(
                    goal.goal_id, task_id, task.title, today, day_start,
                    task.estimated_minutes, goal_deadline, placement_horizon, "infeasible",
                    (
                        "The deadline has passed or no available daily capacity remains; "
                        "duration was not shortened."
                        if placement_horizon < (now.astimezone(placement_horizon.tzinfo) if now else placement_horizon)
                        else "No available daily capacity before the deadline; duration was not shortened."
                    ),
                ))
        explanation = (
            f"Infeasible: {unplaced_minutes} minutes could not be placed before the deadline. "
            f"At most {capacity_at_start} minutes of shared capacity were free at the start "
            "of this goal's allocation; task durations were not shortened."
            if infeasible else
            f"Scheduled {remaining} remaining minutes backward from the deadline."
        )
        results.append(GoalSchedule(
            goal.goal_id, infeasible, remaining, minutes_per_day, tuple(reversed(entries)), explanation
        ))
    return tuple(results)
