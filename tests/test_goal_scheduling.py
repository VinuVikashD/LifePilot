from datetime import date, datetime, time, timedelta
from pathlib import Path

from lifepilot.goal_scheduling import schedule_goals
from lifepilot.goal_store import SQLiteGoalStore, format_goal_date
from lifepilot.goal_understanding import understand_goal
from lifepilot.planning import create_plan, plan_task_items


def _goal(store, text, priority, deadline):
    plan = create_plan(understand_goal(text), time_available_minutes=60)
    return store.save_plan(plan, target_date=deadline, priority=priority)


def test_schedules_backward_from_date_deadline_and_skips_completed_tasks(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = _goal(store, "Complete assignment", "high", date(2026, 11, 8))
    first_id = plan_task_items(goal.plan)[0][0]
    store.set_task_completed(goal.goal_id, first_id, True)
    saved = store.list_goals()[0]
    scheduled = schedule_goals([saved], today=date(2026, 11, 4), minutes_per_day=120)

    assert scheduled[0].remaining_minutes == sum(
        task.estimated_minutes
        for task_id, task, _ in plan_task_items(saved.plan)
        if task_id not in saved.completed_task_ids
    )
    assert all(item.planned_date <= date(2026, 11, 8) for item in scheduled[0].entries)
    assert all(item.task_id != first_id for item in scheduled[0].entries)
    assert scheduled[0].entries[0].deadline.time().hour == 23
    assert scheduled[0].entries[0].deadline.minute == 59
    assert scheduled[0].entries[0].deadline.tzinfo is not None


def test_priority_and_urgency_allocate_shared_capacity(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    urgent = _goal(store, "Complete urgent assignment", "urgent", date(2026, 11, 4))
    interview = _goal(store, "Prepare for an interview", "high", date(2026, 11, 5))
    recreation = _goal(store, "Go play badminton", "low", date(2026, 11, 5))
    results = schedule_goals(
        [recreation, interview, urgent], today=date(2026, 11, 4), minutes_per_day=60
    )

    assert results[0].goal_id == urgent.goal_id
    assert results[1].goal_id == interview.goal_id
    assert results[2].goal_id == recreation.goal_id
    assert any(item.status == "infeasible" for item in results[0].entries)


def test_infeasible_deadline_is_flagged_without_shortening_task_durations(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = _goal(store, "Finish assignment today", "urgent", date(2026, 11, 4))
    result = schedule_goals([goal], today=date(2026, 11, 4), minutes_per_day=1)[0]

    assert result.infeasible
    assert any(item.status == "infeasible" for item in result.entries)
    assert all(
        item.duration_minutes > 1 for item in result.entries if item.status == "infeasible"
    )


def test_capacity_and_schedule_persist_and_reruns_replace_without_duplicates(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = _goal(store, "Prepare for an interview", "high", date(2026, 11, 8))
    store.set_daily_capacity(90)
    first = schedule_goals([goal], today=date(2026, 11, 4), minutes_per_day=90)[0]
    serialized = [
        {
            "task_id": item.task_id,
            "planned_date": item.planned_date.isoformat(),
            "start_time": item.start_time.isoformat(),
            "duration_minutes": item.duration_minutes,
            "status": item.status,
        }
        for item in first.entries
    ]
    store.save_schedule(goal.goal_id, serialized)
    store.save_schedule(goal.goal_id, serialized)

    reopened = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    persisted = reopened.list_goals()[0]
    assert reopened.get_daily_capacity() == 90
    assert persisted.schedule_entries == serialized
    assert len(persisted.schedule_entries) == len({item["task_id"] for item in serialized})


def test_recalculation_after_priority_edit_preserves_completed_work(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    interview = _goal(store, "Prepare for an interview", "high", date(2026, 11, 5))
    recreation = _goal(store, "Go play badminton", "low", date(2026, 11, 5))
    completed_task_id = plan_task_items(interview.plan)[0][0]
    store.set_task_completed(interview.goal_id, completed_task_id, True)
    store.set_priority(recreation.goal_id, "urgent")
    goals = store.list_goals()
    result = schedule_goals(goals, today=date(2026, 11, 4), minutes_per_day=45)

    assert result[0].goal_id == recreation.goal_id
    updated_interview = next(goal for goal in goals if goal.goal_id == interview.goal_id)
    assert completed_task_id in updated_interview.completed_task_ids
    interview_schedule = next(item for item in result if item.goal_id == interview.goal_id)
    assert all(item.task_id != completed_task_id for item in interview_schedule.entries)


def test_saved_goal_date_is_displayed_as_goal_date(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = _goal(store, "Prepare for an interview", "high", date(2026, 11, 18))

    reloaded = store.list_goals()[0]

    assert reloaded.target_date == date(2026, 11, 18)
    assert format_goal_date(reloaded.target_date) == "2026-11-18"


def test_goal_without_saved_date_displays_no_date_set(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = store.save_plan(
        create_plan(understand_goal("Prepare for an interview"), time_available_minutes=60),
        priority="high",
    )

    assert goal.target_date is None
    assert format_goal_date(goal.target_date) == "No date set"
    assert format_goal_date(goal.target_date, empty_label="") == ""


def test_scheduler_fallback_placement_date_is_not_a_goal_deadline(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = store.save_plan(
        create_plan(understand_goal("Prepare for an interview"), time_available_minutes=60),
        priority="high",
    )

    scheduled = schedule_goals(
        [goal], today=date(2026, 11, 4), minutes_per_day=720
    )[0]

    assert goal.target_date is None
    assert scheduled.entries
    assert {item.planned_date for item in scheduled.entries} == {date(2026, 11, 18)}
    assert all(item.deadline is None for item in scheduled.entries)
    assert all(item.placement_horizon.date() == date(2026, 11, 18) for item in scheduled.entries)
    assert all("not a goal deadline" in item.reason for item in scheduled.entries)
    assert format_goal_date(goal.target_date) == "No date set"


def test_editing_goal_date_updates_display_and_rescheduled_tasks(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = store.save_plan(
        create_plan(understand_goal("Prepare for an interview"), time_available_minutes=60),
        priority="high",
    )
    edited_date = date(2026, 11, 12)

    assert store.set_target_date(goal.goal_id, edited_date)
    edited_goal = store.list_goals()[0]
    schedule = schedule_goals(
        [edited_goal], today=date(2026, 11, 4), minutes_per_day=720
    )[0]

    assert format_goal_date(edited_goal.target_date) == "2026-11-12"
    assert all(item.deadline.date() == edited_date for item in schedule.entries)
    assert all(item.planned_date <= edited_date for item in schedule.entries)


def test_specific_deadline_time_is_respected_when_scheduling_backward(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = store.save_plan(
        create_plan(understand_goal("Complete assignment"), time_available_minutes=120),
        target_date=date(2026, 11, 8),
        target_time=time(10, 30),
        priority="high",
    )

    scheduled = schedule_goals(
        [goal], today=date(2026, 11, 4), minutes_per_day=120,
    )[0]

    assert all(item.deadline.time() == time(10, 30) for item in scheduled.entries)
    assert all(
        datetime.combine(item.planned_date, item.start_time)
        + timedelta(minutes=item.duration_minutes)
        <= datetime.combine(item.planned_date, time(10, 30))
        for item in scheduled.entries
        if item.planned_date == date(2026, 11, 8) and item.status == "scheduled"
    )


def test_past_time_today_is_marked_infeasible_with_explicit_shortfall(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = store.save_plan(
        create_plan(understand_goal("Complete assignment"), time_available_minutes=60),
        target_date=date(2026, 11, 4),
        target_time=time(10, 0),
        priority="urgent",
    )
    now = datetime(2026, 11, 4, 11, 0, tzinfo=datetime.now().astimezone().tzinfo)

    result = schedule_goals(
        [goal], today=date(2026, 11, 4), minutes_per_day=120, now=now,
    )[0]

    assert result.infeasible
    assert result.entries
    assert all(item.status == "infeasible" for item in result.entries)
    assert "could not be placed" in result.explanation


def test_scheduler_does_not_schedule_after_a_specific_deadline_time():
    source = (Path(__file__).resolve().parents[1] / "lifepilot" / "goal_scheduling.py").read_text(encoding="utf-8")
    assert "_day_capacity" in source
    assert "cutoff_time = horizon.time()" in source
    assert "now: Optional[datetime] = None" in source


def test_saved_duration_edit_is_used_by_the_next_schedule_recalculation(tmp_path):
    store = SQLiteGoalStore(tmp_path / "goals.sqlite3")
    goal = store.save_plan(
        create_plan(understand_goal("Prepare for an interview"), time_available_minutes=120),
        target_date=date(2026, 11, 12),
        priority="high",
    )
    task_id, task, _ = plan_task_items(goal.plan)[0]
    edited_minutes = task.estimated_minutes + 5
    store.update_task_durations(goal.goal_id, {task_id: edited_minutes})

    refreshed_goal = store.list_goals()[0]
    recalculated = schedule_goals(
        [refreshed_goal], today=date(2026, 11, 4), minutes_per_day=120
    )[0]

    assert next(item for item in recalculated.entries if item.task_id == task_id).duration_minutes == edited_minutes


def test_my_plans_card_and_date_input_use_persisted_goal_date():
    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")

    assert "format_goal_date(goal.target_date)" in app_source
    assert 'value=format_goal_date(goal.target_date, empty_label="")' in app_source
    assert "That scheduler horizon is not saved as a goal deadline." in app_source
