"""A minimal async MCP client built for load generation.

Two transports are supported:

* ``stdio`` -- launches the server as a subprocess and speaks newline-delimited
  JSON-RPC 2.0 over stdin/stdout. Requires no third-party packages. Multiple
  requests are multiplexed over the single pipe using distinct request ids,
  so a server that handles requests concurrently will show real concurrency.

* ``http`` -- POSTs JSON-RPC to a streamable-HTTP MCP endpoint. Requires the
  optional ``httpx`` dependency (``pip install mcp-load-lab[http]``). A shared,
  pooled client is used so connection reuse reflects a realistic caller.

The client intentionally implements only what a load harness needs:
``initialize`` + ``notifications/initialized``, ``tools/list`` and
``tools/call``.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "mcp-load-lab", "version": "0.1.0"}


class MCPError(Exception):
    """Raised for protocol- or transport-level failures."""


class RPCError(MCPError):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.data = data


class ToolResult:
    """Outcome of a ``tools/call``."""

    __slots__ = ("content", "is_error", "raw")

    def __init__(self, content: Any, is_error: bool, raw: dict[str, Any]):
        self.content = content
        self.is_error = is_error
        self.raw = raw


class BaseClient:
    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def initialize(self) -> dict[str, Any]: ...
    async def list_tools(self) -> list[dict[str, Any]]: ...
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...

    async def __aenter__(self):
        await self.start()
        await self.initialize()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    @staticmethod
    def _parse_tool_result(result: dict[str, Any]) -> ToolResult:
        return ToolResult(
            content=result.get("content"),
            is_error=bool(result.get("isError", False)),
            raw=result,
        )


class StdioClient(BaseClient):
    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ):
        self.command = command
        self.args = args or []
        self.env = {**os.environ, **(env or {})}
        self.cwd = cwd
        self._proc: asyncio.subprocess.Process | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._write_lock = asyncio.Lock()
        self._reader_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._proc = await asyncio.create_subprocess_exec(
            self.command,
            *self.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=self.env,
            cwd=self.cwd,
            limit=2**22,  # allow large tool responses on a single line
        )
        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        assert self._proc and self._proc.stdout
        try:
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                mid = msg.get("id")
                if mid is None:
                    continue  # server notification / request; ignored by the harness
                fut = self._pending.pop(mid, None)
                if fut and not fut.done():
                    fut.set_result(msg)
        finally:
            # Fail anything still waiting so callers don't hang on server exit.
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(MCPError("server closed stdout"))
            self._pending.clear()

    async def _send(self, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
        assert self._proc and self._proc.stdin
        mid = next(self._ids)
        payload = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            payload["params"] = params
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        data = (json.dumps(payload) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()
        msg = await fut
        if "error" in msg:
            err = msg["error"]
            raise RPCError(err.get("code", -1), err.get("message", ""), err.get("data"))
        return msg.get("result", {})

    async def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self._proc and self._proc.stdin
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        data = (json.dumps(payload) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()

    async def initialize(self) -> dict[str, Any]:
        result = await self._send(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        )
        await self._notify("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self._send("tools/list", {})
        return result.get("tools", [])

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        result = await self._send("tools/call", {"name": name, "arguments": arguments})
        return self._parse_tool_result(result)

    async def close(self) -> None:
        if self._reader_task:
            self._reader_task.cancel()
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                self._proc.kill()


class HttpClient(BaseClient):
    def __init__(self, url: str, headers: dict[str, str] | None = None):
        self.url = url
        self.headers = headers or {}
        self._ids = itertools.count(1)
        self._session_id: str | None = None
        self._client = None  # lazily created httpx.AsyncClient

    async def start(self) -> None:
        try:
            import httpx  # noqa: F401
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise MCPError(
                "HTTP transport requires httpx. Install with: pip install mcp-load-lab[http]"
            ) from exc
        import httpx

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0),
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=None),
        )

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        return h

    @staticmethod
    def _extract_json(resp) -> dict[str, Any]:
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            # Return the last JSON `data:` line of the SSE stream.
            last: dict[str, Any] = {}
            for raw in resp.text.splitlines():
                if raw.startswith("data:"):
                    chunk = raw[5:].strip()
                    if chunk:
                        try:
                            last = json.loads(chunk)
                        except json.JSONDecodeError:
                            pass
            return last
        return resp.json()

    async def _send(self, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
        assert self._client is not None
        mid = next(self._ids)
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            payload["params"] = params
        resp = await self._client.post(self.url, json=payload, headers=self._headers())
        sid = resp.headers.get("mcp-session-id")
        if sid:
            self._session_id = sid
        resp.raise_for_status()
        msg = self._extract_json(resp)
        if "error" in msg:
            err = msg["error"]
            raise RPCError(err.get("code", -1), err.get("message", ""), err.get("data"))
        return msg.get("result", {})

    async def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self._client is not None
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._client.post(self.url, json=payload, headers=self._headers())

    async def initialize(self) -> dict[str, Any]:
        result = await self._send(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        )
        await self._notify("notifications/initialized")
        return result

    async def list_tools(self) -> list[dict[str, Any]]:
        result = await self._send("tools/list", {})
        return result.get("tools", [])

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        result = await self._send("tools/call", {"name": name, "arguments": arguments})
        return self._parse_tool_result(result)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()


def make_client(transport: dict[str, Any]) -> BaseClient:
    """Build a client from a transport spec dict."""
    ttype = transport.get("type", "stdio")
    if ttype == "stdio":
        if not transport.get("command"):
            raise MCPError("stdio transport requires a 'command'")
        return StdioClient(
            command=transport["command"],
            args=transport.get("args", []),
            env=transport.get("env"),
            cwd=transport.get("cwd"),
        )
    if ttype == "http":
        if not transport.get("url"):
            raise MCPError("http transport requires a 'url'")
        return HttpClient(url=transport["url"], headers=transport.get("headers"))
    raise MCPError(f"unknown transport type: {ttype!r}")
