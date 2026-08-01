"""Latency and throughput aggregation.

No third-party dependencies. Percentiles use linear interpolation between
closest ranks (the same method as numpy's default), computed on the sorted
sample of per-request latencies.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from typing import Any


def percentile(sorted_vals: list[float], p: float) -> float:
    """Return the p-th percentile (0..100) of an already-sorted list."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (p / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return sorted_vals[int(k)]
    return sorted_vals[lo] * (hi - k) + sorted_vals[hi] * (k - lo)


@dataclass
class Sample:
    """One completed request."""

    latency_s: float
    ok: bool
    kind: str  # "ok" | "tool_error" | "rpc_error" | "exception" | "timeout"
    detail: str = ""


@dataclass
class PhaseResult:
    name: str
    concurrency: int
    warmup: bool
    wall_s: float
    samples: list[Sample] = field(default_factory=list)

    # --- derived, filled by finalize() ---
    total: int = 0
    ok_count: int = 0
    fail_count: int = 0
    rps: float = 0.0
    error_rate: float = 0.0
    lat_ms: dict[str, float] = field(default_factory=dict)
    kinds: dict[str, int] = field(default_factory=dict)

    def finalize(self) -> "PhaseResult":
        self.total = len(self.samples)
        self.ok_count = sum(1 for s in self.samples if s.ok)
        self.fail_count = self.total - self.ok_count
        self.rps = (self.total / self.wall_s) if self.wall_s > 0 else 0.0
        self.error_rate = (self.fail_count / self.total) if self.total else 0.0

        kinds: dict[str, int] = {}
        for s in self.samples:
            kinds[s.kind] = kinds.get(s.kind, 0) + 1
        self.kinds = kinds

        lat = sorted(s.latency_s * 1000.0 for s in self.samples)
        if lat:
            self.lat_ms = {
                "min": lat[0],
                "mean": sum(lat) / len(lat),
                "p50": percentile(lat, 50),
                "p90": percentile(lat, 90),
                "p95": percentile(lat, 95),
                "p99": percentile(lat, 99),
                "max": lat[-1],
            }
        else:
            self.lat_ms = {k: 0.0 for k in ("min", "mean", "p50", "p90", "p95", "p99", "max")}
        return self

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("samples", None)  # keep report compact; raw samples not serialized
        return d


def combine(phases: list[PhaseResult], name: str = "overall") -> PhaseResult:
    """Merge several phases into one aggregate (used for the non-warmup total)."""
    merged = PhaseResult(
        name=name,
        concurrency=max((p.concurrency for p in phases), default=0),
        warmup=False,
        wall_s=sum(p.wall_s for p in phases),
    )
    for p in phases:
        merged.samples.extend(p.samples)
    return merged.finalize()
