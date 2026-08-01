"""The load engine.

Uses a closed-loop (concurrency-bound) model: each phase spins up a fixed
number of workers, and every worker repeatedly issues one ``tools/call`` and
records the result until the phase's time budget or request quota is spent.
This is the standard model for measuring how a server behaves at a given
concurrency level. To describe a ramp, list several phases.
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Any

from .client import BaseClient
from .metrics import PhaseResult, Sample


@dataclass
class Call:
    tool: str
    arguments: dict[str, Any]
    weight: float = 1.0


@dataclass
class Phase:
    name: str
    concurrency: int
    duration_s: float | None = None
    requests: int | None = None
    warmup: bool = False


def _pick(calls: list[Call], rng: random.Random) -> Call:
    if len(calls) == 1:
        return calls[0]
    total = sum(c.weight for c in calls)
    r = rng.uniform(0, total)
    upto = 0.0
    for c in calls:
        upto += c.weight
        if r <= upto:
            return c
    return calls[-1]


async def _one_call(
    client: BaseClient, call: Call, timeout_s: float | None
) -> Sample:
    t0 = time.perf_counter()
    try:
        coro = client.call_tool(call.tool, call.arguments)
        if timeout_s:
            result = await asyncio.wait_for(coro, timeout=timeout_s)
        else:
            result = await coro
        dt = time.perf_counter() - t0
        if result.is_error:
            return Sample(dt, False, "tool_error", _first_text(result.content))
        return Sample(dt, True, "ok")
    except asyncio.TimeoutError:
        return Sample(time.perf_counter() - t0, False, "timeout")
    except Exception as exc:  # noqa: BLE001 - record any failure as a sample
        kind = "rpc_error" if exc.__class__.__name__ == "RPCError" else "exception"
        return Sample(time.perf_counter() - t0, False, kind, str(exc))


def _first_text(content: Any) -> str:
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                return str(block.get("text", ""))[:200]
    return ""


async def run_phase(
    client: BaseClient,
    phase: Phase,
    calls: list[Call],
    timeout_s: float | None = None,
    seed: int | None = None,
) -> PhaseResult:
    if phase.duration_s is None and phase.requests is None:
        raise ValueError(f"phase {phase.name!r} needs duration_s or requests")

    samples: list[Sample] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + phase.duration_s if phase.duration_s else None
    remaining = [phase.requests] if phase.requests is not None else None
    rng = random.Random(seed)

    async def worker(worker_id: int) -> None:
        wrng = random.Random((seed or 0) + worker_id)
        while True:
            if deadline is not None and loop.time() >= deadline:
                return
            if remaining is not None:
                if remaining[0] <= 0:
                    return
                remaining[0] -= 1  # safe: no await between check and decrement
            call = _pick(calls, wrng)
            samples.append(await _one_call(client, call, timeout_s))

    t0 = loop.time()
    await asyncio.gather(*(worker(i) for i in range(phase.concurrency)))
    wall = loop.time() - t0

    result = PhaseResult(
        name=phase.name,
        concurrency=phase.concurrency,
        warmup=phase.warmup,
        wall_s=wall,
    )
    result.samples = samples
    return result.finalize()


async def run_scenario(
    client: BaseClient,
    phases: list[Phase],
    calls: list[Call],
    timeout_s: float | None = None,
    seed: int | None = None,
) -> list[PhaseResult]:
    results: list[PhaseResult] = []
    for phase in phases:
        results.append(
            await run_phase(client, phase, calls, timeout_s=timeout_s, seed=seed)
        )
    return results
