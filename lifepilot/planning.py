"""Priority-aware planning that never schedules more time than is available."""

from dataclasses import dataclass
from typing import AbstractSet

from lifepilot.models import ActionPlan, GoalUnderstanding, GoalTask


_ROUTE_TASK_TITLE = "Travel on the confirmed route"
_ROUTE_CONSTRAINT_PREFIX = "Latest confirmed route estimate:"


@dataclass(frozen=True)
class PlanProgressSummary:
    completed_count: int
    total_count: int
    remaining_minutes: int
    progress_fraction: float


def plan_task_items(plan: ActionPlan) -> list[tuple[str, GoalTask, str]]:
    """Return stable per-version keys for scheduled and deferred tasks."""
    items = [
        (task.task_id, task, "planned")
        for task in plan.tasks
    ]
    items.extend(
        (task.task_id, task, "deferred")
        for task in plan.deferred_tasks
    )
    return items


def legacy_task_id_aliases(plan: ActionPlan) -> dict[str, str]:
    """Map older group/index keys to the persistent IDs added to GoalTask."""
    aliases = {}
    for group, tasks in (("planned", plan.tasks), ("deferred", plan.deferred_tasks)):
        for index, task in enumerate(tasks):
            aliases[f"{group}:{index}"] = task.task_id
    return aliases


def plan_progress_summary(
    plan: ActionPlan, completed_task_ids: AbstractSet[str]
) -> PlanProgressSummary:
    """Calculate completion and remaining time for one immutable plan version."""
    tasks = plan_task_items(plan)
    valid_completed = {task_id for task_id, _, _ in tasks} & set(completed_task_ids)
    total = len(tasks)
    remaining = sum(
        task.estimated_minutes
        for task_id, task, _ in tasks
        if task_id not in valid_completed
    )
    return PlanProgressSummary(
        completed_count=len(valid_completed),
        total_count=total,
        remaining_minutes=remaining,
        progress_fraction=(len(valid_completed) / total if total else 0.0),
    )


def with_route_estimate(
    goal: GoalUnderstanding, duration_minutes: int
) -> GoalUnderstanding:
    """Return goal context with one explicit, successful route estimate task.

    The route duration remains an estimate from the provider. It is not shortened
    to fit a plan; the ordinary planner may defer it when the user's time budget
    is insufficient.
    """
    if isinstance(duration_minutes, bool) or not 1 <= duration_minutes <= 480:
        raise ValueError(
            "Route estimates must be between 1 and 480 minutes to fit the plan model."
        )
    route_task = GoalTask(
        title=_ROUTE_TASK_TITLE,
        priority="high",
        estimated_minutes=duration_minutes,
        rationale=(
            "Uses the latest successful provider estimate; actual travel time may differ."
        ),
    )
    tasks = [route_task] + [
        task for task in goal.tasks if task.title != _ROUTE_TASK_TITLE
    ]
    constraints = [
        item for item in goal.constraints
        if not item.startswith(_ROUTE_CONSTRAINT_PREFIX)
    ]
    constraints.append(
        f"{_ROUTE_CONSTRAINT_PREFIX} {duration_minutes} minutes; provider estimate, not guaranteed."
    )
    return goal.model_copy(update={"tasks": tasks, "constraints": constraints})


def _extension_blocks(goal: GoalUnderstanding) -> list[GoalTask]:
    """Goal-specific optional work blocks for longer sessions."""
    if goal.category == "interview":
        return [
            GoalTask(
                title="Complete an additional timed coding round and review the solution",
                priority="high",
                estimated_minutes=60,
                rationale="Uses extra preparation time for another interview-style coding problem.",
            ),
            GoalTask(
                title="Rehearse behavioral answers and follow-up questions aloud",
                priority="medium",
                estimated_minutes=45,
                rationale="Adds practice for communication and role-fit questions.",
            ),
            GoalTask(
                title="Revisit the weakest interview topic and retry one question",
                priority="medium",
                estimated_minutes=45,
                rationale="Turns feedback from the practice rounds into targeted review.",
            ),
        ]
    if goal.category == "study":
        return [
            GoalTask(
                title="Complete another practice set and review incorrect answers",
                priority="medium",
                estimated_minutes=45,
                rationale="Extends study time with active recall and correction.",
            ),
            GoalTask(
                title="Revisit the least confident topic and summarize it from memory",
                priority="low",
                estimated_minutes=30,
                rationale="Uses extra time to strengthen the weakest area.",
            ),
        ]
    if goal.category == "travel":
        return [
            GoalTask(
                title="Double-check bookings and write a travel-day backup plan",
                priority="medium",
                estimated_minutes=30,
                rationale="Uses extra planning time to check dependencies and contingencies.",
            )
        ]
    if goal.category == "task":
        return [
            GoalTask(
                title=f"Make progress on another outstanding part of: {goal.goal}",
                priority="medium",
                estimated_minutes=30,
                rationale="Applies extra time to the same completion goal.",
            )
        ]
    return []


def create_plan(
    goal: GoalUnderstanding, *, time_available_minutes: int = 120
) -> ActionPlan:
    """Schedule the highest-priority whole tasks that fit in the time window.

    Tasks that do not fit are returned as deferred and the plan explains that
    the window only supports partial progress. Task estimates are never silently
    reduced to make an infeasible goal appear feasible.
    """
    if isinstance(time_available_minutes, bool) or not 15 <= time_available_minutes <= 480:
        raise ValueError("Available time must be between 15 and 480 minutes.")

    selected: list[GoalTask] = []
    deferred: list[GoalTask] = []
    minutes_left = time_available_minutes
    for index, task in enumerate(goal.tasks):
        if task.estimated_minutes <= minutes_left:
            selected.append(task)
            minutes_left -= task.estimated_minutes
        else:
            # Preserve task order: later actions may depend on this one, so
            # don't skip ahead just to fill leftover minutes.
            deferred.extend(goal.tasks[index:])
            break

    complete = not deferred

    # Long sessions can support explicit extra practice blocks. Allocate only
    # as much time as remains; short leftovers stay visible as flex time below.
    if complete:
        for extension in _extension_blocks(goal):
            remaining = time_available_minutes - sum(task.estimated_minutes for task in selected)
            if remaining < 15:
                break
            allocated = min(extension.estimated_minutes, remaining)
            selected.append(
                extension.model_copy(update={"estimated_minutes": allocated})
            )

    total = sum(task.estimated_minutes for task in selected)
    unused = time_available_minutes - total
    complete = not deferred
    limitation = None
    time_explanation = "All available time is allocated to the suggested tasks."
    if deferred:
        if not selected:
            shortest = min(task.estimated_minutes for task in deferred)
            limitation = (
                f"No suggested task fits in {time_available_minutes} minutes. "
                f"The shortest focused step is estimated at {shortest} minutes. "
                "Increase the time window or narrow the goal."
            )
            time_explanation = (
                f"No minutes are scheduled; all {unused} available minutes remain unused "
                f"because the shortest task needs {shortest} minutes."
            )
        else:
            limitation = (
                f"This {time_available_minutes}-minute window supports partial progress: "
                f"{total} minutes of tasks are scheduled and "
                f"{len(deferred)} task(s) are deferred. The next task needs "
                f"{deferred[0].estimated_minutes} minutes, but only {minutes_left} remain. "
                "Add time or continue in a later session."
            )
            time_explanation = (
                f"{unused} minutes remain as flex time because they are not enough for the "
                f"next {deferred[0].estimated_minutes}-minute task. The remaining tasks "
                "stay deferred rather than being assigned unrealistically short durations."
            )
    elif unused:
        time_explanation = (
            f"All core tasks and suitable extra practice blocks are scheduled. "
            f"The remaining {unused} minutes are intentionally left as break, transition, "
            "or follow-up time; task estimates are not stretched just to fill the window."
        )

    return ActionPlan(
        goal=goal,
        tasks=selected,
        deferred_tasks=deferred,
        available_minutes=time_available_minutes,
        total_estimated_minutes=total,
        unused_minutes=unused,
        time_explanation=time_explanation,
        is_complete=complete,
        limitation=limitation,
    )


def compare_action_plans(original: ActionPlan, revised: ActionPlan) -> list[str]:
    """Describe task scheduling changes while retaining both validated plans."""
    def indexed(plan: ActionPlan) -> dict[str, tuple[GoalTask, str]]:
        result: dict[str, tuple[GoalTask, str]] = {}
        for task in plan.tasks:
            result[task.title] = (task, "scheduled")
        for task in plan.deferred_tasks:
            result[task.title] = (task, "deferred")
        return result

    before = indexed(original)
    after = indexed(revised)
    changes: list[str] = []
    for title in dict.fromkeys([*before, *after]):
        old = before.get(title)
        new = after.get(title)
        if old is None and new is not None:
            changes.append(
                f"Added {title}: {new[0].estimated_minutes} min ({new[1]})."
            )
        elif new is None and old is not None:
            changes.append(f"Removed {title} from the revised plan.")
        elif old is not None and new is not None and (
            old[0].estimated_minutes != new[0].estimated_minutes or old[1] != new[1]
        ):
            changes.append(
                f"Updated {title}: {old[0].estimated_minutes} min ({old[1]}) → "
                f"{new[0].estimated_minutes} min ({new[1]})."
            )
    if original.available_minutes != revised.available_minutes:
        changes.append(
            f"Available time changed from {original.available_minutes} to "
            f"{revised.available_minutes} minutes."
        )
    return changes or ["The scheduled tasks are unchanged; review the new route estimate."]
