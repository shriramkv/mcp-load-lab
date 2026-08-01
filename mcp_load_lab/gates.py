"""CI gates: assert performance thresholds and drive the process exit code."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

from .metrics import PhaseResult


@dataclass
class Gates:
    max_p95_ms: float | None = None
    max_p99_ms: float | None = None
    max_mean_ms: float | None = None
    max_error_rate: float | None = None
    min_throughput_rps: float | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "Gates":
        d = d or {}
        return cls(
            max_p95_ms=d.get("max_p95_ms"),
            max_p99_ms=d.get("max_p99_ms"),
            max_mean_ms=d.get("max_mean_ms"),
            max_error_rate=d.get("max_error_rate"),
            min_throughput_rps=d.get("min_throughput_rps"),
        )

    def any_set(self) -> bool:
        return any(v is not None for v in asdict(self).values())


@dataclass
class GateCheck:
    name: str
    threshold: float
    actual: float
    passed: bool
    comparison: str  # "<=" or ">="


def evaluate(agg: PhaseResult, gates: Gates) -> list[GateCheck]:
    checks: list[GateCheck] = []

    def le(name: str, actual: float, threshold: float | None) -> None:
        if threshold is not None:
            checks.append(GateCheck(name, threshold, actual, actual <= threshold, "<="))

    def ge(name: str, actual: float, threshold: float | None) -> None:
        if threshold is not None:
            checks.append(GateCheck(name, threshold, actual, actual >= threshold, ">="))

    le("p95_ms", agg.lat_ms.get("p95", 0.0), gates.max_p95_ms)
    le("p99_ms", agg.lat_ms.get("p99", 0.0), gates.max_p99_ms)
    le("mean_ms", agg.lat_ms.get("mean", 0.0), gates.max_mean_ms)
    le("error_rate", agg.error_rate, gates.max_error_rate)
    ge("throughput_rps", agg.rps, gates.min_throughput_rps)
    return checks


def all_passed(checks: list[GateCheck]) -> bool:
    return all(c.passed for c in checks)
