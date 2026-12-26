"""FaultInjector — injects network faults that affect live simulation behavior.

Faults are identified by unique IDs and actively modify gossip propagation:
- Latency: adds extra delay to message relay between specific peers
- Partition: blocks message relay across partition boundary
- Drop: crashes a peer (FAILED state, pruned from mesh)
- Sybil: injects attacker nodes into a topic's mesh
- Eclipse: rewires a target peer's mesh to attacker nodes
"""

from __future__ import annotations

import logging
import random
from typing import TYPE_CHECKING

from backend.events.types import FaultCleared, FaultInjected, PeerRecovered
from backend.peers import is_honest

if TYPE_CHECKING:
    from backend.events.bus import EventBus
    from backend.gossip.base import NodeEngine
    from backend.simulation.clock import SimulationClock
    from backend.simulation.node_pool import NodePool

logger = logging.getLogger(__name__)

# Sybil fanout: how many honest peers each sybil targets
D_SYBIL_FANOUT = 4


class FaultInjector:
    def __init__(
        self,
        event_bus: EventBus,
        clock: SimulationClock,
        node_pool: NodePool,
        rng: random.Random | None = None,
    ) -> None:
        self._rng = rng or random.Random()
        self._event_bus = event_bus
        self._clock = clock
        self._node_pool = node_pool
        # fault_id → fault dict
        self._active_faults: dict[str, dict] = {}

    @property
    def gossip(self) -> NodeEngine:
        return self._node_pool.gossip

    # ── Query ──

    def get_active_faults(self) -> list[dict]:
        return list(self._active_faults.values())

    def attacker_victims(self) -> dict[str, list[str]]:
        """Attacker id → the honest peers it was injected against (stable after pruning)."""
        out: dict[str, list[str]] = {}
        for f in self._active_faults.values():
            out.update(f.get("victims", {}))
        return out

    def attacker_ids(self) -> list[str]:
        """Ids of every live sybil/eclipse attacker, in injection order."""
        ids: list[str] = []
        for f in self._active_faults.values():
            ids.extend(f.get("sybil_ids", []))
            ids.extend(f.get("attacker_ids", []))
        return ids

    def _new_fault_id(self) -> str:
        return f"fault-{self._rng.getrandbits(32):08x}"

    def _next_attacker_ids(self, prefix: str, n: int) -> list[str]:
        """Deterministic ids (`sybil-0..n`), continuing past any live fault of the same kind."""
        live = [i for i in self.attacker_ids() if i.startswith(prefix)]
        base = max((int(i.rsplit("-", 1)[1]) for i in live), default=-1) + 1
        return [f"{prefix}{base + i}" for i in range(n)]

    def get_latency(self, peer_a: str, peer_b: str) -> float:
        """Return extra latency (ms) between two peers from active faults."""
        extra = 0.0
        for f in self._active_faults.values():
            if f["type"] != "latency":
                continue
            pair = {f["peer_a"], f["peer_b"]}
            if peer_a in pair and peer_b in pair:
                jitter = self._rng.uniform(-f.get("jitter_ms", 0), f.get("jitter_ms", 0))
                extra += f["ms"] + jitter
        return max(extra, 0.0)

    def is_partitioned(self, peer_a: str, peer_b: str) -> bool:
        """Return True if a partition fault blocks communication between these peers."""
        for f in self._active_faults.values():
            if f["type"] != "partition":
                continue
            ga = f["group_a"]
            gb = f["group_b"]
            if (peer_a in ga and peer_b in gb) or (peer_a in gb and peer_b in ga):
                return True
        return False

    def is_peer_failed(self, peer_id: str) -> bool:
        """Check if peer was dropped by fault injection."""
        for f in self._active_faults.values():
            if f["type"] == "drop" and f["peer_id"] == peer_id:
                return True
        return False

    def is_eclipsed(self, peer_a: str, peer_b: str) -> bool:
        """True when an active eclipse separates its target from an honest peer."""
        for f in self._active_faults.values():
            if f["type"] != "eclipse":
                continue
            t = f["target"]
            if (peer_a == t and is_honest(peer_b)) or (peer_b == t and is_honest(peer_a)):
                return True
        return False

    # ── Injection ──

    async def inject_latency(
        self, peer_a: str, peer_b: str, ms: float, jitter_ms: float = 0
    ) -> str:
        """Inject latency between two peers. Returns fault_id."""
        fault_id = self._new_fault_id()
        fault = {
            "id": fault_id,
            "type": "latency",
            "peer_a": peer_a,
            "peer_b": peer_b,
            "ms": ms,
            "jitter_ms": jitter_ms,
        }
        self._active_faults[fault_id] = fault
        await self._event_bus.emit(
            FaultInjected(
                at=self._clock.time,
                fault_type="latency",
                target=f"{peer_a}<->{peer_b}",
                params={"ms": ms, "jitter_ms": jitter_ms, "fault_id": fault_id},
            )
        )
        logger.info("Injected latency %s: %s<->%s +%.0fms", fault_id, peer_a, peer_b, ms)
        return fault_id

    async def inject_partition(self, group_a: list[str], group_b: list[str]) -> str:
        """Create a network partition. Returns fault_id."""
        fault_id = self._new_fault_id()
        ga_set = set(group_a)
        gb_set = set(group_b)
        fault = {"id": fault_id, "type": "partition", "group_a": ga_set, "group_b": gb_set}
        self._active_faults[fault_id] = fault

        await self.gossip.cut_partition(ga_set, gb_set)

        await self._event_bus.emit(
            FaultInjected(
                at=self._clock.time,
                fault_type="partition",
                target="network",
                params={"group_a": group_a, "group_b": group_b, "fault_id": fault_id},
            )
        )
        logger.info("Injected partition %s: %d vs %d peers", fault_id, len(group_a), len(group_b))
        return fault_id

    async def drop_peer(self, peer_id: str) -> str:
        """Simulate a peer crash. Returns fault_id."""
        from backend.simulation.node_pool import NodeState

        for fault in self._active_faults.values():
            if fault["type"] == "drop" and fault["peer_id"] == peer_id:
                return fault["id"]  # already down: a second fault would outlive the first clear
        fault_id = self._new_fault_id()
        node = self._node_pool.get_node(peer_id)
        if node:
            node.state = NodeState.FAILED
            node.gossip_score = 0.0

        fault = {"id": fault_id, "type": "drop", "peer_id": peer_id}
        self._active_faults[fault_id] = fault
        await self.gossip.drop_peer(peer_id)

        await self._event_bus.emit(
            FaultInjected(
                at=self._clock.time,
                fault_type="drop",
                target=peer_id,
                params={"fault_id": fault_id},
            )
        )
        logger.info("Dropped peer %s (fault %s)", peer_id, fault_id)
        return fault_id

    async def inject_sybil(self, n_attackers: int, target_topic: str) -> str:
        """Inject sybil attacker nodes into a topic's mesh.

        Sybil nodes occupy mesh slots but never relay messages,
        degrading propagation reliability.
        """
        self.gossip.check_capacity(n_attackers)
        fault_id = self._new_fault_id()
        sybil_ids = self._next_attacker_ids("sybil-", n_attackers)

        honest_peers = sorted(p for p in self.gossip.get_mesh_state(target_topic) if is_honest(p))
        fanout = min(len(honest_peers), D_SYBIL_FANOUT)
        victims = {s: sorted(self._rng.sample(honest_peers, fanout)) for s in sybil_ids}

        fault = {
            "id": fault_id,
            "type": "sybil",
            "n_attackers": n_attackers,
            "target_topic": target_topic,
            "sybil_ids": sybil_ids,
            "victims": victims,  # attacker id → honest peers it was grafted into (for layout)
        }
        self._active_faults[fault_id] = fault
        await self.gossip.add_sybils(target_topic, victims)

        await self._event_bus.emit(
            FaultInjected(
                at=self._clock.time,
                fault_type="sybil",
                target=target_topic,
                params={"n_attackers": n_attackers, "fault_id": fault_id},
            )
        )
        logger.info(
            "Injected %d sybils into topic %s (fault %s)",
            n_attackers,
            target_topic,
            fault_id,
        )
        return fault_id

    async def inject_eclipse(self, target_peer_id: str, n_attackers: int) -> str:
        """Eclipse a target peer by replacing its mesh with attacker nodes.

        The eclipsed peer can only communicate with attacker-controlled nodes,
        effectively isolating it from honest traffic.
        """
        self.gossip.check_capacity(n_attackers)
        fault_id = self._new_fault_id()
        attacker_ids = self._next_attacker_ids("eclipse-", n_attackers)

        fault = {
            "id": fault_id,
            "type": "eclipse",
            "target": target_peer_id,
            "n_attackers": n_attackers,
            "attacker_ids": attacker_ids,
            "victims": {aid: [target_peer_id] for aid in attacker_ids},
        }
        self._active_faults[fault_id] = fault
        await self.gossip.add_eclipse(target_peer_id, attacker_ids)

        await self._event_bus.emit(
            FaultInjected(
                at=self._clock.time,
                fault_type="eclipse",
                target=target_peer_id,
                params={"n_attackers": n_attackers, "fault_id": fault_id},
            )
        )
        logger.info(
            "Eclipsed %s with %d attackers (fault %s)",
            target_peer_id,
            n_attackers,
            fault_id,
        )
        return fault_id

    # ── Recovery ──

    async def clear_fault(self, fault_id: str) -> bool:
        """Remove a specific fault by ID. Returns True if found."""
        fault = self._active_faults.pop(fault_id, None)
        if fault is None:
            return False

        fault_type = fault["type"]

        if fault_type == "drop":
            # Recover the peer
            from backend.simulation.node_pool import NodeState

            await self.gossip.recover_peer(fault["peer_id"])
            node = self._node_pool.get_node(fault["peer_id"])
            if node:
                node.state = NodeState.IDLE
                node.gossip_score = 1.0
                await self._event_bus.emit(
                    PeerRecovered(at=self._clock.time, peer_id=fault["peer_id"])
                )

        elif fault_type in ("sybil", "eclipse"):
            await self.gossip.remove_attackers(
                set(fault.get("sybil_ids") or fault.get("attacker_ids") or [])
            )

        await self._event_bus.emit(
            FaultCleared(at=self._clock.time, fault_id=fault_id, fault_type=fault_type)
        )
        logger.info("Cleared fault %s (%s)", fault_id, fault_type)
        return True

    async def clear_all(self) -> int:
        """Clear all active faults. Returns count cleared."""
        fault_ids = list(self._active_faults.keys())
        count = 0
        for fid in fault_ids:
            if await self.clear_fault(fid):
                count += 1
        return count
