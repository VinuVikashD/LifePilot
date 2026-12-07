import base64
import ctypes
import re
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from lifepilot.routing import notifications
from lifepilot.routing.notifications import (
    NotificationDeliveryError,
    NotificationEvent,
    WindowsToastNotificationSender,
)


def _event():
    return NotificationEvent(
        signature="safe-test-signature",
        title="LifePilot route update",
        message="Estimated travel time increased significantly.",
    )


def _enable_fake_windows_session(monkeypatch):
    class Kernel32:
        @staticmethod
        def GetCurrentProcessId():
            return 1234

        @staticmethod
        def ProcessIdToSessionId(_pid, session_pointer):
            session_pointer._obj.value = 1
            return 1

    monkeypatch.setattr(notifications.sys, "platform", "win32")
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(kernel32=Kernel32()),
        raising=False,
    )


def test_windows_sender_success_builds_toast_with_registered_app_id(monkeypatch):
    _enable_fake_windows_session(monkeypatch)
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(notifications.subprocess, "run", fake_run)

    WindowsToastNotificationSender().send(_event())

    assert captured["args"][:3] == [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
    ]
    assert captured["kwargs"]["capture_output"] is True
    script = captured["args"][-1]
    assert "CreateToastNotifier('LifePilot.RouteMonitor')" in script
    assert "$setting = [int]$notifier.Setting" in script
    assert "if ($setting -ne 0)" in script
    assert "'Notifications disabled'" not in script
    encoded_xml = re.search(r"FromBase64String\('([^']+)'\)", script).group(1)
    root = ET.fromstring(base64.b64decode(encoded_xml))
    assert root.tag == "toast"
    assert root.find("./visual/binding[@template='ToastGeneric']") is not None


@pytest.mark.parametrize(
    ("setting_value", "setting_name"),
    [
        (1, "DisabledForApplication"),
        (2, "DisabledForUser"),
        (3, "DisabledByGroupPolicy"),
        (4, "DisabledByManifest"),
    ],
)
def test_windows_sender_reports_specific_blocked_setting(
    monkeypatch, setting_value, setting_name
):
    _enable_fake_windows_session(monkeypatch)
    monkeypatch.setattr(
        notifications.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1,
            stdout="",
            stderr=f"Notifications blocked: {setting_name} ({setting_value})",
        ),
    )

    with pytest.raises(NotificationDeliveryError) as error:
        WindowsToastNotificationSender().send(_event())

    assert f"Notifications blocked: {setting_name} ({setting_value})" in str(error.value)


def test_windows_sender_exposes_sanitized_powershell_hresult(monkeypatch):
    _enable_fake_windows_session(monkeypatch)
    stderr = (
        'Exception calling "Show": Access denied '
        '(HRESULT 0x80070005) C:\\Users\\Person\\private.ps1 '
        'API_KEY=secret-value 12.971599, 80.219363. '
        'Estimated travel time increased significantly.'
    )
    monkeypatch.setattr(
        notifications.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr=stderr
        ),
    )

    with pytest.raises(NotificationDeliveryError) as error:
        WindowsToastNotificationSender().send(_event())

    message = str(error.value)
    assert "PowerShell exit code 1" in message
    assert "0x80070005" in message
    assert "Access denied" in message
    assert "secret-value" not in message
    assert "C:\\Users" not in message
    assert "12.971599" not in message
    assert _event().message not in message


def test_windows_sender_reports_safe_error_when_powershell_has_no_details(monkeypatch):
    _enable_fake_windows_session(monkeypatch)
    monkeypatch.setattr(
        notifications.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr=""
        ),
    )

    with pytest.raises(NotificationDeliveryError, match="no safe PowerShell error detail"):
        WindowsToastNotificationSender().send(_event())


def test_windows_sender_timeout_is_clear_and_does_not_echo_command(monkeypatch):
    _enable_fake_windows_session(monkeypatch)

    def timeout(*_args, **_kwargs):
        raise notifications.subprocess.TimeoutExpired(
            cmd=["powershell.exe", "sensitive-command"],
            timeout=15,
            stderr="PowerShell call timed out (HRESULT 0x800705B4)",
        )

    monkeypatch.setattr(notifications.subprocess, "run", timeout)

    with pytest.raises(NotificationDeliveryError) as error:
        WindowsToastNotificationSender().send(_event())

    assert "timed out after 15 seconds" in str(error.value)
    assert "0x800705B4" in str(error.value)
    assert "sensitive-command" not in str(error.value)
