"""Opt-in, privacy-preserving alerts for meaningful monitoring changes."""

from __future__ import annotations

import base64
import hashlib
import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Optional, Protocol
import xml.etree.ElementTree as ET

from lifepilot.routing.monitoring import TrafficCheckResult


@dataclass(frozen=True)
class NotificationEvent:
    """Sanitized alert text and a non-sensitive deduplication signature."""

    signature: str
    title: str
    message: str


class DesktopNotificationSender(Protocol):
    def send(self, event: NotificationEvent) -> None:
        """Submit one desktop notification or raise on a detected failure."""


class NotificationDeliveryError(RuntimeError):
    """Fixed-category notification failure safe for logs and persistence."""


_HRESULT_RE = re.compile(r"(?i)\b0x[0-9a-f]{8}\b")
_WINDOWS_PATH_RE = re.compile(r"(?i)(?:\b[A-Z]:\\|\\\\)[^\s\"'<>|]+")
_COORDINATE_PAIR_RE = re.compile(
    r"(?<!\d)-?\d{1,3}\.\d{3,}\s*[,/]\s*-?\d{1,3}\.\d{3,}(?!\d)"
)
_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|authorization|bearer)\b"
    r"\s*[:=]\s*[^\s,;]+"
)
_LONG_B64_RE = re.compile(r"\b[A-Za-z0-9+/]{64,}={0,2}\b")


def _sanitize_powershell_diagnostic(
    output: object, *, event: NotificationEvent
) -> str:
    """Keep a short PowerShell error while removing paths and supplied text."""
    text = str(output or "")
    if event.title:
        text = text.replace(event.title, "[notification title]")
    if event.message:
        text = text.replace(event.message, "[notification message]")

    hresult_match = _HRESULT_RE.search(text)
    hresult = hresult_match.group(0).upper() if hresult_match else None
    safe_line = ""
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        lowered = candidate.lower()
        if (
            candidate.startswith("+")
            or lowered.startswith("at line:")
            or "categoryinfo" in lowered
            or "fullyqualifiederrorid" in lowered
            or "frombase64string" in lowered
            or "$doc.loadxml" in lowered
        ):
            continue
        safe_line = candidate
        break

    safe_line = _LONG_B64_RE.sub("[payload omitted]", safe_line)
    safe_line = _WINDOWS_PATH_RE.sub("[path]", safe_line)
    safe_line = _COORDINATE_PAIR_RE.sub("[coordinates]", safe_line)
    safe_line = _SECRET_RE.sub(r"\1=[redacted]", safe_line)
    safe_line = re.sub(r"\s+", " ", safe_line).strip()[:220]

    details = []
    if hresult:
        details.append(f"HRESULT {hresult}")
    if safe_line:
        details.append(safe_line)
    return "; ".join(details)


def notification_event(result: TrafficCheckResult) -> Optional[NotificationEvent]:
    """Build an alert only for a threshold-crossing duration increase."""
    if not result.significant_duration_increase:
        return None
    signature = hashlib.sha256(b"duration_increase").hexdigest()
    return NotificationEvent(
        signature=signature,
        title="LifePilot route update",
        message="Estimated travel time increased significantly.",
    )


class WindowsToastNotificationSender:
    """Submit Windows toast notifications through the built-in PowerShell WinRT API.

    A successful return confirms the PowerShell toast submission was accepted; Windows
    does not provide a receipt that proves the user saw the toast.
    """

    def __init__(self, *, timeout_seconds: int = 15) -> None:
        self.timeout_seconds = timeout_seconds

    def send(self, event: NotificationEvent) -> None:
        if sys.platform != "win32":
            raise NotificationDeliveryError("Notifications require Windows.")
        try:
            import ctypes

            session_id = ctypes.c_uint()
            kernel32 = ctypes.windll.kernel32
            if not kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session_id)):
                raise NotificationDeliveryError("No interactive Windows session.")
            if session_id.value == 0:
                raise NotificationDeliveryError("No interactive Windows session.")
        except NotificationDeliveryError:
            raise
        except Exception as exc:
            raise NotificationDeliveryError("Windows session unavailable.") from exc

        xml = ET.Element("toast")
        visual = ET.SubElement(xml, "visual")
        binding = ET.SubElement(visual, "binding", template="ToastGeneric")
        ET.SubElement(binding, "text").text = event.title
        ET.SubElement(binding, "text").text = event.message
        encoded = base64.b64encode(ET.tostring(xml, encoding="utf-8")).decode("ascii")
        script = (
            "$ErrorActionPreference='Stop'; "
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
            "ContentType=WindowsRuntime] > $null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
            "ContentType=WindowsRuntime] > $null; "
            "$doc=New-Object Windows.Data.Xml.Dom.XmlDocument; "
            f"$doc.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))); "
            "$toast=[Windows.UI.Notifications.ToastNotification]::new($doc); "
            "$notifier=[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('LifePilot.RouteMonitor'); "
            # WinRT exposes Setting as a NotificationSetting enum. Its
            # documented Enabled value is numeric 0; comparing the enum with
            # the string 'Enabled' can misclassify an enabled notifier.
            "$setting = [int]$notifier.Setting; "
            "$settingName = switch ($setting) { 0 { 'Enabled' } 1 { 'DisabledForApplication' } 2 { 'DisabledForUser' } 3 { 'DisabledByGroupPolicy' } 4 { 'DisabledByManifest' } default { 'Unknown' } }; "
            "if ($setting -ne 0) { throw ('Notifications blocked: ' + $settingName + ' (' + $setting + ')') }; "
            "$notifier.Show($toast)"
        )
        try:
            completed = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                check=False,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=self.timeout_seconds,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            detail = _sanitize_powershell_diagnostic(
                exc.stderr or exc.stdout, event=event
            )
            suffix = f" ({detail})" if detail else ""
            raise NotificationDeliveryError(
                f"Windows PowerShell notification timed out after "
                f"{self.timeout_seconds} seconds{suffix}."
            ) from None
        except OSError as exc:
            raise NotificationDeliveryError(
                f"Could not start Windows PowerShell ({type(exc).__name__})."
            ) from None
        except Exception as exc:
            raise NotificationDeliveryError(
                f"Windows notification submission failed ({type(exc).__name__})."
            ) from None
        if completed.returncode != 0:
            detail = _sanitize_powershell_diagnostic(
                f"{completed.stderr or ''}\n{completed.stdout or ''}", event=event
            )
            suffix = f": {detail}" if detail else ": no safe PowerShell error detail was returned"
            raise NotificationDeliveryError(
                f"Windows notification submission failed "
                f"(PowerShell exit code {completed.returncode}){suffix}."
            )
