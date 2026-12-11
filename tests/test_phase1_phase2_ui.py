from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_my_plans_exposes_persistent_duration_edit_and_deadline_time_controls():
    app_source = (ROOT / "app.py").read_text(encoding="utf-8")
    store_source = (ROOT / "lifepilot" / "goal_store.py").read_text(encoding="utf-8")

    assert 'st.form(f"goal_task_durations_{goal.goal_id}")' in app_source
    assert "goal_store.update_task_durations(" in app_source
    assert '"Deadline time (local)"' in app_source
    assert "goal_store.set_target_deadline(" in app_source
    assert "No duration was changed." in store_source
    duration_form = app_source.split(
        'with st.form(f"goal_task_durations_{goal.goal_id}"):', 1
    )[1].split('target_text = st.text_input(', 1)[0]
    assert "value=task.estimated_minutes" in duration_form
    assert 'key=f"saved_goal_duration_{goal.goal_id}_{task_id}"' in duration_form
    assert "goal_store.update_task_durations(" in duration_form


def test_live_weather_is_requested_only_after_user_click_and_labeled():
    app_source = (ROOT / "app.py").read_text(encoding="utf-8")
    weather_source = (ROOT / "lifepilot" / "weather.py").read_text(encoding="utf-8")

    assert 'st.button("Check destination weather forecast"' in app_source
    assert "OpenMeteoWeatherProvider().get_hourly_forecast(" in app_source
    assert "LIVE · Open-Meteo hourly forecast" in app_source
    assert "https://api.open-meteo.com/v1/forecast" in weather_source


def test_chennai_ml_experiment_is_read_only_and_on_route_monitoring_dashboard():
    app_source = (ROOT / "app.py").read_text(encoding="utf-8")
    route_page = app_source.split(
        'if page_has_section(selected_page, "route_overview"):', 1
    )[1].split("\nwith st.sidebar:", 1)[0]
    assert route_page.index("_render_lifepilot_overview()") < route_page.index(
        "_render_chennai_traffic_ml_experiment()"
    ) < route_page.index("_render_persistent_monitoring_jobs()")

    start = app_source.index("def _render_chennai_traffic_ml_experiment()")
    end = app_source.index("def _save_task_completion(", start)
    renderer = app_source[start:end]
    assert 'st.subheader("Chennai Traffic ML Experiment")' in renderer
    assert "Dataset location" in renderer
    assert "Persistence baseline" in renderer
    assert "not a city-wide Chennai traffic model" in renderer
    assert "prediction_status_message" in renderer
    assert "ML predictive evidence" in renderer
    assert "TomTom live traffic" in renderer
    assert "Open-Meteo weather" in renderer
    assert "Rule-based scheduling risks" in renderer
    assert "held-out test" in renderer
    assert "predict_next_speed(" not in renderer
    assert "get_routing_provider(" not in renderer
    assert "get_hourly_forecast(" not in renderer
