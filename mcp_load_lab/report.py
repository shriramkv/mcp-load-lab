"""Human-readable console tables and machine-readable JSON output."""

from __future__ import annotations

import json
import sys
from typing import Any

from .gates import GateCheck
from .metrics import PhaseResult


def _fmt(v: float) -> str:
    return f"{v:.1f}"


def print_phase_table(phases: list[PhaseResult], stream=sys.stdout) -> None:
    header = [
        "phase", "conc", "reqs", "rps", "ok%",
        "mean", "p50", "p90", "p95", "p99", "max",
    ]
    rows: list[list[str]] = []
    for p in phases:
        ok_pct = (100.0 * p.ok_count / p.total) if p.total else 0.0
        tag = f"{p.name}*" if p.warmup else p.name
        rows.append([
            tag,
            str(p.concurrency),
            str(p.total),
            _fmt(p.rps),
            _fmt(ok_pct),
            _fmt(p.lat_ms["mean"]),
            _fmt(p.lat_ms["p50"]),
            _fmt(p.lat_ms["p90"]),
            _fmt(p.lat_ms["p95"]),
            _fmt(p.lat_ms["p99"]),
            _fmt(p.lat_ms["max"]),
        ])

    widths = [len(h) for h in header]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def line(cells: list[str]) -> str:
        return "  ".join(c.ljust(widths[i]) for i, c in enumerate(cells))

    print(line(header), file=stream)
    print("  ".join("-" * w for w in widths), file=stream)
    for row in rows:
        print(line(row), file=stream)
    print("\n(latencies in ms; * = warmup, excluded from gates)", file=stream)


def print_kinds(agg: PhaseResult, stream=sys.stdout) -> None:
    non_ok = {k: v for k, v in agg.kinds.items() if k != "ok"}
    if non_ok:
        parts = ", ".join(f"{k}={v}" for k, v in sorted(non_ok.items()))
        print(f"\nfailures: {parts}", file=stream)


def print_gates(checks: list[GateCheck], stream=sys.stdout) -> None:
    if not checks:
        return
    print("\ngates:", file=stream)
    for c in checks:
        status = "PASS" if c.passed else "FAIL"
        print(
            f"  [{status}] {c.name} {c.comparison} {_fmt(c.threshold)} "
            f"(actual {_fmt(c.actual)})",
            file=stream,
        )


def build_json_report(
    scenario_name: str,
    phases: list[PhaseResult],
    aggregate: PhaseResult,
    checks: list[GateCheck],
) -> dict[str, Any]:
    return {
        "scenario": scenario_name,
        "phases": [p.to_dict() for p in phases],
        "aggregate": aggregate.to_dict(),
        "gates": [
            {
                "name": c.name,
                "comparison": c.comparison,
                "threshold": c.threshold,
                "actual": c.actual,
                "passed": c.passed,
            }
            for c in checks
        ],
        "passed": all(c.passed for c in checks),
    }


def write_json_report(path: str, report: dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")
