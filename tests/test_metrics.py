from app.core.metrics import MetricsRegistry


def test_metrics_registry_exports_low_cardinality_route_and_p95_without_user_content():
    registry = MetricsRegistry(sample_limit=3)
    for duration in (0.1, 0.2, 0.4, 0.8):
        registry.record(
            method="POST",
            route="/demo/sessions/{session_id}/messages",
            status_code=200,
            seconds=duration,
        )
    output = "\n".join(registry.render_http())
    assert 'route="/demo/sessions/{session_id}/messages"' in output
    assert 'status="200"} 4' in output
    assert 'quantile="0.95"} 0.800000000' in output
    assert "session-secret-value" not in output
