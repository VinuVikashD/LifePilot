from datetime import date, time
import json
import sqlite3
from typing import Optional

import pytest
from pydantic import BaseModel, Field, ValidationError, create_model

from lifepilot.goal_store import (
    SQLiteGoalStore,
    format_goal_deadline,
    infer_local_target_date,
    infer_local_target_time,
)
from lifepilot.goal_understanding import understand_goal
from lifepilot.models import ActionPlan, GoalTask, GoalUnderstanding
from lifepilot.planning import create_plan, plan_progress_summary, plan_task_items


def _plan(goal, minutes=120):
    return create_plan(understand_goal(goal), time_available_minutes=minutes)


def test_multiple_goals_persist_and_deduplicate_streamlit_reruns(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    badminton = store.save_plan(
        _plan("I want to go to badminton tomorrow"),
        target_date=date(2026, 11, 5),
        priority="low",
    )
    interview = store.save_plan(
        _plan("I need to prepare for an interview"), priority="high"
    )
    duplicate = store.save_plan(
        _plan("  I want to go to badminton tomorrow  "),
        target_date=date(2026, 11, 5),
        priority="low",
    )

    reopened = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goals = reopened.list_goals()
    assert len(goals) == 2
    assert duplicate.goal_id == badminton.goal_id
    assert {goal.original_goal for goal in goals} == {
        "I want to go to badminton tomorrow",
        "I need to prepare for an interview",
    }
    assert reopened.list_goals()[0].goal_id == interview.goal_id
    assert badminton.target_date == date(2026, 11, 5)


def test_local_date_interpretation_does_not_invent_deadlines():
    today = date(2026, 11, 4)
    assert infer_local_target_date("practice today", today=today) == today
    assert infer_local_target_date("badminton tomorrow", today=today) == date(2026, 11, 5)
    assert infer_local_target_date("submit by 2026-11-20", today=today) == date(2026, 11, 20)
    assert infer_local_target_date("finish my assignment", today=today) is None


def test_goal_date_and_explicit_time_persist_and_date_only_has_clear_default(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    due = date(2026, 11, 20)
    plan = create_plan(understand_goal("Finish my assignment"), time_available_minutes=90)
    saved = store.save_plan(plan, target_date=due, target_time=time(10, 30))

    reloaded = SQLiteGoalStore(store.path).list_goals()[0]
    assert reloaded.target_date == due
    assert reloaded.target_time == time(10, 30)
    assert "10:30 AM local time" in format_goal_deadline(reloaded.target_date, reloaded.target_time)

    assert store.set_target_deadline(saved.goal_id, due)
    assert store.list_goals()[0].target_time is None
    assert "11:59 PM local default" in format_goal_deadline(due, None)


def test_goal_time_parser_reads_only_explicit_am_pm_times():
    assert infer_local_target_time("submit assignment by 10:30 AM tomorrow") == time(10, 30)
    assert infer_local_target_time("finish it at 3 PM") == time(15, 0)
    assert infer_local_target_time("prepare for interview") is None


def test_saved_goal_task_duration_edit_persists_and_keeps_progress(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    plan = create_plan(understand_goal("Prepare for an interview"), time_available_minutes=120)
    saved = store.save_plan(plan, priority="high")
    task_id, task, _ = plan_task_items(saved.plan)[0]
    store.set_task_completed(saved.goal_id, task_id, True)

    assert store.update_task_durations(saved.goal_id, {task_id: task.estimated_minutes + 5})
    reloaded = SQLiteGoalStore(store.path).list_goals()[0]
    updated_task = next(item for item in plan_task_items(reloaded.plan) if item[0] == task_id)[1]
    assert updated_task.estimated_minutes == task.estimated_minutes + 5
    assert task_id in reloaded.completed_task_ids


def test_saved_goal_initial_task_durations_match_generated_plan(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    plan = create_plan(understand_goal("Prepare for an interview"), time_available_minutes=120)
    saved = store.save_plan(plan, priority="high")

    reloaded = SQLiteGoalStore(store.path).list_goals()[0]
    expected = {
        task_id: task.estimated_minutes
        for task_id, task, _ in plan_task_items(plan)
    }
    actual = {
        task_id: task.estimated_minutes
        for task_id, task, _ in plan_task_items(reloaded.plan)
    }

    assert saved.goal_id == reloaded.goal_id
    assert actual == expected


def test_saved_goal_rejects_invalid_or_over_budget_duration_without_changes(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    plan = create_plan(understand_goal("Prepare for an interview"), time_available_minutes=60)
    saved = store.save_plan(plan, priority="high")
    task_id, task, _ = plan_task_items(saved.plan)[0]

    with pytest.raises(ValueError, match="whole numbers"):
        store.update_task_durations(saved.goal_id, {task_id: 0})
    with pytest.raises(ValueError, match="above the plan's"):
        store.update_task_durations(saved.goal_id, {task_id: 480})
    reloaded = store.list_goals()[0]
    assert next(item for item in plan_task_items(reloaded.plan) if item[0] == task_id)[1].estimated_minutes == task.estimated_minutes


def test_existing_goal_database_gets_additive_deadline_time_migration(tmp_path):
    database = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE personal_goals (
                goal_id TEXT PRIMARY KEY, dedupe_key TEXT NOT NULL UNIQUE,
                original_goal TEXT NOT NULL, category TEXT NOT NULL,
                plan_json TEXT NOT NULL, created_at TEXT NOT NULL,
                target_date TEXT, priority TEXT NOT NULL,
                priority_reason TEXT NOT NULL, status TEXT NOT NULL,
                completed_task_ids_json TEXT NOT NULL DEFAULT '[]',
                schedule_json TEXT NOT NULL DEFAULT '[]'
            )"""
        )

    SQLiteGoalStore(database)

    with sqlite3.connect(database) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(personal_goals)")}
    assert "target_time" in columns


def test_priority_validation_status_transitions_and_task_progress(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = store.save_plan(_plan("Prepare for an interview"), priority="urgent")
    with pytest.raises(ValueError):
        store.set_priority(goal.goal_id, "normal")
    task_id = plan_task_items(goal.plan)[0][0]
    assert store.set_task_completed(goal.goal_id, task_id, True)
    assert task_id in store.list_goals()[0].completed_task_ids
    assert store.set_status(goal.goal_id, "paused")
    assert store.list_goals()[0].status == "paused"
    assert store.set_status(goal.goal_id, "archived")
    assert store.list_goals(include_history=True)[0].status == "archived"


def test_task_completion_toggle_persists_across_store_reload(tmp_path):
    database = tmp_path / "goals.sqlite3"
    goal = SQLiteGoalStore(database).save_plan(
        _plan("Prepare for a Python interview")
    )
    task_id = plan_task_items(goal.plan)[0][0]

    assert SQLiteGoalStore(database).set_task_completed(goal.goal_id, task_id, True)
    checked_goal = SQLiteGoalStore(database).list_goals()[0]
    checked_progress = plan_progress_summary(
        checked_goal.plan, checked_goal.completed_task_ids
    )
    assert task_id in checked_goal.completed_task_ids
    assert checked_progress.completed_count == 1
    assert checked_progress.remaining_minutes < sum(
        task.estimated_minutes for task in checked_goal.plan.tasks + checked_goal.plan.deferred_tasks
    )

    assert SQLiteGoalStore(database).set_task_completed(goal.goal_id, task_id, False)
    unchecked_goal = SQLiteGoalStore(database).list_goals()[0]
    unchecked_progress = plan_progress_summary(
        unchecked_goal.plan, unchecked_goal.completed_task_ids
    )
    assert task_id not in unchecked_goal.completed_task_ids
    assert unchecked_progress.completed_count == 0
    assert unchecked_progress.remaining_minutes == sum(
        task.estimated_minutes
        for task in unchecked_goal.plan.tasks + unchecked_goal.plan.deferred_tasks
    )


def test_task_completion_isolated_between_goals(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    interview = store.save_plan(_plan("Prepare for an interview"))
    assignment = store.save_plan(_plan("Complete a course assignment"))

    interview_task_id = plan_task_items(interview.plan)[0][0]
    assignment_task_id = plan_task_items(assignment.plan)[0][0]
    assert store.set_task_completed(interview.goal_id, interview_task_id, True)

    reloaded = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    interview_after = next(
        goal for goal in reloaded.list_goals() if goal.goal_id == interview.goal_id
    )
    assignment_after = next(
        goal for goal in reloaded.list_goals() if goal.goal_id == assignment.goal_id
    )
    assert interview_task_id in interview_after.completed_task_ids
    assert assignment_task_id not in assignment_after.completed_task_ids


def test_legacy_index_progress_migrates_to_persisted_task_ids(tmp_path):
    database = tmp_path / "goals.sqlite3"
    store = SQLiteGoalStore(database)
    saved = store.save_plan(_plan("Prepare for an interview"))
    legacy = saved.plan.model_dump(mode="json")
    for group in (legacy["goal"]["tasks"], legacy["tasks"], legacy["deferred_tasks"]):
        for task in group:
            task.pop("task_id")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE personal_goals SET plan_json=?,completed_task_ids_json=? WHERE goal_id=?",
            (json.dumps(legacy), json.dumps(["planned:0"]), saved.goal_id),
        )

    upgraded = SQLiteGoalStore(database).list_goals()[0]

    assert upgraded.plan.tasks[0].task_id in upgraded.completed_task_ids
    assert "planned:0" not in upgraded.completed_task_ids


def test_ordinary_goal_persistence_has_no_monitoring_dependency(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    saved = store.save_plan(_plan("Complete my course assignment"), priority="high")
    assert saved.status == "active"
    assert saved.plan.tasks


def test_save_action_plan_instance_and_load_after_reopening_store(tmp_path):
    database = tmp_path / "goals.sqlite3"
    plan = _plan("Prepare for a Python interview")

    saved = SQLiteGoalStore(database).save_plan(plan)
    loaded = SQLiteGoalStore(database).get_by_dedupe_key(saved.dedupe_key)

    assert isinstance(loaded.plan, ActionPlan)
    assert loaded.plan == plan


def test_save_action_plan_instance_from_reloaded_model_class(tmp_path):
    plan = _plan("Prepare for a Python interview")
    reloaded_action_plan = create_model(
        "ActionPlan",
        __base__=BaseModel,
        goal=(GoalUnderstanding, ...),
        tasks=(list[GoalTask], Field(default_factory=list)),
        deferred_tasks=(list[GoalTask], Field(default_factory=list)),
        available_minutes=(int, ...),
        total_estimated_minutes=(int, ...),
        unused_minutes=(int, ...),
        time_explanation=(str, ...),
        is_complete=(bool, ...),
        limitation=(Optional[str], None),
    )
    foreign_instance = reloaded_action_plan.model_validate(plan.model_dump())
    assert not isinstance(foreign_instance, ActionPlan)

    saved = SQLiteGoalStore(tmp_path / "goals.sqlite3").save_plan(foreign_instance)

    assert saved.plan == plan


def test_save_valid_action_plan_dictionary(tmp_path):
    plan = _plan("Study data structures")

    saved = SQLiteGoalStore(tmp_path / "goals.sqlite3").save_plan(
        plan.model_dump(mode="python")
    )

    assert saved.plan == plan


def test_save_serialized_action_plan_json(tmp_path):
    plan = _plan("Complete a project assignment")

    saved = SQLiteGoalStore(tmp_path / "goals.sqlite3").save_plan(plan.model_dump_json())

    assert saved.plan == plan


def test_invalid_plan_data_is_rejected_without_persisting(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    invalid_plan = _plan("Prepare for an interview").model_dump(mode="python")
    invalid_plan["total_estimated_minutes"] += 1

    with pytest.raises(ValidationError):
        store.save_plan(invalid_plan)

    assert store.list_goals(include_history=True) == []
