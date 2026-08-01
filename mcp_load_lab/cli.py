"""Command line interface for mcp-load-lab.

Subcommands:

    run    <scenario.json|.toml>   run a scenario file (with CLI overrides)
    quick                          ad-hoc run without a config file
    tools                          connect and list the server's tools
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from . import __version__
from .client import make_client
from .config import Scenario, load_scenario
from .gates import Gates, all_passed, evaluate
from .metrics import combine
from .report import (
    build_json_report,
    print_gates,
    print_kinds,
    print_phase_table,
    write_json_report,
)
from .runner import Call, Phase, run_scenario


def _parse_arg_token(token: str) -> tuple[str, Any]:
    """Parse ``key=value`` where value is coerced json -> int/float/bool/str."""
    if "=" not in token:
        raise argparse.ArgumentTypeError(f"expected key=value, got {token!r}")
    key, _, raw = token.partition("=")
    try:
        return key, json.loads(raw)
    except json.JSONDecodeError:
        return key, raw


def _split_command(cmd: str) -> tuple[str, list[str]]:
    import shlex

    parts = shlex.split(cmd)
    if not parts:
        raise SystemExit("empty --stdio command")
    return parts[0], parts[1:]


async def _cmd_tools(args: argparse.Namespace) -> int:
    transport = _transport_from_args(args)
    client = make_client(transport)
    async with client:
        tools = await client.list_tools()
    if args.json:
        print(json.dumps(tools, indent=2))
    else:
        if not tools:
            print("(no tools reported)")
        for t in tools:
            name = t.get("name", "?")
            desc = (t.get("description") or "").strip().splitlines()
            first = desc[0] if desc else ""
            print(f"{name}\t{first}")
    return 0


def _transport_from_args(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "stdio", None):
        cmd, cargs = _split_command(args.stdio)
        return {"type": "stdio", "command": cmd, "args": cargs}
    if getattr(args, "http", None):
        return {"type": "http", "url": args.http}
    raise SystemExit("provide --stdio '<command>' or --http <url>")


async def _run_scenario_obj(scenario: Scenario, json_out: str | None) -> int:
    client = make_client(scenario.transport)
    async with client:
        results = await run_scenario(
            client,
            scenario.phases,
            scenario.calls,
            timeout_s=scenario.timeout_s,
            seed=scenario.seed,
        )

    measured = [p for p in results if not p.warmup] or results
    aggregate = combine(measured)
    checks = evaluate(aggregate, scenario.gates)

    print(f"scenario: {scenario.name}\n")
    print_phase_table(results)
    print_kinds(aggregate)
    print_gates(checks)

    if json_out:
        report = build_json_report(scenario.name, results, aggregate, checks)
        write_json_report(json_out, report)
        print(f"\nwrote {json_out}")

    if checks and not all_passed(checks):
        print("\nRESULT: gates FAILED", file=sys.stderr)
        return 1
    print("\nRESULT: ok")
    return 0


async def _cmd_run(args: argparse.Namespace) -> int:
    scenario = load_scenario(args.scenario)
    # CLI overrides
    if args.concurrency or args.duration or args.requests:
        conc = args.concurrency or scenario.phases[-1].concurrency
        scenario.phases = [
            Phase(
                name="cli",
                concurrency=conc,
                duration_s=args.duration,
                requests=args.requests,
            )
        ]
    gate_over = _gates_from_args(args)
    if gate_over.any_set():
        scenario.gates = gate_over
    return await _run_scenario_obj(scenario, args.json)


async def _cmd_quick(args: argparse.Namespace) -> int:
    transport = _transport_from_args(args)
    arguments = dict(args.arg or [])
    calls = [Call(tool=args.tool, arguments=arguments)]
    phases: list[Phase] = []
    if args.warmup:
        phases.append(
            Phase(name="warmup", concurrency=args.concurrency,
                  duration_s=args.warmup, warmup=True)
        )
    phases.append(
        Phase(
            name="load",
            concurrency=args.concurrency,
            duration_s=args.duration,
            requests=args.requests,
        )
    )
    scenario = Scenario(
        name=args.name or f"quick-{args.tool}",
        transport=transport,
        calls=calls,
        phases=phases,
        gates=_gates_from_args(args),
        timeout_s=args.timeout,
    )
    return await _run_scenario_obj(scenario, args.json)


def _gates_from_args(args: argparse.Namespace) -> Gates:
    return Gates(
        max_p95_ms=getattr(args, "max_p95", None),
        max_p99_ms=getattr(args, "max_p99", None),
        max_mean_ms=getattr(args, "max_mean", None),
        max_error_rate=getattr(args, "max_error_rate", None),
        min_throughput_rps=getattr(args, "min_rps", None),
    )


def _add_transport_flags(p: argparse.ArgumentParser) -> None:
    g = p.add_mutually_exclusive_group()
    g.add_argument("--stdio", metavar="CMD",
                   help="launch a stdio MCP server, e.g. --stdio 'python server.py'")
    g.add_argument("--http", metavar="URL",
                   help="connect to a streamable-HTTP MCP endpoint")


def _add_gate_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--max-p95", type=float, dest="max_p95", metavar="MS")
    p.add_argument("--max-p99", type=float, dest="max_p99", metavar="MS")
    p.add_argument("--max-mean", type=float, dest="max_mean", metavar="MS")
    p.add_argument("--max-error-rate", type=float, dest="max_error_rate", metavar="RATE")
    p.add_argument("--min-rps", type=float, dest="min_rps", metavar="RPS")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-load-lab",
        description="Load and latency harness for Model Context Protocol servers.",
    )
    parser.add_argument("--version", action="version",
                        version=f"mcp-load-lab {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="run a scenario file")
    p_run.add_argument("scenario", help="path to scenario .json or .toml")
    p_run.add_argument("--json", metavar="PATH", help="write a JSON report")
    p_run.add_argument("--concurrency", type=int, help="override: single phase concurrency")
    p_run.add_argument("--duration", type=float, metavar="S", help="override: seconds")
    p_run.add_argument("--requests", type=int, help="override: total request count")
    _add_gate_flags(p_run)
    p_run.set_defaults(func=_cmd_run)

    p_quick = sub.add_parser("quick", help="ad-hoc run without a config file")
    _add_transport_flags(p_quick)
    p_quick.add_argument("--tool", required=True, help="tool name to call")
    p_quick.add_argument("--arg", type=_parse_arg_token, action="append",
                         metavar="KEY=VALUE", help="tool argument (repeatable)")
    p_quick.add_argument("--concurrency", type=int, default=8)
    p_quick.add_argument("--duration", type=float, metavar="S")
    p_quick.add_argument("--requests", type=int)
    p_quick.add_argument("--warmup", type=float, metavar="S",
                         help="warmup seconds (excluded from gates)")
    p_quick.add_argument("--timeout", type=float, metavar="S", help="per-call timeout")
    p_quick.add_argument("--name", help="scenario name for the report")
    p_quick.add_argument("--json", metavar="PATH", help="write a JSON report")
    _add_gate_flags(p_quick)
    p_quick.set_defaults(func=_cmd_quick)

    p_tools = sub.add_parser("tools", help="list the server's tools and exit")
    _add_transport_flags(p_tools)
    p_tools.add_argument("--json", action="store_true", help="emit raw JSON")
    p_tools.set_defaults(func=_cmd_tools)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "quick" and args.duration is None and args.requests is None:
        parser.error("quick: provide --duration S or --requests N")
    try:
        return asyncio.run(args.func(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
