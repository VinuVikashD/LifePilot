"""One-shot worker for due persistent route-monitoring jobs.

Run with ``python -m lifepilot.routing.worker``. This module intentionally
performs one bounded pass and exits; an external scheduler can invoke it later.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from lifepilot.config import load_settings
from lifepilot.routing import get_routing_provider
from lifepilot.routing.job_store import (
    MonitoringJob,
    SQLiteMonitoringJobStore,
    default_monitoring_database_path,
)
from lifepilot.routing.monitoring import TomTomTrafficMonitoringService
from lifepilot.routing.notifications import (
    DesktopNotificationSender,
    WindowsToastNotificationSender,
    notification_event,
)
from lifepilot.routing.tomtom import (
    TomTomRoutingError,
)
from lifepilot.routing.monitoring import TrafficCheckResult
from lifepilot.future_travel import (
    FutureTravelService,
    FutureTravelAssessmentError,
    future_travel_notification,
)
from lifepilot.weather import OpenMeteoWeatherProvider
from lifepilot.routing.whatsapp import (
    WhatsAppAlert,
    WhatsAppCloudSender,
    WhatsAppDeliveryError,
    format_traffic_alert,
    format_weather_alert,
)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkerRunSummary:
    claimed: int
    succeeded: int
    failed: int
    completed: int
    notifications_submitted: int = 0
    notification_failures: int = 0


def _classify_error(message: Optional[str], *, provider_missing: bool = False) -> str:
    if provider_missing:
        return "missing_api_key"
    normalized = (message or "").casefold()
    if "timeout" in normalized or "timed out" in normalized:
        return "timeout"
    if "429" in normalized or "rate-limit" in normalized or "quota" in normalized:
        return "rate_limit"
    if "api key" in normalized or "api_key" in normalized:
        return "missing_api_key"
    return "provider_error"


def _trip_cutoff(job: MonitoringJob, now: datetime) -> datetime:
    if job.cutoff_at is not None:
        return job.cutoff_at
    from zoneinfo import ZoneInfo

    return datetime.combine(job.request.requested_date, job.request.requested_time).replace(
        tzinfo=ZoneInfo(job.request.timezone)
    )


def _retry_delay(retry_count: int, interval_seconds: int) -> int:
    # Exponential delay capped at one hour and never shorter than the job cadence.
    return min(3600, max(interval_seconds, 60 * (2 ** min(retry_count, 6))))


def _deliver_whatsapp_alert(
    store: SQLiteMonitoringJobStore,
    job: MonitoringJob,
    alert: Optional[WhatsAppAlert],
    *,
    sender: Optional[WhatsAppCloudSender],
    now: datetime,
    cooldown_minutes: int,
) -> tuple[int, int]:
    """Apply saved consent, dedupe and cooldown before a sanitized send attempt."""
    if alert is None:
        return (0, 0)
    prefs = store.get_whatsapp_preferences()
    # The locally saved preference is the user's chosen cooldown. Keep the
    # worker setting as a fallback for older preference rows.
    effective_cooldown = int(prefs.get("cooldown_minutes") or cooldown_minutes)
    if not store.whatsapp_alert_permitted(
        job.job_id, alert.category, alert.signature,
        now=now, cooldown_minutes=effective_cooldown,
    ):
        return (0, 0)
    channel_enabled = (
        prefs["weather_enabled"] if alert.category == "weather"
        else prefs["traffic_enabled"]
    )
    if job.job_kind == "future_appointment" and not prefs["appointments_enabled"]:
        channel_enabled = False
    configured = bool(sender and sender.config.is_configured)
    recipient = prefs["recipient_number"] or (
        sender.config.recipient_number if sender is not None else None
    )
    if not prefs["enabled"] or not prefs["consent_confirmed"] or not channel_enabled:
        store.record_whatsapp_notification(
            job.job_id, alert.category, alert.signature, status="DISABLED",
            now=now, error_category="user_opt_in_disabled",
        )
        return (0, 0)
    if not prefs.get("recipient_verified", False):
        store.record_whatsapp_notification(
            job.job_id, alert.category, alert.signature, status="DISABLED",
            now=now, error_category="recipient_not_verified",
        )
        return (0, 0)
    if not configured or not recipient:
        store.record_whatsapp_notification(
            job.job_id, alert.category, alert.signature, status="DISABLED",
            now=now, error_category="configuration_missing",
        )
        return (0, 0)
    try:
        result = sender.send(recipient, alert.message)
    except WhatsAppDeliveryError as exc:
        store.record_whatsapp_notification(
            job.job_id, alert.category, alert.signature, status="FAILED",
            now=now, error_category=exc.category,
            provider_status_code=exc.status_code,
            provider_error_code=exc.provider_error_code,
            provider_error_subcode=exc.provider_error_subcode,
            provider_error_type=exc.provider_error_type,
            provider_error_detail=exc.safe_detail,
        )
        return (0, 1)
    except Exception:
        store.record_whatsapp_notification(
            job.job_id, alert.category, alert.signature, status="FAILED",
            now=now, error_category="delivery_failed",
        )
        return (0, 1)
    if getattr(result, "status", None) == "DRY_RUN":
        store.record_whatsapp_dry_run_condition(
            job.job_id, alert.category, alert.signature, now=now,
        )
        return (0, 0)
    store.record_whatsapp_notification(
        job.job_id, alert.category, alert.signature, status="SENT",
        now=now, provider_message_id=result.provider_message_id,
        provider_status_code=getattr(result, "provider_status_code", None),
    )
    return (1, 0)


def _process_claimed_job(
    store: SQLiteMonitoringJobStore,
    provider,
    job: MonitoringJob,
    token: str,
    *,
    clock,
    notifier: Optional[DesktopNotificationSender],
    notification_cooldown_minutes: int,
    weather_provider: Optional[OpenMeteoWeatherProvider] = None,
    future_safety_buffer_minutes: int = 20,
    future_rain_risk_percent: int = 40,
    future_departure_alert_minutes: int = 10,
    future_wind_risk_kmh: float = 40.0,
    future_visibility_risk_meters: int = 3000,
    future_high_rain_risk_percent: int = 70,
    future_precipitation_risk_mm: float = 1.0,
    future_high_precipitation_risk_mm: float = 5.0,
    whatsapp_sender: Optional[WhatsAppCloudSender] = None,
    whatsapp_alert_cooldown_minutes: int = 60,
) -> tuple[int, int, int, int, int]:
    """Process one leased job and return success/failure/completion/alert counts."""
    check_time = clock()
    if check_time >= _trip_cutoff(job, check_time):
        return (0, 0, int(store.complete_job(job.job_id, token, now=check_time)), 0, 0)

    error_category = "internal_error"
    future_assessment = None
    previous_future_assessment = job.latest_future_assessment
    if provider is None:
        result = None
        error_category = "missing_api_key"
    elif job.job_kind == "future_appointment":
        try:
            future_service = FutureTravelService(
                weather_provider,
                now=clock,
                safety_buffer_minutes=future_safety_buffer_minutes,
                rain_risk_percent=future_rain_risk_percent,
                wind_risk_kmh=future_wind_risk_kmh,
                visibility_risk_meters=future_visibility_risk_meters,
                high_rain_risk_percent=future_high_rain_risk_percent,
                precipitation_risk_mm=future_precipitation_risk_mm,
                high_precipitation_risk_mm=future_high_precipitation_risk_mm,
            )
            if previous_future_assessment is None:
                route, future_assessment = future_service.analyze(
                    job.request,
                    origin=job.origin,
                    destination=job.destination,
                    routing_provider=provider,
                    initial_route=job.last_successful_route,
                )
            else:
                route, future_assessment = future_service.refresh(
                    job.request,
                    origin=job.origin,
                    destination=job.destination,
                    routing_provider=provider,
                    previous=previous_future_assessment,
                )
            previous_route = job.last_successful_route or route
            previous_minutes = previous_route.estimated_duration_minutes
            latest_minutes = route.estimated_duration_minutes
            change = latest_minutes - previous_minutes
            percent = change * 100.0 / previous_minutes if previous_minutes else 0.0
            significant = (
                change >= job.thresholds.duration_increase_minutes
                and percent >= job.thresholds.duration_increase_percent
            )
            result = TrafficCheckResult(
                status="suitable" if future_assessment.departure_is_feasible else "replan",
                message=future_assessment.recommendation,
                checked_at=future_assessment.checked_at,
                previous_recommendation=previous_route,
                refreshed_recommendation=route,
                arrival_feasible=future_assessment.departure_is_feasible,
                previous_duration_minutes=previous_minutes,
                latest_duration_minutes=latest_minutes,
                duration_change_minutes=change,
                duration_change_percent=percent,
                duration_increase_significant=significant,
                significant_duration_increase=significant,
                recommended_alternative=min(
                    (
                        alternative for alternative in route.alternatives
                        if route.estimated_duration_minutes
                        - alternative.estimated_duration_minutes
                        >= job.thresholds.alternative_improvement_minutes
                    ),
                    key=lambda alternative: alternative.estimated_duration_minutes,
                    default=None,
                ),
            )
        except FutureTravelAssessmentError as exc:
            result = None
            error_category = exc.category
        except TomTomRoutingError as exc:
            result = None
            error_category = _classify_error(exc.user_message)
        except Exception as exc:
            result = None
            error_category = "internal_error"
            # Exception type is safe diagnostic context; provider messages can
            # contain request data and are deliberately omitted.
            logger.warning(
                "Appointment monitoring check failed (%s).", type(exc).__name__
            )
    else:
        service = TomTomTrafficMonitoringService(
            provider,
            thresholds=job.thresholds,
            now=clock,
        )
        previous = job.last_successful_route
        if previous is None:
            # Existing route data is the baseline when present. For older jobs
            # without one, make a provider request instead of comparing to fiction.
            try:
                route = provider.get_route(
                    job.request, origin=job.origin, destination=job.destination
                )
            except TomTomRoutingError as exc:
                result = None
                error_category = _classify_error(exc.user_message)
            except Exception:
                result = None
                error_category = "internal_error"
            else:
                result = None
                if route is not None:
                    baseline_checked_at = clock()
                    arrival_feasible = service.arrival_feasibility(
                        job.request,
                        route.estimated_duration_minutes,
                        checked_at=baseline_checked_at,
                    )
                    initial_status = (
                        "replan" if arrival_feasible is False else "suitable"
                    )
                    result = TrafficCheckResult(
                        status=initial_status,
                        message=(
                            "The initial route estimate does not fit the requested "
                            "arrival time if you leave now. Leave earlier or review "
                            "another route."
                            if arrival_feasible is False
                            else "Initial persistent route estimate recorded."
                        ),
                        checked_at=baseline_checked_at,
                        previous_recommendation=route,
                        refreshed_recommendation=route,
                        arrival_feasible=arrival_feasible,
                        latest_duration_minutes=route.estimated_duration_minutes,
                    )
                else:
                    error_category = "internal_error"
        else:
            try:
                result = service.refresh(
                    job.request,
                    origin=job.origin,
                    destination=job.destination,
                    previous=previous,
                    previous_arrival_feasible=job.last_arrival_feasible,
                )
                error_category = _classify_error(result.error_message)
            except Exception:
                result = None
                error_category = "internal_error"

    if result is not None and result.refreshed_recommendation is not None:
        next_check = result.checked_at + timedelta(seconds=job.check_interval_seconds)
        if not store.record_success(
            job.job_id,
            token,
            result=result,
            next_check_at=next_check,
            future_assessment=future_assessment,
        ):
            return (0, 0, 0, 0, 0)

        notification_failures = notifications_submitted = 0
        event = (
            future_travel_notification(
                previous_future_assessment,
                future_assessment,
                departure_change_threshold_minutes=future_departure_alert_minutes,
            )
            if job.job_kind == "future_appointment"
            and previous_future_assessment is not None
            and future_assessment is not None
            else notification_event(result)
        )
        if event is None:
            # Recovery below the significant-increase threshold resets the
            # persisted condition so a later increase can alert again.
            store.clear_notification_signature(job.job_id)
        elif job.notifications_enabled:
            allowed = store.notification_permitted(
                job.job_id,
                event.signature,
                now=result.checked_at,
                cooldown_minutes=notification_cooldown_minutes,
            )
            if allowed:
                try:
                    if notifier is None:
                        raise RuntimeError("No desktop notification sender configured.")
                    notifier.send(event)
                except Exception:
                    store.record_notification_failure(job.job_id)
                    notification_failures += 1
                else:
                    if store.record_notification_sent(
                        job.job_id, event.signature, now=result.checked_at
                    ):
                        notifications_submitted += 1
        is_appointment = (
            job.job_kind == "future_appointment" and future_assessment is not None
        )
        weather_alert = None
        if is_appointment and previous_future_assessment is not None:
            weather_alert = format_weather_alert(
                previous_future_assessment, future_assessment
            )
        traffic_alert = format_traffic_alert(
            result,
            previous=previous_future_assessment if is_appointment else None,
            current=future_assessment if is_appointment else None,
            departure_change_threshold_minutes=future_departure_alert_minutes,
        )
        if is_appointment and weather_alert is None:
            store.clear_whatsapp_alert_condition(job.job_id, "weather")
        if traffic_alert is None:
            store.clear_whatsapp_alert_condition(job.job_id, "traffic")
        if whatsapp_sender is not None:
            alerts = ([weather_alert] if is_appointment else []) + [traffic_alert]
            for alert in alerts:
                if alert is None:
                    continue
                sent, failed = _deliver_whatsapp_alert(
                    store,
                    job,
                    alert,
                    sender=whatsapp_sender,
                    now=result.checked_at,
                    cooldown_minutes=whatsapp_alert_cooldown_minutes,
                )
                notifications_submitted += sent
                notification_failures += failed
        return (1, 0, 0, notifications_submitted, notification_failures)

    failure_time = clock()
    retry_count = job.retry_count + 1
    retry_at = failure_time + timedelta(
        seconds=_retry_delay(retry_count, job.check_interval_seconds)
    )
    failed = store.record_failure(
        job.job_id,
        token,
        checked_at=failure_time,
        error_category=error_category,
        retry_count=retry_count,
        retry_after=retry_at,
    )
    return (0, int(failed), 0, 0, 0)


def run_due_jobs(
    store: SQLiteMonitoringJobStore,
    provider,
    *,
    now=None,
    limit: int = 20,
    notifier: Optional[DesktopNotificationSender] = None,
    notification_cooldown_minutes: int = 30,
    weather_provider: Optional[OpenMeteoWeatherProvider] = None,
    future_safety_buffer_minutes: int = 20,
    future_rain_risk_percent: int = 40,
    future_departure_alert_minutes: int = 10,
    future_wind_risk_kmh: float = 40.0,
    future_visibility_risk_meters: int = 3000,
    future_high_rain_risk_percent: int = 70,
    future_precipitation_risk_mm: float = 1.0,
    future_high_precipitation_risk_mm: float = 5.0,
    whatsapp_sender: Optional[WhatsAppCloudSender] = None,
    whatsapp_alert_cooldown_minutes: int = 60,
) -> WorkerRunSummary:
    """Claim and process at most ``limit`` jobs once, using an injected provider."""
    clock = now or (lambda: datetime.now().astimezone())
    checked_at = clock()
    claimed = store.claim_due_jobs(now=checked_at, limit=limit)
    succeeded = failed = completed = 0
    notifications_submitted = notification_failures = 0

    for job, token in claimed:
        try:
            counts = _process_claimed_job(
                store,
                provider,
                job,
                token,
                clock=clock,
                notifier=notifier,
                notification_cooldown_minutes=notification_cooldown_minutes,
                weather_provider=weather_provider,
                future_safety_buffer_minutes=future_safety_buffer_minutes,
                future_rain_risk_percent=future_rain_risk_percent,
                future_departure_alert_minutes=future_departure_alert_minutes,
                future_wind_risk_kmh=future_wind_risk_kmh,
                future_visibility_risk_meters=future_visibility_risk_meters,
                future_high_rain_risk_percent=future_high_rain_risk_percent,
                future_precipitation_risk_mm=future_precipitation_risk_mm,
                future_high_precipitation_risk_mm=future_high_precipitation_risk_mm,
                whatsapp_sender=whatsapp_sender,
                whatsapp_alert_cooldown_minutes=whatsapp_alert_cooldown_minutes,
            )
        except Exception:
            # A job-local exception must not prevent the remaining leases from
            # being processed. Persist a safe retry category when possible.
            logger.error(
                "A monitoring job check failed unexpectedly; continuing with other jobs."
            )
            try:
                failure_time = clock()
                retry_count = job.retry_count + 1
                retry_at = failure_time + timedelta(
                    seconds=_retry_delay(retry_count, job.check_interval_seconds)
                )
                failed += int(store.record_failure(
                    job.job_id,
                    token,
                    checked_at=failure_time,
                    error_category="internal_error",
                    retry_count=retry_count,
                    retry_after=retry_at,
                ))
            except Exception:
                # The lease will permit a retry if the store is temporarily unavailable.
                logger.error(
                    "Could not persist the failed job state; its claim lease will expire."
                )
            continue
        succeeded += counts[0]
        failed += counts[1]
        completed += counts[2]
        notifications_submitted += counts[3]
        notification_failures += counts[4]

    return WorkerRunSummary(
        claimed=len(claimed), succeeded=succeeded, failed=failed, completed=completed,
        notifications_submitted=notifications_submitted,
        notification_failures=notification_failures,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run one pass of due LifePilot route checks.")
    default_database = default_monitoring_database_path()
    parser.add_argument("--database", type=Path, default=default_database)
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        store = SQLiteMonitoringJobStore(args.database)
        settings = load_settings()
        provider = get_routing_provider() if settings.tomtom_api_key else None
        notifier = WindowsToastNotificationSender() if sys.platform == "win32" else None
        summary = run_due_jobs(
            store,
            provider,
            limit=args.limit,
            notifier=notifier,
            notification_cooldown_minutes=getattr(
                settings, "traffic_notification_cooldown_minutes", 30
            ),
            future_safety_buffer_minutes=getattr(
                settings, "future_travel_safety_buffer_minutes", 20
            ),
            future_rain_risk_percent=getattr(
                settings, "future_travel_rain_risk_percent", 40
            ),
            future_departure_alert_minutes=getattr(
                settings, "future_travel_departure_alert_minutes", 10
            ),
            future_wind_risk_kmh=getattr(settings, "future_travel_wind_risk_kmh", 40.0),
            future_visibility_risk_meters=getattr(
                settings, "future_travel_visibility_risk_meters", 3000
            ),
            future_high_rain_risk_percent=getattr(
                settings, "future_travel_high_rain_risk_percent", 70
            ),
            future_precipitation_risk_mm=getattr(
                settings, "future_travel_precipitation_risk_mm", 1.0
            ),
            future_high_precipitation_risk_mm=getattr(
                settings, "future_travel_high_precipitation_risk_mm", 5.0
            ),
            whatsapp_alert_cooldown_minutes=getattr(
                settings, "whatsapp_alert_cooldown_minutes", 60
            ),
        )
    except KeyboardInterrupt:
        print("LifePilot worker interrupted.")
        return 130
    except Exception as exc:
        # Exception text can contain provider URLs or request details. Report a
        # fixed category only so scheduler logs remain concise and sanitized.
        if isinstance(exc, sqlite3.Error):
            category = "local database error"
        elif isinstance(exc, OSError):
            category = "local runtime or file error"
        else:
            category = "unexpected internal error"
        print(f"LifePilot worker failed: {category}.")
        return 1

    # Counts only: no addresses, coordinates, URLs, or credentials are emitted.
    print(
        "LifePilot worker pass: "
        f"claimed={summary.claimed} succeeded={summary.succeeded} "
        f"failed={summary.failed} completed={summary.completed} "
        f"notifications_submitted={summary.notifications_submitted} "
        f"notification_failures={summary.notification_failures}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
