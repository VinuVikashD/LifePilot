"""Local deterministic goal parsing used by the credential-free demo."""

import re

from lifepilot.models import Category, GoalRequest, GoalTask, GoalUnderstanding
from lifepilot.travel import parse_travel_intent


_CATEGORY_TERMS: dict[Category, tuple[str, ...]] = {
    "interview": ("interview", "job interview", "technical interview", "behavioral interview"),
    "travel": ("travel", "trip", "vacation", "holiday", "itinerary", "flight", "road trip"),
    "activity": ("badminton", "gym", "shopping", "appointment", "practice", "workout", "class"),
    "study": ("study", "exam", "course", "learn", "revision", "assignment", "homework"),
    "work": ("work", "project", "meeting", "report", "career", "job", "presentation"),
    "health": ("health", "exercise", "workout", "sleep", "walk", "fitness", "run"),
    "personal": ("home", "family", "personal", "clean", "organize", "errand", "shopping"),
}
_TASK_COMPLETION_TERMS = (
    "finish", "complete", "submit", "wrap up", "to-do", "todo", "get done", "task list"
)


def _has_term(goal: str, term: str) -> bool:
    return bool(re.search(r"\b" + re.escape(term) + r"\b", goal, re.I))


def _infer_category(goal: str) -> Category:
    lowered = goal.lower()
    if parse_travel_intent(goal).is_navigation_goal:
        return "travel"
    # Specific intent categories take precedence over broad words such as study/work.
    for category in ("interview", "travel", "activity", "study", "work", "health", "personal"):
        if any(_has_term(lowered, term) for term in _CATEGORY_TERMS[category]):
            return category
    if any(_has_term(lowered, term) for term in _TASK_COMPLETION_TERMS):
        return "task"
    return "general"


def _extract_constraints(goal: str) -> list[str]:
    constraints: list[str] = []
    time_match = re.search(r"\b(?:in|within|under|less than)\s+(\d+)\s*(minutes?|mins?|hours?|hrs?)\b", goal, re.I)
    if time_match:
        constraints.append(f"Time limit stated in goal: {time_match.group(0)}")

    deadline_match = re.search(
        r"\b(?:by|before|on)\s+(today|tonight|tomorrow|this week|next week|\w+day)\b",
        goal,
        re.I,
    )
    if deadline_match:
        constraints.append(f"Deadline stated in goal: {deadline_match.group(0)}")

    for phrase in ("without a budget", "on a budget", "at home", "no equipment", "beginner"):
        if phrase in goal.lower():
            constraints.append(f"Preference stated in goal: {phrase}")
    return constraints


def _task(title: str, priority: str, minutes: int, rationale: str) -> GoalTask:
    return GoalTask(
        title=title,
        priority=priority,  # type: ignore[arg-type]
        estimated_minutes=minutes,
        rationale=rationale,
    )


def _tasks_for(goal: str, category: str) -> list[GoalTask]:
    lowered = goal.lower()
    if category == "interview":
        language = "Python " if "python" in lowered else ""
        return [
            _task(
                f"Review {language}fundamentals most likely to come up",
                "high",
                20,
                f"Refreshes core concepts for the interview goal: {goal}.",
            ),
            _task(
                f"Practice timed {language}coding problems and explain your approach",
                "high",
                40,
                "Builds problem-solving fluency and clear technical communication.",
            ),
            _task(
                "Prepare role-specific questions and examples from your experience",
                "medium",
                25,
                "Connects your preparation to the role and likely interview topics.",
            ),
            _task(
                "Run a mock interview and review your weakest answers",
                "medium",
                30,
                "Practises answering under interview conditions and identifies gaps.",
            ),
        ]

    if category == "travel":
        return [
            _task("Confirm travel dates, destination, and booking status", "high", 15, f"Establishes the essentials for: {goal}."),
            _task("Check required documents, local transport, and arrival details", "high", 25, "Catches practical dependencies before departure."),
            _task("Build a simple day-by-day itinerary around the main priorities", "medium", 30, "Reserves time for the most important trip activities."),
            _task("Prepare a packing and departure checklist", "low", 20, "Makes the final preparation easy to verify."),
        ]

    if category == "task":
        return [
            _task(f"Define the done condition for: {goal}", "high", 10, "Makes completion observable and specific."),
            _task("List prerequisites and choose the first actionable step", "high", 15, "Removes blockers before work begins."),
            _task(f"Complete the highest-priority part of: {goal}", "high", 30, "Directs the available time toward finishing the requested task."),
            _task("Check the result and record anything still outstanding", "medium", 10, "Confirms whether the task is complete or needs follow-up."),
        ]

    if category == "activity":
        activity = next(
            (term for term in ("badminton", "gym", "shopping", "appointment", "practice", "workout", "class") if term in lowered),
            "activity",
        )
        return [
            _task(f"Prepare what you need for {activity}", "medium", 10, "Makes the activity easier to start on time."),
            _task(f"Complete the planned {activity} activity", "high", 45, f"Uses the main work block for: {goal}."),
            _task("Record a quick note about follow-up or next time", "low", 5, "Keeps any next action visible."),
        ]

    if category == "study":
        if "assignment" in lowered or "homework" in lowered:
            return [
                _task("Read the assignment prompt and list its requirements", "high", 15, f"Clarifies what ‘{goal}’ needs to deliver."),
                _task("Create a short outline for the required answer", "high", 20, "Turns the requirements into a manageable structure."),
                _task("Complete one focused section of the assignment", "medium", 30, "Makes visible progress on the requested coursework."),
                _task("Check the work against the prompt", "low", 15, "Catches missed requirements before submission."),
            ]
        return [
            _task("List the exam topics and mark the least familiar ones", "high", 15, f"Narrows ‘{goal}’ into the topics that need the most attention."),
            _task("Review one high-priority topic using your course notes", "high", 25, "Builds understanding before timed practice."),
            _task("Answer practice questions on that topic", "medium", 25, "Tests recall and application rather than passive reading."),
            _task("Check answers and record topics to revisit", "low", 15, "Creates a concrete follow-up list for the next study block."),
        ]

    if category == "work":
        if "report" in lowered or "presentation" in lowered:
            artifact = "report" if "report" in lowered else "presentation"
            return [
                _task(f"Define the audience and outcome for the {artifact}", "high", 15, f"Makes the purpose of ‘{goal}’ explicit."),
                _task(f"Gather the key evidence for the {artifact}", "high", 25, "Collects material before drafting."),
                _task(f"Draft one main section of the {artifact}", "medium", 30, "Creates a reviewable first version."),
                _task(f"Review the {artifact} for gaps and next steps", "low", 15, "Identifies what remains before it is ready."),
            ]
        return [
            _task("Write the project outcome and its next milestone", "high", 15, f"Defines what progress on ‘{goal}’ means."),
            _task("Break the milestone into its smallest deliverable", "high", 20, "Makes the work specific enough to start."),
            _task("Complete one focused piece of the deliverable", "medium", 30, "Turns planning into direct project progress."),
            _task("Record blockers and the next owner or action", "low", 10, "Keeps the project moving after this work block."),
        ]

    if category == "health":
        if "sleep" in lowered:
            return [
                _task("Choose one sleep routine change that fits tonight", "high", 10, f"Keeps ‘{goal}’ focused on a manageable behavior."),
                _task("Prepare the room and items needed for that routine", "medium", 15, "Reduces friction when it is time to wind down."),
                _task("Set a consistent wind-down reminder", "low", 5, "Makes the intended routine easier to repeat."),
            ]
        activity = "walk" if "walk" in lowered else "workout" if "workout" in lowered or "exercise" in lowered or "run" in lowered else "health habit"
        return [
            _task(f"Choose a safe, suitable {activity} for today", "high", 10, f"Adapts ‘{goal}’ to your current time and setting."),
            _task(f"Complete a short {activity} session at a comfortable pace", "high", 25, "Focuses on a realistic first session rather than an aggressive target."),
            _task("Note how it felt and choose a next session", "medium", 5, "Supports steady adjustment over time."),
        ]

    if category == "personal":
        if "clean" in lowered or "organize" in lowered or "organise" in lowered:
            area = "one small area" if not re.search(r"\b(room|desk|kitchen|closet|wardrobe)\b", lowered) else next(
                (word for word in ("room", "desk", "kitchen", "closet", "wardrobe") if word in lowered),
                "one small area",
            )
            return [
                _task(f"Choose one section of the {area} to reset", "high", 10, f"Scopes ‘{goal}’ so it can fit a single work block."),
                _task(f"Sort items in that section into keep, move, and remove", "high", 20, "Creates a clear sorting decision for each item."),
                _task(f"Put away the kept items and clear the {area}", "medium", 15, "Completes a visible improvement in the chosen area."),
            ]
        return [
            _task("List the specific outcome needed for this errand", "high", 10, f"Makes ‘{goal}’ actionable before you leave or begin."),
            _task("Gather the items or information needed", "medium", 10, "Prevents avoidable backtracking."),
            _task("Complete the first errand step and note what remains", "medium", 20, "Moves the task forward while making dependencies visible."),
        ]

    return [
        _task(f"Define what ‘done’ means for: {goal}", "high", 10, "Sets a clear finish point for this goal."),
        _task(f"Break ‘{goal}’ into one small, concrete step", "high", 15, "Converts the stated goal into work you can start."),
        _task("Complete that step and note the next action", "medium", 25, "Produces a useful result and a clear continuation."),
    ]


def understand_goal(text: str) -> GoalUnderstanding:
    """Parse a natural-language goal into structured demo-mode data."""
    request = GoalRequest(goal=text)
    category = _infer_category(request.goal)
    tasks = _tasks_for(request.goal, category)
    constraints = _extract_constraints(request.goal)

    # Time pressure in the goal raises the priority of the actionable steps.
    urgent = any(
        re.search(r"\b(?:today|tonight|tomorrow)\b", constraint, re.I)
        for constraint in constraints
    ) or any(re.search(r"\b(?:within|under|less than)\s+\d+\s*(?:minutes?|mins?)\b", c, re.I) for c in constraints)
    if urgent:
        promoted = {"low": "medium", "medium": "high", "high": "high"}
        tasks = [
            task.model_copy(update={"priority": promoted[task.priority]})
            for task in tasks
        ]

    return GoalUnderstanding(
        goal=request.goal,
        category=category,
        tasks=tasks,
        constraints=constraints,
    )
