"""Dependency-free Prometheus-compatible metrics registry.

Why hand-rolled?
----------------
The exposition format is simple, and owning it gives us: label validation,
histogram bucket semantics we control, zero dependency surface, and something a
reviewer can actually read end-to-end. It is exercised by unit tests.

Supported types: counter, gauge, histogram (cumulative buckets + ``_sum``/
``_count``, Prometheus spec compliant, including label escaping).
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import pairwise

DEFAULT_BUCKETS: tuple[float, ...] = (
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0,
)

_LabelKey = tuple[tuple[str, str], ...]


def _escape_label_value(value: str) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
    )


def _format_labels(labels: _LabelKey) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{_escape_label_value(v)}"' for k, v in labels)
    return "{" + inner + "}"


def _key(labelnames: tuple[str, ...], labels: Mapping[str, object]) -> _LabelKey:
    if set(labels) != set(labelnames):
        raise ValueError(
            f"Expected labels {sorted(labelnames)}, got {sorted(labels)}"
        )
    return tuple(sorted((name, str(value)) for name, value in labels.items()))


class _MetricFamily:
    def __init__(self, name: str, help_text: str, labelnames: Iterable[str] = ()) -> None:
        self.name = name
        self.help = help_text
        self.labelnames = tuple(labelnames)
        self._lock = threading.Lock()

    def _check_label_names(self, labels: Mapping[str, object]) -> _LabelKey:
        return _key(self.labelnames, labels)

    def labels(self, **labels: object) -> _BoundMetric:
        """Return a child handle with labels pre-bound (Prometheus client API).

        Eagerly validates the label *names* so misconfigurations fail at the
        call site, not silently at scrape time.
        """
        self._check_label_names(labels)
        return _BoundMetric(self, labels)

    def render(self) -> list[str]:
        """Prometheus exposition lines for this family (implemented by kind)."""
        raise NotImplementedError


class _BoundMetric:
    """Child view of a metric family with fixed label values."""

    __slots__ = ("_family", "_labels")

    def __init__(self, family: _MetricFamily, labels: Mapping[str, object]) -> None:
        self._family = family
        self._labels = dict(labels)

    def inc(self, amount: float = 1.0) -> None:
        self._family.inc(amount, **self._labels)  # type: ignore[attr-defined]

    def dec(self, amount: float = 1.0) -> None:
        self._family.dec(amount, **self._labels)  # type: ignore[attr-defined]

    def set(self, value: float) -> None:
        self._family.set(value, **self._labels)  # type: ignore[attr-defined]

    def observe(self, value: float) -> None:
        self._family.observe(value, **self._labels)  # type: ignore[attr-defined]

    def get(self) -> object:
        return self._family.get(**self._labels)  # type: ignore[attr-defined]

    @contextmanager
    def time(self) -> Iterator[None]:
        """Context manager observing elapsed wall time (Histogram only)."""
        started = time.perf_counter()
        try:
            yield
        finally:
            self.observe(time.perf_counter() - started)


class Counter(_MetricFamily):
    """Monotonically increasing value (request counts, tokens consumed, ...)."""

    def __init__(self, name: str, help_text: str, labelnames: Iterable[str] = ()) -> None:
        super().__init__(name, help_text, labelnames)
        self._values: dict[_LabelKey, float] = {}

    def inc(self, amount: float = 1.0, **labels: object) -> None:
        if amount < 0:
            raise ValueError("Counters can only increase")
        key = self._check_label_names(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def get(self, **labels: object) -> float:
        return self._values.get(self._check_label_names(labels), 0.0)

    def render(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {self.help}",
            f"# TYPE {self.name} counter",
        ]
        with self._lock:
            items = sorted(self._values.items())
        if not items and not self.labelnames:
            lines.append(f"{self.name} 0")
        for key, value in items:
            lines.append(f"{self.name}{_format_labels(key)} {_fmt(value)}")
        return lines


class Gauge(_MetricFamily):
    """Value that can go up and down (in-flight jobs, collection size, ...)."""

    def __init__(self, name: str, help_text: str, labelnames: Iterable[str] = ()) -> None:
        super().__init__(name, help_text, labelnames)
        self._values: dict[_LabelKey, float] = {}

    def set(self, value: float, **labels: object) -> None:
        key = self._check_label_names(labels)
        with self._lock:
            self._values[key] = float(value)

    def inc(self, amount: float = 1.0, **labels: object) -> None:
        key = self._check_label_names(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def dec(self, amount: float = 1.0, **labels: object) -> None:
        self.inc(-amount, **labels)

    def get(self, **labels: object) -> float:
        return self._values.get(self._check_label_names(labels), 0.0)

    def render(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {self.help}",
            f"# TYPE {self.name} gauge",
        ]
        with self._lock:
            items = sorted(self._values.items())
        if not items and not self.labelnames:
            lines.append(f"{self.name} 0")
        for key, value in items:
            lines.append(f"{self.name}{_format_labels(key)} {_fmt(value)}")
        return lines


@dataclass
class _HistogramSeries:
    buckets: list[int] = field(default_factory=list)
    sum: float = 0.0
    count: int = 0


class Histogram(_MetricFamily):
    """Latency/size distribution with cumulative buckets."""

    def __init__(
        self,
        name: str,
        help_text: str,
        labelnames: Iterable[str] = (),
        buckets: Iterable[float] = DEFAULT_BUCKETS,
    ) -> None:
        super().__init__(name, help_text, labelnames)
        ordered = sorted(float(b) for b in buckets)
        if not ordered or any(b <= 0 for b in ordered):
            raise ValueError("Histogram buckets must be positive floats")
        if any(b1 >= b2 for b1, b2 in pairwise(ordered)):
            raise ValueError("Histogram buckets must be strictly increasing")
        self.buckets = ordered
        self._series: dict[_LabelKey, _HistogramSeries] = {}

    def observe(self, value: float, **labels: object) -> None:
        key = self._check_label_names(labels)
        with self._lock:
            series = self._series.setdefault(
                key, _HistogramSeries(buckets=[0] * len(self.buckets), sum=0.0, count=0)
            )
            for i, bound in enumerate(self.buckets):
                if value <= bound:
                    series.buckets[i] += 1
            series.sum += value
            series.count += 1

    def get(self, **labels: object) -> _HistogramSeries:
        key = self._check_label_names(labels)
        with self._lock:
            return self._series.get(key, _HistogramSeries([0] * len(self.buckets), 0.0, 0))

    def render(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {self.help}",
            f"# TYPE {self.name} histogram",
        ]
        with self._lock:
            items = sorted(self._series.items())
            snapshot = [(k, list(v.buckets), v.sum, v.count) for k, v in items]
        if not snapshot and not self.labelnames:
            lines.extend(
                [
                    f"{self.name}_bucket{{le=\"{_fmt(b)}\"}} 0" for b in self.buckets
                ]
            )
            lines.append(f'{self.name}_bucket{{le="+Inf"}} 0')
            lines.append(f"{self.name}_sum 0")
            lines.append(f"{self.name}_count 0")
            return lines
        for key, buckets, total_sum, count in snapshot:
            for bound, cumulative in zip(self.buckets, buckets, strict=False):
                lines.append(
                    f"{self.name}_bucket{_format_labels((*key, ('le', _fmt(bound))))} {cumulative}"
                )
            lines.append(
                f"{self.name}_bucket{_format_labels((*key, ('le', '+Inf')))} {count}"
            )
            lines.append(f"{self.name}_sum{_format_labels(key)} {_fmt(total_sum)}")
            lines.append(f"{self.name}_count{_format_labels(key)} {count}")
        return lines


def _fmt(value: float) -> str:
    if value == math.inf:
        return "+Inf"
    if float(value).is_integer():
        return str(int(value))
    return repr(float(value))


class MetricsRegistry:
    """Holds every metric family and renders the Prometheus exposition text."""

    def __init__(self) -> None:
        self._families: dict[str, _MetricFamily] = {}
        self._lock = threading.Lock()

    def register(self, family: _MetricFamily) -> _MetricFamily:
        with self._lock:
            existing = self._families.get(family.name)
            if existing is not None:
                if type(existing) is not type(family):
                    raise ValueError(f"Metric {family.name} already registered")
                return existing
            self._families[family.name] = family
            return family

    def counter(self, name: str, help_text: str, labelnames: Iterable[str] = ()) -> Counter:
        metric = Counter(name, help_text, labelnames)
        return self.register(metric)  # type: ignore[return-value]

    def gauge(self, name: str, help_text: str, labelnames: Iterable[str] = ()) -> Gauge:
        metric = Gauge(name, help_text, labelnames)
        return self.register(metric)  # type: ignore[return-value]

    def histogram(
        self,
        name: str,
        help_text: str,
        labelnames: Iterable[str] = (),
        buckets: Iterable[float] = DEFAULT_BUCKETS,
    ) -> Histogram:
        metric = Histogram(name, help_text, labelnames, buckets)
        return self.register(metric)  # type: ignore[return-value]

    def render(self) -> str:
        with self._lock:
            families = [self._families[k] for k in sorted(self._families)]
        lines: list[str] = []
        for family in families:
            lines.extend(family.render())
        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        """Test helper: drop all registered metrics."""
        with self._lock:
            self._families.clear()


# ---------------------------------------------------------------------------
# Application-wide metric instances (imported by services & middleware)
# ---------------------------------------------------------------------------
registry = MetricsRegistry()

HTTP_REQUESTS = registry.counter(
    "http_requests_total",
    "Total HTTP requests processed",
    ["method", "path", "status"],
)
HTTP_LATENCY = registry.histogram(
    "http_request_duration_seconds",
    "HTTP request latency distribution",
    ["method", "path"],
)
HTTP_IN_FLIGHT = registry.gauge(
    "http_requests_in_flight",
    "Number of HTTP requests currently being processed",
)

LLM_REQUESTS = registry.counter(
    "llm_requests_total",
    "LLM completion requests",
    ["model", "outcome"],
)
LLM_LATENCY = registry.histogram(
    "llm_request_duration_seconds",
    "LLM completion latency",
    ["model"],
)
LLM_TOKENS = registry.counter(
    "llm_tokens_total",
    "Tokens consumed by the LLM",
    ["model", "direction"],  # direction: prompt | completion
)
EMBEDDING_REQUESTS = registry.counter(
    "embedding_requests_total",
    "Embedding API calls",
    ["model", "outcome"],
)
EMBEDDING_TEXTS = registry.counter(
    "embedding_texts_total",
    "Number of texts embedded",
    ["model"],
)
INGESTED_DOCUMENTS = registry.counter(
    "documents_ingested_total",
    "Documents successfully ingested",
    ["file_type"],
)
INGESTION_FAILURES = registry.counter(
    "ingestion_failures_total",
    "Documents that failed ingestion",
    ["stage"],
)
INGESTION_DURATION = registry.histogram(
    "ingestion_duration_seconds",
    "End-to-end document ingestion latency",
    ["file_type"],
)
CHUNKS_CREATED = registry.counter(
    "chunks_created_total",
    "Chunks produced by the chunking stage",
    ["strategy"],
)
RETRIEVALS = registry.counter(
    "retrievals_total",
    "Retrieval pipeline executions",
    ["outcome"],  # outcome: grounded | below_threshold | empty_context
)
RETRIEVAL_LATENCY = registry.histogram(
    "retrieval_duration_seconds",
    "Retrieval pipeline latency",
    ["stage"],  # stage: embed | search | rerank | total
)
GROUNDED_ANSWERS = registry.counter(
    "grounded_answers_total",
    "Answers that passed the grounding verification step",
    ["result"],  # result: passed | failed | retried
)
