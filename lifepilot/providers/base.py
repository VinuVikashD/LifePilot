"""Provider interface for structured goal understanding."""

from typing import Protocol

from lifepilot.models import GoalUnderstanding


class GoalUnderstandingProvider(Protocol):
    """Convert a natural-language goal into locally validated structured data."""

    def understand_goal(
        self, goal: str, *, time_available_minutes: int
    ) -> GoalUnderstanding:
        """Return proposed tasks; the local planner still controls scheduling."""
