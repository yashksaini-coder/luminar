"""Benchmark metrics for one finished run, computed the same way for the model and real engines.

Everything here reads events and message traces only, so a number means the same thing whichever
engine produced it.
"""

from __future__ import annotations

import math
import os
import platform
import subprocess
from pathlib import Path

from backend.events.types import FaultCleared, FaultInjected, GossipGraft, GossipPrune
from backend.headless import HeadlessRun
from backend.peers import is_honest

SETTLE_S = 3.0  # a message published this close to the end has not finished propagating


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile, or None for no data."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * pct / 100) - 1)]


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


def sybil_prune_times(run: HeadlessRun) -> dict[str, float | None]:
    """Sybil → seconds from its first GRAFT until the last honest peer pruned it.

    None if some honest peer that meshed with it never pruned it.
    """
    grafted: dict[str, float] = {}
    holders: dict[str, set[str]] = {}
    done: dict[str, float] = {}
    for e in run.events:
        if isinstance(e, GossipGraft):
            pair = (e.from_peer, e.to_peer)
        elif isinstance(e, GossipPrune):
            pair = (e.to_peer, e.from_peer)
        else:
            continue
        sybil = next((p for p in pair if p.startswith("sybil-")), None)
        if sybil is None:
            continue
        honest = pair[0] if pair[1] == sybil else pair[1]
        if isinstance(e, GossipGraft):
            grafted.setdefault(sybil, e.at)
            holders.setdefault(sybil, set()).add(honest)
        elif e.to_peer == sybil:
            holders.get(sybil, set()).discard(honest)
            if not holders.get(sybil):
                done[sybil] = e.at
    return {s: _round(done[s] - t) if not holders[s] else None for s, t in grafted.items()}


def arrival_ms(hops: list[dict]) -> list[float]:
    """Publish → receipt per mesh delivery, by summing per-hop latency along each path.

    The model's hop timestamps only move once per 100 ms clock tick, so they cannot resolve
    propagation; hop latencies can. IWANT pulls and replays wait for a heartbeat or a reconnect
    and are not mesh propagation.
    """
    at: dict[str, float] = {}
    out = []
    for hop in hops:
        if hop["via"] == "origin":
            at[hop["peer"]] = 0.0
        elif hop["via"] == "mesh" and hop["from"] in at:
            at[hop["peer"]] = at[hop["from"]] + hop["latency_ms"]
            out.append(at[hop["peer"]])
    return out


def _delivery(traces: list, honest: set[str]) -> float | None:
    ratios = [t.delivery_ratio(honest) for t in traces]
    return _round(sum(ratios) / len(ratios)) if ratios else None


def metrics(run: HeadlessRun) -> dict:
    nodes = run.sim.node_pool
    honest = {n["peer_id"] for n in nodes.get_all_status() if is_honest(n["peer_id"])}
    end = run.sim.clock.time
    traces = [t for t in list(nodes.gossip._traces.values()) if t.created_at < end - SETTLE_S]
    start_attack = min((e.at for e in run.events if isinstance(e, FaultInjected)), default=None)
    end_attack = max((e.at for e in run.events if isinstance(e, FaultCleared)), default=end)
    attacked = [
        t for t in traces if start_attack is not None and start_attack <= t.created_at < end_attack
    ]
    calm = [t for t in traces if start_attack is None or t.created_at < start_attack - SETTLE_S]
    prunes = sybil_prune_times(run)
    finished = [v for v in prunes.values() if v is not None]
    arrivals = [ms for t in traces for ms in arrival_ms(t.hops)]
    return {
        "peers": len(honest),
        "links": len(run.edges),
        "messages": len(traces),
        "sybils": len(prunes),
        "sybils_pruned": len(finished),
        "time_to_prune_sybil_s": {
            "median": percentile(finished, 50),
            "max": max(finished, default=None),
        },
        "delivery_ratio_before_attack": _delivery(calm, honest),
        "delivery_ratio_under_attack": _delivery(attacked, honest),
        "propagation_ms": {
            "p50": _round(percentile(arrivals, 50), 1),
            "p95": _round(percentile(arrivals, 95), 1),
        },
        "duplicates_per_message": _round(
            sum(t.duplicates for t in traces) / len(traces) if traces else None, 2
        ),
    }


def _git(*args: str) -> str:
    try:
        root = Path(__file__).parent.parent
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def machine() -> dict:
    cpu = platform.processor() or platform.machine()
    memory_gb = None
    try:
        cpu = next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        )
        memory_gb = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (OSError, ValueError, StopIteration):
        pass  # not Linux: the generic names above are what the platform offers
    return {
        "cpu": cpu,
        "cores": os.cpu_count(),
        "memory_gb": memory_gb,
        "os": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
    }


def build(run: HeadlessRun, scenario: str, duration: float, wall_s: float) -> dict:
    sim = run.sim
    config = {
        "scenario": scenario,
        "engine": sim.engine_kind,
        "nodes": sim.node_pool.node_count,
        "seed": sim.seed,
        "duration_s": duration,
        "commit": _git("rev-parse", "HEAD") or "unknown",
        "uncommitted_changes": bool(_git("status", "--porcelain", "--", "backend", "packages")),
    }
    if sim.engine_kind == "real":
        from importlib.metadata import version

        config["libp2p"] = version("libp2p")
        config["region_latency"] = sim.region_latency
    return {
        "config": config,
        "metrics": metrics(run),
        "machine": machine(),
        "wall_s": round(wall_s, 1),
    }


def _cell(value: object, unit: str = "") -> str:
    return "n/a" if value is None else f"{value}{unit}"


def to_markdown(report: dict) -> str:
    c, m, h = report["config"], report["metrics"], report["machine"]
    prune, prop = m["time_to_prune_sybil_s"], m["propagation_ms"]
    engine = "Python model, 5-50 ms per hop"
    if c["engine"] == "real":
        links = "virtual-region latency per link" if c["region_latency"] else "plain loopback links"
        engine = f"real py-libp2p {c['libp2p']} hosts, {links}"
    repeat = (
        "Model runs are deterministic: this command gives these exact numbers on any machine."
        if c["engine"] == "model"
        else "Real hosts exchange real packets: the seed fixes the topology, the attack and the "
        "publish schedule, while timings vary a little from run to run."
    )
    rows = [
        ("Time to prune a Sybil, median", _cell(prune["median"], " s")),
        ("Time to prune a Sybil, slowest", _cell(prune["max"], " s")),
        ("Sybils pruned", f"{m['sybils_pruned']} of {m['sybils']}"),
        ("Delivery ratio before the attack", _cell(m["delivery_ratio_before_attack"])),
        ("Delivery ratio under attack", _cell(m["delivery_ratio_under_attack"])),
        ("Propagation p50", _cell(prop["p50"], " ms")),
        ("Propagation p95", _cell(prop["p95"], " ms")),
        ("Duplicates per message", _cell(m["duplicates_per_message"])),
        ("Messages measured", _cell(m["messages"])),
        ("Honest peers / links", f"{m['peers']} / {m['links']}"),
    ]
    command = (
        f"uv run luminar run --scenario {c['scenario']} --engine {c['engine']} "
        f"--nodes {c['nodes']} --seed {c['seed']} --duration {c['duration_s']:g}"
        + (" --regions" if c.get("region_latency") else "")
    )
    commit = c["commit"][:12] + (" plus uncommitted changes" if c["uncommitted_changes"] else "")
    return "\n".join(
        [
            f"# {c['scenario']} on the {c['engine']} engine",
            "",
            f"Engine: {engine}. Nodes: {c['nodes']}. Seed: {c['seed']}. Commit: `{commit}`.",
            "",
            "| metric | value |",
            "|---|---|",
            *(f"| {k} | {v} |" for k, v in rows),
            "",
            "```bash",
            command,
            "```",
            "",
            repeat,
            "",
            f"Machine: {h['cpu']}, {h['cores']} threads, {_cell(h['memory_gb'], ' GB')} RAM, "
            f"{h['os']}, Python {h['python']}. Wall time {report['wall_s']} s.",
            "",
        ]
    )
