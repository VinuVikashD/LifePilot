"""Optional OpenAI structured goal parsing for a later integration step.

The Streamlit demo intentionally calls the local parser instead, so no API key
is needed to run or test the current app.
"""

from typing import Optional

from openai import OpenAI

from lifepilot.config import load_settings
from lifepilot.models import GoalRequest, GoalUnderstanding


_INSTRUCTIONS = """Convert the user's goal into the requested structured format.
Use category interview, study, task, travel, work, health, personal, or general. Split the goal into
concrete, ordered tasks. Give every task a priority (high, medium, low), a
realistic estimated duration in minutes, and a short rationale. Preserve
explicit deadlines, time limits, and preferences as constraints. Do not claim
to use live information or predictive models."""


def understand_goal_with_openai(
    text: str,
    *,
    client: Optional[OpenAI] = None,
    model: Optional[str] = None,
) -> GoalUnderstanding:
    """Ask OpenAI for a Pydantic-validated goal structure.

    Credentials and model selection are read from the environment by default.
    Supplying a preconfigured client is useful for integration tests or a future
    dependency-injection layer.
    """
    request = GoalRequest(goal=text)
    settings = load_settings()
    selected_model = model or settings.openai_model
    if not selected_model:
        raise RuntimeError("Set OPENAI_MODEL before using OpenAI goal understanding.")

    if client is None:
        if not settings.openai_api_key:
            raise RuntimeError("Set OPENAI_API_KEY before using OpenAI goal understanding.")
        client = OpenAI(api_key=settings.openai_api_key)

    response = client.responses.parse(
        model=selected_model,
        instructions=_INSTRUCTIONS,
        input=request.goal,
        text_format=GoalUnderstanding,
    )
    if response.output_parsed is None:
        raise ValueError("The OpenAI response did not contain a valid structured goal.")
    return response.output_parsed
