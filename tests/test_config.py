from pathlib import Path

import pytest

from lifepilot import config


def test_load_settings_reads_project_root_env_independent_of_working_directory(
    tmp_path: Path, monkeypatch
):
    project_root = tmp_path / "life-pilot"
    package_dir = project_root / "lifepilot"
    package_dir.mkdir(parents=True)
    config_file = package_dir / "config.py"
    config_file.touch()
    (project_root / ".env").write_text(
        "OLLAMA_MODEL=project-env-model\n", encoding="utf-8"
    )
    unrelated_cwd = tmp_path / "unrelated"
    unrelated_cwd.mkdir()

    monkeypatch.setattr(config, "__file__", str(config_file))
    monkeypatch.chdir(unrelated_cwd)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)

    settings = config.load_settings()

    assert settings.ollama_model == "project-env-model"


def test_process_environment_takes_precedence_over_project_env(
    tmp_path: Path, monkeypatch
):
    project_root = tmp_path / "life-pilot"
    package_dir = project_root / "lifepilot"
    package_dir.mkdir(parents=True)
    config_file = package_dir / "config.py"
    config_file.touch()
    (project_root / ".env").write_text(
        "OLLAMA_MODEL=project-env-model\n", encoding="utf-8"
    )

    monkeypatch.setattr(config, "__file__", str(config_file))
    monkeypatch.setenv("OLLAMA_MODEL", "process-env-model")

    settings = config.load_settings()

    assert settings.ollama_model == "process-env-model"


def test_whatsapp_access_token_loads_from_environment_without_exposing_repr(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "mock-system-user-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_API_VERSION", "v25.0")

    settings = config.load_settings()

    assert settings.whatsapp_access_token == "mock-system-user-token"
    assert settings.whatsapp_phone_number_id == "1234567890"
    assert settings.whatsapp_api_version == "v25.0"
    assert "mock-system-user-token" not in repr(settings)


def test_tomtom_settings_read_environment_without_repr_exposing_key(monkeypatch):
    monkeypatch.setenv("TOMTOM_API_KEY", "mock-tomtom-key")
    monkeypatch.setenv("TOMTOM_LOCATION_BIAS_LABEL", "Bengaluru")

    settings = config.load_settings()

    assert settings.tomtom_api_key == "mock-tomtom-key"
    assert settings.tomtom_location_bias_label == "Bengaluru"
    assert "mock-tomtom-key" not in repr(settings)


def test_traffic_monitoring_thresholds_are_configurable(monkeypatch):
    monkeypatch.setenv("TRAFFIC_DURATION_INCREASE_MINUTES", "8")
    monkeypatch.setenv("TRAFFIC_DURATION_INCREASE_PERCENT", "12.5")
    monkeypatch.setenv("TRAFFIC_ALTERNATIVE_IMPROVEMENT_MINUTES", "4")
    monkeypatch.setenv("TRAFFIC_ARRIVAL_BUFFER_MINUTES", "6")

    settings = config.load_settings()

    assert settings.traffic_duration_increase_minutes == 8
    assert settings.traffic_duration_increase_percent == 12.5
    assert settings.traffic_alternative_improvement_minutes == 4
    assert settings.traffic_arrival_buffer_minutes == 6


def test_significant_duration_increase_threshold_defaults_to_ten_percent(monkeypatch):
    monkeypatch.delenv("TRAFFIC_DURATION_INCREASE_PERCENT", raising=False)

    assert config.load_settings().traffic_duration_increase_percent == 10.0


def test_notification_cooldown_is_configurable_and_defaults_to_30_minutes(monkeypatch):
    monkeypatch.delenv("TRAFFIC_NOTIFICATION_COOLDOWN_MINUTES", raising=False)
    assert config.load_settings().traffic_notification_cooldown_minutes == 30

    monkeypatch.setenv("TRAFFIC_NOTIFICATION_COOLDOWN_MINUTES", "45")
    assert config.load_settings().traffic_notification_cooldown_minutes == 45


def test_monitoring_ui_refresh_interval_is_configurable_and_bounded(monkeypatch):
    monkeypatch.delenv("MONITORING_UI_REFRESH_SECONDS", raising=False)
    assert config.load_settings().monitoring_ui_refresh_seconds == 30

    monkeypatch.setenv("MONITORING_UI_REFRESH_SECONDS", "45")
    assert config.load_settings().monitoring_ui_refresh_seconds == 45

    monkeypatch.setenv("MONITORING_UI_REFRESH_SECONDS", "2")
    try:
        config.load_settings()
    except ValueError as exc:
        assert "between 5 and 300" in str(exc)
    else:
        raise AssertionError("Out-of-range refresh interval should be rejected")


def test_in_app_scheduler_interval_defaults_to_60_and_is_configurable(monkeypatch):
    monkeypatch.delenv("MONITORING_SCHEDULER_INTERVAL_SECONDS", raising=False)
    assert config.load_settings().monitoring_scheduler_interval_seconds == 60

    monkeypatch.setenv("MONITORING_SCHEDULER_INTERVAL_SECONDS", "90")
    assert config.load_settings().monitoring_scheduler_interval_seconds == 90

    monkeypatch.setenv("MONITORING_SCHEDULER_INTERVAL_SECONDS", "2")
    with pytest.raises(ValueError, match="between 5 and 3600"):
        config.load_settings()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("true", True), ("false", False), ("1", True), ("off", False), ("invalid", None)],
)
def test_whatsapp_template_parameter_mode_is_configurable_and_invalid_values_are_safe(
    monkeypatch, raw, expected
):
    monkeypatch.setattr(config, "load_dotenv", lambda **kwargs: None)
    monkeypatch.setenv("WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER", raw)

    settings = config.load_settings()

    assert settings.whatsapp_template_has_body_parameter is expected


def test_existing_route_monitoring_template_configuration_is_loaded(monkeypatch):
    from lifepilot.config import load_settings

    monkeypatch.setenv("WHATSAPP_ALERT_TEMPLATE_NAME", "route_monitoring_update")
    monkeypatch.setenv("WHATSAPP_TEMPLATE_LANGUAGE", "en")
    monkeypatch.setenv("WHATSAPP_TEMPLATE_HAS_BODY_PARAMETER", "true")
    settings = load_settings()
    assert settings.whatsapp_alert_template_name == "route_monitoring_update"
    assert settings.whatsapp_template_language == "en"
    assert settings.whatsapp_template_has_body_parameter is True
    assert "WHATSAPP_ACCESS_TOKEN" not in repr(settings)
