"""Offline dry-run workflow tests; no HTTP clients or real databases are used."""

import json
from types import SimpleNamespace

import pytest

from lifepilot.routing.whatsapp_dry_run import (
    main,
    run_whatsapp_notification_dry_run,
)


def test_dry_run_records_significant_traffic_alternative_and_departure_messages(tmp_path):
    database = tmp_path / "isolated.sqlite3"
    report = run_whatsapp_notification_dry_run(
        database,
        template_name="route_monitoring_update",
        template_language="en",
        template_has_body_parameter=True,
    )

    scenarios = {item["scenario"]: item for item in report["scenarios"]}
    assert set(scenarios) == {
        "significant_duration_increase",
        "meaningfully_faster_alternative",
        "material_departure_change",
        "insignificant_duration_change",
    }
    assert scenarios["significant_duration_increase"]["alert_generated"] is True
    assert "55 minutes, up from 40 minutes" in scenarios[
        "significant_duration_increase"
    ]["message"]
    assert scenarios["meaningfully_faster_alternative"]["alert_generated"] is True
    assert "Alternative 1" in scenarios["meaningfully_faster_alternative"]["message"]
    assert scenarios["material_departure_change"]["alert_generated"] is True
    assert "20 minutes earlier" in scenarios["material_departure_change"]["message"]
    assert scenarios["insignificant_duration_change"]["alert_generated"] is False
    assert scenarios["insignificant_duration_change"]["delivery_status"] == "NOT_SENT"

    assert report["template"] == {
        "name": "route_monitoring_update",
        "language": "en",
        "body_parameter_count": 1,
    }
    assert all(scenario["meta_called"] is False for scenario in scenarios.values())
    assert report["meta_called"] is False
    assert report["tomtom_called"] is False
    assert report["open_meteo_called"] is False
    assert report["database_isolated"] is True

    for message in report["captured_messages"]:
        assert message["status"] == "DRY_RUN"
        assert message["meta_called"] is False
        assert message["body_parameter_count"] == 1
        assert message["template_name"] == "route_monitoring_update"
    assert "recipient" not in json.dumps(report).lower()


def test_dry_run_verifies_consent_preferences_dedup_and_sixty_minute_cooldown(tmp_path):
    report = run_whatsapp_notification_dry_run(
        tmp_path / "isolated.sqlite3",
        template_name="route_monitoring_update",
        template_language="en",
        template_has_body_parameter=True,
    )

    assert report["policy_checks"] == {
        "duplicate_alert_suppressed": True,
        "different_alert_suppressed_within_60_minutes": True,
        "different_alert_allowed_after_60_minutes": True,
        "global_consent_blocks_alert": True,
        "disabled_traffic_preference_blocks_alert": True,
    }


@pytest.mark.parametrize(
    ("template_name", "language", "body_parameter", "message"),
    [
        ("another_template", "en", True, "route_monitoring_update"),
        ("route_monitoring_update", "en", False, "exactly one"),
    ],
)
def test_dry_run_refuses_wrong_template_contract(
    tmp_path, template_name, language, body_parameter, message
):
    with pytest.raises(ValueError, match=message):
        run_whatsapp_notification_dry_run(
            tmp_path / "isolated.sqlite3",
            template_name=template_name,
            template_language=language,
            template_has_body_parameter=body_parameter,
        )


def test_cli_reads_template_settings_and_writes_report_without_credentials(
    tmp_path, monkeypatch, capsys
):
    import lifepilot.routing.whatsapp_dry_run as dry_run_module

    monkeypatch.setattr(
        dry_run_module,
        "load_settings",
        lambda: SimpleNamespace(
            whatsapp_alert_template_name="route_monitoring_update",
            whatsapp_template_language="en",
            whatsapp_template_has_body_parameter=True,
            whatsapp_access_token="must-never-be-copied-to-report",
        ),
    )
    output = tmp_path / "dry-run.json"
    assert main(["--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    stdout = capsys.readouterr().out
    assert report["template"]["name"] == "route_monitoring_update"
    assert "must-never-be-copied-to-report" not in stdout
    assert "must-never-be-copied-to-report" not in output.read_text(encoding="utf-8")
