"""Load a scenario from a JSON or TOML file into runner/gate objects.

Scenario shape (JSON shown; TOML is equivalent)::

    {
      "name": "echo-steady",
      "transport": {
        "type": "stdio",
        "command": "python",
        "args": ["examples/echo_server.py"]
      },
      "calls": [
        {"tool": "sleep", "arguments": {"ms": 20}, "weight": 3},
        {"tool": "echo",  "arguments": {"text": "ping"}, "weight": 1}
      ],
      "phases": [
        {"name": "warmup", "concurrency": 4,  "duration_s": 2, "warmup": true},
        {"name": "steady", "concurrency": 32, "duration_s": 10}
      ],
      "timeout_s": 30,
      "gates": {
        "max_p95_ms": 250,
        "max_error_rate": 0.01,
        "min_throughput_rps": 100
      }
    }
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .gates import Gates
from .runner import Call, Phase


@dataclass
class Scenario:
    name: str
    transport: dict[str, Any]
    calls: list[Call]
    phases: list[Phase]
    gates: Gates
    timeout_s: float | None = None
    seed: int | None = None


def _load_raw(path: str) -> dict[str, Any]:
    p = Path(path)
    text = p.read_bytes()
    if p.suffix.lower() == ".toml":
        return tomllib.loads(text.decode("utf-8"))
    return json.loads(text)


def parse_scenario(data: dict[str, Any], name_hint: str = "scenario") -> Scenario:
    transport = data.get("transport")
    if not isinstance(transport, dict):
        raise ValueError("scenario needs a 'transport' object")

    raw_calls = data.get("calls") or []
    if not raw_calls:
        raise ValueError("scenario needs at least one entry in 'calls'")
    calls = [
        Call(
            tool=c["tool"],
            arguments=c.get("arguments", {}),
            weight=float(c.get("weight", 1.0)),
        )
        for c in raw_calls
    ]

    raw_phases = data.get("phases") or []
    if not raw_phases:
        raise ValueError("scenario needs at least one entry in 'phases'")
    phases = [
        Phase(
            name=ph.get("name", f"phase{i}"),
            concurrency=int(ph["concurrency"]),
            duration_s=ph.get("duration_s"),
            requests=ph.get("requests"),
            warmup=bool(ph.get("warmup", False)),
        )
        for i, ph in enumerate(raw_phases)
    ]

    return Scenario(
        name=data.get("name", name_hint),
        transport=transport,
        calls=calls,
        phases=phases,
        gates=Gates.from_dict(data.get("gates")),
        timeout_s=data.get("timeout_s"),
        seed=data.get("seed"),
    )


def load_scenario(path: str) -> Scenario:
    return parse_scenario(_load_raw(path), name_hint=Path(path).stem)
