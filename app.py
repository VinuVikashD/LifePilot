"""Streamlit entry point for the LifePilot Phase 1 demo."""

import hashlib
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo
import uuid

import streamlit as st

from lifepilot.planning import (
    compare_action_plans,
    create_plan,
    plan_progress_summary,
    plan_task_items,
    with_route_estimate,
)
from lifepilot.config import load_settings
from lifepilot.models import ActionPlan, GoalUnderstanding
from lifepilot.goal_store import (
    GOAL_PRIORITIES,
    SQLiteGoalStore,
    format_goal_date,
    format_goal_deadline,
    goal_deadline_datetime,
    infer_local_target_date,
    infer_local_target_time,
)
from lifepilot.goal_scheduling import schedule_goals
from lifepilot.ui_navigation import (
    PAGE_CHOICES,
    PAGE_PLAN,
    PAGE_ROUTE_MONITORING,
    page_has_section,
    restore_workspace_state,
    stash_workspace_state,
    sync_task_checkbox_state,
    task_completion_widget_key,
)
from lifepilot.plan_editor import (
    MAX_PLAN_TASKS,
    SUPPORTED_PRIORITIES,
    PlanEditEvaluation,
    evaluate_plan_edits,
    initial_plan_editor_entries,
)
from lifepilot.providers.demo import DemoProvider
from lifepilot.providers.ollama import OllamaProvider, OllamaProviderError
from lifepilot.location_component import render_current_location_picker
from lifepilot.destination_map_component import render_destination_map_picker
from lifepilot.routing import GeocodedLocation, get_routing_provider
from lifepilot.routing.base import (
    UserCoordinates,
    location_from_coordinates,
    location_from_map_coordinates,
)
from lifepilot.routing.tomtom import TomTomRoutingError
from lifepilot.routing.base import RouteRecommendation
from lifepilot.routing.monitoring import (
    TrafficCheckResult,
    TrafficMonitoringThresholds,
    TomTomTrafficMonitoringService,
    route_monitor_state_key,
)
from lifepilot.routing.job_store import (
    SQLiteMonitoringJobStore,
    default_monitoring_database_path,
)
from lifepilot.routing.scheduler import InAppMonitoringScheduler
from lifepilot.routing.route_map import build_route_map_payload
from lifepilot.routing.route_map_component import render_route_map
from lifepilot.routing.whatsapp import (
    WhatsAppCloudSender,
    validate_recipient_number,
    whatsapp_error_explanation,
    whatsapp_config_from_settings,
)
from lifepilot.routing.whatsapp_test_alerts import (
    SIMULATED_ALERT_SCENARIOS,
    build_simulated_alert,
    build_simulated_route_update,
    invalidate_stale_confirmation,
    make_simulated_confirmation,
    mask_recipient_number,
    send_simulated_alert_once,
)
from lifepilot.routing.whatsapp_route_sharing import (
    RouteShareOutcome,
    cancel_route_share_confirmation,
    invalidate_route_share_confirmation,
    make_route_share_confirmation,
    route_share_config_from_settings,
    route_share_config_missing_fields,
    route_share_confirmation_fingerprint,
    route_share_message_preview,
    record_route_share_outcome,
    send_selected_route_once,
)
from lifepilot.overview import build_lifepilot_overview
from lifepilot.travel import (
    TravelRouteRequest,
    missing_travel_details,
    parse_time,
    parse_travel_intent,
)
from lifepilot.weather import (
    HourlyWeatherForecast,
    OpenMeteoWeatherProvider,
    WeatherProviderError,
)
from lifepilot.future_travel import (
    FutureTravelAssessment,
    FutureTravelAssessmentError,
    FutureTravelService,
    parse_future_appointment,
)
from lifepilot.risk_engine import TravelRiskAssessment, assess_travel_risk
from lifepilot.ml_traffic.dashboard import load_dashboard_summary as load_ml_traffic_dashboard_summary
from lifepilot.sharing import (
    google_maps_directions_url,
    route_share_options,
    travel_summary_message,
)


def _render_route_comparison(recommendation: RouteRecommendation) -> None:
    """Render route values from one successful provider response."""
    st.subheader("Route recommendation")
    st.markdown(f"**Confirmed origin:** {recommendation.resolved_origin}")
    st.markdown(f"**Confirmed destination:** {recommendation.resolved_destination}")
    if recommendation.traffic_summary:
        st.info(recommendation.traffic_summary)
    st.caption(
        f"LIVE · {recommendation.provider_name}. Each duration and "
        "distance below comes from its corresponding TomTom route response."
    )
    route_rows = [
        {
            "Route": "Primary route",
            "Estimated duration": f"{recommendation.estimated_duration_minutes} min",
            "Distance": f"{recommendation.distance_kilometers:.2f} km",
        }
    ]
    route_rows.extend(
        {
            "Route": alternative.label,
            "Estimated duration": f"{alternative.estimated_duration_minutes} min",
            "Distance": f"{alternative.distance_kilometers:.2f} km",
        }
        for alternative in recommendation.alternatives
    )
    route_delays = [recommendation.traffic_delay_minutes] + [
        alternative.traffic_delay_minutes for alternative in recommendation.alternatives
    ]
    if any(delay is not None for delay in route_delays):
        for row, delay in zip(route_rows, route_delays):
            row["TomTom traffic delay"] = (
                f"{delay} min" if delay is not None else "Not provided"
            )
    st.table(route_rows)


def _render_route_map_and_select(monitor_state: dict, route_key: str):
    """Show actual TomTom route polylines and return the user's current choice."""
    recommendation = RouteRecommendation.model_validate(monitor_state["recommendation"])
    options = route_share_options(recommendation)
    labels = [option.label for option in options]
    selected_key = f"share_route_selection_{route_key}"
    if st.session_state.get(selected_key) not in labels:
        st.session_state[selected_key] = labels[0]
    origin = GeocodedLocation.model_validate(monitor_state["origin"])
    destination = GeocodedLocation.model_validate(monitor_state["destination"])
    payload = build_route_map_payload(
        recommendation,
        origin=origin,
        destination=destination,
        selected_route_label=st.session_state[selected_key],
    )
    if payload["available"]:
        st.markdown("**Interactive route map**")
        map_result = render_route_map(payload, key=f"route_map_{route_key}")
        map_selected = getattr(map_result, "selected_route", None)
        if map_selected in labels:
            # The map component renders before the selectbox widget, so this is a
            # safe place to synchronize route selection across both controls.
            st.session_state[selected_key] = map_selected
    else:
        st.info(
            "TomTom did not provide usable route geometry for this response, so the "
            "interactive route map cannot be displayed. No straight-line substitute was drawn."
        )
    selected_label = st.selectbox(
        "Select a route (or click a line or map legend)",
        labels,
        key=selected_key,
    )
    selected_route = next(option for option in options if option.label == selected_label)
    st.markdown(f"**Selected route: {selected_route.label}**")
    st.caption(
        f"{selected_route.duration_minutes} min · "
        f"{selected_route.distance_kilometers:.2f} km"
    )
    return selected_route


def _render_route_sharing(
    monitor_state: dict, route_key: str, selected_route
) -> None:
    """Send only the exact selected route after a fresh, explicit confirmation."""
    recommendation = RouteRecommendation.model_validate(monitor_state["recommendation"])
    options = route_share_options(recommendation)
    if selected_route.label not in {option.label for option in options}:
        st.warning("Select a route returned by TomTom before sharing.")
        return
    try:
        origin = GeocodedLocation.model_validate(monitor_state.get("origin"))
        destination = GeocodedLocation.model_validate(monitor_state.get("destination"))
        maps_url = google_maps_directions_url(origin, destination)
        request = TravelRouteRequest.model_validate(monitor_state["request"])
        future_assessment = (
            FutureTravelAssessment.model_validate(monitor_state["future_assessment"])
            if monitor_state.get("future_assessment") else None
        )
        summary = travel_summary_message(
            origin=origin,
            destination=destination,
            selected_route=selected_route,
            maps_url=maps_url,
            request=request,
            future_assessment=future_assessment,
        )
        full_preview = route_share_message_preview(summary)
    except (TypeError, ValueError, KeyError):
        st.warning("Confirm both locations and a valid route before sharing.")
        return
    prefs = _monitoring_job_store().get_whatsapp_preferences()
    recipient = prefs.get("recipient_number")
    normalized_recipient = None
    recipient_error = None
    if recipient:
        try:
            normalized_recipient = validate_recipient_number(recipient)
        except ValueError:
            recipient_error = "The saved WhatsApp recipient is invalid. Update it in WhatsApp alert settings."
    masked_recipient = mask_recipient_number(recipient)
    settings = load_settings()
    route_config = route_share_config_from_settings(settings)
    config_missing = route_share_config_missing_fields(settings)
    if not recipient or not prefs.get("recipient_verified"):
        st.info(
            "Send is unavailable until WhatsApp alert settings contain a saved, verified recipient."
        )
    elif not prefs.get("enabled") or not prefs.get("consent_confirmed"):
        st.info(
            "Enable WhatsApp alerts and confirm consent in WhatsApp alert settings before sending."
        )
    elif recipient_error:
        st.warning(recipient_error)
    if config_missing:
        st.info(
            "Route sharing uses the existing route_monitoring_update Utility template with "
            "language en and exactly one text body parameter. Correct these existing alert "
            "settings: " + ", ".join(config_missing) + "."
        )

    st.markdown("**Exact message preview**")
    st.code(full_preview, language=None)
    st.caption(f"Verified recipient: {masked_recipient}")
    st.caption(
        "Google Maps may calculate a different route from the TomTom route selected above. "
        "The preview above is the exact text sent as the template parameter."
    )

    if normalized_recipient is None:
        recipient_fingerprint_value = "unavailable"
    else:
        recipient_fingerprint_value = normalized_recipient
    prefs_stamp = (
        prefs["updated_at"].isoformat() if prefs.get("updated_at") is not None else None
    )
    fingerprint = route_share_confirmation_fingerprint(
        selected_route_label=selected_route.label,
        message=full_preview,
        recipient_number=recipient_fingerprint_value,
        preferences_updated_at=prefs_stamp,
    )
    pending_key = f"_route_share_pending_{route_key}"
    pending = st.session_state.get(pending_key)
    if pending is not None:
        current_pending = invalidate_route_share_confirmation(
            pending, current_fingerprint=fingerprint
        )
        if current_pending is None:
            st.session_state.pop(pending_key, None)
            pending = None
            st.info("The selected route or recipient settings changed. Review the new preview to continue.")

    can_prepare = bool(
        normalized_recipient
        and prefs.get("recipient_verified")
        and prefs.get("enabled")
        and prefs.get("consent_confirmed")
        and not config_missing
    )
    if st.button(
        "Send selected route to my WhatsApp",
        key=f"prepare_route_share_{route_key}",
        disabled=not can_prepare,
        use_container_width=True,
    ):
        pending = make_route_share_confirmation(
            selected_route_label=selected_route.label,
            message=full_preview,
            preview_message=full_preview,
            recipient_number=normalized_recipient,
            preferences_updated_at=prefs_stamp,
        )
        st.session_state[pending_key] = pending

    if pending:
        # Refresh settings immediately before showing final confirmation. These
        # checks do not mutate alert cooldowns or monitoring records.
        live_prefs = _monitoring_job_store().get_whatsapp_preferences()
        live_settings = load_settings()
        live_recipient = live_prefs.get("recipient_number")
        live_normalized = None
        try:
            live_normalized = validate_recipient_number(live_recipient or "")
        except ValueError:
            pass
        live_stamp = (
            live_prefs["updated_at"].isoformat()
            if live_prefs.get("updated_at") is not None else None
        )
        live_fingerprint = route_share_confirmation_fingerprint(
            selected_route_label=selected_route.label,
            message=full_preview,
            recipient_number=live_normalized or "unavailable",
            preferences_updated_at=live_stamp,
        )
        if (
            live_fingerprint != pending["fingerprint"]
            or not live_prefs.get("enabled")
            or not live_prefs.get("consent_confirmed")
            or not live_prefs.get("recipient_verified")
        ):
            st.session_state.pop(pending_key, None)
            pending = None
            st.info("WhatsApp settings changed or consent is unavailable. Prepare a fresh confirmation after reviewing the settings.")

    if pending:
        st.warning("This action sends one real WhatsApp message through Meta.")
        confirmed = st.checkbox(
            "I confirm sending this exact selected route to my verified WhatsApp number.",
            key=f"route_share_confirm_checkbox_{pending['confirmation_id']}",
        )
        send_col, cancel_col = st.columns(2)
        used_ids = st.session_state.setdefault("_route_share_used_confirmations", set())
        if send_col.button(
            "Confirm and send selected route",
            key=f"route_share_confirm_send_{pending['confirmation_id']}",
            disabled=not confirmed or pending["confirmation_id"] in used_ids,
            type="primary",
        ):
            current_prefs = _monitoring_job_store().get_whatsapp_preferences()
            current_settings = load_settings()
            current_config = route_share_config_from_settings(current_settings)
            current_recipient = current_prefs.get("recipient_number")
            try:
                current_recipient_normalized = validate_recipient_number(
                    current_recipient or ""
                )
            except ValueError:
                current_recipient_normalized = "unavailable"
            current_prefs_stamp = (
                current_prefs["updated_at"].isoformat()
                if current_prefs.get("updated_at") is not None else None
            )
            current_fingerprint = route_share_confirmation_fingerprint(
                selected_route_label=selected_route.label,
                message=full_preview,
                recipient_number=current_recipient_normalized,
                preferences_updated_at=current_prefs_stamp,
            )
            if (
                current_fingerprint != pending["fingerprint"]
                or route_share_config_missing_fields(current_settings)
            ):
                outcome = RouteShareOutcome(
                    "DISABLED", error_category="route_or_whatsapp_settings_changed"
                )
            else:
                outcome = send_selected_route_once(
                    sender=WhatsAppCloudSender(current_config),
                    recipient_number=current_recipient,
                    message=pending["message"],
                    confirmation_id=pending["confirmation_id"],
                    used_confirmation_ids=used_ids,
                    confirmed=bool(confirmed),
                    recipient_verified=bool(current_prefs.get("recipient_verified")),
                    alerts_enabled=bool(current_prefs.get("enabled")),
                    consent_confirmed=bool(current_prefs.get("consent_confirmed")),
                )
            record_route_share_outcome(
                st.session_state,
                pending_key=pending_key,
                result_key=f"_route_share_result_{route_key}",
                fingerprint=fingerprint,
                outcome=outcome,
            )
            pending = None
        if pending is not None and cancel_col.button(
            "Cancel route send", key=f"route_share_cancel_{pending['confirmation_id']}"
        ):
            cancel_route_share_confirmation(st.session_state, pending_key=pending_key)
            pending = None
            st.info("Route send cancelled. No message was sent.")

    saved_result = st.session_state.get(f"_route_share_result_{route_key}")
    last_outcome = (
        saved_result.get("outcome")
        if saved_result and saved_result.get("fingerprint") == fingerprint
        else None
    )
    if last_outcome is not None:
        if last_outcome.status == "ACCEPTED":
            st.success("SENT — Meta accepted the selected-route message. This does not confirm device delivery.")
        elif last_outcome.status == "FAILED":
            details = [value for value in (
                f"HTTP {last_outcome.http_status}" if last_outcome.http_status else None,
                f"Meta code {last_outcome.meta_error_code}" if last_outcome.meta_error_code else None,
                f"subcode {last_outcome.meta_error_subcode}" if last_outcome.meta_error_subcode else None,
                last_outcome.error_category,
                last_outcome.safe_detail,
            ) if value]
            st.error("FAILED — selected-route message was not accepted: " + ("; ".join(details) or "delivery failed"))
            explanation = whatsapp_error_explanation(
                last_outcome.error_category,
                last_outcome.meta_error_code,
                last_outcome.meta_error_subcode,
            )
            if explanation:
                st.caption(explanation)
        else:
            st.warning("NOT SENT — " + (last_outcome.error_category or "sending is disabled"))

    with st.expander("Copy navigation link or travel summary"):
        st.markdown("**Copy Navigation Link** · use the copy icon on the link below.")
        st.code(maps_url, language=None)
        st.markdown("**Copy Travel Summary** · use the copy icon on the summary below.")
        st.code(summary, language=None)


@st.fragment(run_every=load_settings().monitoring_ui_refresh_seconds)
def _render_whatsapp_notification_status() -> None:
    """Poll only persisted status; this never invokes a provider or worker."""
    latest = _monitoring_job_store().latest_whatsapp_notification()
    if latest is None:
        st.caption("Last WhatsApp notification: none yet.")
        return
    last_at = latest["attempted_at"].astimezone().strftime("%Y-%m-%d %I:%M %p %Z")
    status_text = latest["status"]
    if latest.get("error_category"):
        status_text += f" · {latest['error_category']}"
    if latest.get("provider_status_code") is not None:
        status_text += f" · HTTP {latest['provider_status_code']}"
    if latest.get("provider_error_code") is not None:
        provider_code = f" · Meta code {latest['provider_error_code']}"
        if latest.get("provider_error_subcode") is not None:
            provider_code += f"/{latest['provider_error_subcode']}"
        status_text += provider_code
    st.caption(
        f"Last WhatsApp notification: {status_text} at {last_at} "
        f"({latest['category']})."
    )
    if latest.get("provider_error_type"):
        st.caption(f"Provider error type: {latest['provider_error_type']}")
    if latest.get("provider_error_detail"):
        st.caption(f"Provider detail: {latest['provider_error_detail']}")
    explanation = whatsapp_error_explanation(
        latest.get("error_category"),
        latest.get("provider_error_code"),
        latest.get("provider_error_subcode"),
    )
    if explanation:
        st.caption(explanation)


def _render_whatsapp_alert_settings() -> None:
    """Expose local WhatsApp consent and status without displaying credentials."""
    store = _monitoring_job_store()
    saved = store.get_whatsapp_preferences()
    settings = load_settings()
    config = whatsapp_config_from_settings(settings)
    st.subheader("WhatsApp alert settings")
    if config.missing_fields:
        st.info(
            "Automatic WhatsApp alerts are disabled until these environment settings "
            "are configured: " + ", ".join(config.missing_fields) + "."
        )
    else:
        st.caption("WhatsApp Cloud API configuration is present. Credentials are kept server-side.")
    st.caption(
        "LifePilot sends approved template messages only. Dynamic alerts require an "
        "approved Utility template with one text placeholder ({{1}}); parameterless "
        "templates send fixed text only. Delivery is not "
        "confirmed by the API acceptance response. Automatic alerts stay disabled until "
        "you receive a test message and confirm it below."
    )
    current_recipient = saved.get("recipient_number") or settings.whatsapp_recipient_number or ""
    with st.form("lifepilot_whatsapp_preferences"):
        recipient = st.text_input(
            "Your WhatsApp number (country code required)",
            value=current_recipient,
            placeholder="+919876543210",
            help="Stored in the local monitoring database. Only the last four digits are shown in status text.",
        )
        enabled = st.checkbox("Enable automatic WhatsApp alerts", value=saved["enabled"])
        consent = st.checkbox(
            "This is my own WhatsApp number, and I opt in to LifePilot alerts on it.",
            value=saved["consent_confirmed"],
        )
        recipient_verified = st.checkbox(
            "I received the LifePilot test message on this WhatsApp number.",
            value=saved["recipient_verified"],
        )
        weather_enabled = st.checkbox("Weather risk alerts", value=saved["weather_enabled"])
        traffic_enabled = st.checkbox(
            "Traffic duration and departure-change alerts", value=saved["traffic_enabled"]
        )
        appointments_enabled = st.checkbox(
            "Future appointment alerts", value=saved["appointments_enabled"]
        )
        cooldown_minutes = st.number_input(
            "Alert cooldown (minutes)", min_value=1, max_value=1440,
            value=int(saved["cooldown_minutes"]), step=5,
        )
        save_preferences = st.form_submit_button("Save WhatsApp alert settings")
    if save_preferences:
        try:
            normalized_recipient = validate_recipient_number(recipient)
            store.save_whatsapp_preferences(
                recipient_number=normalized_recipient,
                enabled=enabled,
                consent_confirmed=consent,
                recipient_verified=recipient_verified,
                weather_enabled=weather_enabled,
                traffic_enabled=traffic_enabled,
                appointments_enabled=appointments_enabled,
                cooldown_minutes=int(cooldown_minutes),
            )
            st.success("WhatsApp alert preferences saved.")
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))

    _render_whatsapp_notification_status()

    if st.button("Send a test WhatsApp notification", key="whatsapp_send_test"):
        current = store.get_whatsapp_preferences()
        recipient_number = current.get("recipient_number")
        if not current["enabled"] or not current["consent_confirmed"]:
            st.warning("Save settings and explicitly enable consent before continuing.")
        elif not config.is_configured or not recipient_number:
            st.error("Test was not prepared. Complete WhatsApp configuration and save a recipient first.")
        elif (
            config.template_name != "route_monitoring_update"
            or config.template_language != "en"
            or config.template_has_body_parameter is not True
        ):
            st.error("The test requires route_monitoring_update, language en, and one text parameter.")
        else:
            st.session_state["_whatsapp_settings_test_pending"] = {
                **make_simulated_confirmation(
                    "congestion_increase", uuid.uuid4().hex
                ),
                "preferences_updated_at": (
                    current["updated_at"].isoformat() if current["updated_at"] else None
                ),
            }

    pending_test = st.session_state.get("_whatsapp_settings_test_pending")
    latest_preferences = store.get_whatsapp_preferences()
    latest_preferences_stamp = (
        latest_preferences["updated_at"].isoformat()
        if latest_preferences["updated_at"] else None
    )
    if pending_test and (
        pending_test.get("preferences_updated_at") != latest_preferences_stamp
        or not latest_preferences["enabled"]
        or not latest_preferences["consent_confirmed"]
    ):
        st.session_state.pop("_whatsapp_settings_test_pending", None)
        pending_test = None
        st.info("WhatsApp settings changed. The previous test confirmation was cancelled.")
    if pending_test:
        st.markdown("**Exact test message**")
        st.code(pending_test["message"], language=None)
        st.caption(f"Recipient: {mask_recipient_number(latest_preferences['recipient_number'])}")
        st.warning("Confirming sends one real WhatsApp test message through Meta.")
        test_confirmed = st.checkbox(
            "I confirm sending this exact test message to my saved number.",
            key=f"whatsapp_settings_test_consent_{pending_test['confirmation_id']}",
        )
        send_col, cancel_col = st.columns(2)
        if send_col.button(
            "Confirm and send test message",
            key=f"whatsapp_settings_test_send_{pending_test['confirmation_id']}",
            disabled=not test_confirmed,
            type="primary",
        ):
            current_config = whatsapp_config_from_settings(load_settings())
            current = store.get_whatsapp_preferences()
            used_ids = st.session_state.setdefault("_whatsapp_test_used_confirmations", set())
            outcome = send_simulated_alert_once(
                config=current_config,
                recipient_number=current.get("recipient_number"),
                route_update=pending_test["route_update"],
                alerts_enabled=bool(current.get("enabled")),
                consent_confirmed=bool(current.get("consent_confirmed")),
                confirmed=bool(test_confirmed),
                confirmation_id=pending_test["confirmation_id"],
                used_confirmation_ids=used_ids,
            )
            now = datetime.now().astimezone()
            status = (
                "SENT" if outcome.status == "ACCEPTED"
                else "FAILED" if outcome.status == "FAILED"
                else "DISABLED"
            )
            store.record_whatsapp_notification(
                "settings-test", "test",
                "settings-test:" + pending_test["confirmation_id"],
                status=status,
                now=now,
                error_category=outcome.error_category,
                provider_message_id=outcome.provider_message_id,
                provider_status_code=outcome.http_status,
                provider_error_code=outcome.meta_error_code,
                provider_error_subcode=outcome.meta_error_subcode,
                provider_error_type=getattr(outcome, "provider_error_type", None),
                provider_error_detail=outcome.safe_detail,
            )
            st.session_state.pop("_whatsapp_settings_test_pending", None)
            if outcome.status == "ACCEPTED":
                st.success("Meta accepted the test message. This does not confirm device delivery.")
            else:
                diagnostics = []
                if outcome.http_status is not None:
                    diagnostics.append(f"HTTP {outcome.http_status}")
                if outcome.meta_error_code is not None:
                    code = f"Meta code {outcome.meta_error_code}"
                    if outcome.meta_error_subcode is not None:
                        code += f"/{outcome.meta_error_subcode}"
                    diagnostics.append(code)
                if outcome.provider_error_type:
                    diagnostics.append(outcome.provider_error_type)
                if outcome.error_category:
                    diagnostics.append(outcome.error_category)
                if outcome.safe_detail:
                    diagnostics.append(outcome.safe_detail)
                st.error("Test message was not accepted: " + "; ".join(diagnostics))
                explanation = whatsapp_error_explanation(
                    outcome.error_category,
                    outcome.meta_error_code,
                    outcome.meta_error_subcode,
                )
                if explanation:
                    st.caption(explanation)
        if cancel_col.button(
            "Cancel test message",
            key=f"whatsapp_settings_test_cancel_{pending_test['confirmation_id']}",
        ):
            st.session_state.pop("_whatsapp_settings_test_pending", None)
            st.info("Test cancelled. No WhatsApp message was sent.")


def _render_whatsapp_test_alerts() -> None:
    """Offer an isolated, explicitly confirmed simulated message send."""
    st.subheader("WhatsApp Test Alerts")
    st.caption(
        "These fixed examples do not use TomTom, Open-Meteo, route records, or monitoring jobs. "
        "If confirmed, one real WhatsApp template message will be sent through Meta. "
        "Test alerts do not use or change automatic-alert cooldowns."
    )

    scenario = st.selectbox(
        "Simulated scenario",
        options=list(SIMULATED_ALERT_SCENARIOS),
        format_func=lambda key: SIMULATED_ALERT_SCENARIOS[key],
        key="whatsapp_simulated_alert_scenario",
    )
    message = build_simulated_alert(scenario)
    st.markdown("**Message preview**")
    st.code(message, language=None)

    prefs = _monitoring_job_store().get_whatsapp_preferences()
    settings = load_settings()
    config = whatsapp_config_from_settings(settings)
    recipient = prefs.get("recipient_number") or settings.whatsapp_recipient_number
    st.caption(f"Recipient: {mask_recipient_number(recipient)}")

    if config.missing_fields:
        st.info(
            "Sending is unavailable until server-side WhatsApp configuration is complete: "
            + ", ".join(config.missing_fields)
            + "."
        )
    elif not prefs.get("enabled") or not prefs.get("consent_confirmed"):
        st.info(
            "Sending is unavailable. Save WhatsApp settings with alerts enabled and explicit consent first."
        )
    elif not recipient:
        st.info("Add and save your WhatsApp recipient in WhatsApp alert settings first.")

    if st.button("Send Test Alert", key="whatsapp_simulated_send_prepare"):
        if not prefs.get("enabled") or not prefs.get("consent_confirmed"):
            st.warning("Enable WhatsApp alerts and save explicit consent before continuing.")
        elif not config.is_configured or not recipient:
            st.error("The configured WhatsApp sender or recipient is unavailable. No message was sent.")
        elif (
            config.template_name != "route_monitoring_update"
            or config.template_language != "en"
            or config.template_has_body_parameter is not True
        ):
            st.error(
                "The test alert requires the configured route_monitoring_update template, "
                "language en, and exactly one text body parameter. No message was sent."
            )
        else:
            pending = make_simulated_confirmation(scenario, uuid.uuid4().hex)
            pending["preferences_updated_at"] = (
                prefs["updated_at"].isoformat() if prefs.get("updated_at") else None
            )
            st.session_state["_whatsapp_simulated_alert_pending"] = pending

    preferences_stamp = (
        prefs["updated_at"].isoformat() if prefs.get("updated_at") else None
    )
    if invalidate_stale_confirmation(
        st.session_state, scenario, preferences_updated_at=preferences_stamp
    ):
        st.info(
            "The selected scenario or saved WhatsApp settings changed, so the previous "
            "confirmation was cancelled. Review the current preview and prepare a fresh confirmation."
        )
    pending = st.session_state.get("_whatsapp_simulated_alert_pending")
    if not pending:
        return

    # Re-read the saved recipient and consent at confirmation time. Neither the
    # recipient nor credentials are kept in pending Streamlit session state.
    current_prefs = _monitoring_job_store().get_whatsapp_preferences()
    current_settings = load_settings()
    current_config = whatsapp_config_from_settings(current_settings)
    current_recipient = (
        current_prefs.get("recipient_number") or current_settings.whatsapp_recipient_number
    )
    st.markdown("**Exact message awaiting confirmation**")
    st.code(pending["message"], language=None)
    st.warning(
        "This action will send one real WhatsApp message through Meta. Review the exact "
        "message above and the masked recipient before confirming."
    )
    st.caption(f"Sending to: {mask_recipient_number(current_recipient)}")
    confirm = st.checkbox(
        "I understand this sends one real message to my configured WhatsApp number.",
        key=f"whatsapp_simulated_confirm_checkbox_{pending['confirmation_id']}",
    )
    confirm_col, cancel_col = st.columns(2)
    if confirm_col.button(
        "Confirm and send one message",
        key=f"whatsapp_simulated_confirm_{pending['confirmation_id']}",
        disabled=not confirm,
        type="primary",
    ):
        used_ids = st.session_state.setdefault("_whatsapp_simulated_used_confirmations", set())
        outcome = send_simulated_alert_once(
            config=current_config,
            recipient_number=current_recipient,
            route_update=pending["route_update"],
            alerts_enabled=bool(current_prefs.get("enabled")),
            consent_confirmed=bool(current_prefs.get("consent_confirmed")),
            confirmed=True,
            confirmation_id=pending["confirmation_id"],
            used_confirmation_ids=used_ids,
        )
        st.session_state.pop("_whatsapp_simulated_alert_pending", None)
        if outcome.status == "ACCEPTED":
            st.success("Meta accepted the simulated test alert. This does not confirm handset delivery.")
        else:
            details = []
            if outcome.http_status is not None:
                details.append(f"HTTP {outcome.http_status}")
            if outcome.meta_error_code is not None:
                meta_code = f"Meta code {outcome.meta_error_code}"
                if outcome.meta_error_subcode is not None:
                    meta_code += f"/{outcome.meta_error_subcode}"
                details.append(meta_code)
            if outcome.error_category:
                details.append(outcome.error_category)
            if outcome.safe_detail:
                details.append(outcome.safe_detail)
            st.error("Test alert was not accepted" + (": " + "; ".join(details) if details else "."))
            if outcome.user_facing_explanation:
                st.caption(outcome.user_facing_explanation)
    if cancel_col.button(
        "Cancel test alert",
        key=f"whatsapp_simulated_cancel_{pending['confirmation_id']}",
    ):
        st.session_state.pop("_whatsapp_simulated_alert_pending", None)
        st.info("Test alert cancelled. No message was sent.")


def _render_risk_evidence(assessment: TravelRiskAssessment) -> None:
    """Display provider, model, and rule-based evidence independently."""
    st.subheader("Decision-support evidence")
    tomtom_column, weather_column, ml_column, schedule_column = st.columns(4)
    if assessment.tomtom is None:
        tomtom_column.markdown("**TomTom route context**")
        tomtom_column.caption("No route estimate is available.")
    else:
        tomtom_column.markdown("**TomTom route estimate**")
        tomtom_column.metric(
            "Estimated duration",
            f"{assessment.tomtom.estimated_duration_minutes} min",
        )
        if assessment.tomtom.traffic_delay_minutes is not None:
            tomtom_column.caption(
                f"Provider-reported traffic delay: "
                f"{assessment.tomtom.traffic_delay_minutes} min."
            )
        tomtom_column.caption(assessment.tomtom.explanation)

    weather_column.markdown("**Open-Meteo weather context**")
    weather_column.metric("Forecast risk", assessment.weather.risk_level.upper())
    weather_column.caption(assessment.weather.explanation)

    ml = assessment.ml_vehicle_speed
    ml_column.markdown("**Chennai ML vehicle-speed indicator**")
    if ml.status == "available":
        ml_column.metric(
            "Observed → predicted vehicle speed",
            f"{ml.observed_speed_mps:.2f} → {ml.predicted_speed_mps:.2f} m/s",
            delta=f"{ml.predicted_speed_change_percent:+.1f}%",
            delta_color="normal",
        )
        ml_column.caption(f"{ml.model_name}, version {ml.model_version}")
        ml_column.caption(
            "Prediction time: "
            + ml.prediction_timestamp.astimezone().strftime("%Y-%m-%d %I:%M:%S %p %Z")
        )
        ml_column.caption(ml.explanation)
        if ml.significant_slowdown:
            ml_column.warning("Research indicator: predicted individual-vehicle slowdown.")
    elif ml.status == "fallback":
        ml_column.info("Persistence fallback · not an ML prediction")
        ml_column.caption(ml.explanation)
    else:
        ml_column.info("ML prediction unavailable")
        ml_column.caption(ml.explanation)
    schedule_column.markdown("**Rule-based scheduling risk**")
    scheduling = assessment.scheduling
    if scheduling.feasibility == "feasible":
        schedule_column.success("Appointment timing feasible")
    elif scheduling.feasibility == "infeasible":
        schedule_column.error("Appointment timing infeasible")
    else:
        schedule_column.info("No appointment deadline assessed")
    schedule_column.caption(scheduling.explanation)
    if scheduling.estimated_duration_minutes is not None:
        schedule_column.caption(
            f"Inputs: {scheduling.estimated_duration_minutes} min route + "
            f"{scheduling.safety_buffer_minutes} min buffer."
        )
    if scheduling.appointment_at is not None:
        schedule_column.caption(
            "Appointment: "
            + scheduling.appointment_at.astimezone().strftime("%Y-%m-%d %I:%M %p %Z")
        )
    if assessment.recommended_departure_at is not None:
        st.markdown("**Departure recommendation**")
        if assessment.departure_is_feasible is False:
            st.error(assessment.departure_recommendation)
        elif ml.significant_slowdown:
            st.warning(assessment.departure_recommendation)
        else:
            st.info(assessment.departure_recommendation)
        if assessment.departure_time_changed_by_ml:
            st.error("Unexpected ML departure override was blocked.")


def _render_future_travel_assessment(
    assessment: FutureTravelAssessment,
    route: Optional[RouteRecommendation] = None,
) -> None:
    """Present route and weather evidence separately for an appointment."""
    decision = assess_travel_risk(
        route=route,
        weather_assessment=assessment,
        # No vehicle-level live observation feed exists; never synthesize model inputs.
        ml_prediction=None,
    )
    st.subheader("Future appointment travel analysis")
    st.caption(
        "LIVE · TomTom future-time route estimate and Open-Meteo hourly forecasts. "
        "Weather risk is separate from traffic; neither provider guarantees future conditions."
    )
    st.write(
        f"Appointment: {assessment.appointment_at.strftime('%A, %d %B %Y at %I:%M %p %Z')}"
    )
    st.write(f"Estimated travel time: {assessment.estimated_duration_minutes} minutes")
    st.write(
        "Recommended departure: "
        + assessment.recommended_departure_at.strftime("%d %b %Y, %I:%M %p %Z")
    )
    st.write(f"Configured safety buffer: {assessment.safety_buffer_minutes} minutes")
    if not assessment.future_departure_route_available:
        st.caption(
            "The calculated departure time has already passed, so a future-departure "
            "TomTom estimate was not available for this run."
        )
    st.markdown(f"**Weather risk: {assessment.weather_risk.upper()}**")
    st.text(assessment.weather_summary)
    _render_risk_evidence(decision)


def _render_destination_weather(monitor_state: dict, route_key: str):
    """Offer a user-triggered live forecast for the already confirmed destination."""
    st.subheader("Destination weather")
    st.caption(
        "Optional, live hourly forecast from Open-Meteo. This does not change the route "
        "estimate or predict traffic."
    )
    state_key = f"open_meteo_forecast_{route_key}"
    if st.button("Check destination weather forecast", key=f"check_weather_{route_key}"):
        try:
            destination = monitor_state.get("destination") or {}
            route_request = TravelRouteRequest.model_validate(monitor_state["request"])
            forecast = OpenMeteoWeatherProvider().get_hourly_forecast(
                latitude=float(destination["latitude"]),
                longitude=float(destination["longitude"]),
                requested_date=route_request.requested_date,
                requested_time=route_request.requested_time,
            )
            st.session_state[state_key] = {
                "forecast_time": forecast.forecast_time.isoformat(),
                "temperature_c": forecast.temperature_c,
                "precipitation_probability_percent": forecast.precipitation_probability_percent,
                "weather_code": forecast.weather_code,
                "precipitation_mm": forecast.precipitation_mm,
                "cloud_cover_percent": forecast.cloud_cover_percent,
                "wind_speed_kmh": forecast.wind_speed_kmh,
                "visibility_m": forecast.visibility_m,
            }
        except WeatherProviderError as exc:
            st.session_state[state_key] = {"error": exc.user_message}
        except (KeyError, TypeError, ValueError):
            st.session_state[state_key] = {
                "error": "The confirmed destination or requested travel time is unavailable."
            }

    saved = st.session_state.get(state_key)
    if not saved:
        return None
    if saved.get("error"):
        st.warning(saved["error"])
        return None
    forecast_time = datetime.fromisoformat(saved["forecast_time"])
    forecast = HourlyWeatherForecast(
        forecast_time=forecast_time,
        temperature_c=saved.get("temperature_c"),
        precipitation_probability_percent=saved.get("precipitation_probability_percent"),
        weather_code=saved.get("weather_code"),
        precipitation_mm=saved.get("precipitation_mm"),
        cloud_cover_percent=saved.get("cloud_cover_percent"),
        wind_speed_kmh=saved.get("wind_speed_kmh"),
        visibility_m=saved.get("visibility_m"),
    )
    st.info(
        f"LIVE · Open-Meteo hourly forecast for {forecast_time.strftime('%Y-%m-%d %I:%M %p').lstrip('0')} local time."
    )
    weather_columns = st.columns(2)
    temperature = saved.get("temperature_c")
    precipitation = saved.get("precipitation_probability_percent")
    weather_columns[0].metric(
        "Temperature",
        f"{temperature:.1f} °C" if temperature is not None else "Not available",
    )
    weather_columns[1].metric(
        "Precipitation probability",
        f"{precipitation}%" if precipitation is not None else "Not available",
    )
    if saved.get("weather_code") is not None:
        st.caption(f"Open-Meteo weather code: {saved['weather_code']}")
    return forecast


def _traffic_monitoring_service(provider):
    settings = load_settings()
    thresholds = TrafficMonitoringThresholds(
        duration_increase_minutes=settings.traffic_duration_increase_minutes,
        duration_increase_percent=settings.traffic_duration_increase_percent,
        alternative_improvement_minutes=settings.traffic_alternative_improvement_minutes,
        arrival_buffer_minutes=settings.traffic_arrival_buffer_minutes,
    )
    return TomTomTrafficMonitoringService(provider, thresholds=thresholds)


@st.cache_resource
def _monitoring_job_store() -> SQLiteMonitoringJobStore:
    """Open the same project-local store used by the one-shot worker."""
    return SQLiteMonitoringJobStore(default_monitoring_database_path())


@st.cache_resource
def _personal_goal_store() -> SQLiteGoalStore:
    return SQLiteGoalStore(default_monitoring_database_path().with_name("goals.sqlite3"))


@st.cache_resource
def _in_app_monitoring_scheduler() -> InAppMonitoringScheduler:
    """Return the process-wide scheduler; Streamlit reruns cannot duplicate it."""
    settings = load_settings()
    return InAppMonitoringScheduler(
        _monitoring_job_store(),
        interval_seconds=settings.monitoring_scheduler_interval_seconds,
    ).start()


def _safe_job_result(job) -> str:
    """Map persisted status fields to fixed UI text, never raw provider details."""
    if job.last_check_status == "suitable":
        return "Latest provider estimate does not currently trigger re-planning."
    if job.last_check_status == "replan":
        return "Latest check suggests reviewing the available route options."
    if job.last_check_status == "unavailable":
        reasons = {
            "missing_api_key": "TomTom is not configured.",
            "timeout": "The routing request timed out.",
            "rate_limit": "TomTom rate-limited the request.",
            "provider_error": "The routing provider could not refresh the estimate.",
            "internal_error": "The in-app scheduler could not complete the check.",
        }
        reason = reasons.get(job.error_category, "The refresh was unavailable.")
        return f"Latest check unavailable. The last successful route is retained. {reason}"
    if job.last_successful_route is not None:
        return "The confirmed route is saved; no in-app check has completed yet."
    return "No successful in-app check is recorded yet."


def _format_overview_time(value) -> str:
    if not isinstance(value, datetime):
        return "Not available"
    try:
        return value.astimezone().strftime("%Y-%m-%d %I:%M %p %Z")
    except (OverflowError, ValueError):
        return "Not available"


def _render_saved_goals() -> None:
    """Show durable personal plans independently of route-monitoring jobs."""
    st.header("My plans")
    try:
        goal_store = _personal_goal_store()
        goals = goal_store.list_goals()
        history = goal_store.list_goals(include_history=True)
    except Exception:
        st.warning("Saved plans are temporarily unavailable.")
        return
    if not goals:
        st.info("No active plans yet. Create a goal below to save your first plan.")
    capacity_default = goal_store.get_daily_capacity()
    capacity = st.slider(
        "Daily planning capacity (minutes)", 15, 720, capacity_default, step=15,
        key="personal_goal_daily_capacity",
    )
    if capacity != capacity_default:
        goal_store.set_daily_capacity(capacity)
    local_today = datetime.now().astimezone().date()
    schedules = schedule_goals(
        goals, today=local_today, minutes_per_day=capacity,
        now=datetime.now().astimezone(),
    )
    all_schedule_entries = []
    for schedule in schedules:
        serialized = [
            {
                "goal_id": item.goal_id, "task_id": item.task_id,
                "title": item.title, "planned_date": item.planned_date.isoformat(),
                "start_time": item.start_time.isoformat(),
                "duration_minutes": item.duration_minutes,
                "deadline": item.deadline.isoformat() if item.deadline else None,
                "placement_horizon": item.placement_horizon.isoformat(),
                "status": item.status,
                "reason": item.reason,
            }
            for item in schedule.entries
        ]
        goal_store.save_schedule(schedule.goal_id, serialized)
        all_schedule_entries.extend(serialized)
    st.subheader("Today's and upcoming schedule")
    today_entries = [item for item in all_schedule_entries if item["planned_date"] == local_today.isoformat()]
    upcoming_entries = [item for item in all_schedule_entries if item["planned_date"] > local_today.isoformat()]
    if not today_entries and not upcoming_entries:
        st.caption("No incomplete tasks are scheduled.")
    if any(goal.target_date is None for goal in goals):
        st.caption(
            "For goals without a planned date or deadline, task dates use a 14-day "
            "placement horizon. That scheduler horizon is not saved as a goal deadline."
        )
    for label, entries in (("Today", today_entries), ("Upcoming", upcoming_entries)):
        if entries:
            st.markdown(f"**{label}**")
            for item in sorted(entries, key=lambda row: (row["planned_date"], row["start_time"])):
                goal = next((value for value in goals if value.goal_id == item["goal_id"]), None)
                priority = goal.priority.title() if goal else "—"
                deadline = (
                    format_goal_deadline(goal.target_date, goal.target_time)
                    if goal else "No deadline"
                )
                st.write(
                    f"{item['planned_date']} {item['start_time']} · {item['title']} · "
                    f"{item['duration_minutes']} min · {priority} priority · deadline {deadline} · "
                    f"{item['status'].title()}"
                )
                st.caption(item["reason"])
    for schedule in schedules:
        if schedule.infeasible:
            st.error(f"Goal {schedule.goal_id}: {schedule.explanation}")
    for goal in goals:
        with st.container(border=True):
            st.markdown(f"**{goal.original_goal}**")
            local_today = datetime.now().astimezone().date()
            deadline = goal_deadline_datetime(goal.target_date, goal.target_time)
            local_now = datetime.now().astimezone()
            if deadline is not None and deadline < local_now:
                st.error(
                    f"Overdue since {format_goal_deadline(goal.target_date, goal.target_time)}. "
                    "Remaining work is not considered achievable by this deadline."
                )
            elif goal.target_date == local_today:
                st.info("Planned for today")
            elif goal.target_date is not None:
                st.info(f"Upcoming · {goal.target_date.isoformat()}")
            st.caption(
                f"{goal.category.title()} · {goal.priority.title()} priority · "
                f"{format_goal_date(goal.target_date)} · "
                f"{goal.status.title()}"
            )
            st.caption(
                "Goal deadline: "
                + format_goal_deadline(goal.target_date, goal.target_time)
            )
            st.caption(goal.priority_reason)
            progress = plan_progress_summary(goal.plan, goal.completed_task_ids)
            st.caption(
                f"{progress.completed_count} of {progress.total_count} tasks complete · "
                f"{progress.remaining_minutes} min remaining"
            )
            st.progress(progress.progress_fraction)
            for task_id, task, _ in plan_task_items(goal.plan):
                key = task_completion_widget_key(
                    goal.goal_id, "current", task_id
                )
                sync_task_checkbox_state(
                    st.session_state, key, task_id in goal.completed_task_ids
                )
                st.checkbox(
                    f"{task.title} · {task.estimated_minutes} min · {task.priority.title()}",
                    key=key,
                    on_change=_save_personal_goal_task,
                    args=(goal.goal_id, task_id, key),
                )
            with st.form(f"goal_task_durations_{goal.goal_id}"):
                duration_edits = {}
                for task_id, task, _ in plan_task_items(goal.plan):
                    duration_edits[task_id] = st.number_input(
                        f"{task.title} duration (minutes)",
                        min_value=1,
                        max_value=480,
                        step=5,
                        value=task.estimated_minutes,
                        key=f"saved_goal_duration_{goal.goal_id}_{task_id}",
                    )
                save_durations = st.form_submit_button("Save task durations")
            if save_durations:
                try:
                    goal_store.update_task_durations(
                        goal.goal_id,
                        {task_id: int(minutes) for task_id, minutes in duration_edits.items()},
                    )
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
            target_text = st.text_input(
                "Planned date or deadline (YYYY-MM-DD)",
                value=format_goal_date(goal.target_date, empty_label=""),
                key=f"personal_goal_date_{goal.goal_id}",
            )
            has_specific_time = st.checkbox(
                "Set a specific deadline time",
                value=goal.target_time is not None,
                key=f"personal_goal_has_time_{goal.goal_id}",
            )
            deadline_time_value = None
            if has_specific_time:
                deadline_time_value = st.time_input(
                    "Deadline time (local)",
                    value=goal.target_time or time(17, 0),
                    key=f"personal_goal_time_{goal.goal_id}",
                )
            else:
                st.caption("Date-only deadlines use 11:59 PM local time.")
            date_column, priority_column, status_column = st.columns(3)
            if date_column.button("Save date", key=f"save_goal_date_{goal.goal_id}"):
                try:
                    parsed = date.fromisoformat(target_text) if target_text.strip() else None
                    goal_store.set_target_deadline(
                        goal.goal_id,
                        parsed,
                        deadline_time_value if parsed is not None and has_specific_time else None,
                    )
                    st.rerun()
                except ValueError:
                    st.error("Enter a valid date in YYYY-MM-DD format.")
            selected_priority = priority_column.selectbox(
                "Goal priority",
                GOAL_PRIORITIES,
                index=GOAL_PRIORITIES.index(goal.priority),
                key=f"personal_goal_priority_{goal.goal_id}",
            )
            if selected_priority != goal.priority and priority_column.button(
                "Save priority", key=f"save_goal_priority_{goal.goal_id}"
            ):
                goal_store.set_priority(goal.goal_id, selected_priority)
                st.rerun()
            if status_column.button("Pause", key=f"pause_goal_{goal.goal_id}"):
                goal_store.set_status(goal.goal_id, "paused")
                st.rerun()
            if goal.status == "paused" and status_column.button(
                "Resume", key=f"resume_goal_{goal.goal_id}"
            ):
                goal_store.set_status(goal.goal_id, "active")
                st.rerun()
            if status_column.button("Mark complete", key=f"complete_goal_{goal.goal_id}"):
                goal_store.set_status(goal.goal_id, "completed")
                st.rerun()
            if status_column.button("Archive", key=f"archive_goal_{goal.goal_id}"):
                goal_store.set_status(goal.goal_id, "archived")
                st.rerun()
            if status_column.button("Cancel", key=f"cancel_goal_{goal.goal_id}"):
                goal_store.set_status(goal.goal_id, "cancelled")
                st.rerun()
    with st.expander("Completed and archived history"):
        past = [goal for goal in history if goal.status in ("completed", "archived", "cancelled")]
        if not past:
            st.caption("No completed, cancelled, or archived goals yet.")
        for goal in past:
            st.write(f"{goal.original_goal} · {goal.status.title()}")


def _save_personal_goal_task(goal_id: str, task_id: str, widget_key: str) -> None:
    _personal_goal_store().set_task_completed(
        goal_id, task_id, bool(st.session_state.get(widget_key, False))
    )


def _stash_workspace_widget_state() -> None:
    stash_workspace_state(st.session_state)


def _render_lifepilot_overview() -> None:
    """Render a compact read-only view of persisted monitoring and plan state."""
    st.header("LifePilot Overview")
    try:
        overview = build_lifepilot_overview(_monitoring_job_store())
    except Exception:
        st.warning("The overview is temporarily unavailable because saved data could not be read.")
        return

    metric_columns = st.columns(4)
    metric_columns[0].metric("Active monitoring jobs", overview.active_monitoring_jobs)
    metric_columns[1].metric(
        "Plans with pending replan suggestions", overview.plans_pending_replan
    )
    metric_columns[2].metric(
        "Tasks completed / total",
        f"{overview.tasks_completed} / {overview.tasks_total}",
    )
    metric_columns[3].metric(
        "Next scheduled monitoring check",
        _format_overview_time(overview.next_scheduled_check),
    )

    if not overview.jobs:
        st.info(
            "No active monitoring jobs yet. Confirm a route and opt in to persistent "
            "monitoring to see it here."
        )
    else:
        if not overview.has_saved_plans:
            st.info(
                "These active jobs do not have saved plan versions yet. Plan progress "
                "will appear here when a saved plan is available."
            )
        table_rows = []
        for job in overview.jobs:
            if job.latest_duration_minutes is None:
                route_estimate = "Not available"
            else:
                route_estimate = f"{job.latest_duration_minutes} min"
            change_parts = []
            if job.duration_change_minutes is not None:
                change_parts.append(f"{job.duration_change_minutes:+d} min")
            if job.duration_change_percent is not None:
                change_parts.append(f"{job.duration_change_percent:+.1f}%")
            if change_parts:
                route_estimate += " · change " + " (".join(change_parts)
                if len(change_parts) > 1:
                    route_estimate += ")"
            table_rows.append(
                {
                    "Goal or route": job.name,
                    "Status": job.status,
                    "Last check": _format_overview_time(job.last_checked_at),
                    "Result": job.last_check_result,
                    "Latest route estimate": route_estimate,
                    "Plan progress": (
                        f"{job.tasks_completed} / {job.tasks_total} tasks"
                        if job.tasks_total
                        else "No saved plan"
                    ),
                    "Replan": "Pending review" if job.pending_replan else "—",
                    "Next check": _format_overview_time(job.next_check_at),
                }
            )
        st.table(table_rows)

    st.markdown("[Go to detailed route monitoring ↓](#route-monitoring)")


@st.cache_data(ttl=60, show_spinner=False)
def _cached_chennai_ml_dashboard_summary() -> dict:
    return load_ml_traffic_dashboard_summary()


def _render_chennai_traffic_ml_experiment_legacy() -> None:
    """Show read-only model metadata and held-out metrics on Route Monitoring."""
    st.subheader("Chennai Traffic ML Experiment")
    result = _cached_chennai_ml_dashboard_summary()
    if not result.get("available") or not result.get("summary"):
        st.info(result.get("message") or "The Chennai traffic experiment is unavailable.")
        return

    summary = result["summary"]
    metrics = summary["metrics"]
    selected = metrics[summary["model_name"]]
    baseline = metrics["Persistence baseline"]
    collection_date = date.fromisoformat(summary["collection_date"]).strftime("%d %B %Y")

    metric_columns = st.columns(4)
    metric_columns[0].metric("Selected model", summary["model_name"])
    metric_columns[1].metric("Test MAE", f"{selected['mae_kmh']:.3f} km/h")
    metric_columns[2].metric("Test RMSE", f"{selected['rmse_kmh']:.3f} km/h")
    metric_columns[3].metric("Test R²", f"{selected['r2']:.3f}")

    st.write(
        f"**Dataset location:** {summary['location']}  ·  **Collected:** {collection_date}  ·  "
        f"**Source observations:** {summary['source_observations']:,}  ·  "
        f"**Valid examples:** {summary['valid_examples']:,}"
    )
    st.write(
        f"**Prediction horizon:** approximately {summary['prediction_horizon_seconds']:.1f} "
        "seconds after feature availability."
    )
    improvement = baseline["mae_kmh"] - selected["mae_kmh"]
    if improvement >= 0:
        st.write(
            f"On this held-out period, selected-model MAE is **{improvement:.3f} km/h lower** "
            f"than the persistence baseline ({baseline['mae_kmh']:.3f} km/h)."
        )
    else:
        st.write(
            f"On this held-out period, selected-model MAE is **{abs(improvement):.3f} km/h higher** "
            f"than the persistence baseline ({baseline['mae_kmh']:.3f} km/h)."
        )

    comparison_rows = []
    for model_name in ("Persistence baseline", "Linear Regression", "Random Forest"):
        model_metrics = metrics[model_name]
        comparison_rows.append(
            {
                "Model": model_name,
                "Test MAE (km/h)": round(model_metrics["mae_kmh"], 3),
                "Test RMSE (km/h)": round(model_metrics["rmse_kmh"], 3),
                "Test R²": round(model_metrics["r2"], 3),
            }
        )
    st.dataframe(comparison_rows, hide_index=True, use_container_width=True)
    st.caption(
        f"Study coverage: {summary['geographic_coverage']}  ·  "
        f"Source files: {', '.join(summary['source_files'])}"
    )
    st.warning(
        "Historical single-road-section research experiment from 13 February 2014. "
        "It is not a city-wide Chennai traffic model and does not predict route duration, "
        "TomTom traffic, appointments, or replanning."
    )
    st.caption(
        "No sample prediction is shown because LifePilot has no observed vehicle-state "
        "input stream for this experiment; no input values or predictions are fabricated."
    )


def _render_chennai_traffic_ml_experiment() -> None:
    """Show saved model evaluation and honest prediction availability."""
    st.subheader("Chennai Traffic ML Experiment")
    result = _cached_chennai_ml_dashboard_summary()
    summary = result.get("summary")
    if not summary:
        st.info(result.get("message") or "The Chennai traffic experiment is unavailable.")
        return

    metrics = summary["metrics"]
    selected = metrics[summary["model_name"]]
    collection_date = date.fromisoformat(summary["collection_date"]).strftime("%d %B %Y")
    st.markdown("### Model and held-out evaluation")
    columns = st.columns(5)
    columns[0].metric("Selected model", summary["model_name"])
    columns[1].metric("Model artifact", "Available" if result.get("model_available") else "Unavailable")
    columns[2].metric("Prediction availability", "Unavailable")
    columns[3].metric("Test MAE", f"{selected['mae_kmh']:.3f} km/h")
    columns[4].metric("Test RMSE", f"{selected['rmse_kmh']:.3f} km/h")
    st.metric("Held-out test R²", f"{selected['r2']:.3f}")

    st.markdown("### Dataset and experiment")
    st.write(
        f"**Dataset location:** {summary['location']} · **Collected:** {collection_date} · "
        f"**Source observations:** {summary['source_observations']:,} · "
        f"**Valid examples:** {summary['valid_examples']:,}"
    )
    st.write(f"**Source:** {summary['dataset_source']}.")
    st.write(f"**Coverage:** {summary['dataset_description']}.")
    st.write(f"**Target:** {summary['target_definition']}")
    st.write(
        f"**Prediction horizon:** approximately {summary['prediction_horizon_seconds']:.1f} "
        "seconds after feature availability."
    )
    st.write(
        f"**Chronological split:** {summary['split_method']}. Training: {summary['training_rows']:,} rows; "
        f"held-out test: {summary['test_rows']:,} rows ({summary['test_fraction_of_timeline']:.0%} "
        "of the distinct timestamp timeline)."
    )
    st.caption(
        f"Train target range: {summary['train_target_start']} to {summary['train_target_end']} · "
        f"Test boundary: {summary['test_start_boundary']} · "
        f"Test target range: {summary['test_target_start']} to {summary['test_target_end']}"
    )

    comparison_rows = []
    for model_name in ("Persistence baseline", "Linear Regression", "Random Forest"):
        model_metrics = metrics[model_name]
        comparison_rows.append({
            "Model": model_name,
            "Test MAE (km/h)": round(model_metrics["mae_kmh"], 3),
            "Test RMSE (km/h)": round(model_metrics["rmse_kmh"], 3),
            "Test R²": round(model_metrics["r2"], 3),
        })
    st.dataframe(comparison_rows, hide_index=True, use_container_width=True)
    st.caption(
        "All comparison rows use the same untouched chronological test set. The choice between "
        f"Linear Regression and Random Forest used an earlier validation window ({summary['selection_method']}); "
        f"cutoff {summary['validation_cutoff']}."
    )
    if summary.get("validation_metrics"):
        validation_rows = [{
            "Validation model": name,
            "Validation MAE (km/h)": round(values["mae_kmh"], 3),
            "Validation RMSE (km/h)": round(values["rmse_kmh"], 3),
            "Validation R²": round(values["r2"], 3),
        } for name, values in summary["validation_metrics"].items()]
        with st.expander("Model selection validation (not final test metrics)"):
            st.dataframe(validation_rows, hide_index=True, use_container_width=True)
    st.write(
        "**Model selection:** Linear Regression was selected on the inner chronological validation window, "
        "not on final test results. On this held-out slice it slightly outperformed Random Forest and "
        "both ML models outperformed the persistence baseline."
    )
    if not result.get("model_available"):
        st.warning(result.get("model_status_message", "Saved model artifact is unavailable."))

    st.markdown("### Prediction and risk visualization")
    st.info(summary["prediction_status_message"])
    st.caption(
        "Observed and predicted vehicle speed, prediction status, and ML risk findings are displayed only "
        "when a validated individual-vehicle record is supplied. No compatible live vehicle observations "
        "are connected, so no live prediction chart or value is shown. A persistence fallback, if supplied, "
        "is labeled separately and is not an ML prediction."
    )
    evidence = st.columns(4)
    evidence[0].markdown("**ML predictive evidence**")
    evidence[0].caption("Unavailable without compatible vehicle-level inputs.")
    evidence[1].markdown("**TomTom live traffic**")
    evidence[1].caption("Route estimate and provider traffic delay are separate from this model.")
    evidence[2].markdown("**Open-Meteo weather**")
    evidence[2].caption("Forecast risk is a separate source and is not an ML feature.")
    evidence[3].markdown("**Rule-based scheduling risks**")
    evidence[3].caption("Appointment feasibility uses the route estimate and configured buffer.")

    with st.expander("Model schema, attribution, and preprocessing"):
        st.write(", ".join(summary["feature_names"]))
        st.caption(summary["processing_caveat"])
        st.caption(f"Attribution: {summary['attribution']}")
        st.caption(f"Dataset terms: {summary['license']}")
    st.caption(
        f"Study coverage: {summary['geographic_coverage']} · Source files: {', '.join(summary['source_files'])}"
    )
    st.warning(
        "Historical single-road-section research experiment from 13 February 2014. This is not a city-wide Chennai traffic model. "
        "It does not predict route duration, traffic volume, congestion, appointments, or replanning. "
        "The held-out period is a later slice of this same session, not a different day, road, or season."
    )


def _save_task_completion(
    store, job_id: str, plan_version_id: str, task_id: str, widget_key: str
) -> None:
    store.set_task_completed(
        job_id,
        plan_version_id,
        task_id,
        bool(st.session_state.get(widget_key, False)),
    )


def _render_action_plan_progress(
    store, job_id: str, plan_version_id: str, plan, *, is_active: bool
) -> None:
    """Render task details and persist checkbox changes for this plan version."""
    task_items = plan_task_items(plan)
    completed = store.get_completed_task_ids(job_id, plan_version_id)
    summary = plan_progress_summary(plan, completed)
    if is_active:
        st.success("Active plan version")
    st.caption(
        f"Planned {plan.total_estimated_minutes} of {plan.available_minutes} available minutes."
    )
    st.markdown(
        f"**{summary.completed_count} of {summary.total_count} tasks completed**"
    )
    st.progress(summary.progress_fraction)
    st.caption(f"Remaining estimated time: {summary.remaining_minutes} min")
    st.caption(plan.time_explanation)
    for task_id, task, status in task_items:
        widget_key = task_completion_widget_key(job_id, plan_version_id, task_id)
        sync_task_checkbox_state(
            st.session_state, widget_key, task_id in completed
        )
        st.checkbox(
            f"{task.title} · {task.estimated_minutes} min · "
            f"{task.priority.title()} priority · {status}",
            key=widget_key,
            on_change=_save_task_completion,
            args=(store, job_id, plan_version_id, task_id, widget_key),
        )
    if plan.limitation:
        st.warning(plan.limitation)

    reset_requested_key = f"plan_reset_requested_{job_id}_{plan_version_id}"
    if st.button("Reset progress", key=f"plan_reset_{job_id}_{plan_version_id}"):
        st.session_state[reset_requested_key] = True
        st.rerun()
    if st.session_state.get(reset_requested_key):
        st.warning("Reset all completion checkboxes for this plan version?")
        confirm_column, cancel_column = st.columns(2)
        if confirm_column.button(
            "Confirm reset", key=f"plan_reset_confirm_{job_id}_{plan_version_id}"
        ):
            store.reset_plan_progress(job_id, plan_version_id)
            for task_id, _, _ in task_items:
                widget_key = (
                    task_completion_widget_key(job_id, plan_version_id, task_id)
                )
                st.session_state.pop(widget_key, None)
            st.session_state.pop(reset_requested_key, None)
            st.rerun()
        if cancel_column.button(
            "Keep progress", key=f"plan_reset_cancel_{job_id}_{plan_version_id}"
        ):
            st.session_state.pop(reset_requested_key, None)
            st.rerun()


def _plan_editor_value_key(editor_id: str, task_id: str, field: str) -> str:
    return f"plan_edit_{editor_id}_{task_id}_{field}"


def _capture_plan_editor_entries(editor_id: str, entries: list[dict]) -> list[dict]:
    """Collect current widget values before an add/remove-triggered rerun."""
    captured = []
    for entry in entries:
        current = dict(entry)
        for field in ("title", "estimated_minutes", "priority"):
            key = _plan_editor_value_key(editor_id, entry["task_id"], field)
            if key in st.session_state:
                current[field] = st.session_state[key]
        captured.append(current)
    return captured


def _render_editable_plan(
    base_plan: ActionPlan, editor_id: str
) -> PlanEditEvaluation:
    """Render a rerun-safe editor and return the exact validated draft plan."""
    entries_key = f"plan_edit_entries_{editor_id}"
    if entries_key not in st.session_state:
        st.session_state[entries_key] = initial_plan_editor_entries(base_plan)
    entries = [dict(entry) for entry in st.session_state[entries_key]]

    st.subheader("Review and edit tasks")
    st.caption(
        "Edit task details below. Your entries stay in this session as the app reruns. "
        "Tasks marked to continue later remain deferred."
    )
    remove_task_id = None
    for index, entry in enumerate(entries, start=1):
        task_id = entry["task_id"]
        title_key = _plan_editor_value_key(editor_id, task_id, "title")
        minutes_key = _plan_editor_value_key(editor_id, task_id, "estimated_minutes")
        priority_key = _plan_editor_value_key(editor_id, task_id, "priority")
        for key, field in (
            (title_key, "title"),
            (minutes_key, "estimated_minutes"),
            (priority_key, "priority"),
        ):
            if key not in st.session_state:
                st.session_state[key] = entry[field]
        with st.container(border=True):
            st.text_input(
                f"Task {index} title",
                max_chars=180,
                key=title_key,
            )
            duration_column, priority_column = st.columns(2)
            duration_column.number_input(
                "Estimated minutes",
                step=5,
                help="Enter a positive whole number from 1 to 480 minutes.",
                key=minutes_key,
            )
            priority_column.selectbox(
                "Priority",
                SUPPORTED_PRIORITIES,
                key=priority_key,
            )
            if entry.get("deferred", False):
                st.caption("Marked to continue later.")
            if entry.get("rationale"):
                st.caption(entry["rationale"])
            if st.button(
                "Remove task",
                key=f"plan_edit_{editor_id}_{task_id}_remove",
                disabled=len(entries) <= 1,
            ):
                remove_task_id = task_id

    if remove_task_id is not None:
        captured = _capture_plan_editor_entries(editor_id, entries)
        st.session_state[entries_key] = [
            entry for entry in captured if entry["task_id"] != remove_task_id
        ]
        st.rerun()

    if st.button(
        "Add custom task",
        key=f"plan_edit_{editor_id}_add",
        disabled=len(entries) >= MAX_PLAN_TASKS,
    ):
        captured = _capture_plan_editor_entries(editor_id, entries)
        captured.append(
            {
                "task_id": f"custom-{uuid.uuid4().hex[:12]}",
                "title": "New task",
                "estimated_minutes": 15,
                "priority": "medium",
                "rationale": "Added by the user.",
                "deferred": False,
            }
        )
        st.session_state[entries_key] = captured
        st.rerun()

    current_entries = _capture_plan_editor_entries(editor_id, entries)
    st.session_state[entries_key] = current_entries
    evaluation = evaluate_plan_edits(base_plan, current_entries)

    available_column, planned_column, remaining_column = st.columns(3)
    available_column.metric("Available time", f"{evaluation.available_minutes} min")
    planned_column.metric("Planned time", f"{evaluation.planned_minutes} min")
    remaining_column.metric("Remaining", f"{evaluation.remaining_minutes} min")
    if evaluation.exceeds_budget:
        st.warning(
            f"The plan exceeds available time by {-evaluation.remaining_minutes} minutes. "
            "Task durations have not been shortened. Reduce durations or remove tasks "
            "before saving."
        )
    if evaluation.errors:
        st.error("Please correct the task details: " + " ".join(evaluation.errors))
    if evaluation.plan is not None:
        st.caption(evaluation.plan.time_explanation)
        if evaluation.plan.limitation:
            st.info(evaluation.plan.limitation)
    return evaluation


@st.fragment(run_every=load_settings().monitoring_ui_refresh_seconds)
def _render_persistent_monitoring_jobs() -> None:
    """Render persisted active and paused jobs independently of session state."""
    st.header("Route monitoring", anchor="route-monitoring")
    st.caption(
        "The in-app scheduler checks due jobs every "
        f"{load_settings().monitoring_scheduler_interval_seconds} seconds while this "
        "Streamlit process is running. Active jobs are recovered from SQLite after a "
        "restart. UI refresh only reads persisted results. Desktop notifications are "
        "separately opt-in and require a signed-in Windows session."
    )
    database = default_monitoring_database_path()
    if not database.is_file():
        st.info("No active or paused persistent monitoring jobs are saved.")
        return

    try:
        store = _monitoring_job_store()
        jobs = [job for job in store.list_jobs(include_cancelled=False)
                if job.status in ("active", "paused")]
    except Exception:
        st.warning("Persistent monitoring storage is currently unavailable.")
        return

    if not jobs:
        st.info("No active or paused persistent monitoring jobs are saved.")
        return

    check_status_labels = {
        "suitable": "Suitable",
        "replan": "Review route",
        "unavailable": "Unavailable",
    }
    for job in jobs:
        with st.container(border=True):
            st.markdown(f"**Job status: {job.status.title()}**")
            if job.next_check_at is not None:
                st.caption(
                    "Next check: "
                    + job.next_check_at.astimezone().strftime("%Y-%m-%d %I:%M %p %Z")
                )
            last_status = check_status_labels.get(
                job.last_check_status, "Not checked yet"
            )
            st.caption(f"Last check status: {last_status}")
            if job.last_checked_at is not None:
                st.caption(
                    "Last check: "
                    + job.last_checked_at.astimezone().strftime(
                        "%Y-%m-%d %I:%M %p %Z"
                    )
                )
            st.info(_safe_job_result(job))
            if job.job_kind == "future_appointment":
                st.markdown("**Future appointment weather and departure assessment**")
                if job.latest_future_assessment is None:
                    st.caption("No successful future appointment refresh is available yet.")
                else:
                    assessment = job.latest_future_assessment
                    st.caption(
                        f"Weather risk: {assessment.weather_risk.upper()} · "
                        f"Estimated travel: {assessment.estimated_duration_minutes} min · "
                        "Recommended departure: "
                        + assessment.recommended_departure_at.astimezone(
                            ZoneInfo(job.request.timezone)
                        ).strftime("%d %b, %I:%M %p %Z")
                    )
                    st.write(assessment.recommendation)
            st.markdown("**Successful route duration comparison**")
            if job.previous_duration_minutes is None:
                st.caption("Previous successful duration: No prior comparison available.")
            else:
                st.caption(
                    f"Previous successful duration: {job.previous_duration_minutes} min"
                )
            if job.latest_duration_minutes is not None:
                st.caption(
                    f"Latest successful duration: {job.latest_duration_minutes} min"
                )
            else:
                st.caption("Latest successful duration: Not available yet.")
            if (
                job.duration_change_minutes is not None
                and job.duration_change_percent is not None
            ):
                st.caption(
                    f"Duration change: {job.duration_change_minutes:+d} min "
                    f"({job.duration_change_percent:+.1f}%)."
                )
                if job.significant_duration_increase:
                    st.warning(
                        "Significant route-duration increase detected "
                        f"(threshold: {job.thresholds.duration_increase_percent:.1f}%)."
                    )
                else:
                    st.caption(
                        "No significant route-duration increase detected "
                        f"(threshold: {job.thresholds.duration_increase_percent:.1f}%)."
                    )
            else:
                st.caption(
                    "A significant route-duration change will be assessed after "
                    "two successful estimates."
                )

            suggestions = store.list_replan_suggestions(job.job_id)
            pending_suggestions = [
                suggestion for suggestion in suggestions
                if suggestion.status == "pending"
            ]
            active_version = job.active_plan_version or "original"
            if job.original_plan is not None:
                st.markdown(
                    "**Active plan version:** "
                    + ("Original plan" if active_version == "original" else "Revised plan")
                )
                with st.expander(
                    "Original trip plan", expanded=active_version == "original"
                ):
                    _render_action_plan_progress(
                        store,
                        job.job_id,
                        "original",
                        job.original_plan,
                        is_active=active_version == "original",
                    )

            if pending_suggestions:
                suggestion = pending_suggestions[-1]
                st.warning(
                    "A successful route check increased the estimate by "
                    f"{suggestion.duration_change_minutes:+d} minutes "
                    f"({suggestion.duration_change_percent:+.1f}%). Review whether "
                    "your trip plan should change. Your original plan will remain saved."
                )
                review_column, dismiss_column = st.columns(2)
                replan_draft_key = f"replan_draft_{job.job_id}_{suggestion.suggestion_id}"
                if review_column.button(
                    "Review and update my plan",
                    key=f"review_replan_{suggestion.suggestion_id}",
                ) and replan_draft_key not in st.session_state:
                    if job.original_goal_understanding is None or job.original_plan is None:
                        st.error(
                            "This monitoring job has no saved original plan to revise."
                        )
                    else:
                        try:
                            revised_goal = with_route_estimate(
                                job.original_goal_understanding,
                                suggestion.latest_duration_minutes,
                            )
                            revised_plan = create_plan(
                                revised_goal,
                                time_available_minutes=job.original_plan.available_minutes,
                            )
                            st.session_state[replan_draft_key] = {
                                "plan": revised_plan.model_dump(mode="json"),
                                "editor_id": uuid.uuid4().hex[:12],
                            }
                        except ValueError as exc:
                            st.error(f"A safe revised plan could not be created: {exc}")

                replan_draft = st.session_state.get(replan_draft_key)
                if replan_draft is not None:
                    revised_base_plan = ActionPlan.model_validate(replan_draft["plan"])
                    st.markdown("**Review the revised tasks before accepting**")
                    revised_evaluation = _render_editable_plan(
                        revised_base_plan, replan_draft["editor_id"]
                    )
                    revised_plan = revised_evaluation.plan
                    if st.button(
                        "Accept and save revised plan",
                        key=f"accept_replan_{suggestion.suggestion_id}",
                        disabled=revised_plan is None,
                    ):
                        if store.accept_replan_suggestion(
                            job.job_id,
                            suggestion.suggestion_id,
                            revised_plan,
                        ):
                            st.session_state.pop(replan_draft_key, None)
                            st.rerun()
                        st.warning("The suggestion is no longer available to accept.")
                if dismiss_column.button(
                    "Dismiss this suggestion",
                    key=f"dismiss_replan_{suggestion.suggestion_id}",
                ):
                    if store.dismiss_replan_suggestion(
                        job.job_id, suggestion.suggestion_id
                    ):
                        st.rerun()
                    st.warning("The suggestion could not be dismissed.")

            accepted_suggestions = [
                suggestion for suggestion in suggestions
                if suggestion.status == "accepted" and suggestion.revised_plan is not None
            ]
            for suggestion in accepted_suggestions:
                created = suggestion.revised_plan_created_at
                created_label = (
                    created.astimezone().strftime("%Y-%m-%d %I:%M %p %Z")
                    if created is not None else "time unavailable"
                )
                with st.expander(
                    f"Revised plan · {created_label}",
                    expanded=active_version == suggestion.suggestion_id,
                ):
                    if job.original_plan is not None:
                        st.markdown("**What changed**")
                        for change in compare_action_plans(
                            job.original_plan, suggestion.revised_plan
                        ):
                            st.markdown(f"- {change}")
                    st.markdown("**Revised plan**")
                    _render_action_plan_progress(
                        store,
                        job.job_id,
                        suggestion.suggestion_id,
                        suggestion.revised_plan,
                        is_active=active_version == suggestion.suggestion_id,
                    )

            dismissed_count = sum(
                suggestion.status == "dismissed" for suggestion in suggestions
            )
            if dismissed_count:
                st.caption(
                    f"{dismissed_count} route-change suggestion(s) dismissed. "
                    "A dismissed suggestion will not return unless a successful check "
                    "first clears the increase condition."
                )

            notification_preference = st.checkbox(
                "Enable Windows desktop notifications for significant route changes.",
                value=job.notifications_enabled,
                key=f"monitoring_notifications_{job.job_id}",
            )
            if st.button(
                "Save notification preference",
                key=f"save_monitoring_notifications_{job.job_id}",
                disabled=(notification_preference == job.notifications_enabled),
            ):
                if store.set_notifications_enabled(job.job_id, notification_preference):
                    st.rerun()
                st.warning("The notification preference could not be saved.")

            if job.job_kind == "future_appointment":
                control_column, cancel_column, complete_column = st.columns(3)
            else:
                control_column, cancel_column = st.columns(2)
                complete_column = None
            if job.status == "active":
                if control_column.button(
                    "Pause monitoring job", key=f"pause_monitoring_{job.job_id}"
                ):
                    if store.pause_job(job.job_id):
                        st.rerun()
                    st.warning("The monitoring job could not be paused.")
            else:
                if control_column.button(
                    "Resume monitoring job", key=f"resume_monitoring_{job.job_id}"
                ):
                    if store.resume_job(job.job_id):
                        st.rerun()
                    st.warning("The monitoring job could not be resumed.")
            if cancel_column.button(
                "Cancel monitoring job", key=f"cancel_monitoring_{job.job_id}"
            ):
                if store.cancel_job(job.job_id):
                    st.rerun()
                st.warning("The monitoring job could not be cancelled.")
            if complete_column is not None and complete_column.button(
                "Mark appointment complete",
                key=f"complete_appointment_{job.job_id}",
            ):
                if store.mark_job_completed(job.job_id):
                    st.rerun()
                st.warning("The appointment monitoring job could not be completed.")


st.set_page_config(page_title="LifePilot", page_icon="🧭", layout="wide")
st.markdown(
    """
    <style>
    :root {
        --lp-page: #F5F8FC;
        --lp-card: #FFFFFF;
        --lp-primary: #2563EB;
        --lp-accent: #0D9488;
        --lp-text: #25364A;
        --lp-muted: #64748B;
        --lp-border: #E2E8F0;
        --lp-success: #16A34A;
        --lp-warning: #D97706;
        --lp-error: #DC2626;
        --lp-shadow: 0 2px 8px rgba(37, 54, 74, .06);
    }
    html, body, .stApp, [data-testid="stAppViewContainer"] {
        background: var(--lp-page);
        color: var(--lp-text);
    }
    [data-testid="stHeader"] {
        background: rgba(245, 248, 252, .96);
    }
    [data-testid="stMain"] {
        color: var(--lp-text);
    }
    [data-testid="stMainBlockContainer"] {
        width: 100%;
        max-width: none !important;
        min-width: 0;
        box-sizing: border-box;
        padding-left: clamp(1rem, 2vw, 2rem);
        padding-right: clamp(1rem, 2vw, 2rem);
        padding-top: clamp(1rem, 2vw, 1.75rem);
        padding-bottom: 2rem;
    }
    [data-testid="stSidebar"] {
        background: var(--lp-card);
        border-right: 1px solid var(--lp-border);
    }
    [data-testid="stSidebarContent"] {
        padding: 1.1rem .85rem;
    }
    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"],
    [data-testid="stSidebar"] label,
    [data-testid="stSidebar"] p {
        color: var(--lp-text);
    }
    h1, h2, h3, h4, h5, h6 {
        color: var(--lp-text);
        letter-spacing: -.02em;
        line-height: 1.25;
    }
    [data-testid="stCaptionContainer"], small, .stCaption {
        color: var(--lp-muted);
    }
    [data-testid="stMarkdownContainer"] a {
        color: var(--lp-primary);
    }
    [data-testid="stHorizontalBlock"] {
        gap: clamp(.75rem, 1.4vw, 1.5rem);
    }
    [data-testid="stVerticalBlockBorderWrapper"],
    [data-testid="stMetric"] {
        background: var(--lp-card);
        border: 1px solid var(--lp-border);
        border-radius: 12px;
        box-shadow: var(--lp-shadow);
    }
    [data-testid="stVerticalBlockBorderWrapper"] {
        padding: .85rem 1rem;
    }
    [data-testid="stMetric"] {
        padding: .85rem 1rem;
    }
    [data-testid="stMetricLabel"], [data-testid="stMetricDelta"] {
        color: var(--lp-muted);
    }
    [data-testid="stMetricValue"] {
        color: var(--lp-text);
        font-weight: 650;
    }
    [data-testid="stForm"] {
        background: var(--lp-card);
        border: 1px solid var(--lp-border);
        border-radius: 12px;
        padding: 1rem;
        box-shadow: var(--lp-shadow);
    }
    [data-testid="stExpander"] {
        background: var(--lp-card);
        border: 1px solid var(--lp-border);
        border-radius: 10px;
        overflow: hidden;
    }
    [data-testid="stExpander"] summary {
        color: var(--lp-text);
    }
    [data-testid="stTabs"] [role="tablist"] {
        gap: .35rem;
        border-bottom: 1px solid var(--lp-border);
    }
    [data-testid="stTabs"] button[role="tab"] {
        color: var(--lp-muted);
        border-radius: 8px 8px 0 0;
    }
    [data-testid="stTabs"] button[role="tab"][aria-selected="true"] {
        color: var(--lp-primary);
        border-bottom-color: var(--lp-primary);
    }
    button[kind="primary"], [data-testid="stBaseButton-primary"] {
        background: var(--lp-primary);
        border-color: var(--lp-primary);
        color: #FFFFFF;
        border-radius: 8px;
        font-weight: 600;
    }
    button[kind="secondary"], [data-testid="stBaseButton-secondary"] {
        background: #FFFFFF;
        border: 1px solid var(--lp-border);
        color: var(--lp-text);
        border-radius: 8px;
        font-weight: 550;
    }
    button[kind="primary"]:hover, [data-testid="stBaseButton-primary"]:hover {
        background: #1D4ED8;
        border-color: #1D4ED8;
        color: #FFFFFF;
    }
    button[kind="secondary"]:hover, [data-testid="stBaseButton-secondary"]:hover {
        border-color: var(--lp-primary);
        color: var(--lp-primary);
    }
    [data-baseweb="input"] > div,
    [data-baseweb="textarea"] > div,
    [data-baseweb="select"] > div,
    [data-testid="stDateInput"] input,
    [data-testid="stTimeInput"] input {
        background: #FFFFFF;
        border-color: var(--lp-border);
        border-radius: 8px;
        color: var(--lp-text);
    }
    [data-baseweb="input"] input,
    [data-baseweb="textarea"] textarea,
    [data-baseweb="select"] input {
        color: var(--lp-text);
    }
    [data-baseweb="input"] > div:focus-within,
    [data-baseweb="textarea"] > div:focus-within,
    [data-baseweb="select"] > div:focus-within {
        border-color: var(--lp-primary);
        box-shadow: 0 0 0 1px var(--lp-primary);
    }
    [data-testid="stDataFrame"], [data-testid="stTable"] {
        width: 100%;
        background: var(--lp-card);
        border: 1px solid var(--lp-border);
        border-radius: 10px;
        overflow: hidden;
    }
    [data-testid="stCodeBlock"] pre {
        background: #F8FAFC;
        border: 1px solid var(--lp-border);
        border-radius: 8px;
        color: var(--lp-text);
    }
    [data-testid="stAlert"] {
        border-radius: 10px;
        border: 1px solid var(--lp-border);
    }
    [data-testid="stProgress"] > div > div {
        background: var(--lp-primary);
    }
    [data-testid="stHorizontalBlock"] {
        min-width: 0;
    }
    @media (max-width: 760px) {
        [data-testid="stHorizontalBlock"] { flex-wrap: wrap; }
        [data-testid="column"] {
            flex: 1 1 18rem !important;
            min-width: min(100%, 18rem);
        }
    }
    @media (max-width: 520px) {
        [data-testid="column"] { flex-basis: 100% !important; }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

with st.sidebar:
    selected_page = st.radio(
        "Navigate",
        PAGE_CHOICES,
        key="lifepilot_navigation_page",
        on_change=_stash_workspace_widget_state,
    )
restore_workspace_state(st.session_state)

# One cached resource starts one scheduler thread per Streamlit process. It performs
# due checks in the background; the UI fragment remains read-only polling.
_in_app_monitoring_scheduler()

st.title("🧭 LifePilot")
st.caption("AI-Driven Real-Time Decision Support and Adaptive Planning System")
st.info(
    "Demo planning uses deterministic local logic. Confirmed routes use TomTom when "
    "configured; destination weather is an on-demand Open-Meteo forecast. The historical "
    "Chennai speed experiment is shown separately and is not used for route estimates."
)

# The dashboard summary is kept on the Route Monitoring page.
if page_has_section(selected_page, "landing"):
    st.header("Plan your day with LifePilot")
    st.write(
        "Choose a workspace from the sidebar. Create a plan with AI, manage saved "
        "goals and schedules, or review confirmed travel routes and monitoring jobs."
    )
    card_columns = st.columns(3)
    card_columns[0].subheader("Plan with AI")
    card_columns[0].caption("Turn a goal into an editable, time-aware plan.")
    card_columns[1].subheader("My Plans")
    card_columns[1].caption("Track tasks, priorities, dates, and shared capacity.")
    card_columns[2].subheader("Route Monitoring")
    card_columns[2].caption("Create and manage confirmed travel plans and checks.")
    st.stop()

if page_has_section(selected_page, "personal_goals"):
    _render_saved_goals()
    st.stop()

# Persistent jobs are read only while Route Monitoring is open. The scheduler
# remains a process-level cached resource and is not tied to page rendering.
if page_has_section(selected_page, "route_overview"):
    # Keep the read-only summary beside the route controls; the cached scheduler
    # continues independently of which page is currently displayed.
    _render_lifepilot_overview()
    _render_chennai_traffic_ml_experiment()
    _render_persistent_monitoring_jobs()
    _render_whatsapp_alert_settings()
    _render_whatsapp_test_alerts()

with st.sidebar:
    st.subheader("Run mode")
    run_mode = st.selectbox(
        "Goal understanding",
        ["Demo mode", "Ollama (local Qwen3)"],
        key="lifepilot_run_mode",
    )
    if run_mode == "Demo mode":
        st.caption("Uses deterministic local rules. No model or API credentials required.")
    else:
        st.caption("Uses the configured local Ollama model. No cloud API credentials are sent.")

if selected_page == PAGE_ROUTE_MONITORING:
    st.header("Plan a route")
else:
    st.header("What would you like to accomplish?")
goal_text = st.text_area(
    "Describe a goal",
    placeholder=(
        "For example: Find a route to the airport by 7 PM"
        if selected_page == PAGE_ROUTE_MONITORING
        else "For example: Prepare for my statistics exam next week"
    ),
    height=110,
    key=(
        "route_monitor_goal_input"
        if selected_page == PAGE_ROUTE_MONITORING
        else "plan_with_ai_goal_input"
    ),
)
time_available = st.slider(
    "Available time today (minutes)",
    15,
    480,
    120,
    step=15,
    key=(
        "route_monitor_available_minutes"
        if selected_page == PAGE_ROUTE_MONITORING
        else "plan_with_ai_available_minutes"
    ),
)
plan_context_id = hashlib.sha256(
    f"{run_mode}\0{goal_text.strip()}\0{time_available}".encode("utf-8")
).hexdigest()[:16]
generated_plan_state_key = f"generated_plan_{plan_context_id}"

travel_intent = parse_travel_intent(goal_text)
appointment_intent = parse_future_appointment(goal_text)
route_form_requested = travel_intent.is_navigation_goal or appointment_intent.detected
if travel_intent.is_ambiguous:
    st.info(
        "This could mean an activity or a route request. Describe it as an activity, "
        "or say ‘plan a route to …’ if you need directions."
    )
travel_origin = ""
travel_destination = ""
travel_time_text = ""
travel_time_kind = None
travel_transport_mode = "unspecified"
travel_resolution_key = None
travel_resolution = None
origin_candidates = []
destination_candidates = []
selected_origin_index = None
selected_destination_index = None
locations_confirmed = False
origin_confirmed = False
map_destination_confirmed = False
destination_method = "TomTom text search"
destination_map_point = None
destination_map_state_key = None
destination_method_key = None
route_monitor_key = None
monitor_request = None
monitor_origin_candidate = None
monitor_destination_candidate = None
current_location_mode = False
current_location_event = None
current_location_state_key = None
current_location_candidate = None
plan_clicked = False
if selected_page == PAGE_ROUTE_MONITORING and route_form_requested:
    # Version widget keys to discard destination values saved by the old parser.
    travel_key = "v2_" + hashlib.sha256(goal_text.encode("utf-8")).hexdigest()[:12]
    st.subheader("Travel details")
    st.caption("Category: Travel")
    starting_location_method = st.radio(
        "How would you like to set your starting location?",
        ["Use my current location", "Enter location manually"],
        index=1,
        key=f"travel_origin_method_{travel_key}",
    )
    current_location_mode = starting_location_method == "Use my current location"
    current_location_state_key = f"travel_current_location_{travel_key}"
    if current_location_mode:
        travel_origin = "Current location"
        saved_coordinates = st.session_state.get(current_location_state_key)
        if saved_coordinates:
            try:
                current_location_candidate = location_from_coordinates(
                    UserCoordinates.model_validate(saved_coordinates)
                )
            except (TypeError, ValueError):
                st.session_state.pop(current_location_state_key, None)
                st.warning(
                    "The saved current location is invalid. Detect your location again "
                    "before requesting a route."
                )
    else:
        travel_origin = st.text_input(
            "Where are you starting from?",
            value=travel_intent.origin or "",
            placeholder="Enter your starting location",
            key=f"travel_origin_{travel_key}",
        )
    travel_destination = st.text_input(
        "Destination",
        value=travel_intent.destination or appointment_intent.destination or "",
        placeholder="Enter your destination",
        key=f"travel_destination_{travel_key}",
    )
    parsed_initial_time = travel_intent.requested_time or appointment_intent.requested_time
    initial_time = (
        parsed_initial_time.strftime("%I:%M %p").lstrip("0")
        if parsed_initial_time
        else ""
    )
    travel_time_text = st.text_input(
        "Appointment arrival time" if appointment_intent.detected else "Arrival or departure time",
        value=initial_time,
        placeholder="For example, 3:00 PM",
        key=f"travel_time_{travel_key}",
    )
    initial_date = travel_intent.requested_date or appointment_intent.requested_date
    if initial_date is None and not appointment_intent.detected:
        initial_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    travel_date = st.date_input(
        "Appointment date" if appointment_intent.detected else "Travel date",
        value=initial_date,
        key=f"travel_date_{travel_key}",
    )
    time_kind_options = ["Arrival time"] if appointment_intent.detected else ["Arrival time", "Departure time"]
    if appointment_intent.detected:
        st.caption("An appointment time is treated as the required arrival time.")
        selected_time_kind = time_kind_options[0]
    elif travel_intent.time_kind:
        time_kind_index = 0 if travel_intent.time_kind == "arrival" else 1
        selected_time_kind = st.selectbox(
            "Does this time mean arrival or departure?",
            time_kind_options,
            index=time_kind_index,
            key=f"travel_time_kind_{travel_key}",
        )
    else:
        time_kind_options.insert(0, "Choose arrival or departure")
        selected_time_kind = st.selectbox(
            "Does this time mean arrival or departure?",
            time_kind_options,
            key=f"travel_time_kind_{travel_key}",
        )
    if selected_time_kind == "Arrival time":
        travel_time_kind = "arrival"
    elif selected_time_kind == "Departure time":
        travel_time_kind = "departure"

    mode_labels = {
        "Not specified": "unspecified",
        "Driving": "driving",
        "Public transit": "public_transit",
        "Walking": "walking",
        "Cycling": "cycling",
    }
    selected_mode = st.selectbox(
        "Transport mode (optional)",
        list(mode_labels),
        key=f"travel_transport_mode_{travel_key}",
    )
    travel_transport_mode = mode_labels[selected_mode]
    if current_location_mode:
        location_fingerprint = (
            f"coordinates:{current_location_candidate.latitude!r},"
            f"{current_location_candidate.longitude!r}"
            if current_location_candidate
            else "coordinates:not-yet-submitted"
        )
    else:
        location_fingerprint = f"address:{travel_origin.strip().casefold()}"
    address_fingerprint = hashlib.sha256(
        f"{location_fingerprint}\0{travel_destination.strip().casefold()}".encode("utf-8")
    ).hexdigest()[:12]
    # Version the candidate cache for place-name and locality confirmation flags.
    travel_resolution_key = f"travel_resolution_v3_{address_fingerprint}"
    travel_resolution = st.session_state.get(travel_resolution_key)
    destination_map_fingerprint = hashlib.sha256(
        f"{travel_key}\0{travel_destination.strip().casefold()}".encode("utf-8")
    ).hexdigest()[:12]
    destination_map_state_key = f"travel_destination_map_point_{destination_map_fingerprint}"
    destination_method_key = f"travel_destination_method_{travel_key}"
    destination_map_point = st.session_state.get(destination_map_state_key)
    if destination_map_point is not None:
        try:
            destination_map_point = UserCoordinates.model_validate(
                destination_map_point
            ).model_dump()
            st.session_state[destination_map_state_key] = destination_map_point
        except (TypeError, ValueError):
            destination_map_point = None
            st.session_state.pop(destination_map_state_key, None)

    with st.expander(
        "Choose destination on a map (fallback)",
        expanded=destination_map_point is not None or travel_resolution is None,
    ):
        st.caption(
            "Pan and zoom the map, then click the intended destination. Map tiles "
            "are provided by OpenStreetMap; this is a point selection, not an address lookup."
        )
        map_control = render_destination_map_picker(
            selected_point=destination_map_point,
            key=f"travel_destination_map_{destination_map_fingerprint}",
        )
        clicked_point = map_control.destination_point
        if clicked_point is not None:
            try:
                destination_map_point = UserCoordinates.model_validate(
                    clicked_point
                ).model_dump()
                st.session_state[destination_map_state_key] = destination_map_point
                # Set before the radio widget is instantiated below.
                st.session_state[destination_method_key] = "Select on map"
                st.rerun()
            except (TypeError, ValueError):
                st.error("The map returned invalid coordinates. Select the point again.")
        if destination_map_point is not None:
            st.markdown(
                "**Selected destination point:** "
                f"{destination_map_point['latitude']:.6f}, "
                f"{destination_map_point['longitude']:.6f}"
            )
            if st.button(
                "Clear selected destination point",
                key=f"clear_destination_map_{destination_map_fingerprint}",
            ):
                st.session_state.pop(destination_map_state_key, None)
                st.session_state[destination_method_key] = "TomTom text search"
                st.rerun()

    if destination_method_key not in st.session_state:
        st.session_state[destination_method_key] = (
            "Select on map" if destination_map_point is not None else "TomTom text search"
        )
    destination_method = st.radio(
        "How would you like to set your destination?",
        ["TomTom text search", "Select on map"],
        horizontal=True,
        key=destination_method_key,
    )
    if destination_method == "Select on map" and destination_map_point is not None:
        map_coordinate_fingerprint = hashlib.sha256(
            f"{destination_map_point['latitude']},{destination_map_point['longitude']}".encode()
        ).hexdigest()[:12]
        map_destination_confirmed = st.checkbox(
            "I confirm this map point is the intended destination.",
            key=f"confirm_destination_map_{destination_map_fingerprint}_{map_coordinate_fingerprint}",
        )

    if travel_resolution:
        origin_candidates = [
            GeocodedLocation.model_validate(item)
            for item in travel_resolution["origin_candidates"]
        ]
        destination_candidates = [
            GeocodedLocation.model_validate(item)
            for item in travel_resolution["destination_candidates"]
        ]
        st.subheader("Confirm locations")
        st.caption(
            "Review the resolved locations. LifePilot will calculate a route only after "
            "you confirm them."
        )
        if current_location_mode:
            st.markdown(f"**Starting location from your device:** {current_location_candidate.display_label}")
        else:
            selected_origin_index = st.selectbox(
                "Resolved starting location",
                options=list(range(len(origin_candidates))),
                format_func=lambda index: origin_candidates[index].display_label,
                key=f"travel_origin_match_v2_{address_fingerprint}",
            )
        if destination_method == "TomTom text search":
            selected_destination_index = st.selectbox(
            "Resolved destination",
            options=list(range(len(destination_candidates))),
            format_func=lambda index: (
                destination_candidates[index].display_label
                + (
                    " · place name mismatch"
                    if destination_candidates[index].name_match is False
                    else ""
                )
                + (
                    " · locality mismatch: "
                    + ", ".join(destination_candidates[index].unmatched_localities)
                    if destination_candidates[index].locality_match is False
                    else ""
                )
            ),
            key=f"travel_destination_match_v3_{address_fingerprint}",
            )
            selected_destination_candidate = destination_candidates[
                selected_destination_index
            ]
            destination_matches_request = (
                selected_destination_candidate.name_match is not False
                and selected_destination_candidate.locality_match is not False
            )
            if not destination_matches_request:
                mismatch_details = []
                if selected_destination_candidate.name_match is False:
                    mismatch_details.append("the requested place name")
                if selected_destination_candidate.locality_match is False:
                    mismatch_details.append(", ".join(selected_destination_candidate.unmatched_localities))
                st.warning(
                    "TomTom could not verify this destination as entered: this candidate "
                    "does not match " + " and ".join(mismatch_details) + ". It cannot be routed. "
                    "Edit the destination query, enter a fuller address, "
                    "or provide a destination map pin/coordinates."
                )
            locations_confirmed = st.checkbox(
                (
                    "I confirm this is my intended starting location and destination."
                    if current_location_mode
                    else "I confirm these are the intended starting location and destination."
                ),
                key=(
                    f"travel_locations_confirmed_v3_{address_fingerprint}_"
                    f"{selected_origin_index}_{selected_destination_index}"
                ),
                disabled=not destination_matches_request,
            )
        elif not current_location_mode and origin_candidates:
            origin_confirmed = st.checkbox(
                "I confirm this is the intended starting location.",
                key=f"travel_map_origin_confirmed_{address_fingerprint}_{selected_origin_index}",
            )

    if current_location_mode:
        monitor_origin_candidate = current_location_candidate
        monitor_origin_confirmed = current_location_candidate is not None
    elif origin_candidates and selected_origin_index is not None:
        monitor_origin_candidate = origin_candidates[selected_origin_index]
        monitor_origin_confirmed = (
            origin_confirmed
            if destination_method == "Select on map"
            else locations_confirmed
        )
    else:
        monitor_origin_confirmed = False

    if destination_method == "Select on map":
        if destination_map_point is not None:
            monitor_destination_candidate = location_from_map_coordinates(
                destination_map_point, confirmed=True
            )
        monitor_destination_confirmed = map_destination_confirmed
    elif destination_candidates and selected_destination_index is not None:
        monitor_destination_candidate = destination_candidates[
            selected_destination_index
        ]
        monitor_destination_confirmed = locations_confirmed and (
            monitor_destination_candidate.name_match is not False
            and monitor_destination_candidate.locality_match is not False
        )
    else:
        monitor_destination_confirmed = False

    monitor_missing = missing_travel_details(
        origin=travel_origin,
        destination=travel_destination,
        requested_time=parse_time(travel_time_text),
        time_kind=travel_time_kind,
    )
    if (
        not monitor_missing
        and monitor_origin_candidate is not None
        and monitor_destination_candidate is not None
        and monitor_origin_confirmed
        and monitor_destination_confirmed
    ):
        monitor_request = TravelRouteRequest(
            origin=travel_origin,
            destination=travel_destination,
            requested_time=parse_time(travel_time_text),
            requested_date=travel_date,
            time_kind=travel_time_kind,
            transport_mode=travel_transport_mode,
        )
        route_monitor_key = route_monitor_state_key(
            monitor_request,
            monitor_origin_candidate,
            monitor_destination_candidate,
        )
    st.caption(
            "The requested date and time are interpreted in your computer's local timezone. "
        "Route durations are estimates; future traffic is not guaranteed."
    )
    if current_location_mode:
        current_location_missing = missing_travel_details(
            origin="Current location",
            destination=travel_destination,
            requested_time=parse_time(travel_time_text),
            time_kind=travel_time_kind,
        )
        current_location_control = render_current_location_picker(
            route_enabled=not current_location_missing,
            key=f"travel_current_location_picker_{travel_key}",
        )
        current_location_event = current_location_control.route_request
        plan_clicked = current_location_event is not None
    else:
        plan_clicked = st.button("Create my plan", type="primary")
else:
    if selected_page == PAGE_PLAN:
        if travel_intent.is_navigation_goal:
            st.info(
                "This is a route request. Open Route Monitoring to enter locations "
                "and request a route."
            )
        plan_clicked = st.button(
            "Create my plan",
            type="primary",
            disabled=travel_intent.is_navigation_goal,
        )
    else:
        if goal_text.strip() and not route_form_requested:
            st.info("Enter a clear route request to open the travel planning form.")
        plan_clicked = False

if plan_clicked:
    if not goal_text.strip():
        st.warning("Enter a goal to create a plan.")
    elif selected_page == PAGE_ROUTE_MONITORING and route_form_requested:
        coordinates = None
        if current_location_mode:
            travel_origin = "Current location"
            try:
                coordinates = UserCoordinates.model_validate(current_location_event)
            except (TypeError, ValueError):
                st.warning(
                    "Current location coordinates are missing or invalid. Detect and "
                    "confirm your location again before requesting a route."
                )
                st.stop()
        requested_time = parse_time(travel_time_text)
        missing = missing_travel_details(
            origin=travel_origin,
            destination=travel_destination,
            requested_time=requested_time,
            time_kind=travel_time_kind,
        )
        if missing:
            st.warning("Please provide: " + ", ".join(missing) + ".")
            st.stop()
        if appointment_intent.detected and travel_date is None:
            st.warning("Please choose the appointment date. No date was found in the goal text.")
            st.stop()

        route_request = TravelRouteRequest(
            origin=travel_origin,
            destination=travel_destination,
            requested_time=requested_time,
            requested_date=travel_date,
            time_kind=travel_time_kind,
            transport_mode=travel_transport_mode,
        )
        routing_provider = get_routing_provider()
        if routing_provider is None:
            st.info(
                "TomTom routing is not configured. Add TOMTOM_API_KEY to the project "
                "root .env file and submit the travel request again. No route has been estimated."
            )
            st.stop()

        try:
            use_map_destination = destination_method == "Select on map"
            if use_map_destination:
                try:
                    destination_candidate = location_from_map_coordinates(
                        destination_map_point,
                        confirmed=map_destination_confirmed,
                    )
                except ValueError as exc:
                    st.warning(str(exc))
                    st.stop()

            if current_location_mode:
                origin_candidate = location_from_coordinates(coordinates)
                st.session_state[current_location_state_key] = coordinates.model_dump()
                if not use_map_destination:
                    coordinate_key = (
                        f"coordinates:{coordinates.latitude!r},{coordinates.longitude!r}"
                    )
                    address_fingerprint = hashlib.sha256(
                        f"{coordinate_key}\0{travel_destination.strip().casefold()}".encode("utf-8")
                    ).hexdigest()[:12]
                    travel_resolution_key = f"travel_resolution_v3_{address_fingerprint}"
                    travel_resolution = st.session_state.get(travel_resolution_key)
                    if travel_resolution is None:
                        # Retain the explicitly confirmed GPS origin if destination
                        # text geocoding fails and the user needs to retry.
                        destination_candidates = routing_provider.resolve_destination(
                            route_request
                        )
                        st.session_state[travel_resolution_key] = {
                            "origin_candidates": [origin_candidate.model_dump()],
                            "destination_candidates": [
                                item.model_dump() for item in destination_candidates
                            ],
                        }
                        st.rerun()
                    if not locations_confirmed:
                        st.warning(
                            "Review and confirm the resolved destination above before "
                            "LifePilot requests a route."
                        )
                        st.stop()
                    if selected_destination_index is None:
                        st.warning("Select a resolved destination before requesting a route.")
                        st.stop()
                    destination_candidate = GeocodedLocation.model_validate(
                        travel_resolution["destination_candidates"][
                            selected_destination_index
                        ]
                    )
                    if (
                        destination_candidate.name_match is False
                        or destination_candidate.locality_match is False
                    ):
                        st.error(
                            "The selected destination does not match the requested place "
                            "or locality. Choose a verified candidate or edit the "
                            "destination; no route was requested."
                        )
                        st.stop()
            elif use_map_destination:
                if travel_resolution is None:
                    # Resolve only the manual origin; never geocode the chosen map point.
                    origin_candidates = routing_provider.resolve_origin(route_request)
                    st.session_state[travel_resolution_key] = {
                        "origin_candidates": [item.model_dump() for item in origin_candidates],
                        "destination_candidates": [],
                    }
                    st.rerun()
                if not origin_confirmed:
                    st.warning(
                        "Review and confirm the resolved starting location above "
                        "before LifePilot requests a route."
                    )
                    st.stop()
                origin_candidate = GeocodedLocation.model_validate(
                    travel_resolution["origin_candidates"][selected_origin_index]
                )
            else:
                if travel_resolution is None:
                    origin_candidates, destination_candidates = (
                        routing_provider.resolve_locations(route_request)
                    )
                    st.session_state[travel_resolution_key] = {
                        "origin_candidates": [item.model_dump() for item in origin_candidates],
                        "destination_candidates": [
                            item.model_dump() for item in destination_candidates
                        ],
                    }
                    st.rerun()
                if not locations_confirmed:
                    st.warning(
                        "Review and confirm the resolved starting location and destination "
                        "above before LifePilot requests a route."
                    )
                    st.stop()
                origin_candidate = GeocodedLocation.model_validate(
                    travel_resolution["origin_candidates"][selected_origin_index]
                )
                destination_candidate = GeocodedLocation.model_validate(
                    travel_resolution["destination_candidates"][selected_destination_index]
                )
                if (
                    destination_candidate.name_match is False
                    or destination_candidate.locality_match is False
                ):
                    mismatch_details = []
                    if destination_candidate.name_match is False:
                        mismatch_details.append("the requested place name")
                    if destination_candidate.locality_match is False:
                        mismatch_details.extend(destination_candidate.unmatched_localities)
                    st.error(
                        "The selected destination does not match "
                        f"{', '.join(mismatch_details)}. Enter a fuller address or provide a "
                        "destination map pin/coordinates. No route was requested."
                    )
                    st.stop()
            recommendation = routing_provider.get_route(
                route_request,
                origin=origin_candidate,
                destination=destination_candidate,
            )
            future_assessment = None
            future_analysis_error = None
            if appointment_intent.detected:
                settings = load_settings()
                try:
                    recommendation, future_assessment = FutureTravelService(
                        safety_buffer_minutes=(
                            settings.future_travel_safety_buffer_minutes
                        ),
                        rain_risk_percent=settings.future_travel_rain_risk_percent,
                        wind_risk_kmh=settings.future_travel_wind_risk_kmh,
                        visibility_risk_meters=(
                            settings.future_travel_visibility_risk_meters
                        ),
                        high_rain_risk_percent=(
                            settings.future_travel_high_rain_risk_percent
                        ),
                        precipitation_risk_mm=(
                            settings.future_travel_precipitation_risk_mm
                        ),
                        high_precipitation_risk_mm=(
                            settings.future_travel_high_precipitation_risk_mm
                        ),
                    ).analyze(
                        route_request,
                        origin=origin_candidate,
                        destination=destination_candidate,
                        routing_provider=routing_provider,
                        initial_route=recommendation,
                    )
                except FutureTravelAssessmentError as exc:
                    # Preserve the valid initial route and explain which analysis
                    # could not be completed; do not infer a departure or weather risk.
                    future_analysis_error = exc.user_message
            route_monitor_key = route_monitor_state_key(
                route_request, origin_candidate, destination_candidate
            )
            monitor_service = _traffic_monitoring_service(routing_provider)
            checked_at = datetime.now().astimezone()
            st.session_state[route_monitor_key] = {
                "request": route_request.model_dump(mode="json"),
                "origin": origin_candidate.model_dump(mode="json"),
                "destination": destination_candidate.model_dump(mode="json"),
                "recommendation": recommendation.model_dump(mode="json"),
                "arrival_feasible": monitor_service.arrival_feasibility(
                    route_request,
                    recommendation.estimated_duration_minutes,
                    checked_at=checked_at,
                ),
                "checked_at": checked_at.isoformat(),
                "last_check": None,
                "future_appointment": bool(appointment_intent.detected),
                "future_assessment": (
                    future_assessment.model_dump(mode="json")
                    if future_assessment else None
                ),
                "future_analysis_error": future_analysis_error,
            }
        except TomTomRoutingError as exc:
            st.error(exc.user_message)
            st.stop()
    else:
        provider = DemoProvider() if run_mode == "Demo mode" else OllamaProvider()
        try:
            if run_mode == "Ollama (local Qwen3)":
                with st.spinner(
                    "🧠 **LifePilot is thinking...**  \n"
                    "Ollama is generating your personalized plan. This may take a little while.",
                    show_time=True,
                ):
                    understanding = provider.understand_goal(
                        goal_text, time_available_minutes=time_available
                    )
                    # Keep the loading state active through local schedule validation.
                    plan = create_plan(
                        understanding, time_available_minutes=time_available
                    )
            else:
                understanding = provider.understand_goal(
                    goal_text, time_available_minutes=time_available
                )
                # Every provider's proposal goes through the same local scheduler and
                # Pydantic duration invariants before it is shown to the user.
                plan = create_plan(understanding, time_available_minutes=time_available)
            st.session_state[generated_plan_state_key] = {
                "understanding": understanding.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "editor_id": uuid.uuid4().hex[:12],
            }
        except OllamaProviderError as exc:
            st.error(exc.user_message)
            st.stop()



if (
    selected_page == PAGE_PLAN
    and not travel_intent.is_navigation_goal
    and goal_text.strip()
):
    generated_plan = st.session_state.get(generated_plan_state_key)
    if generated_plan is not None:
        understanding = GoalUnderstanding.model_validate(generated_plan["understanding"])
        base_plan = ActionPlan.model_validate(generated_plan["plan"])
        st.subheader("Goal understanding")
        st.write(understanding.goal)
        st.caption(f"Category: {understanding.category.title()}")
        if understanding.constraints:
            st.markdown("**Constraints noticed**")
            for constraint in understanding.constraints:
                st.caption(f"• {constraint}")
        suggested_priority = (
            "high" if understanding.category == "interview" else "medium"
        )
        goal_priority = st.selectbox(
            "Goal priority",
            GOAL_PRIORITIES,
            index=GOAL_PRIORITIES.index(suggested_priority),
            key=f"new_goal_priority_{plan_context_id}",
        )
        suggested_date = infer_local_target_date(understanding.goal)
        suggested_time = infer_local_target_time(understanding.goal)
        target_date_text = st.text_input(
            "Planned date or deadline (YYYY-MM-DD)",
            value=suggested_date.isoformat() if suggested_date else "",
            key=f"new_goal_date_{plan_context_id}",
        )
        assignment_needs_date = (
            understanding.category == "task"
            and "assignment" in understanding.goal.casefold()
            and not target_date_text.strip()
        )
        if assignment_needs_date:
            st.warning("Add the assignment deadline; LifePilot will not guess one.")
        target_date = None
        if target_date_text.strip():
            try:
                target_date = date.fromisoformat(target_date_text.strip())
            except ValueError:
                st.warning("Use YYYY-MM-DD for the planned date or deadline.")
        set_specific_deadline_time = st.checkbox(
            "Set a specific deadline time",
            value=suggested_time is not None,
            key=f"new_goal_has_time_{plan_context_id}",
        )
        target_time = None
        if set_specific_deadline_time:
            target_time = st.time_input(
                "Deadline time (local)",
                value=suggested_time or time(17, 0),
                key=f"new_goal_time_{plan_context_id}",
            )
        elif target_date is not None:
            st.caption("Date-only deadlines use 11:59 PM local time.")
        evaluation = _render_editable_plan(base_plan, generated_plan["editor_id"])
        generated_plan["edited_plan"] = (
            evaluation.plan.model_dump(mode="json")
            if evaluation.plan is not None
            else None
        )
        if evaluation.plan is not None and (target_date is not None or not target_date_text.strip()):
            reason = (
                "Interview preparation is prioritized above recreational activities."
                if understanding.category == "interview" and goal_priority == "high"
                else "Priority is based on the selected goal priority and deadline."
            )
            _personal_goal_store().save_plan(
                evaluation.plan,
                target_date=target_date,
                target_time=target_time if target_date is not None else None,
                priority=goal_priority,
                priority_reason=reason,
            )
        st.session_state[generated_plan_state_key] = generated_plan
        st.caption(
            (
                "This plan uses deterministic demo logic. It does not use live data "
                "or a trained prediction model."
                if run_mode == "Demo mode"
                else "Goal understanding uses the configured local Ollama model. "
                "Scheduling is validated locally; the separate traffic model is not "
                "used in this planning flow."
            )
        )


if (
    selected_page == PAGE_ROUTE_MONITORING
    and route_form_requested
    and route_monitor_key is not None
    and route_monitor_key in st.session_state
):
    monitor_state = st.session_state[route_monitor_key]
    st.markdown("#### Persistent monitoring job")
    st.caption(
        "Create a local job for this confirmed trip. The job stores route details in the "
        "project's ignored SQLite database. Periodic checks run while the Streamlit "
        "application process remains running and resume from SQLite after a restart."
    )
    persistent_store = None
    persistent_job = None
    try:
        persistent_store = _monitoring_job_store()
        persistent_job = persistent_store.find_job_for_trip(
            route_monitor_key, include_inactive=True
        )
    except Exception:
        st.warning("Persistent monitoring storage is currently unavailable.")

    active_or_paused_job = persistent_job and persistent_job.status in ("active", "paused")
    edited_trip_plan = None
    if not active_or_paused_job:
        trip_plan_state_key = f"travel_plan_{route_monitor_key}"
        route_minutes = RouteRecommendation.model_validate(
            monitor_state["recommendation"]
        ).estimated_duration_minutes
        trip_plan_context = hashlib.sha256(
            f"{run_mode}\0{goal_text.strip()}\0{time_available}\0{route_minutes}".encode(
                "utf-8"
            )
        ).hexdigest()[:16]
        trip_plan_record = st.session_state.get(trip_plan_state_key)
        retry_trip_plan = False
        if (
            trip_plan_record is not None
            and trip_plan_record.get("context") == trip_plan_context
            and trip_plan_record.get("error")
        ):
            retry_trip_plan = st.button(
                "Retry preparing the trip plan",
                key=f"retry_trip_plan_{route_monitor_key}",
            )
        if (
            trip_plan_record is None
            or trip_plan_record.get("context") != trip_plan_context
            or retry_trip_plan
        ):
            goal_provider = DemoProvider() if run_mode == "Demo mode" else OllamaProvider()
            try:
                if run_mode == "Ollama (local Qwen3)":
                    with st.spinner(
                        "Ollama is preparing your editable trip plan...",
                        show_time=True,
                    ):
                        trip_understanding = goal_provider.understand_goal(
                            goal_text, time_available_minutes=time_available
                        )
                        trip_understanding = with_route_estimate(
                            trip_understanding, route_minutes
                        )
                        trip_plan = create_plan(
                            trip_understanding,
                            time_available_minutes=time_available,
                        )
                else:
                    trip_understanding = goal_provider.understand_goal(
                        goal_text, time_available_minutes=time_available
                    )
                    trip_understanding = with_route_estimate(
                        trip_understanding, route_minutes
                    )
                    trip_plan = create_plan(
                        trip_understanding,
                        time_available_minutes=time_available,
                    )
                trip_plan_record = {
                    "context": trip_plan_context,
                    "plan": trip_plan.model_dump(mode="json"),
                    "editor_id": uuid.uuid4().hex[:12],
                }
                st.session_state[trip_plan_state_key] = trip_plan_record
            except OllamaProviderError as exc:
                trip_plan_record = {
                    "context": trip_plan_context,
                    "error": exc.user_message,
                }
                st.session_state[trip_plan_state_key] = trip_plan_record
            except ValueError:
                trip_plan_record = {
                    "context": trip_plan_context,
                    "error": "LifePilot could not build a valid trip plan. Review the time budget and try again.",
                }
                st.session_state[trip_plan_state_key] = trip_plan_record

        if trip_plan_record is not None and trip_plan_record.get("error"):
            st.error(trip_plan_record["error"])
        elif trip_plan_record is not None and trip_plan_record.get("plan"):
            trip_base_plan = ActionPlan.model_validate(trip_plan_record["plan"])
            st.subheader("Trip plan")
            st.write(trip_base_plan.goal.goal)
            st.caption(f"Category: {trip_base_plan.goal.category.title()}")
            trip_priority = st.selectbox(
                "Goal priority",
                GOAL_PRIORITIES,
                index=GOAL_PRIORITIES.index("medium"),
                key=f"trip_goal_priority_{route_monitor_key}",
            )
            trip_evaluation = _render_editable_plan(
                trip_base_plan, trip_plan_record["editor_id"]
            )
            edited_trip_plan = trip_evaluation.plan
            if edited_trip_plan is not None:
                trip_request_for_plan = TravelRouteRequest.model_validate(
                    monitor_state["request"]
                )
                _personal_goal_store().save_plan(
                    edited_trip_plan,
                    target_date=trip_request_for_plan.requested_date,
                    priority=trip_priority,
                    priority_reason="Travel date is taken from the confirmed trip request.",
                )
            trip_plan_record["edited_plan"] = (
                edited_trip_plan.model_dump(mode="json")
                if edited_trip_plan is not None
                else None
            )
            st.session_state[trip_plan_state_key] = trip_plan_record

    if active_or_paused_job:
        st.caption(
            "A persistent job already exists for this trip. Its status and controls are "
            "available in the Route monitoring section above."
        )
    elif persistent_store is not None:
        persistent_request = TravelRouteRequest.model_validate(monitor_state["request"])
        trip_timezone = ZoneInfo(persistent_request.timezone)
        requested_cutoff = datetime.combine(
            persistent_request.requested_date,
            persistent_request.requested_time,
            tzinfo=trip_timezone,
        )
        cutoff_date = st.date_input(
            "Stop monitoring by (date)",
            value=persistent_request.requested_date,
            key=f"monitor_cutoff_date_{route_monitor_key}",
        )
        cutoff_time = st.time_input(
            "Stop monitoring by (time)",
            value=persistent_request.requested_time,
            key=f"monitor_cutoff_time_{route_monitor_key}",
        )
        cutoff_at = datetime.combine(cutoff_date, cutoff_time, tzinfo=trip_timezone)
        current_time = datetime.now(trip_timezone)
        cutoff_valid = current_time < cutoff_at <= requested_cutoff
        st.caption(
            "The default cutoff is the requested trip time. Choose an earlier cutoff "
            "if you want checks to stop sooner; the cutoff cannot be after the trip. "
            f"Selected local cutoff: {cutoff_at.strftime('%Y-%m-%d %I:%M %p %Z')}."
        )
        if not cutoff_valid:
            st.warning(
                "Choose a future cutoff at or before the requested arrival/departure time."
            )
        persistent_consent = st.checkbox(
            (
                "I explicitly opt in to automatic future appointment checks and alerts."
                if monitor_state.get("future_appointment")
                else "I explicitly opt in to saving a persistent monitoring job for this trip."
            ),
            value=False,
            key=f"persistent_monitor_consent_{route_monitor_key}",
        )
        notification_consent = st.checkbox(
            (
                "Also allow Windows desktop notifications when forecast risk increases or "
                "the suggested departure moves earlier."
                if monitor_state.get("future_appointment")
                else "Also allow Windows desktop notifications for significant route changes."
            ),
            value=False,
            key=f"persistent_notification_consent_{route_monitor_key}",
            disabled=not persistent_consent,
        )
        st.caption(
            "Notifications are submitted only by the in-app scheduler and can appear only in a signed-in "
            "Windows desktop session."
        )
        if st.button(
            "Create persistent monitoring job",
            key=f"create_persistent_monitor_{route_monitor_key}",
            disabled=(
                not persistent_consent
                or not cutoff_valid
                or (
                    edited_trip_plan is None
                    and not monitor_state.get("future_appointment")
                )
                or (
                    monitor_state.get("future_appointment")
                    and not monitor_state.get("future_assessment")
                )
            ),
        ):
            try:
                settings = load_settings()
                if edited_trip_plan is None and not monitor_state.get("future_appointment"):
                    raise ValueError(
                        "Correct the task details and fit the plan within available time first."
                    )
                thresholds = TrafficMonitoringThresholds(
                    duration_increase_minutes=settings.traffic_duration_increase_minutes,
                    duration_increase_percent=settings.traffic_duration_increase_percent,
                    alternative_improvement_minutes=(
                        settings.traffic_alternative_improvement_minutes
                    ),
                    arrival_buffer_minutes=settings.traffic_arrival_buffer_minutes,
                )
                appointment_check_interval = (
                    settings.future_appointment_check_interval_seconds
                    if monitor_state.get("future_appointment") else 300
                )
                persistent_store.create_job(
                    opted_in=persistent_consent,
                    origin_confirmed=bool(monitor_origin_confirmed),
                    destination_confirmed=bool(monitor_destination_confirmed),
                    request=persistent_request,
                    origin=GeocodedLocation.model_validate(monitor_state["origin"]),
                    destination=GeocodedLocation.model_validate(
                        monitor_state["destination"]
                    ),
                    thresholds=thresholds,
                    initial_recommendation=RouteRecommendation.model_validate(
                        monitor_state["recommendation"]
                    ),
                    initial_arrival_feasible=monitor_state.get("arrival_feasible"),
                    trip_key=route_monitor_key,
                    cutoff_at=cutoff_at,
                    next_check_at=(
                        current_time + timedelta(seconds=appointment_check_interval)
                        if monitor_state.get("future_appointment") else current_time
                    ),
                    check_interval_seconds=appointment_check_interval,
                    notifications_enabled=notification_consent,
                    original_goal_understanding=(
                        edited_trip_plan.goal if edited_trip_plan is not None else None
                    ),
                    original_plan=edited_trip_plan,
                    planning_mode=run_mode,
                    job_kind=(
                        "future_appointment"
                        if monitor_state.get("future_appointment") else "route"
                    ),
                    initial_future_assessment=(
                        FutureTravelAssessment.model_validate(
                            monitor_state["future_assessment"]
                        )
                        if monitor_state.get("future_assessment") else None
                    ),
                    now=current_time,
                )
                st.rerun()
            except OllamaProviderError as exc:
                st.error(exc.user_message)
            except ValueError as exc:
                st.error(f"The original trip plan could not be saved: {exc}")
            except Exception:
                st.error(
                    "The persistent monitoring job could not be created. No new job was enabled."
                )

    monitor_enabled = st.checkbox(
        "Allow me to refresh this confirmed route manually",
        value=False,
        key=f"traffic_monitor_consent_{route_monitor_key}",
    )
    if monitor_enabled and st.button(
        "Refresh route estimates now", key=f"traffic_monitor_refresh_{route_monitor_key}"
    ):
        previous_recommendation = RouteRecommendation.model_validate(
            monitor_state["recommendation"]
        )
        request = TravelRouteRequest.model_validate(monitor_state["request"])
        origin = GeocodedLocation.model_validate(monitor_state["origin"])
        destination = GeocodedLocation.model_validate(monitor_state["destination"])
        provider = get_routing_provider()
        if provider is None:
            check_result = TrafficCheckResult(
                status="unavailable",
                message=(
                    "Unable to refresh traffic data. The last successful route is still shown."
                ),
                checked_at=datetime.now().astimezone(),
                previous_recommendation=previous_recommendation,
                error_message=(
                    "TomTom routing is not configured. Configure TOMTOM_API_KEY and try again."
                ),
            )
        else:
            check_result = _traffic_monitoring_service(provider).refresh(
                request,
                origin=origin,
                destination=destination,
                previous=previous_recommendation,
                previous_arrival_feasible=monitor_state.get("arrival_feasible"),
            )
        monitor_state["last_check"] = check_result.model_dump(mode="json")
        if check_result.refreshed_recommendation is not None:
            # Replace the prior route only after a successful provider response.
            monitor_state["recommendation"] = (
                check_result.refreshed_recommendation.model_dump(mode="json")
            )
            monitor_state["arrival_feasible"] = check_result.arrival_feasible
            monitor_state["checked_at"] = check_result.checked_at.isoformat()
        st.session_state[route_monitor_key] = monitor_state

    current_recommendation = RouteRecommendation.model_validate(
        monitor_state["recommendation"]
    )
    _render_route_comparison(current_recommendation)
    selected_route = _render_route_map_and_select(monitor_state, route_monitor_key)
    _render_route_sharing(monitor_state, route_monitor_key, selected_route)
    if monitor_state.get("future_appointment"):
        if monitor_state.get("future_assessment"):
            _render_future_travel_assessment(
                FutureTravelAssessment.model_validate(
                    monitor_state["future_assessment"]
                ),
                current_recommendation,
            )
        else:
            st.error(
                "Future appointment analysis is unavailable. "
                + str(monitor_state.get("future_analysis_error") or "Try again later.")
            )
            _render_risk_evidence(
                assess_travel_risk(route=current_recommendation)
            )
    else:
        forecast = _render_destination_weather(monitor_state, route_monitor_key)
        settings = load_settings()
        _render_risk_evidence(
            assess_travel_risk(
                route=current_recommendation,
                weather_forecast=forecast,
                weather_thresholds={
                    "rain_risk_percent": settings.future_travel_rain_risk_percent,
                    "wind_risk_kmh": settings.future_travel_wind_risk_kmh,
                    "visibility_risk_meters": settings.future_travel_visibility_risk_meters,
                    "high_rain_risk_percent": settings.future_travel_high_rain_risk_percent,
                    "precipitation_risk_mm": settings.future_travel_precipitation_risk_mm,
                    "high_precipitation_risk_mm": settings.future_travel_high_precipitation_risk_mm,
                },
            )
        )
    if monitor_state.get("last_check"):
        latest_check = TrafficCheckResult.model_validate(monitor_state["last_check"])
        if latest_check.status == "unavailable":
            st.error(latest_check.message)
            if latest_check.error_message:
                st.caption(latest_check.error_message)
        elif latest_check.status == "replan":
            st.warning(latest_check.message)
        else:
            st.success(latest_check.message)
        st.caption(
            "Last check: "
            + latest_check.checked_at.astimezone().strftime("%Y-%m-%d %I:%M:%S %p %Z")
            + ". These are provider estimates for the requested travel time, not a claim "
            "of live traffic."
        )
        if latest_check.duration_change_minutes is not None:
            st.caption(
                "Estimated duration change since the previous successful check: "
                f"{latest_check.duration_change_minutes:+d} min "
                f"({latest_check.duration_change_percent:+.1f}%)."
            )
        if latest_check.alternatives_changed:
            st.caption("The available alternative routes changed since the last check.")
        if latest_check.recommended_alternative is not None:
            alternative = latest_check.recommended_alternative
            st.info(
                f"Review {alternative.label}: "
                f"{alternative.estimated_duration_minutes} min, "
                f"{alternative.distance_kilometers:.2f} km."
            )
