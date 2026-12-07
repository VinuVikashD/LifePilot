"""Credential-free deterministic provider for demos and offline use."""

from lifepilot.goal_understanding import understand_goal
from lifepilot.models import GoalUnderstanding


class DemoProvider:
    """Wrap the existing rule-based goal parser behind the provider interface."""

    def understand_goal(
        self, goal: str, *, time_available_minutes: int = 120
    ) -> GoalUnderstanding:
        # Time is accepted to keep the same interface as model-backed providers.
        del time_available_minutes
        return understand_goal(goal)
