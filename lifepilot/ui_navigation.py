"""Page names and section routing for the Streamlit interface."""

from typing import Dict, Tuple


PAGE_OVERVIEW = "Overview"
PAGE_PLAN = "Plan with AI"
PAGE_MY_PLANS = "My Plans"
PAGE_ROUTE_MONITORING = "Route Monitoring"

PAGE_CHOICES = (
    PAGE_OVERVIEW,
    PAGE_PLAN,
    PAGE_MY_PLANS,
    PAGE_ROUTE_MONITORING,
)
WORKSPACE_STATE_KEY = "lifepilot_navigation_widget_state"
NAVIGATION_STATE_KEY = "lifepilot_navigation_page"

_PAGE_SECTIONS: Dict[str, Tuple[str, ...]] = {
    PAGE_OVERVIEW: ("landing",),
    PAGE_PLAN: ("goal_planning",),
    PAGE_MY_PLANS: ("personal_goals",),
    PAGE_ROUTE_MONITORING: ("route_overview", "monitoring_jobs", "travel_planning"),
}


def _is_transient_widget_key(key: str) -> bool:
    """Identify internal Streamlit form-submit state that cannot be restored."""
    return key.startswith("FormSubmitter:")


def page_has_section(page: str, section: str) -> bool:
    """Return whether a section belongs on a navigable page."""
    return section in _PAGE_SECTIONS.get(page, ())


def stash_workspace_state(session_state) -> None:
    """Keep editable widget values, excluding transient form-submit buttons."""
    saved = {
        key: value
        for key, value in session_state.get(WORKSPACE_STATE_KEY, {}).items()
        if not _is_transient_widget_key(key)
    }
    for key, value in session_state.items():
        if (
            key not in (WORKSPACE_STATE_KEY, NAVIGATION_STATE_KEY)
            and not _is_transient_widget_key(key)
        ):
            saved[key] = value
    session_state[WORKSPACE_STATE_KEY] = saved


def restore_workspace_state(session_state) -> None:
    """Restore widget keys after Streamlit cleaned up widgets on another page."""
    saved = session_state.get(WORKSPACE_STATE_KEY, {})
    for key, value in saved.items():
        if (
            key not in (WORKSPACE_STATE_KEY, NAVIGATION_STATE_KEY)
            and not _is_transient_widget_key(key)
            and key not in session_state
        ):
            session_state[key] = value


def task_completion_widget_key(owner_id: str, plan_version_id: str, task_id: str) -> str:
    """Build a stable checkbox key scoped to its goal/job and plan version."""
    safe_task_id = task_id.replace(":", "_")
    return f"task_complete_{owner_id}_{plan_version_id}_{safe_task_id}"


def sync_task_checkbox_state(session_state, widget_key: str, completed: bool) -> None:
    """Make persisted completion state authoritative before widget rendering."""
    session_state[widget_key] = bool(completed)
