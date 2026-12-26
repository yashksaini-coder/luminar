"""Real-mode tests: actual py-libp2p hosts on loopback, small N, wall-clock time."""

from __future__ import annotations

from contextlib import asynccontextmanager
from itertools import combinations

import pytest
import trio

pytest.importorskip("libp2p")

from backend.events.types import (
    FaultCleared,
    FaultInjected,
    GossipIHave,
    GossipIWant,
    GossipMessage,
    GossipPrune,
    PeerRecovered,
)
from backend.fault.injector import FaultInjector
from backend.gossip.base import CapacityError
from backend.headless import run_scenario
from backend.simulation.engine import SimulationEngine
from backend.simulation.node_pool import DEFAULT_TOPIC as TOPIC
from backend.simulation.node_pool import NodeState


class Net:
    def __init__(self, n: int, edges: list[tuple[str, str]]) -> None:
        self.sim = SimulationEngine(n_nodes=n, engine_kind="real", seed=5)
        self.gossip = self.sim.node_pool.gossip
        self.faults = FaultInjector(
            self.sim.event_bus, self.sim.clock, self.sim.node_pool, rng=self.sim.rng
        )
        self.gossip._fault_injector = self.faults
        self.events: list = []
        self.sim.event_bus.sinks.append(self.events.append)
        self.sim.node_pool.wire_topology(edges)

    def of(self, cls):
        return [e for e in self.events if isinstance(e, cls)]

    def links(self, name: str) -> set[str]:
        peer = self.gossip._peers[name]
        return {self.gossip.name_of(i) for i in peer.connected()} if peer.alive else set()

    async def until(self, cond, timeout: float = 10.0) -> None:
        with trio.fail_after(timeout):
            while not cond():
                await trio.sleep(0.02)

    async def meshed(self, names: list[str], degree: int = 1) -> None:
        def ok():
            self.gossip.refresh_views()
            mesh = self.gossip.get_mesh_state(TOPIC)
            return all(len(mesh[n]) >= degree for n in names)

        await self.until(ok)

    async def publish(self, origin: str) -> str:
        return await self.gossip.publish(origin, TOPIC, None)

    def delivered(self, msg_id: str) -> set[str]:
        return {h["peer"] for h in self.gossip.get_trace(msg_id)["hops"]}


def full(names) -> list[tuple[str, str]]:
    return list(combinations(names, 2))


@asynccontextmanager
async def network(n: int, edges: list[tuple[str, str]] | None = None):
    names = [f"peer-{i}" for i in range(n)]
    net = Net(n, edges or full(names))
    async with trio.open_nursery() as nursery:
        await nursery.start(net.sim.clock.run)
        await net.gossip.start(nursery)
        net.sim.clock.play()
        await net.meshed(names)
        yield net
        nursery.cancel_scope.cancel()


async def test_message_travels_a_line_hop_by_hop():
    line = [("peer-0", "peer-1"), ("peer-1", "peer-2"), ("peer-2", "peer-3")]
    async with network(4, line) as net:
        msg_id = await net.publish("peer-0")
        await net.until(lambda: len(net.delivered(msg_id)) == 4)
        hops = {h["peer"]: (h["from"], h["hop"]) for h in net.gossip.get_trace(msg_id)["hops"]}
        assert hops == {
            "peer-0": (None, 0),
            "peer-1": ("peer-0", 1),
            "peer-2": ("peer-1", 2),
            "peer-3": ("peer-2", 3),
        }
        assert net.gossip.received["peer-3"] == 1
        assert net.gossip.get_analytics(TOPIC)["avg_delivery_ratio"] == 1.0
        net.gossip.refresh_views()
        detail = net.gossip.get_score_detail(TOPIC, "peer-0")
        assert detail["source"] == "py-libp2p PeerScorer"
        assert detail["p2_first_delivery"] > 0
        assert net.gossip.tracer.errors == 0


async def test_ihave_reaches_peers_outside_the_mesh():
    async with network(12) as net:  # 11 neighbours, mesh capped at 8: some are gossip-only
        await net.publish("peer-0")
        await net.until(lambda: net.of(GossipIHave))
        assert net.of(GossipIHave)[0].msg_ids == ["msg-1"]


async def test_iwant_pulls_a_message_the_mesh_did_not_deliver():
    """With empty meshes nothing is forwarded: only IHAVE/IWANT can bring the message."""
    async with network(3) as net:
        for peer in net.gossip._peers.values():
            peer.router.degree = peer.router.degree_low = 0
            peer.router.mesh[TOPIC].clear()
        msg_id = await net.publish("peer-1")
        await net.until(lambda: "peer-0" in net.delivered(msg_id))
        hop = next(h for h in net.gossip.get_trace(msg_id)["hops"] if h["peer"] == "peer-0")
        assert hop["via"] == "iwant"
        assert "peer-0" in {e.from_peer for e in net.of(GossipIWant)}


async def test_clock_is_pinned_to_wall_time():
    async with network(2) as net:
        net.sim.clock.speed = 50
        assert net.sim.clock.speed == 1.0


async def test_reset_forgets_messages_but_keeps_the_mesh():
    async with network(3) as net:
        msg_id = await net.publish("peer-0")
        await net.until(lambda: len(net.delivered(msg_id)) == 3)
        net.gossip.reset()
        assert net.gossip.get_recent_traces() == []
        await net.meshed(["peer-0", "peer-1", "peer-2"])
        again = await net.publish("peer-1")
        assert again == "msg-1"
        await net.until(lambda: len(net.delivered(again)) == 3)


async def test_drop_stops_the_host_and_clear_restarts_it():
    async with network(3) as net:
        fault = await net.faults.drop_peer("peer-0")
        assert not net.gossip._peers["peer-0"].alive
        await net.until(lambda: "peer-0" not in net.links("peer-1") | net.links("peer-2"))
        with pytest.raises(RuntimeError, match="not running"):
            await net.publish("peer-0")

        assert await net.faults.clear_fault(fault)
        assert net.of(PeerRecovered)
        await net.until(lambda: net.links("peer-0") == {"peer-1", "peer-2"})
        await net.meshed(["peer-0"])
        assert net.sim.node_pool.get_node("peer-0").state != NodeState.FAILED
        msg_id = await net.publish("peer-0")
        await net.until(lambda: len(net.delivered(msg_id)) == 3)


async def test_partition_disconnects_and_refuses_redials():
    left, right = ["peer-0", "peer-1"], ["peer-2", "peer-3"]
    async with network(4) as net:
        fault = await net.faults.inject_partition(left, right)
        await net.until(lambda: not (net.links("peer-0") | net.links("peer-1")) & set(right))
        msg_id = await net.publish("peer-0")
        await trio.sleep(1.5)  # several reconcile passes: long enough for a redial
        assert not net.links("peer-0") & set(right)
        assert net.delivered(msg_id) == set(left)

        await net.faults.clear_fault(fault)
        await net.until(lambda: net.links("peer-0") >= set(right))
        assert [type(e) for e in net.events if e.category == "fault"] == [
            FaultInjected,
            FaultCleared,
        ]


async def test_latency_delays_one_link():
    async with network(2) as net:

        async def hop_ms() -> float:
            msg_id = await net.publish("peer-0")
            await net.until(lambda: len(net.delivered(msg_id)) == 2)
            return net.gossip.get_trace(msg_id)["hops"][1]["latency_ms"]

        assert await hop_ms() < 150
        await net.faults.inject_latency("peer-0", "peer-1", 300, jitter_ms=50)
        assert 250 <= await hop_ms() < 500


async def test_sybil_is_pruned_by_py_libp2ps_scorer():
    async with network(6) as net:
        fault = await net.faults.inject_sybil(1, TOPIC)

        def pruned():
            return [e for e in net.of(GossipPrune) if e.to_peer == "sybil-0"]

        await net.until(lambda: len(pruned()) >= 4)  # every victim
        assert {e.reason for e in pruned()} == {"score"}
        observers = [
            p.router.scorer.score(net.gossip._peers["sybil-0"].id, [TOPIC])
            for n, p in net.gossip._peers.items()
            if n == pruned()[-1].from_peer
        ]
        assert observers and observers[0] < 0
        assert any(e.via == "spam" and e.from_peer == "sybil-0" for e in net.of(GossipMessage))

        await net.faults.clear_fault(fault)
        assert "sybil-0" not in net.gossip.get_mesh_state(TOPIC)


async def test_attacker_hosts_share_one_budget(monkeypatch):
    monkeypatch.setattr("backend.gossip.real.MAX_HOSTS", 4)
    async with network(2) as net:
        with pytest.raises(CapacityError, match="limit of 4"):
            await net.faults.inject_sybil(3, TOPIC)
        assert net.faults.get_active_faults() == []
        await net.faults.inject_eclipse("peer-0", 2)
        with pytest.raises(CapacityError):
            await net.faults.inject_sybil(1, TOPIC)


async def test_overlapping_drop_and_clear_never_run_a_host_twice():
    async with network(2) as net:
        first = await net.faults.drop_peer("peer-0")
        assert await net.faults.drop_peer("peer-0") == first  # one fault per dropped peer
        async with trio.open_nursery() as nursery:
            nursery.start_soon(net.faults.clear_fault, first)
            nursery.start_soon(net.gossip.recover_peer, "peer-0")
            nursery.start_soon(net.gossip.recover_peer, "peer-0")
        await net.meshed(["peer-0"])
        second = await net.faults.drop_peer("peer-0")
        assert second != first
        assert not net.gossip._peers["peer-0"].alive


async def test_teardown_error_does_not_stop_the_network():
    async with network(3) as net:
        peer = net.gossip._peers["peer-0"]
        build, raised = peer._build, []

        def build_with_a_failing_close():
            build()
            run = peer.host.run

            @asynccontextmanager
            async def failing(addrs):
                try:
                    async with run(addrs):
                        yield
                finally:
                    raised.append(1)
                    raise OSError("close failed")

            peer.host.run = failing

        peer._build = build_with_a_failing_close
        await net.faults.clear_fault(await net.faults.drop_peer("peer-0"))  # restart with it
        assert peer.alive and not raised
        await net.faults.drop_peer("peer-0")
        assert raised  # the failure really happened
        msg_id = await net.publish("peer-1")
        await net.until(lambda: {"peer-1", "peer-2"} <= net.delivered(msg_id))


async def test_attackers_after_a_reset_have_their_own_identity():
    """A reset re-seeds the RNG; attacker keys must not repeat the honest peers' keys."""
    async with network(5) as net:
        net.sim.new_run()
        net.gossip.reset()
        await net.faults.inject_sybil(3, TOPIC)
        assert len({p.id for p in net.gossip._peers.values()}) == 8


async def test_eclipse_surrounds_the_target():
    async with network(5) as net:
        fault = await net.faults.inject_eclipse("peer-0", 4)
        attackers = {f"eclipse-{i}" for i in range(4)}
        await net.until(lambda: net.links("peer-0") == attackers)
        msg_id = await net.publish("peer-1")
        await net.until(lambda: len(net.delivered(msg_id)) >= 4)
        await trio.sleep(0.5)
        assert "peer-0" not in net.delivered(msg_id)

        await net.faults.clear_fault(fault)
        await net.until(lambda: net.links("peer-0") == {f"peer-{i}" for i in range(1, 5)})


def test_sybil_eclipse_scenario_runs_end_to_end():
    run = run_scenario("demo_sybil_eclipse", seed=3, n_nodes=12, duration=26, engine_kind="real")
    prunes = [e for e in run.events if isinstance(e, GossipPrune) and e.reason == "score"]
    assert {e.to_peer for e in prunes} >= {f"sybil-{i}" for i in range(5)}
    assert sum(isinstance(e, FaultCleared) for e in run.events) == 2
    assert all(n["state"] != "attacker" for n in run.sim.get_snapshot()["nodes"])
