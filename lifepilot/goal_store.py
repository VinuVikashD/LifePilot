"""SQLite persistence and local-date helpers for independent personal goals."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from lifepilot.models import ActionPlan, validate_action_plan
from lifepilot.planning import legacy_task_id_aliases, plan_task_items


GOAL_PRIORITIES = ("urgent", "high", "medium", "low")
GOAL_STATUSES = ("active", "paused", "completed", "cancelled", "archived")


class PersistedGoal(BaseModel):
    goal_id: str
    dedupe_key: str
    original_goal: str
    category: str
    plan: ActionPlan
    created_at: datetime
    target_date: Optional[date] = None
    target_time: Optional[time] = None
    priority: str = "medium"
    priority_reason: str = "User-selected priority."
    status: str = "active"
    completed_task_ids: set[str] = Field(default_factory=set)
    schedule_entries: list[dict] = Field(default_factory=list)


def goal_dedupe_key(goal: str, plan: ActionPlan) -> str:
    normalized = " ".join(goal.casefold().split())
    identity = f"{normalized}\0{plan.available_minutes}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def infer_local_target_date(goal: str, *, today: Optional[date] = None) -> Optional[date]:
    """Read only explicit today/tomorrow/ISO-date phrases; never invent deadlines."""
    local_today = today or datetime.now().astimezone().date()
    text = goal.casefold()
    if re.search(r"\btomorrow\b", text):
        return local_today + timedelta(days=1)
    if re.search(r"\btoday\b", text):
        return local_today
    match = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", text)
    if match:
        try:
            return date(*(int(value) for value in match.groups()))
        except ValueError:
            return None
    return None


def infer_local_target_time(goal: str) -> Optional[time]:
    """Read an explicit 12-hour clock time without guessing an AM/PM value."""
    match = re.search(r"\b(1[0-2]|0?[1-9])(?::([0-5][0-9]))?\s*(am|pm)\b", goal.casefold())
    if not match:
        return None
    hour = int(match.group(1)) % 12
    if match.group(3) == "pm":
        hour += 12
    return time(hour, int(match.group(2) or 0))


def goal_deadline_datetime(
    target_date: Optional[date], target_time: Optional[time] = None, *, tzinfo=None
) -> Optional[datetime]:
    """Return a local-aware deadline; date-only deadlines end at 11:59 PM."""
    if target_date is None:
        return None
    local_zone = tzinfo or datetime.now().astimezone().tzinfo
    return datetime.combine(target_date, target_time or time(23, 59), tzinfo=local_zone)


def format_goal_date(target_date: Optional[date], *, empty_label: str = "No date set") -> str:
    """Format only the persisted goal date; scheduler placement dates stay separate."""
    return target_date.isoformat() if target_date is not None else empty_label


def format_goal_deadline(
    target_date: Optional[date], target_time: Optional[time],
    *, empty_label: str = "No date set",
) -> str:
    """Format the saved deadline only; date-only deadlines default to local 11:59 PM."""
    if target_date is None:
        return empty_label
    if target_time is None:
        return f"{target_date.isoformat()} (date only; 11:59 PM local default)"
    return f"{target_date.isoformat()} at {target_time.strftime('%I:%M %p').lstrip('0')} local time"


class SQLiteGoalStore:
    """Separate durable store for all plans; travel monitoring remains optional."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS personal_goals (
                    goal_id TEXT PRIMARY KEY, dedupe_key TEXT NOT NULL UNIQUE,
                    original_goal TEXT NOT NULL, category TEXT NOT NULL,
                    plan_json TEXT NOT NULL, created_at TEXT NOT NULL,
                    target_date TEXT, target_time TEXT, priority TEXT NOT NULL,
                    priority_reason TEXT NOT NULL, status TEXT NOT NULL,
                    completed_task_ids_json TEXT NOT NULL DEFAULT '[]',
                    schedule_json TEXT NOT NULL DEFAULT '[]'
                )"""
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(personal_goals)")}
            if "schedule_json" not in columns:
                connection.execute(
                    "ALTER TABLE personal_goals ADD COLUMN schedule_json TEXT NOT NULL DEFAULT '[]'"
                )
            if "target_time" not in columns:
                connection.execute("ALTER TABLE personal_goals ADD COLUMN target_time TEXT")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS personal_goal_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            self._migrate_legacy_task_ids(connection)

    @staticmethod
    def _migrate_legacy_task_ids(connection: sqlite3.Connection) -> None:
        """Persist stable task IDs and remap legacy group/index progress keys."""
        rows = connection.execute(
            "SELECT goal_id,plan_json,completed_task_ids_json FROM personal_goals"
        ).fetchall()
        for row in rows:
            raw_plan = json.loads(row["plan_json"])
            plan = validate_action_plan(raw_plan)
            plan_task_records = list(raw_plan.get("tasks", [])) + list(
                raw_plan.get("deferred_tasks", [])
            )
            goal_task_records = raw_plan.get("goal", {}).get("tasks", [])
            missing_ids = any(
                "task_id" not in task
                for task in plan_task_records + list(goal_task_records)
            )
            aliases = legacy_task_id_aliases(plan)
            completed = set(json.loads(row["completed_task_ids_json"] or "[]"))
            remapped = {aliases.get(task_id, task_id) for task_id in completed}
            if missing_ids or remapped != completed:
                connection.execute(
                    "UPDATE personal_goals SET plan_json=?,completed_task_ids_json=? "
                    "WHERE goal_id=?",
                    (plan.model_dump_json(), json.dumps(sorted(remapped)), row["goal_id"]),
                )

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def get_daily_capacity(self, default: int = 120) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM personal_goal_settings WHERE key='daily_capacity_minutes'"
            ).fetchone()
        return int(row["value"]) if row else default

    def set_daily_capacity(self, minutes: int) -> None:
        if not 15 <= minutes <= 720:
            raise ValueError("Daily planning capacity must be 15 to 720 minutes.")
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO personal_goal_settings(key,value) VALUES('daily_capacity_minutes',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(minutes),),
            )

    def save_schedule(self, goal_id: str, entries: list[dict]) -> bool:
        with self._connect() as connection:
            return connection.execute(
                "UPDATE personal_goals SET schedule_json=? WHERE goal_id=?",
                (json.dumps(entries, sort_keys=True), goal_id),
            ).rowcount == 1

    def save_plan(
        self, plan: ActionPlan, *, target_date: Optional[date] = None,
        target_time: Optional[time] = None,
        priority: str = "medium", priority_reason: str = "User-selected priority.",
        now: Optional[datetime] = None,
    ) -> PersistedGoal:
        if priority not in GOAL_PRIORITIES:
            raise ValueError("Choose Urgent, High, Medium, or Low priority.")
        if target_time is not None and target_date is None:
            raise ValueError("A deadline time requires a planned date or deadline date.")
        plan = validate_action_plan(plan)
        local_now = (now or datetime.now().astimezone()).astimezone()
        key = goal_dedupe_key(plan.goal.goal, plan)
        goal_id = key[:24]
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO personal_goals
                   (goal_id,dedupe_key,original_goal,category,plan_json,created_at,
                     target_date,target_time,priority,priority_reason,status,completed_task_ids_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'active','[]')
                   ON CONFLICT(dedupe_key) DO UPDATE SET plan_json=excluded.plan_json,
                     category=excluded.category,target_date=excluded.target_date,
                     target_time=excluded.target_time,
                    priority=excluded.priority,priority_reason=excluded.priority_reason""",
                (goal_id, key, plan.goal.goal, plan.goal.category, plan.model_dump_json(),
                 local_now.isoformat(), target_date.isoformat() if target_date else None,
                  target_time.isoformat() if target_time else None, priority, priority_reason),
            )
        return self.get_by_dedupe_key(key)

    def list_goals(self, *, include_history: bool = False) -> list[PersistedGoal]:
        query = "SELECT * FROM personal_goals"
        if not include_history:
            query += " WHERE status IN ('active','paused')"
        query += " ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, target_date IS NULL, target_date, created_at"
        with self._connect() as connection:
            rows = connection.execute(query).fetchall()
        return [self._from_row(row) for row in rows]

    def get_by_dedupe_key(self, key: str) -> PersistedGoal:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM personal_goals WHERE dedupe_key=?", (key,)
            ).fetchone()
        if row is None:
            raise KeyError("Saved goal was not found.")
        return self._from_row(row)

    def set_status(self, goal_id: str, status: str) -> bool:
        if status not in GOAL_STATUSES:
            raise ValueError("Unknown goal status.")
        with self._connect() as connection:
            return connection.execute(
                "UPDATE personal_goals SET status=? WHERE goal_id=?", (status, goal_id)
            ).rowcount == 1

    def set_target_date(self, goal_id: str, target_date: Optional[date]) -> bool:
        with self._connect() as connection:
            return connection.execute(
                "UPDATE personal_goals SET target_date=?, target_time=CASE WHEN ? IS NULL "
                "THEN NULL ELSE target_time END WHERE goal_id=?",
                (target_date.isoformat() if target_date else None,
                 target_date.isoformat() if target_date else None, goal_id),
            ).rowcount == 1

    def set_target_deadline(
        self, goal_id: str, target_date: Optional[date], target_time: Optional[time] = None
    ) -> bool:
        if target_time is not None and target_date is None:
            raise ValueError("A deadline time requires a planned date or deadline date.")
        with self._connect() as connection:
            return connection.execute(
                "UPDATE personal_goals SET target_date=?,target_time=? WHERE goal_id=?",
                (target_date.isoformat() if target_date else None,
                 target_time.isoformat() if target_time else None, goal_id),
            ).rowcount == 1

    def update_task_durations(self, goal_id: str, durations: dict[str, int]) -> bool:
        """Persist exact user-entered task durations and keep ActionPlan invariants."""
        goals = self.list_goals(include_history=True)
        goal = next((item for item in goals if item.goal_id == goal_id), None)
        if goal is None:
            return False
        if not durations:
            return True
        if any(
            not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 480
            for minutes in durations.values()
        ):
            raise ValueError("Task durations must be whole numbers from 1 to 480 minutes.")

        plan_data = goal.plan.model_dump(mode="python")
        valid_ids = {
            task.get("task_id")
            for group in (plan_data["tasks"], plan_data["deferred_tasks"], plan_data["goal"]["tasks"])
            for task in group
        }
        if set(durations) - valid_ids:
            raise ValueError("A selected task is not part of this saved plan.")
        for group in (plan_data["tasks"], plan_data["deferred_tasks"], plan_data["goal"]["tasks"]):
            for task in group:
                if task.get("task_id") in durations:
                    task["estimated_minutes"] = durations[task["task_id"]]

        planned_total = sum(task["estimated_minutes"] for task in plan_data["tasks"])
        if planned_total > plan_data["available_minutes"]:
            raise ValueError(
                f"These durations total {planned_total} minutes, above the plan's "
                f"{plan_data['available_minutes']}-minute available-time limit. "
                "No duration was changed. Defer a task or revise the durations before saving."
            )
        plan_data["total_estimated_minutes"] = planned_total
        plan_data["unused_minutes"] = plan_data["available_minutes"] - planned_total
        plan_data["is_complete"] = not plan_data["deferred_tasks"]
        plan_data["limitation"] = (
            plan_data.get("limitation") or "Some tasks are deferred until more time is available."
            if plan_data["deferred_tasks"] else None
        )
        updated_plan = validate_action_plan(plan_data)
        with self._connect() as connection:
            return connection.execute(
                "UPDATE personal_goals SET plan_json=? WHERE goal_id=?",
                (updated_plan.model_dump_json(), goal_id),
            ).rowcount == 1

    def set_priority(self, goal_id: str, priority: str) -> bool:
        if priority not in GOAL_PRIORITIES:
            raise ValueError("Choose Urgent, High, Medium, or Low priority.")
        with self._connect() as connection:
            return connection.execute(
                "UPDATE personal_goals SET priority=? WHERE goal_id=?",
                (priority, goal_id),
            ).rowcount == 1

    def set_task_completed(self, goal_id: str, task_id: str, completed: bool) -> bool:
        goal = next((item for item in self.list_goals(include_history=True) if item.goal_id == goal_id), None)
        if goal is None:
            return False
        valid_ids = {task_id for task_id, _, _ in plan_task_items(goal.plan)}
        if task_id not in valid_ids:
            raise ValueError("Task is not part of this plan.")
        completed_ids = set(goal.completed_task_ids)
        if completed:
            completed_ids.add(task_id)
        else:
            completed_ids.discard(task_id)
        with self._connect() as connection:
            return connection.execute(
                "UPDATE personal_goals SET completed_task_ids_json=? WHERE goal_id=?",
                (json.dumps(sorted(completed_ids)), goal_id),
            ).rowcount == 1

    @staticmethod
    def _from_row(row: sqlite3.Row) -> PersistedGoal:
        return PersistedGoal(
            goal_id=row["goal_id"], dedupe_key=row["dedupe_key"],
            original_goal=row["original_goal"], category=row["category"],
            plan=ActionPlan.model_validate_json(row["plan_json"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            target_date=date.fromisoformat(row["target_date"]) if row["target_date"] else None,
            target_time=time.fromisoformat(row["target_time"]) if row["target_time"] else None,
            priority=row["priority"], priority_reason=row["priority_reason"],
            status=row["status"],
            completed_task_ids=set(json.loads(row["completed_task_ids_json"])),
            schedule_entries=json.loads(row["schedule_json"] or "[]"),
        )
