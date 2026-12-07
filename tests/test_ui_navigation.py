from pathlib import Path

from lifepilot.ui_navigation import (
    PAGE_CHOICES,
    PAGE_MY_PLANS,
    PAGE_OVERVIEW,
    PAGE_PLAN,
    PAGE_ROUTE_MONITORING,
    page_has_section,
    restore_workspace_state,
    stash_workspace_state,
    sync_task_checkbox_state,
    task_completion_widget_key,
)


def test_navigation_routes_each_workspace_to_its_own_sections():
    assert PAGE_CHOICES == (
        PAGE_OVERVIEW,
        PAGE_PLAN,
        PAGE_MY_PLANS,
        PAGE_ROUTE_MONITORING,
    )
    assert page_has_section(PAGE_OVERVIEW, "landing")
    assert page_has_section(PAGE_PLAN, "goal_planning")
    assert page_has_section(PAGE_MY_PLANS, "personal_goals")
    assert page_has_section(PAGE_ROUTE_MONITORING, "monitoring_jobs")
    assert page_has_section(PAGE_ROUTE_MONITORING, "travel_planning")
    assert not page_has_section(PAGE_PLAN, "travel_planning")
    assert not page_has_section(PAGE_MY_PLANS, "monitoring_jobs")


def test_streamlit_app_uses_sidebar_navigation_and_page_specific_widget_state():
    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )

    assert '"Navigate"' in app_source
    assert 'key="lifepilot_navigation_page"' in app_source
    assert '"plan_with_ai_goal_input"' in app_source
    assert '"route_monitor_goal_input"' in app_source
    assert "on_change=_stash_workspace_widget_state" in app_source
    assert "restore_workspace_state(st.session_state)" in app_source
    assert 'if page_has_section(selected_page, "personal_goals"):' in app_source
    assert 'if page_has_section(selected_page, "route_overview"):' in app_source


def test_streamlit_app_uses_one_global_wide_responsive_layout():
    app_source = (Path(__file__).resolve().parents[1] / "app.py").read_text(
        encoding="utf-8"
    )

    assert app_source.count("st.set_page_config(") == 1
    assert 'layout="wide"' in app_source
    assert 'data-testid="stMainBlockContainer"' in app_source
    assert "max-width: none !important" in app_source
    assert "padding-left: clamp(1rem, 2vw, 2rem)" in app_source
    assert "@media (max-width: 760px)" in app_source
    assert "@media (max-width: 520px)" in app_source


def test_navigation_stashes_and_restores_unsaved_widget_edits():
    state = {
        "lifepilot_navigation_page": PAGE_PLAN,
        "plan_with_ai_goal_input": "Prepare for interviews",
        "personal_goal_date_goal-1": "2026-11-18",
    }

    stash_workspace_state(state)
    state.pop("plan_with_ai_goal_input")
    state.pop("personal_goal_date_goal-1")
    state["lifepilot_navigation_page"] = PAGE_ROUTE_MONITORING
    restore_workspace_state(state)

    assert state["plan_with_ai_goal_input"] == "Prepare for interviews"
    assert state["personal_goal_date_goal-1"] == "2026-11-18"
    assert state["lifepilot_navigation_page"] == PAGE_ROUTE_MONITORING


def test_task_checkbox_key_is_scoped_by_goal_plan_version_and_task():
    original = task_completion_widget_key("job-a", "original", "planned:0")
    revised = task_completion_widget_key("job-a", "revision-1", "planned:0")
    another_goal = task_completion_widget_key("job-b", "original", "planned:0")
    another_task = task_completion_widget_key("job-a", "original", "planned:1")

    assert len({original, revised, another_goal, another_task}) == 4


def test_checkbox_sync_overrides_stale_session_value_from_persisted_state():
    state = {"task_checkbox": False}

    sync_task_checkbox_state(state, "task_checkbox", True)
    assert state["task_checkbox"] is True

    sync_task_checkbox_state(state, "task_checkbox", False)
    assert state["task_checkbox"] is False
