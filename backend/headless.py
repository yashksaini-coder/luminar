"""Headless runs: one scenario, one seed, no server.

Model runs use trio's MockClock, so every sleep is skipped and a 60 s scenario takes seconds of
CPU. With the scheduler pinned as well, the same seed gives the same event sequence. Real-engine
runs do socket I/O and therefore run on the wall clock; there the seed fixes the topology, the
fault targets and the publish schedule, not the packet timing.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import orjson
import trio
import trio.testing

from backend.events.types import BaseEvent
from backend.fault.injector import FaultInjector
from backend.scenarios.library import SCENARIOS
from backend.scenarios.runner import ScenarioRunner
from backend.simulation.engine import SimulationEngine
from backend.simulation.node_pool import DEFAULT_TOPIC
from backend.topology.manager import TopologyConfig, TopologyManager


@dataclass
class HeadlessRun:
    sim: SimulationEngine
    faults: FaultInjector
    edges: list[tuple[str, str]]
    events: list[BaseEvent]
    frames: list[tuple[int, dict]] = field(default_factory=list)  # reel: (ms, WebSocket frame)


@contextlib.contextmanager
def _pinned_scheduler(seed: int) -> Iterator[None]:
    """Make trio run ready tasks in a seeded order instead of a random one.

    ponytail: private trio switches, the same two that trio's own Hypothesis plugin sets. If trio
    renames them this raises AttributeError and the determinism test fails, rather than silently
    drifting.
    """
    from trio._core import _run

    old, state = _run._ALLOW_DETERMINISTIC_SCHEDULING, _run._r.getstate()
    _run._ALLOW_DETERMINISTIC_SCHEDULING = True
    _run._r.seed(seed)
    try:
        yield
    finally:
        _run._ALLOW_DETERMINISTIC_SCHEDULING = old
        _run._r.setstate(state)


def _open_reel(run: HeadlessRun, runner: ScenarioRunner) -> None:
    """Start a reel the way a WebSocket connection starts: edges, scenario, snapshot, events."""
    run.frames.append((0, {"type": "edges", "edges": run.edges}))
    run.frames.append((0, {"type": "scenario", **runner.get_status()}))
    _add_state_frames(run)

    def add_event(event: BaseEvent) -> None:
        run.frames.append((int(event.at * 1000), event.to_dict()))

    run.sim.event_bus.sinks.append(add_event)


def _add_state_frames(run: HeadlessRun, with_analytics: bool = False) -> None:
    sim = run.sim
    at = int(sim.clock.time * 1000)
    snapshot = {"type": "snapshot", **sim.get_snapshot()}
    snapshot["gossip"].pop("recent_traces", None)  # same trim as /ws/events
    run.frames.append((at, snapshot))
    if with_analytics:
        analytics = sim.node_pool.gossip.get_analytics(DEFAULT_TOPIC)
        run.frames.append((at, {"type": "analytics", **analytics}))


def write_reel(run: HeadlessRun, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        for t, frame in run.frames:
            fh.write(orjson.dumps({"t": t, "frame": frame}) + b"\n")


def run_scenario(
    scenario_id: str,
    *,
    seed: int,
    n_nodes: int = 20,
    duration: float | None = None,
    engine_kind: str = "model",
    frames: bool = False,
    region_latency: bool = False,
) -> HeadlessRun:
    """Run a scenario to its end and return the simulation with every event it emitted.

    `frames=True` also keeps the frames a WebSocket client would have seen, for `write_reel`.
    """
    scenario = SCENARIOS[scenario_id]
    sim = SimulationEngine(
        n_nodes=n_nodes, engine_kind=engine_kind, seed=seed, region_latency=region_latency
    )
    faults = FaultInjector(sim.event_bus, sim.clock, sim.node_pool, rng=sim.rng)
    sim.node_pool.gossip._fault_injector = faults
    topology = TopologyManager()
    graph = topology.generate(
        TopologyConfig(
            topo_type=scenario.topology_type,
            n_nodes=n_nodes,
            seed=seed,
            **scenario.topology_params,
        )
    )
    edges = topology.graph_to_edges(graph)
    run = HeadlessRun(sim, faults, edges, [])
    sim.event_bus.sinks.append(run.events.append)  # the ring is bounded, a report is not
    runner = ScenarioRunner()
    runner.set_scenario(scenario)
    end = scenario.duration if duration is None else duration

    async def main() -> None:
        sim.wire_topology(edges, topology.graph_layout(graph))
        async with trio.open_nursery() as nursery:
            await sim.start(nursery)
            nursery.start_soon(runner.run, sim.clock, faults)
            if frames:
                _open_reel(run, runner)
            sim.clock.play()
            ticks = 0
            while sim.clock.time < end:
                await trio.sleep(0.1)
                ticks += 1
                if frames and ticks % 5 == 0:
                    _add_state_frames(run, with_analytics=ticks % 20 == 0)
            nursery.cancel_scope.cancel()

    if engine_kind == "model":
        with _pinned_scheduler(seed):
            trio.run(main, clock=trio.testing.MockClock(autojump_threshold=0))
    else:
        trio.run(main)
    return run
