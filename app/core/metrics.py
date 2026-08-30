from collections import defaultdict, deque
from math import ceil


class MetricsRegistry:
    """Low-cardinality, in-process HTTP metrics without request/user content."""

    def __init__(self, *, sample_limit: int = 2_000) -> None:
        if sample_limit <= 0:
            raise ValueError("Metrics sample limit must be positive")
        self._sample_limit = sample_limit
        self._counts: dict[tuple[str, str, int], int] = defaultdict(int)
        self._durations: dict[tuple[str, str], deque[float]] = defaultdict(
            lambda: deque(maxlen=self._sample_limit)
        )

    def record(self, *, method: str, route: str, status_code: int, seconds: float) -> None:
        key = (method, route, status_code)
        self._counts[key] += 1
        self._durations[(method, route)].append(max(seconds, 0.0))

    def render_http(self) -> list[str]:
        lines = [
            "# HELP rag_http_requests_total HTTP requests by route and status.",
            "# TYPE rag_http_requests_total counter",
        ]
        for (method, route, status_code), count in sorted(self._counts.items()):
            labels = self._labels(
                method=method,
                route=route,
                status=str(status_code),
            )
            lines.append(f"rag_http_requests_total{{{labels}}} {count}")
        lines.extend(
            [
                "# HELP rag_http_request_duration_seconds Request duration samples.",
                "# TYPE rag_http_request_duration_seconds summary",
            ]
        )
        for (method, route), samples in sorted(self._durations.items()):
            if not samples:
                continue
            ordered = sorted(samples)
            p95 = ordered[max(ceil(len(ordered) * 0.95) - 1, 0)]
            labels = self._labels(method=method, route=route)
            lines.append(
                f'rag_http_request_duration_seconds{{{labels},quantile="0.95"}} {p95:.9f}'
            )
            lines.append(
                f"rag_http_request_duration_seconds_sum{{{labels}}} {sum(samples):.9f}"
            )
            lines.append(
                f"rag_http_request_duration_seconds_count{{{labels}}} {len(samples)}"
            )
        return lines

    @classmethod
    def _labels(cls, **values: str) -> str:
        return ",".join(
            f'{key}="{cls._escape(value)}"' for key, value in values.items()
        )

    @staticmethod
    def _escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
