"""Validation and reconstruction helpers for user-edited action plans."""

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence
import uuid

from lifepilot.models import ActionPlan, GoalTask, GoalUnderstanding


MAX_PLAN_TASKS = 12
SUPPORTED_PRIORITIES = ("high", "medium", "low")


@dataclass(frozen=True)
class PlanEditEvaluation:
    """Validated plan edits plus an honest time-budget summary."""

    plan: Optional[ActionPlan]
    available_minutes: int
    planned_minutes: int
    remaining_minutes: int
    errors: tuple[str, ...] = ()

    @property
    def exceeds_budget(self) -> bool:
        return self.planned_minutes > self.available_minutes

    @property
    def can_save(self) -> bool:
        return self.plan is not None and not self.errors


def initial_plan_editor_entries(plan: ActionPlan) -> list[dict[str, Any]]:
    """Make editable rows while retaining planned/deferred task membership."""
    entries: list[dict[str, Any]] = []
    for tasks, deferred in (
        (plan.tasks, False),
        (plan.deferred_tasks, True),
    ):
        for task in tasks:
            entries.append(
                {
                    "task_id": task.task_id,
                    **task.model_dump(),
                    "deferred": deferred,
                }
            )
    return entries


def evaluate_plan_edits(
    base_plan: ActionPlan,
    entries: Sequence[Mapping[str, Any]],
) -> PlanEditEvaluation:
    """Validate user edits and rebuild a plan without changing entered durations.

    Tasks marked ``deferred`` remain in the plan's later-task list. Planned task
    durations are summed exactly as entered. An over-budget draft has no savable
    ``ActionPlan`` until the user edits it to fit.
    """
    available = base_plan.available_minutes
    planned_minutes = 0
    errors: list[str] = []
    planned_tasks: list[GoalTask] = []
    deferred_tasks: list[GoalTask] = []
    all_tasks: list[GoalTask] = []

    if not entries:
        errors.append("Keep at least one task or add a custom task.")
    if len(entries) > MAX_PLAN_TASKS:
        errors.append(f"A plan can contain at most {MAX_PLAN_TASKS} tasks.")

    for index, entry in enumerate(entries, start=1):
        raw_title = entry.get("title", "")
        raw_minutes = entry.get("estimated_minutes")
        raw_priority = entry.get("priority")
        is_deferred = entry.get("deferred", False)

        if isinstance(raw_minutes, int) and not isinstance(raw_minutes, bool):
            if not is_deferred:
                planned_minutes += raw_minutes
        else:
            errors.append(f"Task {index}: duration must be a whole number of minutes.")

        if not isinstance(raw_title, str) or not raw_title.strip():
            errors.append(f"Task {index}: enter a title.")
        if not isinstance(raw_minutes, int) or isinstance(raw_minutes, bool) or not 1 <= raw_minutes <= 480:
            errors.append(f"Task {index}: duration must be between 1 and 480 minutes.")
        if raw_priority not in SUPPORTED_PRIORITIES:
            errors.append(f"Task {index}: choose high, medium, or low priority.")
        if not isinstance(is_deferred, bool):
            errors.append(f"Task {index}: task timing is invalid.")

        if (
            not isinstance(raw_title, str)
            or not raw_title.strip()
            or not isinstance(raw_minutes, int)
            or isinstance(raw_minutes, bool)
            or not 1 <= raw_minutes <= 480
            or raw_priority not in SUPPORTED_PRIORITIES
            or not isinstance(is_deferred, bool)
        ):
            continue

        task_data = {
            "task_id": str(entry.get("task_id") or uuid.uuid4().hex),
            "title": raw_title.strip(),
            "estimated_minutes": raw_minutes,
            "priority": raw_priority,
            "rationale": str(entry.get("rationale", "Added by the user."))[:300]
            or "Added by the user.",
        }
        task = GoalTask.model_validate(task_data)
        all_tasks.append(task)
        (deferred_tasks if is_deferred else planned_tasks).append(task)

    remaining = available - planned_minutes
    if errors or planned_minutes > available:
        return PlanEditEvaluation(
            plan=None,
            available_minutes=available,
            planned_minutes=planned_minutes,
            remaining_minutes=remaining,
            errors=tuple(errors),
        )

    goal_data = base_plan.goal.model_dump()
    goal_data["tasks"] = [task.model_dump() for task in all_tasks]
    edited_goal = GoalUnderstanding.model_validate(goal_data)

    if deferred_tasks:
        limitation = (
            f"{len(deferred_tasks)} task(s) remain marked to continue later."
        )
        time_explanation = (
            f"{planned_minutes} of {available} available minutes are assigned to planned tasks. "
            f"{remaining} minutes remain unassigned; tasks marked to continue later stay deferred."
        )
    elif remaining:
        limitation = None
        time_explanation = (
            f"The plan uses {planned_minutes} of {available} available minutes. "
            f"The remaining {remaining} minutes are left as flexible time."
        )
    else:
        limitation = None
        time_explanation = "All available time is assigned to planned tasks."

    edited_plan = ActionPlan.model_validate(
        {
            "goal": edited_goal.model_dump(),
            "tasks": [task.model_dump() for task in planned_tasks],
            "deferred_tasks": [task.model_dump() for task in deferred_tasks],
            "available_minutes": available,
            "total_estimated_minutes": planned_minutes,
            "unused_minutes": remaining,
            "time_explanation": time_explanation,
            "is_complete": not deferred_tasks,
            "limitation": limitation,
        }
    )
    return PlanEditEvaluation(
        plan=edited_plan,
        available_minutes=available,
        planned_minutes=planned_minutes,
        remaining_minutes=remaining,
    )
