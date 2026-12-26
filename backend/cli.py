"""`luminar run` — run one scenario headless and write a benchmark report.

uv run luminar run --scenario sybil_eclipse --engine model --seed 1 --out report/
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
import time
from pathlib import Path

import orjson

from backend import report
from backend.gossip.base import ENGINE_KINDS, MAX_NODES
from backend.headless import run_scenario, write_reel
from backend.scenarios.library import SCENARIOS


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="luminar", description="Luminar headless runner")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run a scenario headless and write a report")
    run.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    run.add_argument("--engine", choices=ENGINE_KINDS, default="model")
    run.add_argument("--nodes", type=int, default=20)
    run.add_argument("--seed", type=int, default=1)
    run.add_argument("--duration", type=float, help="simulated seconds (default: the scenario's)")
    run.add_argument("--out", type=Path, default=Path("report"), help="output directory")
    run.add_argument(
        "--regions", action="store_true", help="real engine: add virtual-region latency per link"
    )
    run.add_argument("--reel", type=Path, help="also write the run as a replayable .jsonl reel")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not 2 <= args.nodes <= MAX_NODES[args.engine]:
        parser.error(f"--nodes must be 2..{MAX_NODES[args.engine]} for --engine {args.engine}")
    duration = SCENARIOS[args.scenario].duration if args.duration is None else args.duration
    if args.regions and args.engine != "real":
        parser.error("--regions only applies to --engine real")
    if not (math.isfinite(duration) and duration > 0):
        parser.error("--duration must be a positive number of seconds")
    try:  # before the run: a real one takes a minute, too long to lose to a bad path
        args.out.mkdir(parents=True, exist_ok=True)
        if args.reel is not None:
            args.reel.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        parser.error(f"cannot write there: {exc}")
    logging.basicConfig(level=logging.WARNING)
    if args.engine == "real":
        print(f"real hosts run in real time: this takes about {duration:g} s", file=sys.stderr)

    started = time.perf_counter()
    try:
        run = run_scenario(
            args.scenario,
            seed=args.seed,
            n_nodes=args.nodes,
            duration=duration,
            engine_kind=args.engine,
            frames=args.reel is not None,
            region_latency=args.regions,
        )
    except RuntimeError as exc:
        if "uv sync --extra real" in str(exc):
            print(exc, file=sys.stderr)
            return 2
        raise
    result = report.build(run, args.scenario, duration, time.perf_counter() - started)

    stem = args.out / f"{args.scenario}-{args.engine}-seed{args.seed}"
    markdown = report.to_markdown(result)
    stem.with_suffix(".json").write_bytes(orjson.dumps(result, option=orjson.OPT_INDENT_2) + b"\n")
    stem.with_suffix(".md").write_text(markdown)
    if args.reel is not None:
        write_reel(run, args.reel)
    print(markdown)
    print(f"wrote {stem}.json and {stem}.md", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
