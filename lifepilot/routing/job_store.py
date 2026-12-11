"""SQLite persistence for explicitly opted-in route monitoring jobs."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional
from zoneinfo import ZoneInfo

from lifepilot.routing.base import GeocodedLocation, RouteRecommendation
from lifepilot.routing.monitoring import TrafficMonitoringThresholds
from lifepilot.models import ActionPlan, GoalUnderstanding, validate_action_plan
from lifepilot.planning import legacy_task_id_aliases, plan_task_items
from lifepilot.travel import TravelRouteRequest
from lifepilot.future_travel import FutureTravelAssessment


def default_monitoring_database_path() -> Path:
    """Return the project-local SQLite path shared by the UI and worker."""
    project_root = Path(__file__).resolve().parents[2]
    return project_root / ".lifepilot" / "monitoring.sqlite3"


def _aware_utc(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone.")
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _aware_utc(value, field_name="timestamp").isoformat()


def _sanitize_whatsapp_error_detail(value: Optional[str]) -> Optional[str]:
    """Bound provider diagnostics and remove common credential/personal-data forms."""
    if not isinstance(value, str) or not value.strip():
        return None
    detail = value[:1200]
    detail = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", detail)
    detail = re.sub(r"(?i)https?://\S+", "[URL omitted]", detail)
    detail = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[email omitted]", detail)
    detail = re.sub(r"\b(?:EA[A-Za-z0-9]{20,}|[A-Za-z0-9_-]{40,})\b", "[token omitted]", detail)
    detail = re.sub(r"(?<!\w)\+?\d[\d\s().-]{6,}\d(?!\w)", "[number omitted]", detail)
    detail = re.sub(r"[\x00-\x1f\x7f]", " ", detail)
    detail = re.sub(r"\s+", " ", detail).strip()
    return detail[:360] or None


@dataclass(frozen=True)
class MonitoringJob:
    """Persisted job data passed between the store and worker."""

    job_id: str
    status: str
    request: TravelRouteRequest
    origin: GeocodedLocation
    destination: GeocodedLocation
    thresholds: TrafficMonitoringThresholds
    created_at: datetime
    updated_at: datetime
    next_check_at: datetime
    cutoff_at: Optional[datetime]
    check_interval_seconds: int
    trip_key: Optional[str] = None
    last_successful_route: Optional[RouteRecommendation] = None
    last_arrival_feasible: Optional[bool] = None
    last_checked_at: Optional[datetime] = None
    last_check_status: Optional[str] = None
    error_category: Optional[str] = None
    retry_count: int = 0
    retry_after: Optional[datetime] = None
    notifications_enabled: bool = False
    last_notification_signature: Optional[str] = None
    last_notification_at: Optional[datetime] = None
    notification_error_category: Optional[str] = None
    previous_duration_minutes: Optional[int] = None
    latest_duration_minutes: Optional[int] = None
    duration_change_minutes: Optional[int] = None
    duration_change_percent: Optional[float] = None
    significant_duration_increase: bool = False
    original_goal_understanding: Optional[GoalUnderstanding] = None
    original_plan: Optional[ActionPlan] = None
    planning_mode: Optional[str] = None
    replan_condition_active: bool = False
    active_replan_suggestion_id: Optional[str] = None
    active_plan_version: Optional[str] = None
    job_kind: str = "route"
    latest_future_assessment: Optional[FutureTravelAssessment] = None
    previous_future_assessment: Optional[FutureTravelAssessment] = None


@dataclass(frozen=True)
class ReplanSuggestion:
    """One persisted significant route-change event and its user decision."""

    suggestion_id: str
    job_id: str
    status: str
    created_at: datetime
    previous_duration_minutes: int
    latest_duration_minutes: int
    duration_change_minutes: int
    duration_change_percent: float
    revised_plan: Optional[ActionPlan] = None
    revised_plan_created_at: Optional[datetime] = None


class SQLiteMonitoringJobStore:
    """Small local job store with atomic claims to prevent concurrent checks."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS monitoring_jobs (
                    job_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL CHECK(status IN ('active','paused','cancelled','completed')),
                    request_json TEXT NOT NULL,
                    origin_json TEXT NOT NULL,
                    destination_json TEXT NOT NULL,
                    thresholds_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    next_check_at TEXT NOT NULL,
                    cutoff_at TEXT,
                    trip_key TEXT,
                    check_interval_seconds INTEGER NOT NULL CHECK(check_interval_seconds > 0),
                    last_successful_route_json TEXT,
                    last_arrival_feasible INTEGER,
                    last_checked_at TEXT,
                    last_check_status TEXT,
                    error_category TEXT,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    retry_after TEXT,
                    claim_token TEXT,
                    claimed_until TEXT,
                    opted_in_at TEXT NOT NULL,
                    notifications_enabled INTEGER NOT NULL DEFAULT 0,
                    last_notification_signature TEXT,
                    last_notification_at TEXT,
                    notification_error_category TEXT,
                    previous_duration_minutes INTEGER,
                    latest_duration_minutes INTEGER,
                    duration_change_minutes INTEGER,
                    duration_change_percent REAL,
                    significant_duration_increase INTEGER NOT NULL DEFAULT 0,
                    original_goal_understanding_json TEXT,
                    original_plan_json TEXT,
                    planning_mode TEXT,
                    replan_condition_active INTEGER NOT NULL DEFAULT 0,
                    active_replan_suggestion_id TEXT,
                    active_plan_version TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_monitoring_jobs_due
                ON monitoring_jobs(status, next_check_at, claimed_until);
                CREATE TABLE IF NOT EXISTS monitoring_replan_suggestions (
                    suggestion_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','accepted','dismissed','recovered')),
                    created_at TEXT NOT NULL,
                    previous_duration_minutes INTEGER NOT NULL,
                    latest_duration_minutes INTEGER NOT NULL,
                    duration_change_minutes INTEGER NOT NULL,
                    duration_change_percent REAL NOT NULL,
                    revised_plan_json TEXT,
                    revised_plan_created_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_replan_suggestions_job
                ON monitoring_replan_suggestions(job_id, created_at);
                CREATE TABLE IF NOT EXISTS monitoring_plan_progress (
                    job_id TEXT NOT NULL,
                    plan_version_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    completed INTEGER NOT NULL CHECK(completed IN (0,1)),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(job_id, plan_version_id, task_id)
                );
                CREATE TABLE IF NOT EXISTS whatsapp_alert_preferences (
                    preference_id INTEGER PRIMARY KEY CHECK(preference_id=1),
                    enabled INTEGER NOT NULL DEFAULT 0,
                    consent_confirmed INTEGER NOT NULL DEFAULT 0,
                    recipient_verified INTEGER NOT NULL DEFAULT 0,
                    recipient_number TEXT,
                    weather_enabled INTEGER NOT NULL DEFAULT 0,
                    traffic_enabled INTEGER NOT NULL DEFAULT 0,
                    appointments_enabled INTEGER NOT NULL DEFAULT 0,
                    cooldown_minutes INTEGER NOT NULL DEFAULT 60,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS whatsapp_alert_conditions (
                    job_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    active_signature TEXT,
                    last_attempt_at TEXT,
                    last_sent_at TEXT,
                    PRIMARY KEY(job_id,category)
                );
                CREATE TABLE IF NOT EXISTS whatsapp_notification_events (
                    event_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('SENT','FAILED','DISABLED')),
                    attempted_at TEXT NOT NULL,
                    accepted_at TEXT,
                    error_category TEXT,
                    provider_message_id TEXT,
                    provider_status_code INTEGER,
                    provider_error_code INTEGER,
                    provider_error_subcode INTEGER,
                    provider_error_type TEXT,
                    provider_error_detail TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_whatsapp_events_recent
                    ON whatsapp_notification_events(attempted_at DESC);
                """
            )
            whatsapp_columns = {
                row["name"] for row in connection.execute(
                    "PRAGMA table_info(whatsapp_notification_events)"
                )
            }
            if "provider_status_code" not in whatsapp_columns:
                connection.execute(
                    "ALTER TABLE whatsapp_notification_events "
                    "ADD COLUMN provider_status_code INTEGER"
                )
                whatsapp_columns.add("provider_status_code")
            for column, declaration in (
                ("provider_error_code", "INTEGER"),
                ("provider_error_subcode", "INTEGER"),
                ("provider_error_type", "TEXT"),
                ("provider_error_detail", "TEXT"),
            ):
                if column not in whatsapp_columns:
                    connection.execute(
                        f"ALTER TABLE whatsapp_notification_events "
                        f"ADD COLUMN {column} {declaration}"
                    )
            preference_columns = {
                row["name"] for row in connection.execute(
                    "PRAGMA table_info(whatsapp_alert_preferences)"
                )
            }
            if "recipient_verified" not in preference_columns:
                connection.execute(
                    "ALTER TABLE whatsapp_alert_preferences "
                    "ADD COLUMN recipient_verified INTEGER NOT NULL DEFAULT 0"
                )
            # Existing local databases from the worker-only phase are upgraded
            # additively; no job data is rewritten or discarded.
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(monitoring_jobs)")
            }
            if "cutoff_at" not in columns:
                connection.execute("ALTER TABLE monitoring_jobs ADD COLUMN cutoff_at TEXT")
            if "trip_key" not in columns:
                connection.execute("ALTER TABLE monitoring_jobs ADD COLUMN trip_key TEXT")
            for column, declaration in (
                ("notifications_enabled", "INTEGER NOT NULL DEFAULT 0"),
                ("last_notification_signature", "TEXT"),
                ("last_notification_at", "TEXT"),
                ("notification_error_category", "TEXT"),
                ("previous_duration_minutes", "INTEGER"),
                ("latest_duration_minutes", "INTEGER"),
                ("duration_change_minutes", "INTEGER"),
                ("duration_change_percent", "REAL"),
                ("significant_duration_increase", "INTEGER NOT NULL DEFAULT 0"),
                ("original_goal_understanding_json", "TEXT"),
                ("original_plan_json", "TEXT"),
                ("planning_mode", "TEXT"),
                ("replan_condition_active", "INTEGER NOT NULL DEFAULT 0"),
                ("active_replan_suggestion_id", "TEXT"),
                ("active_plan_version", "TEXT"),
                ("job_kind", "TEXT NOT NULL DEFAULT 'route'"),
                ("latest_future_assessment_json", "TEXT"),
                ("previous_future_assessment_json", "TEXT"),
            ):
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE monitoring_jobs ADD COLUMN {column} {declaration}"
                    )
            connection.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS idx_monitoring_jobs_active_trip
                   ON monitoring_jobs(trip_key)
                   WHERE trip_key IS NOT NULL AND status IN ('active','paused')"""
            )
            connection.execute(
                """UPDATE monitoring_jobs SET active_plan_version='original'
                   WHERE active_plan_version IS NULL AND original_plan_json IS NOT NULL"""
            )
            connection.execute(
                """UPDATE monitoring_jobs SET active_plan_version=(
                       SELECT suggestion_id FROM monitoring_replan_suggestions
                       WHERE monitoring_replan_suggestions.job_id=monitoring_jobs.job_id
                         AND status='accepted' AND revised_plan_json IS NOT NULL
                       ORDER BY revised_plan_created_at DESC LIMIT 1
                   )
                   WHERE original_plan_json IS NOT NULL AND EXISTS (
                       SELECT 1 FROM monitoring_replan_suggestions
                       WHERE monitoring_replan_suggestions.job_id=monitoring_jobs.job_id
                         AND status='accepted' AND revised_plan_json IS NOT NULL
                   )"""
            )
            self._migrate_legacy_task_ids(connection)

    @staticmethod
    def _migrate_legacy_task_ids(connection: sqlite3.Connection) -> None:
        """Upgrade stored plan tasks and completion rows without losing progress."""
        originals = connection.execute(
            "SELECT job_id,original_plan_json FROM monitoring_jobs "
            "WHERE original_plan_json IS NOT NULL"
        ).fetchall()
        for row in originals:
            SQLiteMonitoringJobStore._migrate_plan_task_ids(
                connection,
                row["job_id"],
                "original",
                row["original_plan_json"],
            )

        revised = connection.execute(
            "SELECT job_id,suggestion_id,revised_plan_json "
            "FROM monitoring_replan_suggestions WHERE revised_plan_json IS NOT NULL"
        ).fetchall()
        for row in revised:
            SQLiteMonitoringJobStore._migrate_plan_task_ids(
                connection,
                row["job_id"],
                row["suggestion_id"],
                row["revised_plan_json"],
                suggestion_id=row["suggestion_id"],
            )

    @staticmethod
    def _migrate_plan_task_ids(
        connection: sqlite3.Connection,
        job_id: str,
        plan_version_id: str,
        serialized_plan: str,
        *,
        suggestion_id: Optional[str] = None,
    ) -> None:
        raw_plan = json.loads(serialized_plan)
        plan = validate_action_plan(raw_plan)
        task_records = list(raw_plan.get("tasks", [])) + list(
            raw_plan.get("deferred_tasks", [])
        )
        goal_task_records = raw_plan.get("goal", {}).get("tasks", [])
        missing_ids = any(
            "task_id" not in task
            for task in task_records + list(goal_task_records)
        )
        if missing_ids:
            if suggestion_id is not None:
                connection.execute(
                    "UPDATE monitoring_replan_suggestions SET revised_plan_json=? "
                    "WHERE job_id=? AND suggestion_id=?",
                    (plan.model_dump_json(), job_id, suggestion_id),
                )
            else:
                connection.execute(
                    "UPDATE monitoring_jobs SET original_plan_json=? WHERE job_id=?",
                    (plan.model_dump_json(), job_id),
                )

        aliases = legacy_task_id_aliases(plan)
        for old_task_id, new_task_id in aliases.items():
            if old_task_id == new_task_id:
                continue
            old_row = connection.execute(
                "SELECT completed,updated_at FROM monitoring_plan_progress "
                "WHERE job_id=? AND plan_version_id=? AND task_id=?",
                (job_id, plan_version_id, old_task_id),
            ).fetchone()
            if old_row is None:
                continue
            connection.execute(
                """INSERT INTO monitoring_plan_progress
                   (job_id,plan_version_id,task_id,completed,updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(job_id,plan_version_id,task_id) DO UPDATE SET
                       completed=MAX(completed,excluded.completed),
                       updated_at=excluded.updated_at""",
                (
                    job_id,
                    plan_version_id,
                    new_task_id,
                    old_row["completed"],
                    old_row["updated_at"],
                ),
            )
            connection.execute(
                "DELETE FROM monitoring_plan_progress "
                "WHERE job_id=? AND plan_version_id=? AND task_id=?",
                (job_id, plan_version_id, old_task_id),
            )

    def create_job(
        self,
        *,
        opted_in: bool,
        origin_confirmed: bool,
        destination_confirmed: bool,
        request: TravelRouteRequest,
        origin: GeocodedLocation,
        destination: GeocodedLocation,
        thresholds: Optional[TrafficMonitoringThresholds] = None,
        initial_recommendation: Optional[RouteRecommendation] = None,
        initial_arrival_feasible: Optional[bool] = None,
        trip_key: Optional[str] = None,
        cutoff_at: Optional[datetime] = None,
        next_check_at: Optional[datetime] = None,
        check_interval_seconds: int = 300,
        notifications_enabled: bool = False,
        original_goal_understanding: Optional[GoalUnderstanding] = None,
        original_plan: Optional[ActionPlan] = None,
        planning_mode: Optional[str] = None,
        job_kind: str = "route",
        initial_future_assessment: Optional[FutureTravelAssessment] = None,
        now: Optional[datetime] = None,
    ) -> MonitoringJob:
        """Create an active job only after explicit consent and endpoint confirmation."""
        if not opted_in:
            raise ValueError("Explicit opt-in is required to create a monitoring job.")
        if not origin_confirmed or not destination_confirmed:
            raise ValueError("Confirm both origin and destination before monitoring.")
        if not 1 <= check_interval_seconds <= 86400:
            raise ValueError("Check interval must be between 1 second and 24 hours.")
        # Validate serialized input contracts before writing durable location data.
        request = TravelRouteRequest.model_validate(request)
        origin = GeocodedLocation.model_validate(origin)
        destination = GeocodedLocation.model_validate(destination)
        created = _aware_utc(now or datetime.now().astimezone(), field_name="now")
        due = _aware_utc(next_check_at or created, field_name="next_check_at")
        trip_cutoff = datetime.combine(
            request.requested_date,
            request.requested_time,
            tzinfo=ZoneInfo(request.timezone),
        )
        cutoff = _aware_utc(
            cutoff_at or trip_cutoff,
            field_name="cutoff_at",
        )
        if cutoff > _aware_utc(trip_cutoff, field_name="trip cutoff"):
            raise ValueError("Monitoring cutoff cannot be later than the requested trip time.")
        chosen_thresholds = thresholds or TrafficMonitoringThresholds()
        if job_kind not in {"route", "future_appointment"}:
            raise ValueError("Unsupported monitoring job type.")
        if job_kind == "future_appointment" and initial_future_assessment is None:
            raise ValueError("A future appointment needs an initial successful assessment.")
        if initial_future_assessment is not None:
            initial_future_assessment = FutureTravelAssessment.model_validate(
                initial_future_assessment
            )
        if (original_goal_understanding is None) != (original_plan is None):
            raise ValueError("Store both the original goal understanding and its plan.")
        if original_goal_understanding is not None:
            original_goal_understanding = GoalUnderstanding.model_validate(
                original_goal_understanding
            )
            original_plan = validate_action_plan(original_plan)
        job_id = uuid.uuid4().hex
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if trip_key:
                existing = connection.execute(
                    """SELECT * FROM monitoring_jobs WHERE trip_key=?
                       AND status IN ('active','paused') LIMIT 1""",
                    (trip_key,),
                ).fetchone()
                if existing:
                    return self._from_row(existing)
            connection.execute(
                """INSERT INTO monitoring_jobs (
                    job_id,status,request_json,origin_json,destination_json,
                    thresholds_json,created_at,updated_at,next_check_at,cutoff_at,trip_key,
                    check_interval_seconds,last_successful_route_json,
                    last_arrival_feasible,opted_in_at,notifications_enabled,
                    latest_duration_minutes,original_goal_understanding_json,
                    original_plan_json,planning_mode,active_plan_version
                    ,job_kind,latest_future_assessment_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job_id,
                    "active",
                    request.model_dump_json(),
                    origin.model_dump_json(),
                    destination.model_dump_json(),
                    chosen_thresholds.model_dump_json(),
                    _iso(created),
                    _iso(created),
                    _iso(due),
                    _iso(cutoff),
                    trip_key,
                    check_interval_seconds,
                    initial_recommendation.model_dump_json()
                    if initial_recommendation else None,
                    None if initial_arrival_feasible is None
                    else int(initial_arrival_feasible),
                    _iso(created),
                    int(bool(notifications_enabled)),
                    initial_recommendation.estimated_duration_minutes
                    if initial_recommendation else None,
                    original_goal_understanding.model_dump_json()
                    if original_goal_understanding else None,
                    original_plan.model_dump_json() if original_plan else None,
                    planning_mode,
                    "original" if original_plan else None,
                    job_kind,
                    initial_future_assessment.model_dump_json()
                    if initial_future_assessment else None,
                ),
            )
        job = self.get_job(job_id)
        assert job is not None
        return job

    def find_job_for_trip(
        self, trip_key: str, *, include_inactive: bool = False
    ) -> Optional[MonitoringJob]:
        """Find the latest job for a non-sensitive key, active/paused by default."""
        with self._connect() as connection:
            if include_inactive:
                row = connection.execute(
                    """SELECT * FROM monitoring_jobs WHERE trip_key=?
                       ORDER BY created_at DESC LIMIT 1""",
                    (trip_key,),
                ).fetchone()
            else:
                row = connection.execute(
                    """SELECT * FROM monitoring_jobs WHERE trip_key=?
                       AND status IN ('active','paused') LIMIT 1""",
                    (trip_key,),
                ).fetchone()
        return self._from_row(row) if row else None

    def list_jobs(
        self,
        *,
        include_cancelled: bool = True,
        status: Optional[str] = None,
    ) -> list[MonitoringJob]:
        """List persisted jobs, optionally filtering to one lifecycle status."""
        if status is not None and status not in {
            "active", "paused", "cancelled", "completed"
        }:
            raise ValueError("Unknown monitoring job status.")
        query = "SELECT * FROM monitoring_jobs"
        conditions: list[str] = []
        params: list[object] = []
        if not include_cancelled:
            conditions.append("status != 'cancelled'")
        if status is not None:
            conditions.append("status=?")
            params.append(status)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY created_at DESC"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._from_row(row) for row in rows]

    def get_job(self, job_id: str) -> Optional[MonitoringJob]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM monitoring_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._from_row(row) if row else None

    def get_whatsapp_preferences(self) -> dict:
        """Read local WhatsApp consent and alert settings; credentials stay in env."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM whatsapp_alert_preferences WHERE preference_id=1"
            ).fetchone()
        if row is None:
            return {
                "enabled": False, "consent_confirmed": False,
                "recipient_verified": False,
                "recipient_number": None, "weather_enabled": False,
                "traffic_enabled": False, "appointments_enabled": False,
                "cooldown_minutes": 60, "updated_at": None,
            }
        return {
            "enabled": bool(row["enabled"]),
            "consent_confirmed": bool(row["consent_confirmed"]),
            "recipient_verified": bool(row["recipient_verified"]),
            "recipient_number": row["recipient_number"],
            "weather_enabled": bool(row["weather_enabled"]),
            "traffic_enabled": bool(row["traffic_enabled"]),
            "appointments_enabled": bool(row["appointments_enabled"]),
            "cooldown_minutes": int(row["cooldown_minutes"]),
            "updated_at": datetime.fromisoformat(row["updated_at"]),
        }

    def save_whatsapp_preferences(
        self, *, recipient_number: str, enabled: bool, consent_confirmed: bool,
        recipient_verified: bool = False,
        weather_enabled: bool, traffic_enabled: bool, appointments_enabled: bool,
        cooldown_minutes: int = 60, now: Optional[datetime] = None,
    ) -> dict:
        """Persist explicit consent and category switches without storing credentials."""
        from lifepilot.routing.whatsapp import validate_recipient_number

        if not 1 <= cooldown_minutes <= 1440:
            raise ValueError("WhatsApp alert cooldown must be between 1 and 1440 minutes.")
        normalized_number = validate_recipient_number(recipient_number)
        if enabled and not consent_confirmed:
            raise ValueError("Explicit WhatsApp consent is required before enabling alerts.")
        timestamp = _iso(now or datetime.now().astimezone())
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT recipient_number FROM whatsapp_alert_preferences WHERE preference_id=1"
            ).fetchone()
            if existing is not None and existing["recipient_number"] != normalized_number:
                recipient_verified = False
            connection.execute(
                """INSERT INTO whatsapp_alert_preferences (
                    preference_id,enabled,consent_confirmed,recipient_verified,recipient_number,
                    weather_enabled,traffic_enabled,appointments_enabled,
                    cooldown_minutes,updated_at
                ) VALUES (1,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(preference_id) DO UPDATE SET
                    enabled=excluded.enabled,consent_confirmed=excluded.consent_confirmed,
                    recipient_verified=excluded.recipient_verified,
                    recipient_number=excluded.recipient_number,
                    weather_enabled=excluded.weather_enabled,
                    traffic_enabled=excluded.traffic_enabled,
                    appointments_enabled=excluded.appointments_enabled,
                    cooldown_minutes=excluded.cooldown_minutes,updated_at=excluded.updated_at""",
                (
                    int(bool(enabled)), int(bool(consent_confirmed)),
                    int(bool(recipient_verified)), normalized_number,
                    int(bool(weather_enabled)), int(bool(traffic_enabled)),
                    int(bool(appointments_enabled)), cooldown_minutes, timestamp,
                ),
            )
            connection.execute(
                "UPDATE whatsapp_alert_conditions SET active_signature=NULL"
            )
        return self.get_whatsapp_preferences()

    def whatsapp_alert_permitted(
        self, job_id: str, category: str, signature: str, *,
        now: datetime, cooldown_minutes: int,
    ) -> bool:
        """Deduplicate an active alert and apply per-job/category cooldown."""
        current = _aware_utc(now, field_name="now")
        with self._connect() as connection:
            row = connection.execute(
                """SELECT active_signature,last_attempt_at FROM whatsapp_alert_conditions
                   WHERE job_id=? AND category=?""", (job_id, category)
            ).fetchone()
        if row is None:
            return True
        if row["active_signature"] == signature:
            return False
        last_attempt = row["last_attempt_at"]
        if last_attempt:
            elapsed = current - datetime.fromisoformat(last_attempt).astimezone(timezone.utc)
            if elapsed < timedelta(minutes=cooldown_minutes):
                return False
        return True

    def record_whatsapp_notification(
        self, job_id: str, category: str, signature: str, *, status: str,
        now: datetime, error_category: Optional[str] = None,
        provider_message_id: Optional[str] = None,
        provider_status_code: Optional[int] = None,
        provider_error_code: Optional[int] = None,
        provider_error_subcode: Optional[int] = None,
        provider_error_type: Optional[str] = None,
        provider_error_detail: Optional[str] = None,
    ) -> None:
        """Append safe delivery state and update dedupe/cooldown state atomically."""
        if status not in {"SENT", "FAILED", "DISABLED"}:
            raise ValueError("Unsupported WhatsApp notification status.")
        attempted = _iso(now)
        accepted = attempted if status == "SENT" else None
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO whatsapp_notification_events (
                    event_id,job_id,category,signature,status,attempted_at,
                    accepted_at,error_category,provider_message_id,provider_status_code,
                    provider_error_code,provider_error_subcode,provider_error_type,
                    provider_error_detail
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex, job_id, category, signature, status,
                 attempted, accepted, error_category, provider_message_id,
                 provider_status_code,
                 provider_error_code if isinstance(provider_error_code, int) and not isinstance(provider_error_code, bool) else None,
                 provider_error_subcode if isinstance(provider_error_subcode, int) and not isinstance(provider_error_subcode, bool) else None,
                 provider_error_type[:48] if isinstance(provider_error_type, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", provider_error_type) else None,
                 _sanitize_whatsapp_error_detail(provider_error_detail)),
            )
            connection.execute(
                """INSERT INTO whatsapp_alert_conditions (
                    job_id,category,active_signature,last_attempt_at,last_sent_at
                ) VALUES (?,?,?,?,?) ON CONFLICT(job_id,category) DO UPDATE SET
                    active_signature=CASE WHEN excluded.active_signature IS NULL
                        THEN whatsapp_alert_conditions.active_signature
                        ELSE excluded.active_signature END,
                    last_attempt_at=excluded.last_attempt_at,
                    last_sent_at=COALESCE(excluded.last_sent_at,
                        whatsapp_alert_conditions.last_sent_at)""",
                (
                    job_id, category,
                    signature if status in {"SENT", "DISABLED"} else None,
                    attempted if status != "DISABLED" else None,
                    accepted,
                ),
            )

    def record_whatsapp_dry_run_condition(
        self, job_id: str, category: str, signature: str, *, now: datetime,
    ) -> None:
        """Update dedupe/cooldown state for a dry-run without recording delivery."""
        attempted = _iso(now)
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO whatsapp_alert_conditions (
                    job_id,category,active_signature,last_attempt_at,last_sent_at
                ) VALUES (?,?,?,?,NULL) ON CONFLICT(job_id,category) DO UPDATE SET
                    active_signature=excluded.active_signature,
                    last_attempt_at=excluded.last_attempt_at""",
                (job_id, category, signature, attempted),
            )

    def clear_whatsapp_alert_condition(self, job_id: str, category: str) -> None:
        """Reset dedupe when the underlying weather/traffic condition recovers."""
        with self._connect() as connection:
            connection.execute(
                """UPDATE whatsapp_alert_conditions SET active_signature=NULL
                   WHERE job_id=? AND category=?""", (job_id, category)
            )

    def latest_whatsapp_notification(self, job_id: Optional[str] = None) -> Optional[dict]:
        with self._connect() as connection:
            if job_id is None:
                row = connection.execute(
                    "SELECT * FROM whatsapp_notification_events ORDER BY attempted_at DESC LIMIT 1"
                ).fetchone()
            else:
                row = connection.execute(
                    """SELECT * FROM whatsapp_notification_events WHERE job_id=?
                       ORDER BY attempted_at DESC LIMIT 1""", (job_id,)
                ).fetchone()
        if row is None:
            return None
        return {
            "job_id": row["job_id"], "category": row["category"],
            "status": row["status"], "attempted_at": datetime.fromisoformat(row["attempted_at"]),
            "accepted_at": datetime.fromisoformat(row["accepted_at"]) if row["accepted_at"] else None,
            "error_category": row["error_category"],
            "provider_status_code": row["provider_status_code"],
            "provider_error_code": row["provider_error_code"],
            "provider_error_subcode": row["provider_error_subcode"],
            "provider_error_type": row["provider_error_type"],
            "provider_error_detail": row["provider_error_detail"],
        }

    def notification_permitted(
        self,
        job_id: str,
        signature: str,
        *,
        now: datetime,
        cooldown_minutes: int,
    ) -> bool:
        """Return whether a consented active job may submit this alert now."""
        if cooldown_minutes < 0:
            raise ValueError("Notification cooldown cannot be negative.")
        current = _aware_utc(now, field_name="now")
        with self._connect() as connection:
            row = connection.execute(
                """SELECT status,notifications_enabled,last_notification_signature,
                          last_notification_at FROM monitoring_jobs WHERE job_id=?""",
                (job_id,),
            ).fetchone()
        if not row or row["status"] != "active" or not row["notifications_enabled"]:
            return False
        if row["last_notification_signature"] == signature:
            return False
        last_at = row["last_notification_at"]
        if last_at:
            elapsed = current - datetime.fromisoformat(last_at).astimezone(timezone.utc)
            if elapsed < timedelta(minutes=cooldown_minutes):
                return False
        return True

    def clear_notification_signature(self, job_id: str) -> bool:
        """Allow a future recurrence to alert again after the condition clears."""
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET last_notification_signature=NULL
                   WHERE job_id=? AND status='active'""",
                (job_id,),
            )
        return cursor.rowcount == 1

    def record_notification_sent(
        self, job_id: str, signature: str, *, now: datetime
    ) -> bool:
        timestamp = _iso(now)
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET last_notification_signature=?,
                   last_notification_at=?,notification_error_category=NULL
                   WHERE job_id=? AND status='active' AND notifications_enabled=1""",
                (signature, timestamp, job_id),
            )
        return cursor.rowcount == 1

    def record_notification_failure(self, job_id: str) -> bool:
        """Record a fixed safe failure category without touching route state."""
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET notification_error_category='delivery_failed'
                   WHERE job_id=? AND status='active' AND notifications_enabled=1""",
                (job_id,),
            )
        return cursor.rowcount == 1

    def set_notifications_enabled(self, job_id: str, enabled: bool) -> bool:
        """Persist an explicit notification preference for an existing job."""
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET notifications_enabled=?,
                   last_notification_signature=CASE WHEN ?=0 THEN NULL
                       ELSE last_notification_signature END,
                   notification_error_category=NULL
                   WHERE job_id=? AND status IN ('active','paused')""",
                (int(bool(enabled)), int(bool(enabled)), job_id),
            )
        return cursor.rowcount == 1

    def pause_job(self, job_id: str, *, now: Optional[datetime] = None) -> bool:
        return self._set_status(job_id, "paused", now=now)

    def resume_job(self, job_id: str, *, now: Optional[datetime] = None) -> bool:
        timestamp = _iso(now or datetime.now().astimezone())
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET status='active',updated_at=?,
                   next_check_at=?,claim_token=NULL,claimed_until=NULL,
                   error_category=NULL,retry_after=NULL
                   WHERE job_id=? AND status='paused'""",
                (timestamp, timestamp, job_id),
            )
        return cursor.rowcount == 1

    def cancel_job(self, job_id: str, *, now: Optional[datetime] = None) -> bool:
        return self._set_status(job_id, "cancelled", now=now)

    def mark_job_completed(self, job_id: str, *, now: Optional[datetime] = None) -> bool:
        """Stop an active or paused appointment job the user has completed."""
        return self._set_status(job_id, "completed", now=now)

    def _set_status(self, job_id: str, status: str, *, now: Optional[datetime]) -> bool:
        timestamp = _iso(now or datetime.now().astimezone())
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET status=?,updated_at=?,
                   claim_token=NULL,claimed_until=NULL
                   WHERE job_id=? AND status IN ('active','paused')""",
                (status, timestamp, job_id),
            )
        return cursor.rowcount == 1

    def claim_due_jobs(
        self,
        *,
        now: Optional[datetime] = None,
        limit: int = 20,
        lease_seconds: int = 180,
    ) -> list[tuple[MonitoringJob, str]]:
        """Atomically lease due jobs; concurrent worker processes cannot double-claim."""
        if limit < 1 or lease_seconds < 1:
            raise ValueError("limit and lease_seconds must be positive.")
        current = _aware_utc(now or datetime.now().astimezone(), field_name="now")
        current_text = _iso(current)
        lease_until = _iso(current + timedelta(seconds=lease_seconds))
        claimed: list[tuple[MonitoringJob, str]] = []
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """SELECT * FROM monitoring_jobs
                   WHERE status='active' AND next_check_at<=?
                   AND (claimed_until IS NULL OR claimed_until<=?)
                   ORDER BY next_check_at LIMIT ?""",
                (current_text, current_text, limit),
            ).fetchall()
            for row in rows:
                token = uuid.uuid4().hex
                updated = connection.execute(
                    """UPDATE monitoring_jobs SET claim_token=?,claimed_until=?,updated_at=?
                       WHERE job_id=? AND status='active'
                       AND (claimed_until IS NULL OR claimed_until<=?)""",
                    (token, lease_until, current_text, row["job_id"], current_text),
                )
                if updated.rowcount == 1:
                    refreshed = connection.execute(
                        "SELECT * FROM monitoring_jobs WHERE job_id=?", (row["job_id"],)
                    ).fetchone()
                    claimed.append((self._from_row(refreshed), token))
            connection.commit()
        return claimed

    def record_success(
        self,
        job_id: str,
        claim_token: str,
        *,
        result,
        next_check_at: datetime,
        future_assessment: Optional[FutureTravelAssessment] = None,
    ) -> bool:
        checked_at = _iso(result.checked_at)
        next_check = _iso(next_check_at)
        route_json = result.refreshed_recommendation.model_dump_json()
        latest_duration = result.latest_duration_minutes
        if latest_duration is None:
            latest_duration = result.refreshed_recommendation.estimated_duration_minutes
        future_json = (
            FutureTravelAssessment.model_validate(future_assessment).model_dump_json()
            if future_assessment is not None else None
        )
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET last_successful_route_json=?,
                   last_arrival_feasible=?,last_checked_at=?,last_check_status=?,
                   previous_duration_minutes=?,latest_duration_minutes=?,
                   duration_change_minutes=?,duration_change_percent=?,
                   significant_duration_increase=?,
                   previous_future_assessment_json=CASE WHEN ? IS NULL
                       THEN previous_future_assessment_json
                       ELSE latest_future_assessment_json END,
                   latest_future_assessment_json=COALESCE(?,latest_future_assessment_json),
                   error_category=NULL,retry_count=0,retry_after=NULL,next_check_at=?,
                   updated_at=?,claim_token=NULL,claimed_until=NULL
                   WHERE job_id=? AND claim_token=? AND status='active'""",
                (
                    route_json,
                    None if result.arrival_feasible is None else int(result.arrival_feasible),
                    checked_at,
                    result.status,
                    result.previous_duration_minutes,
                    latest_duration,
                    result.duration_change_minutes,
                    result.duration_change_percent,
                    int(result.significant_duration_increase),
                    future_json,
                    future_json,
                    next_check,
                    checked_at,
                    job_id,
                    claim_token,
                ),
            )
            if cursor.rowcount == 1:
                row = connection.execute(
                    """SELECT original_plan_json,replan_condition_active,
                              active_replan_suggestion_id
                       FROM monitoring_jobs WHERE job_id=?""",
                    (job_id,),
                ).fetchone()
                if result.significant_duration_increase and row["original_plan_json"]:
                    if not row["replan_condition_active"]:
                        previous_duration = result.previous_duration_minutes
                        change_minutes = result.duration_change_minutes
                        change_percent = result.duration_change_percent
                        if (
                            previous_duration is not None
                            and change_minutes is not None
                            and change_percent is not None
                        ):
                            suggestion_id = uuid.uuid4().hex
                            connection.execute(
                                """INSERT INTO monitoring_replan_suggestions (
                                    suggestion_id,job_id,status,created_at,
                                    previous_duration_minutes,latest_duration_minutes,
                                    duration_change_minutes,duration_change_percent
                                ) VALUES (?,?,?,?,?,?,?,?)""",
                                (
                                    suggestion_id,
                                    job_id,
                                    "pending",
                                    checked_at,
                                    previous_duration,
                                    latest_duration,
                                    change_minutes,
                                    change_percent,
                                ),
                            )
                            connection.execute(
                                """UPDATE monitoring_jobs SET replan_condition_active=1,
                                   active_replan_suggestion_id=? WHERE job_id=?""",
                                (suggestion_id, job_id),
                            )
                elif not result.significant_duration_increase and row["replan_condition_active"]:
                    active_id = row["active_replan_suggestion_id"]
                    if active_id:
                        connection.execute(
                            """UPDATE monitoring_replan_suggestions SET status='recovered'
                               WHERE suggestion_id=? AND status='pending'""",
                            (active_id,),
                        )
                    connection.execute(
                        """UPDATE monitoring_jobs SET replan_condition_active=0,
                           active_replan_suggestion_id=NULL WHERE job_id=?""",
                        (job_id,),
                    )
        return cursor.rowcount == 1

    def list_replan_suggestions(self, job_id: str) -> list[ReplanSuggestion]:
        """Return the durable review history for one monitoring job."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM monitoring_replan_suggestions
                   WHERE job_id=? ORDER BY created_at, suggestion_id""",
                (job_id,),
            ).fetchall()
        return [self._suggestion_from_row(row) for row in rows]

    def dismiss_replan_suggestion(
        self, job_id: str, suggestion_id: str, *, now: Optional[datetime] = None
    ) -> bool:
        """Persist explicit dismissal without modifying either plan."""
        timestamp = _iso(now or datetime.now().astimezone())
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_replan_suggestions SET status='dismissed'
                   WHERE suggestion_id=? AND job_id=? AND status='pending'""",
                (suggestion_id, job_id),
            )
            if cursor.rowcount == 1:
                connection.execute(
                    """UPDATE monitoring_jobs SET updated_at=?
                               WHERE job_id=? AND active_replan_suggestion_id=?""",
                    (timestamp, job_id, suggestion_id),
                )
        return cursor.rowcount == 1

    def accept_replan_suggestion(
        self,
        job_id: str,
        suggestion_id: str,
        revised_plan: ActionPlan,
        *,
        now: Optional[datetime] = None,
    ) -> bool:
        """Persist a revised plan only after the UI's explicit review action."""
        plan = validate_action_plan(revised_plan)
        timestamp = _iso(now or datetime.now().astimezone())
        with self._connect() as connection:
            job = connection.execute(
                "SELECT original_plan_json FROM monitoring_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if not job or not job["original_plan_json"]:
                return False
            original = ActionPlan.model_validate_json(job["original_plan_json"])
            if plan.available_minutes != original.available_minutes:
                raise ValueError("Revised plan must retain the original available-time budget.")
            cursor = connection.execute(
                """UPDATE monitoring_replan_suggestions SET status='accepted',
                   revised_plan_json=?,revised_plan_created_at=?
                   WHERE suggestion_id=? AND job_id=? AND status='pending'""",
                (plan.model_dump_json(), timestamp, suggestion_id, job_id),
            )
            if cursor.rowcount == 1:
                connection.execute(
                    """UPDATE monitoring_jobs SET updated_at=?,active_plan_version=?
                       WHERE job_id=? AND active_replan_suggestion_id=?""",
                    (timestamp, suggestion_id, job_id, suggestion_id),
                )
        return cursor.rowcount == 1

    @staticmethod
    def _plan_json_for_version(
        connection: sqlite3.Connection, job_id: str, plan_version_id: str
    ) -> Optional[str]:
        if plan_version_id == "original":
            row = connection.execute(
                "SELECT original_plan_json FROM monitoring_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            return row["original_plan_json"] if row else None
        row = connection.execute(
            """SELECT revised_plan_json FROM monitoring_replan_suggestions
               WHERE suggestion_id=? AND job_id=? AND status='accepted'""",
            (plan_version_id, job_id),
        ).fetchone()
        return row["revised_plan_json"] if row else None

    def get_completed_task_ids(self, job_id: str, plan_version_id: str) -> set[str]:
        """Load completed task keys for one saved plan version."""
        with self._connect() as connection:
            plan_json = self._plan_json_for_version(connection, job_id, plan_version_id)
            if not plan_json:
                raise ValueError("The requested plan version does not exist.")
            plan = ActionPlan.model_validate_json(plan_json)
            valid_keys = {task_id for task_id, _, _ in plan_task_items(plan)}
            rows = connection.execute(
                """SELECT task_id FROM monitoring_plan_progress
                   WHERE job_id=? AND plan_version_id=? AND completed=1""",
                (job_id, plan_version_id),
            ).fetchall()
        return {row["task_id"] for row in rows if row["task_id"] in valid_keys}

    def set_task_completed(
        self,
        job_id: str,
        plan_version_id: str,
        task_id: str,
        completed: bool,
        *,
        now: Optional[datetime] = None,
    ) -> bool:
        """Persist one checkbox state after validating its immutable plan version."""
        timestamp = _iso(now or datetime.now().astimezone())
        with self._connect() as connection:
            plan_json = self._plan_json_for_version(connection, job_id, plan_version_id)
            if not plan_json:
                raise ValueError("The requested plan version does not exist.")
            plan = ActionPlan.model_validate_json(plan_json)
            valid_keys = {key for key, _, _ in plan_task_items(plan)}
            if task_id not in valid_keys:
                raise ValueError("The task does not belong to this plan version.")
            if completed:
                connection.execute(
                    """INSERT INTO monitoring_plan_progress (
                           job_id,plan_version_id,task_id,completed,updated_at
                       ) VALUES (?,?,?,?,?)
                       ON CONFLICT(job_id,plan_version_id,task_id) DO UPDATE SET
                           completed=excluded.completed,updated_at=excluded.updated_at""",
                    (job_id, plan_version_id, task_id, 1, timestamp),
                )
            else:
                connection.execute(
                    """DELETE FROM monitoring_plan_progress
                       WHERE job_id=? AND plan_version_id=? AND task_id=?""",
                    (job_id, plan_version_id, task_id),
                )
        return True

    def reset_plan_progress(
        self,
        job_id: str,
        plan_version_id: str,
    ) -> int:
        """Clear completion state for exactly one saved plan version."""
        with self._connect() as connection:
            plan_json = self._plan_json_for_version(connection, job_id, plan_version_id)
            if not plan_json:
                raise ValueError("The requested plan version does not exist.")
            cursor = connection.execute(
                """DELETE FROM monitoring_plan_progress
                   WHERE job_id=? AND plan_version_id=?""",
                (job_id, plan_version_id),
            )
        return cursor.rowcount

    def record_failure(
        self,
        job_id: str,
        claim_token: str,
        *,
        checked_at: datetime,
        error_category: str,
        retry_count: int,
        retry_after: datetime,
    ) -> bool:
        # Accept only fixed categories; never persist exception text, URLs, or coordinates.
        safe_categories = {
            "missing_api_key", "timeout", "rate_limit", "provider_error", "internal_error"
        }
        if error_category not in safe_categories:
            error_category = "provider_error"
        checked = _iso(checked_at)
        retry = _iso(retry_after)
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET last_checked_at=?,last_check_status='unavailable',
                   error_category=?,retry_count=?,retry_after=?,next_check_at=?,updated_at=?,
                   claim_token=NULL,claimed_until=NULL
                   WHERE job_id=? AND claim_token=? AND status='active'""",
                (
                    checked,
                    error_category,
                    retry_count,
                    retry,
                    retry,
                    checked,
                    job_id,
                    claim_token,
                ),
            )
        return cursor.rowcount == 1

    def complete_job(
        self, job_id: str, claim_token: str, *, now: Optional[datetime] = None
    ) -> bool:
        timestamp = _iso(now or datetime.now().astimezone())
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE monitoring_jobs SET status='completed',updated_at=?,
                   claim_token=NULL,claimed_until=NULL
                   WHERE job_id=? AND claim_token=? AND status='active'""",
                (timestamp, job_id, claim_token),
            )
        return cursor.rowcount == 1

    @staticmethod
    def _from_row(row: sqlite3.Row) -> MonitoringJob:
        return MonitoringJob(
            job_id=row["job_id"],
            status=row["status"],
            request=TravelRouteRequest.model_validate_json(row["request_json"]),
            origin=GeocodedLocation.model_validate_json(row["origin_json"]),
            destination=GeocodedLocation.model_validate_json(row["destination_json"]),
            thresholds=TrafficMonitoringThresholds.model_validate_json(row["thresholds_json"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            next_check_at=datetime.fromisoformat(row["next_check_at"]),
            cutoff_at=(datetime.fromisoformat(row["cutoff_at"]) if row["cutoff_at"] else None),
            check_interval_seconds=row["check_interval_seconds"],
            trip_key=row["trip_key"],
            last_successful_route=(
                RouteRecommendation.model_validate_json(row["last_successful_route_json"])
                if row["last_successful_route_json"] else None
            ),
            last_arrival_feasible=(
                None if row["last_arrival_feasible"] is None
                else bool(row["last_arrival_feasible"])
            ),
            last_checked_at=(
                datetime.fromisoformat(row["last_checked_at"])
                if row["last_checked_at"] else None
            ),
            last_check_status=row["last_check_status"],
            error_category=row["error_category"],
            retry_count=row["retry_count"],
            retry_after=(
                datetime.fromisoformat(row["retry_after"]) if row["retry_after"] else None
            ),
            notifications_enabled=bool(row["notifications_enabled"]),
            last_notification_signature=row["last_notification_signature"],
            last_notification_at=(
                datetime.fromisoformat(row["last_notification_at"])
                if row["last_notification_at"] else None
            ),
            notification_error_category=row["notification_error_category"],
            previous_duration_minutes=row["previous_duration_minutes"],
            latest_duration_minutes=(
                row["latest_duration_minutes"]
                if row["latest_duration_minutes"] is not None
                else (
                    RouteRecommendation.model_validate_json(row["last_successful_route_json"])
                    .estimated_duration_minutes
                    if row["last_successful_route_json"] else None
                )
            ),
            duration_change_minutes=row["duration_change_minutes"],
            duration_change_percent=row["duration_change_percent"],
            significant_duration_increase=bool(row["significant_duration_increase"]),
            original_goal_understanding=(
                GoalUnderstanding.model_validate_json(row["original_goal_understanding_json"])
                if row["original_goal_understanding_json"] else None
            ),
            original_plan=(
                ActionPlan.model_validate_json(row["original_plan_json"])
                if row["original_plan_json"] else None
            ),
            planning_mode=row["planning_mode"],
            replan_condition_active=bool(row["replan_condition_active"]),
            active_replan_suggestion_id=row["active_replan_suggestion_id"],
            active_plan_version=row["active_plan_version"],
            job_kind=row["job_kind"] if "job_kind" in row.keys() else "route",
            latest_future_assessment=(
                FutureTravelAssessment.model_validate_json(
                    row["latest_future_assessment_json"]
                )
                if "latest_future_assessment_json" in row.keys()
                and row["latest_future_assessment_json"] else None
            ),
            previous_future_assessment=(
                FutureTravelAssessment.model_validate_json(
                    row["previous_future_assessment_json"]
                )
                if "previous_future_assessment_json" in row.keys()
                and row["previous_future_assessment_json"] else None
            ),
        )

    @staticmethod
    def _suggestion_from_row(row: sqlite3.Row) -> ReplanSuggestion:
        return ReplanSuggestion(
            suggestion_id=row["suggestion_id"],
            job_id=row["job_id"],
            status=row["status"],
            created_at=datetime.fromisoformat(row["created_at"]),
            previous_duration_minutes=row["previous_duration_minutes"],
            latest_duration_minutes=row["latest_duration_minutes"],
            duration_change_minutes=row["duration_change_minutes"],
            duration_change_percent=row["duration_change_percent"],
            revised_plan=(
                ActionPlan.model_validate_json(row["revised_plan_json"])
                if row["revised_plan_json"] else None
            ),
            revised_plan_created_at=(
                datetime.fromisoformat(row["revised_plan_created_at"])
                if row["revised_plan_created_at"] else None
            ),
        )
