"""In-process Prometheus-style metrics registry for the API host.

Tracks request counts and latency histograms per (method, route template,
status), MCP tool call counts, and write/rejection counters. Rendered at
`GET /metrics` in Prometheus text exposition format. Thread-safe.
"""

from __future__ import annotations

import threading
from typing import Any

LATENCY_BUCKETS_MS: tuple[float, ...] = (5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 5000.0)


def _label_value(value: str) -> str:
    """Escape one Prometheus label value."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class MetricsRegistry:
    """Thread-safe counters and latency histograms."""

    def __init__(self) -> None:
        """Create an empty registry."""
        self._lock = threading.Lock()
        self._request_counts: dict[tuple[str, str, str], int] = {}
        self._latency_buckets: dict[tuple[str, str], list[int]] = {}
        self._latency_sum_ms: dict[tuple[str, str], float] = {}
        self._latency_count: dict[tuple[str, str], int] = {}
        self._mcp_calls: dict[tuple[str, str], int] = {}
        self._extra_gauges: dict[str, float] = {}

    def observe_request(self, method: str, route: str, status: int, duration_ms: float) -> None:
        """Record one HTTP request outcome and latency."""
        with self._lock:
            key = (method.upper(), route, str(status))
            self._request_counts[key] = self._request_counts.get(key, 0) + 1
            label = (method.upper(), route)
            buckets = self._latency_buckets.setdefault(label, [0] * len(LATENCY_BUCKETS_MS))
            for index, bound in enumerate(LATENCY_BUCKETS_MS):
                if duration_ms <= bound:
                    buckets[index] += 1
            self._latency_sum_ms[label] = self._latency_sum_ms.get(label, 0.0) + duration_ms
            self._latency_count[label] = self._latency_count.get(label, 0) + 1

    def observe_mcp_tool(self, tool: str, outcome: str) -> None:
        """Record one MCP tool call outcome."""
        with self._lock:
            key = (tool, outcome)
            self._mcp_calls[key] = self._mcp_calls.get(key, 0) + 1

    def set_gauge(self, name: str, value: float) -> None:
        """Set one named gauge value."""
        with self._lock:
            self._extra_gauges[name] = float(value)

    def snapshot(self) -> dict[str, Any]:
        """Return a copy of all recorded metric state."""
        with self._lock:
            return {
                "request_counts": dict(self._request_counts),
                "latency_buckets": {k: list(v) for k, v in self._latency_buckets.items()},
                "latency_sum_ms": dict(self._latency_sum_ms),
                "latency_count": dict(self._latency_count),
                "mcp_calls": dict(self._mcp_calls),
                "gauges": dict(self._extra_gauges),
            }

    def render_prometheus(self) -> str:
        """Render all metrics in Prometheus text exposition format."""
        data = self.snapshot()
        lines: list[str] = [
            "# HELP dashanan_http_requests_total HTTP requests by method, route and status",
            "# TYPE dashanan_http_requests_total counter",
        ]
        for (method, route, status), count in sorted(data["request_counts"].items()):
            lines.append(
                f'dashanan_http_requests_total{{method="{_label_value(method)}",'
                f'route="{_label_value(route)}",status="{status}"}} {count}'
            )
        lines.append("# HELP dashanan_http_request_duration_ms HTTP request latency in milliseconds")
        lines.append("# TYPE dashanan_http_request_duration_ms histogram")
        for (method, route), buckets in sorted(data["latency_buckets"].items()):
            labels = f'method="{_label_value(method)}",route="{_label_value(route)}"'
            for bound, count in zip(LATENCY_BUCKETS_MS, buckets, strict=True):
                lines.append(
                    f'dashanan_http_request_duration_ms_bucket{{{labels},le="{bound:g}"}} {count}'
                )
            total = data["latency_count"].get((method, route), 0)
            lines.append(
                f'dashanan_http_request_duration_ms_bucket{{{labels},le="+Inf"}} {total}'
            )
            lines.append(
                f"dashanan_http_request_duration_ms_sum{{{labels}}} "
                f"{data['latency_sum_ms'].get((method, route), 0.0):.3f}"
            )
            lines.append(
                f"dashanan_http_request_duration_ms_count{{{labels}}} {total}"
            )
        lines.append("# HELP dashanan_mcp_tool_calls_total MCP tool calls by tool and outcome")
        lines.append("# TYPE dashanan_mcp_tool_calls_total counter")
        for (tool, outcome), count in sorted(data["mcp_calls"].items()):
            lines.append(
                f'dashanan_mcp_tool_calls_total{{tool="{_label_value(tool)}",'
                f'outcome="{_label_value(outcome)}"}} {count}'
            )
        for name, value in sorted(data["gauges"].items()):
            lines.append(f"# TYPE {name} gauge")
            lines.append(f"{name} {value:g}")
        return "\n".join(lines) + "\n"
