"""Py2pEngine — a NodeEngine whose peers are actual py-libp2p GossipSub hosts.

Every peer is a libp2p host with its own key, TCP listener on 127.0.0.1, Noise/Yamux connections
and GossipSub router, all in one trio nursery. The routers report through `luminar_otel.tracer`,
and this engine turns those callbacks into the same bus events the model emits, so nothing
downstream changes. Mesh and scores are read back from the routers, never computed here.

The set of links is declarative: `_desired_links()` is the topology plus attacker links, minus
whatever the active faults forbid, and a reconcile loop dials and hangs up until reality matches.
A partition therefore closes real connections and refuses redials for as long as it lasts.

Real nodes run on the wall clock: playback speed is fixed at 1x, and pausing stops new publishes
but not the hosts' own heartbeats.
"""

from __future__ import annotations

import hashlib
import logging
import random
import time
from collections import Counter, OrderedDict
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import orjson
import trio
from libp2p import new_host
from libp2p.crypto.ed25519 import create_new_key_pair
from libp2p.peer.id import ID
from libp2p.peer.peerinfo import PeerInfo
from libp2p.pubsub.score import PeerScorer, ScoreParams, TopicScoreParams
from libp2p.tools.anyio_service.context import background_trio_service
from luminar_otel.tracer import TeeTracer, TracedGossipSub, TracedPubsub, Tracer
from multiaddr import Multiaddr

from backend.events.types import (
    BaseEvent,
    GossipGraft,
    GossipIHave,
    GossipIWant,
    GossipMessage,
    GossipPrune,
    PeerConnected,
    PeerDisconnected,
)
from backend.gossip.base import MAX_NODES, CapacityError
from backend.gossip.engine import (
    D_HIGH,
    D_LOW,
    HEARTBEAT_INTERVAL,
    MAX_TRACES,
    D,
    MessageTrace,
    compute_analytics,
)
from backend.peers import is_attacker, is_honest

if TYPE_CHECKING:
    from backend.events.bus import EventBus
    from backend.simulation.clock import SimulationClock

logger = logging.getLogger(__name__)

PROTOCOL = "/meshsub/1.1.0"
LISTEN = "/ip4/127.0.0.1/tcp/0"
RECONCILE_S = 0.25
VIEW_S = 0.5
DIAL_TIMEOUT_S = 5.0
DIAL_RETRY_S = 1.0
START_TIMEOUT_S = 30.0
SPAM_INTERVAL_S = 1.0
# Honest and attacker hosts together: each one is sockets, keys and a share of one core
MAX_HOSTS = MAX_NODES["real"] + 14

# py-libp2p's defaults leave every weight at 0 and every threshold at -inf, which scores nothing
# and gates nothing. Same spirit as the model's toy constants, NOT any client's production values.
SCORE_PARAMS: dict[str, Any] = {
    # P1: py-libp2p counts mesh joins here, not seconds in mesh, so the weight stays small.
    "p1_time_in_mesh": TopicScoreParams(weight=0.5, cap=4.0, decay=1.0),
    "p2_first_message_deliveries": TopicScoreParams(weight=1.0, cap=10.0, decay=0.9),
    # P3: py-libp2p rewards mesh deliveries but never records any, so it cannot express the
    # spec's deficit penalty. Explicitly off.
    "p3_mesh_message_deliveries": TopicScoreParams(weight=0.0, cap=0.0, decay=1.0),
    "p4_invalid_messages": TopicScoreParams(weight=10.0, cap=100.0, decay=0.5),
    "p5_behavior_penalty_weight": 1.0,
    "p5_behavior_penalty_decay": 0.9,
    "p5_behavior_penalty_threshold": 0.0,
    "p6_appl_slack_weight": 0.0,
    # P7: every host shares 127.0.0.1, so a colocation penalty would punish all of them.
    "p7_ip_colocation_weight": 0.0,
    "gossip_threshold": -10.0,
    "publish_threshold": -50.0,
    "graylist_threshold": -80.0,
    "accept_px_threshold": 0.0,
}


class _AttackerGossipSub(TracedGossipSub):
    """Takes mesh slots like any peer but never forwards; it only sends its own messages."""

    async def publish(self, msg_forwarder: ID, pubsub_msg: Any) -> None:
        if msg_forwarder == self._me:
            await super().publish(msg_forwarder, pubsub_msg)


class RealPeer:
    """One libp2p host with its GossipSub router. `run()` owns the whole lifecycle."""

    def __init__(self, name: str, seed: bytes, engine: Py2pEngine) -> None:
        self.name = name
        self.key_pair = create_new_key_pair(seed)
        self.id = ID.from_pubkey(self.key_pair.public_key)
        self._engine = engine
        self.alive = False
        self.scope: trio.CancelScope | None = None
        self.stopped = trio.Event()
        self._lifecycle = trio.Lock()  # start and stop never overlap

    async def start(self, nursery: trio.Nursery, topic: str) -> None:
        async with self._lifecycle:
            if not self.alive:
                await nursery.start(self.run, topic)

    def _build(self) -> None:
        engine, name = self._engine, self.name
        self.host = new_host(key_pair=self.key_pair)
        cls = _AttackerGossipSub if is_attacker(name) else TracedGossipSub
        self.router = cls(
            protocols=[PROTOCOL],
            degree=D,
            degree_low=D_LOW,
            degree_high=D_HIGH,
            heartbeat_interval=HEARTBEAT_INTERVAL,
            score_params=ScoreParams(**SCORE_PARAMS),
            # Off: both adapt degree or grafting from IP diversity and local health, and every
            # host here shares one IP and one process.
            adaptive_gossip_enabled=False,
            eclipse_protection_enabled=False,
            # Per forwarder, not per author: the default 10/s penalises honest hubs.
            max_messages_per_topic_per_second=1000.0,
            tracer=engine.tracer,
            link_delay_ms=lambda to: engine.link_delay_ms(name, engine.name_of(to)),
        )
        self.pubsub = TracedPubsub(self.host, self.router)

    async def run(self, topic: str, task_status=trio.TASK_STATUS_IGNORED) -> None:
        self._build()
        self.stopped = trio.Event()
        started = False
        try:
            with trio.CancelScope() as self.scope:
                async with (
                    self.host.run([Multiaddr(LISTEN)]),
                    background_trio_service(self.pubsub),
                    background_trio_service(self.router),
                ):
                    await self.pubsub.wait_until_ready()
                    if is_honest(self.name):
                        self.pubsub.set_topic_validator(topic, _is_valid, False)
                    subscription = await self.pubsub.subscribe(topic)
                    self.alive = started = True
                    task_status.started()
                    while True:  # deliveries are traced in the router; just keep the queue empty
                        await subscription.get()
        except Exception:
            if not started:
                raise  # never started: let nursery.start() report it
            logger.exception("%s crashed; the rest of the network keeps running", self.name)
        finally:
            self.alive = False
            self.stopped.set()

    async def stop(self) -> None:
        async with self._lifecycle:
            if self.scope is not None and not self.stopped.is_set():
                self.alive = False
                self.scope.cancel()
                await self.stopped.wait()

    def connected(self) -> set[ID]:
        return set(self.host.get_connected_peers())


def _encode(msg_id: str, origin: str) -> bytes:
    return orjson.dumps({"id": msg_id, "origin": origin, "sent_ns": time.time_ns()})


def _is_valid(_forwarder: ID, msg: Any) -> bool:
    """Topic validator: a well-formed payload. Sybil spam fails it."""
    try:
        return "id" in orjson.loads(msg.data)
    except (orjson.JSONDecodeError, TypeError):
        return False


class _BusTracer(Tracer):
    """Router callbacks → traces and bus events, in Luminar's peer names."""

    def __init__(self, engine: Py2pEngine) -> None:
        self.e = engine

    def publish(self, peer, topic, mid, data):
        name = self.e.name_of(peer)
        if is_honest(name):
            self.e.on_publish(name, topic, mid, data)

    def send(self, peer, to, mid, via):
        self.e.on_send(self.e.name_of(peer), self.e.name_of(to), mid, via)

    def deliver(self, peer, frm, topic, mid, data):
        self.e.on_deliver(self.e.name_of(peer), self.e.name_of(frm), topic, mid)

    def duplicate(self, peer, frm, topic, mid):
        trace = self.e.trace_of(mid)
        if trace is not None and is_honest(self.e.name_of(peer)):
            trace.duplicates += 1

    def reject(self, peer, frm, topic, mid, reason):
        self.e.on_reject(self.e.name_of(peer), self.e.name_of(frm), topic, reason)

    def graft(self, peer, to, topic):
        a, b = self.e.name_of(peer), self.e.name_of(to)
        self.e.emit(GossipGraft(at=self.e.now, from_peer=a, to_peer=b, topic=topic))

    def prune(self, peer, to, topic, reason):
        a, b = self.e.name_of(peer), self.e.name_of(to)
        self.e.emit(GossipPrune(at=self.e.now, from_peer=a, to_peer=b, topic=topic, reason=reason))

    def ihave(self, peer, to, topic, mids):
        names = self.e.msg_names(mids)
        if names:
            self.e.emit(GossipIHave(at=self.e.now, from_peer=self.e.name_of(peer), msg_ids=names))

    def iwant(self, peer, to, mids):
        names = self.e.msg_names(mids)
        if names:
            self.e.emit(GossipIWant(at=self.e.now, from_peer=self.e.name_of(peer), msg_ids=names))


class Py2pEngine:
    """NodeEngine backed by py-libp2p hosts. Mutations run on the trio thread."""

    def __init__(
        self, event_bus: EventBus, clock: SimulationClock, rng: random.Random | None = None
    ) -> None:
        self._bus = event_bus
        self._clock = clock
        self._rng = rng or random.Random()
        clock.realtime = True
        self._fault_injector: Any = None
        self.tracer = TeeTracer(_BusTracer(self))
        self.received: Counter[str] = Counter()
        self.rejected: Counter[str] = Counter()  # reason → messages
        # Extra one-way delay per link on top of loopback; None = loopback only
        self.base_delay_ms: Callable[[str, str], float] | None = None

        self._topic = ""
        self._peers: dict[str, RealPeer] = {}
        self._names: dict[ID, str] = {}
        # Keys come from this salt, never from _rng directly: a reset re-seeds _rng, and drawing
        # attacker keys from it again would hand them the honest peers' identities.
        self._key_salt = self._rng.randbytes(16)
        self._keys_made = 0
        self._topology: set[frozenset[str]] = set()
        self._attacker_links: dict[str, set[str]] = {}  # attacker → honest peers it dials
        self._attack_topic = ""
        self._up: set[frozenset[str]] = set()  # links already announced with PeerConnected
        self._dialling: dict[frozenset[str], float] = {}  # link → earliest next attempt

        self._traces: OrderedDict[str, MessageTrace] = OrderedDict()
        self._t0: dict[str, float] = {}  # msg name → trio time of publish
        self._by_mid: OrderedDict[str, str] = OrderedDict()  # wire id → msg name
        # msg name → link → (trio time, why it was sent)
        self._sent: dict[str, dict[tuple[str, str], tuple[float, str]]] = {}
        self._msg_counter = 0
        self._spam_counter = 0

        self._nursery: trio.Nursery | None = None
        self._token: trio.lowlevel.TrioToken | None = None
        # Immutable views built on the trio thread, so API threads never walk router state
        self._mesh_view: dict[str, list[str]] = {}
        self._score_view: dict[str, float] = {}
        self._detail_view: dict[str, dict] = {}

    # ── Small helpers ──

    @property
    def now(self) -> float:
        return self._clock.time

    def name_of(self, peer: ID) -> str:
        return self._names.get(peer) or str(peer)

    def msg_names(self, mids: list[str]) -> list[str]:
        return [n for m in mids if (n := self._by_mid.get(m)) is not None]

    def trace_of(self, mid: str) -> MessageTrace | None:
        return self._traces.get(self._by_mid.get(mid, ""))

    def emit(self, event: BaseEvent) -> None:
        self._bus.emit_nowait(event)

    def link_delay_ms(self, a: str, b: str) -> float:
        base = self.base_delay_ms(a, b) if self.base_delay_ms else 0.0
        return base + (self._fault_injector.get_latency(a, b) if self._fault_injector else 0.0)

    # ── Lifecycle ──

    async def start(self, nursery: trio.Nursery) -> None:
        """Boot every host, connect the topology, and return once the links are up."""
        self._nursery = nursery
        self._token = trio.lowlevel.current_trio_token()
        logging.getLogger("libp2p").setLevel(logging.CRITICAL)  # hang-ups are routine here
        with trio.fail_after(START_TIMEOUT_S):
            async with trio.open_nursery() as boot:
                for peer in self._peers.values():
                    boot.start_soon(peer.start, nursery, self._topic)
            nursery.start_soon(self._reconcile_loop)
            nursery.start_soon(self._view_loop)
            while not self._desired_links() <= self._actual_links():
                await trio.sleep(0.05)
        self.refresh_views()

    def set_topology(self, edges: list[tuple[str, str]]) -> None:
        self._topology = {frozenset(e) for e in edges if e[0] != e[1]}

    def subscribe_all(self, peer_ids: list[str], topic: str) -> None:
        """Declare the peers. Hosts exist from the first call and are booted by `start()`."""
        self._topic = topic
        for name in peer_ids:
            if name not in self._peers:
                self._add_peer(name)

    def has_topic(self, topic: str) -> bool:
        return topic == self._topic

    def _add_peer(self, name: str) -> RealPeer:
        # Counted, so a sybil injected twice is a new identity without the old one's backoff
        self._keys_made += 1
        material = self._key_salt + f"{name}|{self._keys_made}".encode()
        peer = RealPeer(name, hashlib.sha256(material).digest(), self)
        self._peers[name] = peer
        self._names[peer.id] = name
        return peer

    def reset(self) -> None:
        """Forget messages and scores. Callable from any thread; hosts and links stay up."""
        if self._token is None or trio.lowlevel.in_trio_run():
            self._reset_now()
        else:
            trio.from_thread.run_sync(self._reset_now, trio_token=self._token)

    def _reset_now(self) -> None:
        for store in (self._traces, self._t0, self._by_mid, self._sent):
            store.clear()
        self.received.clear()
        self.rejected.clear()
        self._msg_counter = self._spam_counter = 0
        for peer in self._peers.values():
            if not peer.alive:
                continue
            router = peer.router
            router.scorer = PeerScorer(router.scorer.params)
            router.back_off.clear()
            router.graft_flood_tracking.clear()
            for topic, members in router.mesh.items():
                for member in members:
                    router.scorer.on_join_mesh(member, topic)
        self.refresh_views()

    # ── Links ──

    def _allowed(self, a: str, b: str) -> bool:
        fi = self._fault_injector
        return fi is None or not (
            fi.is_peer_failed(a)
            or fi.is_peer_failed(b)
            or fi.is_partitioned(a, b)
            or fi.is_eclipsed(a, b)
        )

    def _desired_links(self) -> set[frozenset[str]]:
        links = self._topology | {
            frozenset((a, v)) for a, victims in self._attacker_links.items() for v in victims
        }
        alive = {n for n, p in self._peers.items() if p.alive}
        return {link for link in links if link <= alive and self._allowed(*link)}

    def _actual_links(self) -> set[frozenset[str]]:
        """Links both ends agree are connected."""
        ends = {
            name: {self.name_of(i) for i in peer.connected()}
            for name, peer in self._peers.items()
            if peer.alive
        }
        return {
            frozenset((a, b)) for a, others in ends.items() for b in others if a in ends.get(b, ())
        }

    async def reconcile(self) -> None:
        """One pass: hang up links that must not exist, dial the ones that should."""
        desired, actual = self._desired_links(), self._actual_links()
        for link in sorted(actual - desired, key=sorted):
            a, b = sorted(link)
            for x, y in ((a, b), (b, a)):
                peer = self._peers.get(x)
                if peer is not None and peer.alive and y in self._peers:
                    with trio.move_on_after(DIAL_TIMEOUT_S):
                        await peer.host.disconnect(self._peers[y].id)
        now = trio.current_time()
        for link in sorted(desired - actual, key=sorted):
            if self._dialling.get(link, 0.0) <= now:
                self._dialling[link] = now + DIAL_TIMEOUT_S
                self._nursery.start_soon(self._dial, link)
        self._announce(actual & desired)

    def _announce(self, up: set[frozenset[str]]) -> None:
        for link in sorted(up - self._up, key=sorted):
            a, b = sorted(link)
            self.emit(PeerConnected(at=self.now, peer_id=a, remote_peer_id=b))
        for link in sorted(self._up - up, key=sorted):
            a, b = sorted(link)
            self.emit(PeerDisconnected(at=self.now, peer_id=a, reason=f"link to {b} closed"))
        self._up = up

    async def _dial(self, link: frozenset[str]) -> None:
        a, b = (self._peers.get(n) for n in sorted(link))
        try:
            if a is None or b is None or not (a.alive and b.alive):
                return
            with trio.move_on_after(DIAL_TIMEOUT_S):
                await a.host.connect(PeerInfo(b.id, b.host.get_addrs()))
        except Exception as exc:
            logger.debug("dial %s failed: %s", "-".join(sorted(link)), exc)
        finally:
            self._dialling[link] = trio.current_time() + DIAL_RETRY_S

    async def _reconcile_loop(self) -> None:
        while True:
            try:
                await self.reconcile()
            except Exception:
                logger.exception("reconcile failed; retrying")
            await trio.sleep(RECONCILE_S)

    # ── Publishing and tracer callbacks ──

    async def publish(self, origin: str, topic: str, nursery: trio.Nursery) -> str:
        peer = self._peers.get(origin)
        if peer is None or not peer.alive:
            raise RuntimeError(f"{origin} is not running")
        self._msg_counter += 1
        msg_id = f"msg-{self._msg_counter}"
        await peer.pubsub.publish(topic, _encode(msg_id, origin))
        return msg_id

    def on_publish(self, origin: str, topic: str, mid: str, data: bytes) -> None:
        name = orjson.loads(data)["id"]
        trace = MessageTrace(msg_id=name, topic=topic, origin=origin, created_at=self.now)
        trace.add_hop(origin, self.now, 0.0, 0)
        self._traces[name] = trace
        self._t0[name] = trio.current_time()
        self._sent[name] = {}
        self._by_mid[mid] = name
        while len(self._traces) > MAX_TRACES:
            old, _ = self._traces.popitem(last=False)
            self._t0.pop(old, None)
            self._sent.pop(old, None)
        while len(self._by_mid) > MAX_TRACES:
            self._by_mid.popitem(last=False)
        self.emit(GossipMessage(at=self.now, topic=topic, from_peer=origin, msg_id=name, hops=0))

    def on_send(self, frm: str, to: str, mid: str, via: str) -> None:
        name = self._by_mid.get(mid)
        if name in self._sent:
            self._sent[name][(frm, to)] = (trio.current_time(), via)

    def on_deliver(self, to: str, frm: str, topic: str, mid: str) -> None:
        trace = self.trace_of(mid)
        if trace is None:  # sent before a reset
            return
        name = trace.msg_id
        now = trio.current_time()
        sent_at, via = self._sent[name].get((frm, to), (now, "mesh"))
        latency_ms = (now - sent_at) * 1000.0
        hop = next((h["hop"] for h in trace.hops if h["peer"] == frm), 0) + 1
        self.received[to] += 1
        # Hop times use the monotonic clock: the sim clock only moves every tick
        received_at = trace.created_at + (now - self._t0[name])
        trace.add_hop(to, received_at, latency_ms, hop, from_peer=frm, via=via)
        self.emit(
            GossipMessage(
                at=self.now,
                topic=topic,
                from_peer=frm,
                to_peer=to,
                msg_id=name,
                hops=hop,
                latency_ms=round(latency_ms, 2),
                via=via,
            )
        )

    def on_reject(self, to: str, frm: str, topic: str, reason: str) -> None:
        self.rejected[reason] += 1
        self._spam_counter += 1
        self.emit(
            GossipMessage(
                at=self.now,
                topic=topic,
                from_peer=frm,
                to_peer=to,
                msg_id=f"spam-{self._spam_counter}",
                hops=0,
                via="spam",
            )
        )

    async def heartbeat(self, topic: str) -> None:
        """The hosts run their own heartbeats; only refresh what the pool reads right after."""
        self.refresh_views()

    # ── Fault effects (called by FaultInjector once the fault is registered) ──

    def check_capacity(self, extra: int) -> None:
        if len(self._peers) + extra > MAX_HOSTS:
            raise CapacityError(
                f"{len(self._peers)} real hosts are running; {extra} more would pass the "
                f"limit of {MAX_HOSTS}. Clear faults or inject fewer attackers."
            )

    async def cut_partition(self, group_a: set[str], group_b: set[str]) -> None:
        await self.reconcile()

    async def drop_peer(self, peer_id: str) -> None:
        if (peer := self._peers.get(peer_id)) is not None:
            await peer.stop()
        await self.reconcile()

    async def recover_peer(self, peer_id: str) -> None:
        peer = self._peers.get(peer_id)
        if peer is not None and self._allowed(peer_id, peer_id):  # not dropped again meanwhile
            await peer.start(self._nursery, self._topic)

    async def add_sybils(self, topic: str, targets: dict[str, list[str]]) -> None:
        await self._add_attackers(targets)
        for name in targets:
            if name in self._peers:
                self._nursery.start_soon(self._spam_loop, self._peers[name], topic)

    async def add_eclipse(self, target: str, attacker_ids: list[str]) -> None:
        await self._add_attackers({a: [target] for a in attacker_ids})

    async def _add_attackers(self, targets: dict[str, list[str]]) -> None:
        peers = {name: self._add_peer(name) for name in targets}
        async with trio.open_nursery() as boot:
            for peer in peers.values():
                boot.start_soon(peer.start, self._nursery, self._topic)
        # The fault may have been cleared while its hosts were booting
        self._attacker_links.update({n: set(v) for n, v in targets.items() if n in self._peers})
        await self.reconcile()

    async def remove_attackers(self, attacker_ids: set[str]) -> None:
        async with trio.open_nursery() as stopping:
            for name in sorted(attacker_ids):
                self._attacker_links.pop(name, None)
                peer = self._peers.pop(name, None)
                if peer is not None:  # its id stays in _names: late callbacks still resolve
                    stopping.start_soon(peer.stop)
        self.refresh_views()

    async def _spam_loop(self, peer: RealPeer, topic: str) -> None:
        """Publish messages every honest validator rejects, once per heartbeat."""
        while peer.alive:
            try:
                await peer.pubsub.publish(topic, b"spam")
            except Exception as exc:
                logger.debug("spam from %s failed: %s", peer.name, exc)
            await trio.sleep(SPAM_INTERVAL_S)

    # ── Views ──

    async def _view_loop(self) -> None:
        while True:
            self.refresh_views()
            await trio.sleep(VIEW_S)

    def refresh_views(self) -> None:
        topic = self._topic
        mesh: dict[str, list[str]] = {}
        seen: dict[str, dict[str, dict]] = {}  # scored peer → observer → stats
        for name, peer in self._peers.items():
            if not peer.alive:
                mesh[name] = []
                continue
            members = [self.name_of(i) for i in peer.router.mesh.get(topic, ())]
            mesh[name] = sorted(members)
            if is_attacker(name):
                continue  # an attacker's opinion of others is not evidence
            for other in peer.connected():
                stats = peer.router.scorer.get_score_stats(other, topic)
                seen.setdefault(self.name_of(other), {})[name] = stats
        self._mesh_view = mesh
        self._detail_view = {n: _breakdown(n, by, mesh) for n, by in seen.items()}
        self._score_view = {n: d["total"] for n, d in self._detail_view.items()}

    def get_mesh_state(self, topic: str) -> dict[str, list[str]]:
        return self._mesh_view if topic == self._topic else {}

    def get_scores(self, topic: str) -> dict[str, float]:
        """Each peer's score, averaged over the honest neighbours that score it."""
        return self._score_view if topic == self._topic else {}

    def get_score_detail(self, topic: str, peer_id: str) -> dict:
        return self._detail_view.get(peer_id) or _breakdown(peer_id, {}, self._mesh_view)

    def get_trace(self, msg_id: str) -> dict | None:
        trace = self._traces.get(msg_id)
        return trace.to_dict() if trace else None

    def get_recent_traces(self, limit: int = 50) -> list[dict]:
        return [t.to_dict() for t in list(self._traces.values())[: -limit - 1 : -1]]

    def get_analytics(self, topic: str) -> dict:
        honest = {n for n in list(self._peers) if is_honest(n)}
        traces = [t for t in list(self._traces.values()) if t.topic == topic]
        return compute_analytics(traces, honest, self._mesh_view)


def _breakdown(name: str, by_observer: dict[str, dict], mesh: dict[str, list[str]]) -> dict:
    """Mean score of one peer over its observers, split the way py-libp2p's scorer sums it."""
    p = ScoreParams(**SCORE_PARAMS)
    n = max(len(by_observer), 1)

    def mean(fn: Callable[[dict], float]) -> float:
        return round(sum(fn(s) for s in by_observer.values()) / n, 3)

    def capped(key: str, param: TopicScoreParams) -> Callable[[dict], float]:
        return lambda s: param.weight * min(s[key], param.cap)

    penalties = (
        "behavior_penalty",
        "graft_flood_penalty",
        "iwant_spam_penalty",
        "ihave_spam_penalty",
        "equivocation_penalty",
    )
    return {
        "peer_id": name,
        "source": "py-libp2p PeerScorer",
        "total": mean(lambda s: s["total_score"]),
        "p1_time_in_mesh": mean(capped("time_in_mesh", p.p1_time_in_mesh)),
        "p2_first_delivery": mean(capped("first_deliveries", p.p2_first_message_deliveries)),
        "p3_mesh_delivery": mean(capped("mesh_deliveries", p.p3_mesh_message_deliveries)),
        "p4_invalid_messages": -mean(capped("invalid_messages", p.p4_invalid_messages)) + 0.0,
        "p5_behaviour": -mean(lambda s: p.p5_behavior_penalty_weight * sum(s[k] for k in penalties))
        + 0.0,
        "p7_ip_colocation": -mean(lambda s: s["ip_colocation_penalty"]) + 0.0,
        "in_mesh": any(name in mesh.get(o, ()) for o in by_observer),
        "first_deliveries": mean(lambda s: s["first_deliveries"]),
        "observers": {o: round(s["total_score"], 3) for o, s in sorted(by_observer.items())},
    }
