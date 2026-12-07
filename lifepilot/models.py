"""Structured, validated data exchanged by goal understanding and planning."""

from typing import Any, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator


Category = Literal[
    "interview", "study", "task", "travel", "activity", "work", "health", "personal", "general"
]
Priority = Literal["high", "medium", "low"]


class GoalRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=1000)
    time_available_minutes: int = Field(default=120, ge=15, le=480)

    @field_validator("goal")
    @classmethod
    def strip_and_reject_blank_goal(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Goal cannot be blank.")
        return value


class GoalTask(BaseModel):
    task_id: str = Field(default_factory=lambda: uuid4().hex, min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=180)
    priority: Priority
    estimated_minutes: int = Field(gt=0, le=480)
    rationale: str = Field(min_length=1, max_length=300)


class GoalUnderstanding(BaseModel):
    goal: str = Field(min_length=1, max_length=1000)
    category: Category = "general"
    tasks: list[GoalTask] = Field(min_length=1, max_length=12)
    constraints: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("goal")
    @classmethod
    def strip_goal(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Goal cannot be blank.")
        return value


class ActionPlan(BaseModel):
    goal: GoalUnderstanding
    tasks: list[GoalTask] = Field(default_factory=list)
    deferred_tasks: list[GoalTask] = Field(default_factory=list)
    available_minutes: int = Field(ge=15, le=480)
    total_estimated_minutes: int = Field(ge=0, le=480)
    unused_minutes: int = Field(ge=0, le=480)
    time_explanation: str = Field(min_length=1)
    is_complete: bool
    limitation: Optional[str] = None

    @model_validator(mode="after")
    def validate_plan_durations(self) -> "ActionPlan":
        task_ids = [task.task_id for task in self.tasks + self.deferred_tasks]
        if len(task_ids) != len(set(task_ids)):
            raise ValueError("Task IDs must be unique within a plan version.")
        actual_total = sum(task.estimated_minutes for task in self.tasks)
        if self.total_estimated_minutes != actual_total:
            raise ValueError("total_estimated_minutes must match the planned tasks.")
        if actual_total > self.available_minutes:
            raise ValueError("Planned task durations exceed available time.")
        if self.unused_minutes != self.available_minutes - actual_total:
            raise ValueError("unused_minutes must equal available time minus planned time.")
        if self.is_complete != (not self.deferred_tasks):
            raise ValueError("is_complete must reflect whether tasks were deferred.")
        if not self.is_complete and not self.limitation:
            raise ValueError("A partial plan must explain its limitation.")
        return self


def validate_action_plan(value: Any) -> ActionPlan:
    """Validate plan data across Streamlit reloads and persistence boundaries.

    A Pydantic model instance from a reloaded module can have the same class
    name and fields as ``ActionPlan`` while having a different Python class
    identity. Convert model instances to ordinary Python data before
    validation so the canonical model and all of its validators are used.
    """
    if isinstance(value, (str, bytes, bytearray)):
        return ActionPlan.model_validate_json(value)
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python")
    return ActionPlan.model_validate(value)
