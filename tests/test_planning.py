import pytest
from pydantic import ValidationError

from lifepilot.goal_understanding import understand_goal
from lifepilot.models import GoalTask, GoalUnderstanding
from lifepilot.openai_goal_understanding import understand_goal_with_openai
from lifepilot.planning import (
    compare_action_plans,
    create_plan,
    plan_progress_summary,
    plan_task_items,
    with_route_estimate,
)


def test_study_goal_parses_into_goal_specific_tasks_and_constraints():
    result = understand_goal("Prepare for my statistics exam by Friday in 90 minutes")

    assert result.category == "study"
    assert result.goal == "Prepare for my statistics exam by Friday in 90 minutes"
    assert "Deadline stated in goal: by Friday" in result.constraints
    assert "Time limit stated in goal: in 90 minutes" in result.constraints
    assert any("exam topics" in task.title for task in result.tasks)
    assert all(task.priority in {"high", "medium", "low"} for task in result.tasks)
    assert all(task.estimated_minutes > 0 for task in result.tasks)


def test_assignment_and_report_generate_different_domain_actions():
    assignment = understand_goal("Finish my course assignment")
    report = understand_goal("Prepare my work report")

    assert assignment.category == "study"
    assert report.category == "work"
    assert "assignment prompt" in assignment.tasks[0].title
    assert "audience" in report.tasks[0].title


def test_general_goal_uses_the_user_goal_in_suggested_actions():
    goal = understand_goal("Think about my next step")

    assert goal.category == "general"
    assert any("next step" in task.title for task in goal.tasks)


def test_python_interview_gets_interview_category_and_relevant_tasks():
    goal = understand_goal("Prepare for a Python interview")

    assert goal.category == "interview"
    titles = [task.title.lower() for task in goal.tasks]
    assert any("python fundamentals" in title for title in titles)
    assert any("coding problems" in title for title in titles)
    assert any("role-specific questions" in title for title in titles)
    assert any("mock interview" in title for title in titles)


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("Study for my biology exam", "study"),
        ("Finish my weekly to-do list", "task"),
        ("I want to go to badminton tomorrow", "activity"),
        ("I want to play badminton tomorrow", "activity"),
        ("Plan a route to the badminton court tomorrow", "travel"),
        ("Find the fastest route to the airport", "travel"),
        ("I need to prepare for an interview", "interview"),
        ("Plan a trip to Kyoto", "travel"),
        ("Think about my next step", "general"),
    ],
)
def test_rule_based_category_classification(text, category):
    assert understand_goal(text).category == category


def test_urgent_interview_constraint_promotes_task_priorities():
    goal = understand_goal("Prepare for a Python interview by tomorrow")

    assert "Deadline stated in goal: by tomorrow" in goal.constraints
    assert all(task.priority == "high" for task in goal.tasks)


def test_complete_plan_fits_available_time():
    goal = understand_goal("Prepare for my statistics exam")
    plan = create_plan(goal, time_available_minutes=120)

    assert plan.is_complete
    assert not plan.deferred_tasks
    assert plan.total_estimated_minutes == sum(task.estimated_minutes for task in plan.tasks)
    assert plan.total_estimated_minutes <= plan.available_minutes


def test_partial_plan_explains_deferred_tasks():
    goal = understand_goal("Prepare for my statistics exam")
    plan = create_plan(goal, time_available_minutes=30)

    assert not plan.is_complete
    assert plan.tasks
    assert plan.deferred_tasks
    assert plan.total_estimated_minutes <= 30
    assert "partial progress" in plan.limitation


def test_insufficient_time_returns_explanation_instead_of_infeasible_task():
    goal = GoalUnderstanding(
        goal="Complete a full research review",
        category="study",
        tasks=[
            GoalTask(
                title="Read and compare the required papers",
                priority="high",
                estimated_minutes=45,
                rationale="The comparison needs sustained reading time.",
            )
        ],
    )

    plan = create_plan(goal, time_available_minutes=15)

    assert plan.tasks == []
    assert len(plan.deferred_tasks) == 1
    assert plan.total_estimated_minutes == 0
    assert "No suggested task fits" in plan.limitation
    assert "narrow the goal" in plan.limitation


def test_short_interview_session_explains_unallocated_time():
    goal = understand_goal("Prepare for a Python interview")
    plan = create_plan(goal, time_available_minutes=45)

    assert plan.total_estimated_minutes <= 45
    assert plan.unused_minutes == 25
    assert plan.deferred_tasks
    assert "25 minutes remain as flex time" in plan.time_explanation


def test_long_interview_session_allocates_extra_practice_and_explains_remainder():
    goal = understand_goal("Prepare for a Python interview")
    plan = create_plan(goal, time_available_minutes=250)

    extra = [task for task in plan.tasks if "additional" in task.title.lower() or "revisit" in task.title.lower()]
    assert plan.total_estimated_minutes == 250
    assert plan.unused_minutes == 0
    assert any(task.estimated_minutes == 30 for task in extra)
    assert not plan.deferred_tasks


def test_route_replan_uses_latest_estimate_and_preserves_time_budget():
    goal = understand_goal("I want to travel to the office")
    original_goal = with_route_estimate(goal, 30)
    original = create_plan(original_goal, time_available_minutes=120)

    revised_goal = with_route_estimate(original_goal, 45)
    revised = create_plan(revised_goal, time_available_minutes=original.available_minutes)
    changes = compare_action_plans(original, revised)

    assert original.goal.goal == revised.goal.goal == goal.goal
    assert original.available_minutes == revised.available_minutes == 120
    assert original.total_estimated_minutes <= original.available_minutes
    assert revised.total_estimated_minutes <= revised.available_minutes
    assert original.goal.tasks[0].estimated_minutes == 30
    assert revised.goal.tasks[0].estimated_minutes == 45
    assert any("Travel on the confirmed route" in change for change in changes)


def test_route_estimate_outside_supported_duration_is_rejected():
    goal = understand_goal("Travel to the airport")

    with pytest.raises(ValueError, match="between 1 and 480 minutes"):
        with_route_estimate(goal, 481)


def test_plan_progress_calculates_completed_count_and_remaining_task_minutes():
    plan = create_plan(
        understand_goal("Prepare for a Python interview"),
        time_available_minutes=45,
    )
    task_items = plan_task_items(plan)
    completed = {task_items[0][0], task_items[-1][0]}

    summary = plan_progress_summary(plan, completed)

    assert summary.completed_count == 2
    assert summary.total_count == len(task_items)
    assert summary.remaining_minutes == sum(
        task.estimated_minutes
        for task_id, task, _ in task_items
        if task_id not in completed
    )
    assert summary.progress_fraction == 2 / len(task_items)


def test_very_long_session_explains_buffer_after_all_practice_blocks():
    goal = understand_goal("Prepare for a Python interview")
    plan = create_plan(goal, time_available_minutes=300)

    assert plan.total_estimated_minutes == 265
    assert plan.unused_minutes == 35
    assert "remaining 35 minutes" in plan.time_explanation


@pytest.mark.parametrize("minutes", [0, 14, 481, -1])
def test_planner_rejects_time_outside_supported_range(minutes):
    goal = understand_goal("Make progress on my goal")
    with pytest.raises(ValueError, match="between 15 and 480"):
        create_plan(goal, time_available_minutes=minutes)


def test_demo_parser_needs_no_openai_credentials(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)

    result = understand_goal("Organize my desk")

    assert result.category == "personal"
    assert result.tasks


def test_openai_parser_reports_missing_credentials_only_when_requested(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_MODEL", "configured-model")

    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        understand_goal_with_openai("Prepare for my exam")


def test_openai_parser_accepts_injected_client_without_environment_key(monkeypatch):
    class FakeResponses:
        def parse(self, **kwargs):
            self.kwargs = kwargs
            return type("ParsedResponse", (), {"output_parsed": expected})()

    class FakeClient:
        responses = FakeResponses()

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    expected = understand_goal("Prepare for my statistics exam")
    client = FakeClient()

    result = understand_goal_with_openai("Prepare for my exam", client=client, model="test-model")

    assert result == expected
    assert client.responses.kwargs["text_format"].__name__ == "GoalUnderstanding"
    assert client.responses.kwargs["model"] == "test-model"
