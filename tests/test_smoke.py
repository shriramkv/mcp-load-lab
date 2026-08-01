"""End-to-end smoke tests using the bundled example server."""

import asyncio
import sys
from pathlib import Path

import pytest

from mcp_load_lab.client import StdioClient
from mcp_load_lab.gates import Gates, all_passed, evaluate
from mcp_load_lab.metrics import combine, percentile
from mcp_load_lab.runner import Call, Phase, run_scenario

SERVER = str(Path(__file__).resolve().parents[1] / "examples" / "echo_server.py")


def _client() -> StdioClient:
    return StdioClient(command=sys.executable, args=[SERVER])


def test_percentile_interpolates():
    data = [10.0, 20.0, 30.0, 40.0]
    assert percentile(data, 50) == 25.0
    assert percentile(data, 0) == 10.0
    assert percentile(data, 100) == 40.0


def test_percentile_empty_and_single():
    assert percentile([], 95) == 0.0
    assert percentile([7.0], 95) == 7.0


def test_tools_discovery():
    async def go():
        async with _client() as c:
            names = {t["name"] for t in await c.list_tools()}
        return names

    names = asyncio.run(go())
    assert {"echo", "sleep", "fib", "flaky"} <= names


def test_load_run_concurrency_and_gates():
    async def go():
        async with _client() as c:
            phases = [
                Phase("warmup", concurrency=4, requests=20, warmup=True),
                Phase("load", concurrency=16, duration_s=1.0),
            ]
            calls = [Call(tool="sleep", arguments={"ms": 10})]
            return await run_scenario(c, phases, calls, timeout_s=5, seed=1)

    results = asyncio.run(go())
    measured = [p for p in results if not p.warmup]
    agg = combine(measured)
    assert agg.total > 0
    assert agg.ok_count == agg.total  # sleep never errors
    # 16 workers on ~10ms calls should clear well over 100 rps
    checks = evaluate(agg, Gates(min_throughput_rps=100, max_error_rate=0.0))
    assert all_passed(checks)


def test_tool_errors_counted():
    async def go():
        async with _client() as c:
            phases = [Phase("load", concurrency=4, requests=200)]
            calls = [Call(tool="flaky", arguments={"rate": 1.0})]  # always fails
            return await run_scenario(c, phases, calls, seed=2)

    results = asyncio.run(go())
    agg = combine(results)
    assert agg.ok_count == 0
    assert agg.kinds.get("tool_error", 0) == agg.total


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
