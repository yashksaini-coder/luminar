"""NodeEngine — the seam between the simulator shell and whatever runs GossipSub.

`ModelEngine` (backend/gossip/engine.py) is the in-process Python model; `ENGINE=real` swaps in
actual py-libp2p hosts. Both publish the same event types on the same bus, so the API, the
WebSocket stream and the UI never need to know which one is running.
"""

from __future__ import annotations

import os
import random
from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import trio

    from backend.events.bus import EventBus
    from backend.simulation.clock import SimulationClock

ENGINE_KINDS = ("model", "real")
# Above this one core saturates and real hosts stop delivering (measured: 50 → 100 %, 100 → 39 %)
MAX_NODES = {"model": 500, "real": 50}


class CapacityError(ValueError):
    """The engine cannot host this many more peers."""


class NodeEngine(Protocol):
    """What the node pool, scenario runner, snapshot builder and REST API call."""

    received: Mapping[str, int]  # peer_id → messages received

    async def start(self, nursery: trio.Nursery) -> None: ...
    def set_topology(self, edges: list[tuple[str, str]]) -> None: ...
    def subscribe_all(self, peer_ids: list[str], topic: str) -> None: ...
    def has_topic(self, topic: str) -> bool: ...
    async def publish(self, origin: str, topic: str, nursery: trio.Nursery) -> str: ...
    async def heartbeat(self, topic: str) -> None: ...
    def reset(self) -> None: ...

    def check_capacity(self, extra: int) -> None: ...  # raises CapacityError

    # What a fault does to the network. FaultInjector registers the fault and emits the events.
    async def cut_partition(self, group_a: set[str], group_b: set[str]) -> None: ...
    async def drop_peer(self, peer_id: str) -> None: ...
    async def recover_peer(self, peer_id: str) -> None: ...
    async def add_sybils(self, topic: str, targets: dict[str, list[str]]) -> None: ...
    async def add_eclipse(self, target: str, attacker_ids: list[str]) -> None: ...
    async def remove_attackers(self, attacker_ids: set[str]) -> None: ...

    def get_mesh_state(self, topic: str) -> dict[str, list[str]]: ...
    def get_scores(self, topic: str) -> dict[str, float]: ...
    def get_score_detail(self, topic: str, peer_id: str) -> dict: ...
    def get_trace(self, msg_id: str) -> dict | None: ...
    def get_recent_traces(self, limit: int = 50) -> list[dict]: ...
    def get_analytics(self, topic: str) -> dict: ...


def engine_kind() -> str:
    """The engine selected by the `ENGINE` environment variable (default `model`)."""
    kind = os.environ.get("ENGINE", "").strip().lower() or "model"
    if kind not in ENGINE_KINDS:
        raise ValueError(f"ENGINE must be one of {', '.join(ENGINE_KINDS)}, got {kind!r}")
    return kind


def make_node_engine(
    kind: str, event_bus: EventBus, clock: SimulationClock, rng: random.Random | None = None
) -> NodeEngine:
    if kind == "real":
        try:
            from backend.gossip.real import Py2pEngine
        except ImportError as exc:
            raise RuntimeError(
                f"ENGINE=real needs the py-libp2p extra ({exc}). Run `uv sync --extra real`."
            ) from exc
        return Py2pEngine(event_bus, clock, rng=rng)
    from backend.gossip.engine import ModelEngine

    return ModelEngine(event_bus, clock, rng=rng)
