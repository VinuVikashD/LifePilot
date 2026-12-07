import pytest
from pydantic import ValidationError

from lifepilot.models import ActionPlan, GoalRequest, GoalTask, GoalUnderstanding


def _task(minutes=20):
    return GoalTask(
        title="Review one topic",
        priority="high",
        estimated_minutes=minutes,
        rationale="Focus effort on the hardest topic.",
    )


def test_goal_request_trims_and_validates_goal():
    request = GoalRequest(goal="  Prepare for my exam  ", time_available_minutes=60)
    assert request.goal == "Prepare for my exam"
    assert request.time_available_minutes == 60


@pytest.mark.parametrize("goal", ["", "   "])
def test_goal_request_rejects_blank_goal(goal):
    with pytest.raises(ValidationError):
        GoalRequest(goal=goal)


def test_goal_understanding_requires_known_category_and_structured_tasks():
    with pytest.raises(ValidationError):
        GoalUnderstanding(
            goal="Study",
            category="unknown",
            tasks=[_task()],
        )


@pytest.mark.parametrize("priority", ["urgent", "normal", ""])
def test_goal_task_rejects_unknown_priority(priority):
    with pytest.raises(ValidationError):
        GoalTask(
            title="Review topic",
            priority=priority,
            estimated_minutes=20,
            rationale="Focus on a difficult topic.",
        )


@pytest.mark.parametrize("minutes", [0, -5, 481])
def test_goal_task_rejects_invalid_duration(minutes):
    with pytest.raises(ValidationError):
        _task(minutes)


def test_action_plan_rejects_duration_over_budget():
    goal = GoalUnderstanding(goal="Study", category="study", tasks=[_task(30)])
    with pytest.raises(ValidationError, match="exceed available time"):
        ActionPlan(
            goal=goal,
            tasks=[_task(30)],
            available_minutes=20,
            total_estimated_minutes=30,
            unused_minutes=0,
            time_explanation="test explanation",
            is_complete=True,
        )


def test_action_plan_rejects_inaccurate_total():
    goal = GoalUnderstanding(goal="Study", category="study", tasks=[_task(20)])
    with pytest.raises(ValidationError, match="must match"):
        ActionPlan(
            goal=goal,
            tasks=[_task(20)],
            available_minutes=30,
            total_estimated_minutes=25,
            unused_minutes=10,
            time_explanation="test explanation",
            is_complete=True,
        )
