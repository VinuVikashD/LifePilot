"""Single-process scheduler for persisted route-monitoring jobs."""

from __future__ import annotations

import logging
import sys
import threading
from time import monotonic
from typing import Callable, Optional

from lifepilot.config import load_settings
from lifepilot.routing import get_routing_provider
from lifepilot.routing.job_store import SQLiteMonitoringJobStore
from lifepilot.routing.notifications import WindowsToastNotificationSender
from lifepilot.routing.worker import WorkerRunSummary, run_due_jobs
from lifepilot.weather import OpenMeteoWeatherProvider
from lifepilot.routing.whatsapp import WhatsAppCloudSender, whatsapp_config_from_settings


logger = logging.getLogger(__name__)


class InAppMonitoringScheduler:
    """Poll SQLite for due jobs in one daemon thread, without blocking Streamlit."""

    def __init__(
        self,
        store: SQLiteMonitoringJobStore,
        *,
        interval_seconds: int = 60,
        settings_loader: Callable = load_settings,
        provider_factory: Callable = get_routing_provider,
        notifier_factory: Optional[Callable] = None,
        weather_provider_factory: Callable = OpenMeteoWeatherProvider,
        run_due_jobs_fn: Callable = run_due_jobs,
        clock: Optional[Callable] = None,
    ) -> None:
        if not 5 <= interval_seconds <= 3600:
            raise ValueError("Scheduler interval must be between 5 and 3600 seconds.")
        self.store = store
        self.interval_seconds = interval_seconds
        self._settings_loader = settings_loader
        self._provider_factory = provider_factory
        self._notifier_factory = notifier_factory or self._default_notifier
        self._weather_provider_factory = weather_provider_factory
        self._run_due_jobs = run_due_jobs_fn
        self._clock = clock
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _default_notifier():
        return WindowsToastNotificationSender() if sys.platform == "win32" else None

    def start(self) -> "InAppMonitoringScheduler":
        """Start once per resource instance; the initial pass resumes due jobs."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="lifepilot-monitoring-scheduler",
                daemon=True,
            )
            self._thread.start()
        logger.info(
            "LifePilot in-app monitoring scheduler started (interval_seconds=%d).",
            self.interval_seconds,
        )
        return self

    def stop(self, *, join_timeout: Optional[float] = None) -> None:
        """Signal the daemon thread to stop; provided for tests and clean shutdowns."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=join_timeout)

    def run_once(self) -> WorkerRunSummary:
        """Run the established worker check path once for all due persisted jobs."""
        settings = self._settings_loader()
        provider = self._provider_factory() if settings.tomtom_api_key else None
        run_options = {
            "notifier": self._notifier_factory(),
            "notification_cooldown_minutes": getattr(
                settings, "traffic_notification_cooldown_minutes", 30
            ),
            "future_safety_buffer_minutes": getattr(
                settings, "future_travel_safety_buffer_minutes", 20
            ),
            "future_rain_risk_percent": getattr(
                settings, "future_travel_rain_risk_percent", 40
            ),
            "future_departure_alert_minutes": getattr(
                settings, "future_travel_departure_alert_minutes", 10
            ),
            "weather_provider": self._weather_provider_factory(),
            "whatsapp_sender": WhatsAppCloudSender(
                whatsapp_config_from_settings(settings)
            ),
            "whatsapp_alert_cooldown_minutes": getattr(
                settings, "whatsapp_alert_cooldown_minutes", 60
            ),
            "future_wind_risk_kmh": getattr(
                settings, "future_travel_wind_risk_kmh", 40.0
            ),
            "future_visibility_risk_meters": getattr(
                settings, "future_travel_visibility_risk_meters", 3000
            ),
            "future_high_rain_risk_percent": getattr(
                settings, "future_travel_high_rain_risk_percent", 70
            ),
            "future_precipitation_risk_mm": getattr(
                settings, "future_travel_precipitation_risk_mm", 1.0
            ),
            "future_high_precipitation_risk_mm": getattr(
                settings, "future_travel_high_precipitation_risk_mm", 5.0
            ),
        }
        if self._clock is not None:
            run_options["now"] = self._clock
        summary = self._run_due_jobs(self.store, provider, **run_options)
        logger.info(
            "LifePilot monitoring pass: claimed=%d succeeded=%d failed=%d "
            "completed=%d notification_failures=%d.",
            summary.claimed,
            summary.succeeded,
            summary.failed,
            summary.completed,
            summary.notification_failures,
        )
        return summary

    def _run_loop(self) -> None:
        # Run immediately so due jobs persisted before an app restart are resumed.
        while not self._stop_event.is_set():
            pass_started = monotonic()
            try:
                self.run_once()
            except Exception:
                # Avoid exception text: provider exceptions can contain request data.
                logger.error(
                    "LifePilot monitoring pass failed unexpectedly; the scheduler "
                    "will retry on its next cycle."
                )
            delay = max(0.0, self.interval_seconds - (monotonic() - pass_started))
            if self._stop_event.wait(delay):
                break
