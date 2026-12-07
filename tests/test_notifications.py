from datetime import datetime, timezone

from lifepilot.routing.base import RouteAlternative, RouteRecommendation
from lifepilot.routing.monitoring import TrafficCheckResult
from lifepilot.routing.notifications import notification_event


def _result(**updates):
    base = TrafficCheckResult(
        status="suitable",
        message="safe internal service text",
        checked_at=datetime(2026, 10, 23, tzinfo=timezone.utc),
        previous_recommendation=RouteRecommendation(
            summary="Private address pair",
            estimated_duration_minutes=30,
            distance_kilometers=10,
            provider_name="TomTom",
            resolved_origin="Private origin",
            resolved_destination="Private destination",
        ),
    )
    return base.model_copy(update=updates)


def test_significant_duration_increase_creates_sanitized_event():
    event = notification_event(_result(significant_duration_increase=True))

    assert event.title == "LifePilot route update"
    assert "increased significantly" in event.message
    assert "Private address" not in event.message


def test_arrival_or_alternative_changes_alone_do_not_notify():
    alternative = RouteAlternative(
        label="Private street name", estimated_duration_minutes=20,
        distance_kilometers=8,
    )

    assert notification_event(
        _result(arrival_feasibility_changed=True, arrival_feasible=False)
    ) is None
    assert notification_event(_result(recommended_alternative=alternative)) is None


def test_unchanged_result_does_not_create_notification():
    assert notification_event(_result()) is None
