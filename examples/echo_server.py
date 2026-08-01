#!/usr/bin/env python3
"""A tiny, dependency-free async MCP server over stdio, for demos and tests.

It implements just enough of the protocol for mcp-load-lab to drive it:
``initialize``, ``tools/list`` and ``tools/call``. Requests are handled
concurrently (each on its own task), so latency-bound tools like ``sleep``
scale with concurrency the way a real async server would.

Tools:
    echo(text)   -> returns the same text
    sleep(ms)    -> waits ms milliseconds, then returns a note (I/O-bound)
    fib(n)       -> returns the n-th Fibonacci number (CPU-bound)
    flaky(rate)  -> returns isError with probability `rate` (for error testing)
"""

from __future__ import annotations

import asyncio
import json
import random
import sys

PROTOCOL_VERSION = "2025-06-18"

TOOLS = [
    {
        "name": "echo",
        "description": "Echo back the provided text.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "sleep",
        "description": "Sleep for `ms` milliseconds (I/O-bound work).",
        "inputSchema": {
            "type": "object",
            "properties": {"ms": {"type": "number"}},
            "required": ["ms"],
        },
    },
    {
        "name": "fib",
        "description": "Compute the n-th Fibonacci number recursively (CPU-bound).",
        "inputSchema": {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
        },
    },
    {
        "name": "flaky",
        "description": "Fail with probability `rate` (0..1) for error-path testing.",
        "inputSchema": {
            "type": "object",
            "properties": {"rate": {"type": "number"}},
            "required": ["rate"],
        },
    },
]


def _fib(n: int) -> int:
    if n < 2:
        return n
    return _fib(n - 1) + _fib(n - 2)


def _text(s: str) -> dict:
    return {"content": [{"type": "text", "text": s}]}


async def call_tool(name: str, args: dict) -> dict:
    if name == "echo":
        return _text(str(args.get("text", "")))
    if name == "sleep":
        ms = float(args.get("ms", 0))
        await asyncio.sleep(ms / 1000.0)
        return _text(f"slept {ms}ms")
    if name == "fib":
        n = int(args.get("n", 0))
        return _text(str(_fib(n)))
    if name == "flaky":
        rate = float(args.get("rate", 0))
        if random.random() < rate:
            return {"content": [{"type": "text", "text": "injected failure"}],
                    "isError": True}
        return _text("ok")
    return {"content": [{"type": "text", "text": f"unknown tool {name}"}],
            "isError": True}


async def handle(msg: dict, out_lock: asyncio.Lock) -> None:
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if mid is None:
        return  # a notification (e.g. notifications/initialized)

    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "echo-server", "version": "0.1.0"},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = await call_tool(params.get("name", ""), params.get("arguments") or {})
    else:
        await _write({"jsonrpc": "2.0", "id": mid,
                      "error": {"code": -32601, "message": f"method not found: {method}"}},
                     out_lock)
        return

    await _write({"jsonrpc": "2.0", "id": mid, "result": result}, out_lock)


async def _write(obj: dict, out_lock: asyncio.Lock) -> None:
    line = json.dumps(obj) + "\n"
    async with out_lock:
        sys.stdout.write(line)
        sys.stdout.flush()


async def main() -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=2**22)
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)
    out_lock = asyncio.Lock()
    tasks: set[asyncio.Task] = set()

    while True:
        line = await reader.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = asyncio.create_task(handle(msg, out_lock))
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
