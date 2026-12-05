"""Metrics registry: Prometheus exposition format, labels, histograms."""

from __future__ import annotations

import pytest

from core.metrics import MetricsRegistry

pytestmark = pytest.mark.unit


class TestCounter:
    def test_inc_and_render(self) -> None:
        registry = MetricsRegistry()
        counter = registry.counter("test_total", "A test counter")
        counter.inc()
        counter.inc(4)
        rendered = registry.render()
        assert "# TYPE test_total counter" in rendered
        assert "test_total 5" in rendered

    def test_labels(self) -> None:
        registry = MetricsRegistry()
        counter = registry.counter("labeled_total", "help", labelnames=("path",))
        counter.labels(path="/api/chat").inc()
        counter.labels(path="/api/chat").inc(2)
        counter.labels(path="/api/upload").inc()
        rendered = registry.render()
        assert 'labeled_total{path="/api/chat"} 3' in rendered
        assert 'labeled_total{path="/api/upload"} 1' in rendered

    def test_negative_inc_rejected(self) -> None:
        registry = MetricsRegistry()
        counter = registry.counter("neg_total", "help")
        with pytest.raises(ValueError):
            counter.inc(-1)

    def test_wrong_label_names_rejected(self) -> None:
        registry = MetricsRegistry()
        counter = registry.counter("strict_total", "help", labelnames=("a",))
        with pytest.raises(ValueError):
            counter.inc(b="x")

    def test_label_escaping(self) -> None:
        registry = MetricsRegistry()
        counter = registry.counter("esc_total", "help", labelnames=("v",))
        counter.labels(v='quote " and \n newline').inc()
        rendered = registry.render()
        assert '\\"' in rendered
        assert "\\n" in rendered


class TestGauge:
    def test_set_inc_dec(self) -> None:
        registry = MetricsRegistry()
        gauge = registry.gauge("gauge_current", "help")
        gauge.set(10)
        gauge.inc(5)
        gauge.dec(3)
        assert gauge.get() == 12

    def test_labels(self) -> None:
        registry = MetricsRegistry()
        gauge = registry.gauge("gauge_l", "help", labelnames=("k",))
        gauge.labels(k="v").set(7)
        assert gauge.labels(k="v").get() == 7


class TestHistogram:
    def test_observe_and_buckets(self) -> None:
        registry = MetricsRegistry()
        histogram = registry.histogram("lat_seconds", "help", buckets=(0.1, 1.0, 10.0))
        histogram.observe(0.05)
        histogram.observe(0.5)
        histogram.observe(5.0)
        rendered = registry.render()
        assert "# TYPE lat_seconds histogram" in rendered
        assert 'lat_seconds_bucket{le="0.1"} 1' in rendered
        assert 'lat_seconds_bucket{le="+Inf"} 3' in rendered
        assert "lat_seconds_count 3" in rendered
        assert "lat_seconds_sum 5.55" in rendered

    def test_time_context_manager(self) -> None:
        registry = MetricsRegistry()
        histogram = registry.histogram(
            "timed_seconds", "help", labelnames=("stage",), buckets=(10.0,)
        )
        with histogram.labels(stage="x").time():
            pass
        series = histogram.labels(stage="x").get()
        assert series.count == 1
        assert series.sum >= 0.0

    def test_invalid_buckets_rejected(self) -> None:
        registry = MetricsRegistry()
        # Buckets are sorted before validation, so only genuinely invalid sets
        # (duplicates, non-positive) are rejected.
        with pytest.raises(ValueError):
            registry.histogram("bad", "help", buckets=(1.0, 1.0))
        with pytest.raises(ValueError):
            registry.histogram("bad2", "help", buckets=(-1.0,))

    def test_labels_on_histogram(self) -> None:
        registry = MetricsRegistry()
        histogram = registry.histogram("h_l", "help", labelnames=("s",), buckets=(1.0,))
        histogram.labels(s="a").observe(0.5)
        rendered = registry.render()
        assert 'h_l_bucket{s="a",le="1"} 1' in rendered


class TestRegistry:
    def test_duplicate_registration_is_idempotent(self) -> None:
        registry = MetricsRegistry()
        first = registry.counter("dup_total", "help")
        second = registry.counter("dup_total", "help again")
        assert first is second  # re-registration returns the existing family

    def test_type_conflict_rejected(self) -> None:
        registry = MetricsRegistry()
        registry.counter("clash_total", "help")
        with pytest.raises(ValueError):
            registry.gauge("clash_total", "help")

    def test_reset(self) -> None:
        registry = MetricsRegistry()
        registry.counter("r_total", "help").inc(3)
        registry.reset()
        assert "r_total 3" not in registry.render()

    def test_app_metrics_registered(self) -> None:
        from core import metrics as app_metrics

        rendered = app_metrics.registry.render()
        assert "http_requests_total" in rendered
        assert "llm_requests_total" in rendered
        assert "documents_ingested_total" in rendered
