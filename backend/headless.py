"""Headless runs: one scenario, one seed, no server.

Model runs use trio's MockClock, so every sleep is skipped and a 60 s scenario takes seconds of
CPU. With the scheduler pinned as well, the same seed gives the same event sequence. Real-engine
runs do socket I/O and therefore run on the wall clock; there the seed fixes the topology, the
fault targets and the publish schedule, not the packet timing.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import trio
import trio.testing

from backend.events.types import BaseEvent
from backend.fault.injector import FaultInjector
from backend.scenarios.library import SCENARIOS
from backend.scenarios.runner import ScenarioRunner
from backend.simulation.engine import SimulationEngine
from backend.topology.manager import TopologyConfig, TopologyManager


@dataclass
class HeadlessRun:
    sim: SimulationEngine
    faults: FaultInjector
    edges: list[tuple[str, str]]
    events: list[BaseEvent]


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


def run_scenario(
    scenario_id: str,
    *,
    seed: int,
    n_nodes: int = 20,
    duration: float | None = None,
    engine_kind: str = "model",
    on_start: Callable[[HeadlessRun], None] | None = None,
) -> HeadlessRun:
    """Run a scenario to its end and return the simulation with every event it emitted."""
    scenario = SCENARIOS[scenario_id]
    sim = SimulationEngine(n_nodes=n_nodes, engine_kind=engine_kind, seed=seed)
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
        if on_start is not None:
            on_start(run)
        async with trio.open_nursery() as nursery:
            await sim.start(nursery)
            nursery.start_soon(runner.run, sim.clock, faults)
            sim.clock.play()
            while sim.clock.time < end:
                await trio.sleep(0.1)
            nursery.cancel_scope.cancel()

    if engine_kind == "model":
        with _pinned_scheduler(seed):
            trio.run(main, clock=trio.testing.MockClock(autojump_threshold=0))
    else:
        trio.run(main)
    return run
