"""Tracer adapter for py-libp2p GossipSub.

py-libp2p has no pubsub tracer hook (go-libp2p-pubsub's `EventTracer`), so these subclasses wrap
the choke points every message and control frame passes through. When an upstream hook exists,
only this file changes.
"""

from __future__ import annotations

import contextvars
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

import trio
from libp2p.peer.id import ID
from libp2p.pubsub.gossipsub import GossipSub
from libp2p.pubsub.pb import rpc_pb2
from libp2p.pubsub.pubsub import Pubsub

logger = logging.getLogger(__name__)

# Why the current task is sending messages: "mesh" (normal forwarding), "iwant" (a gossip pull) or
# "replay" (py-libp2p re-sending recent messages to a peer that just connected).
_send_via: contextvars.ContextVar[str] = contextvars.ContextVar("send_via", default="mesh")


def _hex(mid: bytes | str) -> str:
    return mid.hex() if isinstance(mid, bytes) else mid


class Tracer:
    """Receives GossipSub events. Every method runs on the trio thread and must not block.

    `peer` is always the local host the event happened on; `mid` is the message id in hex.
    """

    def publish(self, peer: ID, topic: str, mid: str, data: bytes) -> None: ...
    def send(self, peer: ID, to: ID, mid: str, via: str) -> None: ...
    def deliver(self, peer: ID, frm: ID, topic: str, mid: str, data: bytes) -> None: ...
    def duplicate(self, peer: ID, frm: ID, topic: str, mid: str) -> None: ...
    def reject(self, peer: ID, frm: ID, topic: str, mid: str, reason: str) -> None: ...
    def graft(self, peer: ID, to: ID, topic: str) -> None: ...
    def prune(self, peer: ID, to: ID, topic: str, reason: str) -> None: ...
    def ihave(self, peer: ID, to: ID, topic: str, mids: list[str]) -> None: ...
    def iwant(self, peer: ID, to: ID, mids: list[str]) -> None: ...
    def heartbeat(self, peer: ID, router: GossipSub) -> None: ...
    def stopped(self, peer: ID) -> None: ...


class TeeTracer(Tracer):
    """Fans every event out to several tracers. One that raises never affects the router."""

    def __init__(self, *tracers: Tracer) -> None:
        self.tracers = list(tracers)
        self.errors = 0

    def _fan(self, name: str, *args: Any) -> None:
        for tracer in self.tracers:
            try:
                getattr(tracer, name)(*args)
            except Exception:
                self.errors += 1
                if self.errors <= 3:
                    logger.exception("tracer %s.%s raised", type(tracer).__name__, name)


def _forward(name: str) -> Callable[..., None]:
    def method(self: TeeTracer, *args: Any) -> None:
        self._fan(name, *args)

    return method


for _name in [n for n in vars(Tracer) if not n.startswith("_")]:
    setattr(TeeTracer, _name, _forward(_name))


class TracedGossipSub(GossipSub):
    """GossipSub that reports to a tracer, can delay a link, and prunes on negative score.

    The prune is the one behavioural change: spec v1.1 says the heartbeat prunes every mesh peer
    with a negative score, while py-libp2p 0.8.3 prunes only when the mesh exceeds degree_high.
    """

    def __init__(
        self,
        *args: Any,
        tracer: Tracer,
        link_delay_ms: Callable[[ID], float] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.tracer = TeeTracer(tracer)
        self._link_delay_ms = link_delay_ms
        self._due: dict[ID, float] = defaultdict(float)

    @property
    def _me(self) -> ID:
        return self.pubsub.my_id

    def _mid(self, msg: rpc_pb2.Message) -> str:
        return self.pubsub.get_message_id(msg).hex()

    # ── Messages ──

    async def publish(self, msg_forwarder: ID, pubsub_msg: rpc_pb2.Message) -> None:
        """Called once per accepted message: our own publish, or a first valid delivery."""
        mid = self._mid(pubsub_msg)
        for topic in pubsub_msg.topicIDs:
            if msg_forwarder == self._me:
                self.tracer.publish(self._me, topic, mid, pubsub_msg.data)
            else:
                self.tracer.deliver(self._me, msg_forwarder, topic, mid, pubsub_msg.data)
        await super().publish(msg_forwarder, pubsub_msg)

    def send_rpc(self, peer_id: ID, rpc: rpc_pb2.RPC, priority: bool = False) -> None:
        for msg in rpc.publish:
            self.tracer.send(self._me, peer_id, self._mid(msg), _send_via.get())
        delay = self._link_delay_ms(peer_id) / 1000.0 if self._link_delay_ms else 0.0
        now = trio.current_time()
        due = max(now + delay, self._due[peer_id])  # jitter must not reorder one stream
        if due <= now:
            super().send_rpc(peer_id, rpc, priority)
            return
        self._due[peer_id] = due
        self.manager.run_task(self._send_later, peer_id, rpc, priority, due)

    async def _sending(self, via: str, call: Awaitable[None]) -> None:
        token = _send_via.set(via)
        try:
            await call
        finally:
            _send_via.reset(token)

    async def handle_iwant(self, iwant_msg: rpc_pb2.ControlIWant, sender_peer_id: ID) -> None:
        await self._sending("iwant", super().handle_iwant(iwant_msg, sender_peer_id))

    async def send_recent_messages(self, peer_id: ID, topic: str) -> None:
        await self._sending("replay", super().send_recent_messages(peer_id, topic))

    async def flush_pending_messages(self, peer_id: ID) -> None:
        await self._sending("replay", super().flush_pending_messages(peer_id))

    async def _send_later(self, peer_id: ID, rpc: rpc_pb2.RPC, priority: bool, due: float) -> None:
        await trio.sleep_until(due)
        super().send_rpc(peer_id, rpc, priority)

    # ── Control ──

    async def emit_control_message(self, control_msg: rpc_pb2.ControlMessage, to_peer: ID) -> None:
        # emit_graft/prune/ihave/iwant and the packed heartbeat frames all end up here. The
        # heartbeat packer reuses its lists between peers, so a frame can repeat a topic: dedupe.
        for topic in dict.fromkeys(g.topicID for g in control_msg.graft):
            self.tracer.graft(self._me, to_peer, topic)
        for topic in dict.fromkeys(p.topicID for p in control_msg.prune):
            self.tracer.prune(self._me, to_peer, topic, self._prune_reason(to_peer, topic))
        have: dict[str, dict[str, None]] = {}
        for ihave in control_msg.ihave:
            have.setdefault(ihave.topicID, {}).update(dict.fromkeys(map(_hex, ihave.messageIDs)))
        for topic, mids in have.items():
            self.tracer.ihave(self._me, to_peer, topic, list(mids))
        for iwant in control_msg.iwant:
            self.tracer.iwant(self._me, to_peer, [_hex(m) for m in iwant.messageIDs])
        await super().emit_control_message(control_msg, to_peer)

    def _prune_reason(self, peer: ID, topic: str) -> str:
        return "score" if self.scorer.score(peer, [topic]) < 0 else "overflow"

    def mesh_heartbeat(self):
        bad: list[tuple[ID, str]] = []
        for topic, peers in self.mesh.items():
            for peer in [p for p in peers if self.scorer.score(p, [topic]) < 0]:
                peers.discard(peer)
                self._notify_mesh_peer_removed(peer, topic)
                self.scorer.on_leave_mesh(peer, topic)
                self._add_back_off(peer, topic, False)
                bad.append((peer, topic))
        to_graft, to_prune = super().mesh_heartbeat()
        for peer, topic in bad:
            to_prune[peer].append(topic)
        self.tracer.heartbeat(self._me, self)
        return to_graft, to_prune


class TracedPubsub(Pubsub):
    """Pubsub that reports duplicates and rejections, which never reach the router."""

    async def push_msg(self, msg_forwarder: ID, msg: rpc_pb2.Message) -> None:
        tracer: Tracer = self.router.tracer
        mid = self.get_message_id(msg).hex()
        if self._is_msg_seen(msg):
            if msg_forwarder != self.my_id:
                for topic in msg.topicIDs:
                    tracer.duplicate(self.my_id, msg_forwarder, topic, mid)
            return
        gated = not self.router.scorer.allow_publish(msg_forwarder, list(msg.topicIDs))
        await super().push_msg(msg_forwarder, msg)
        if msg_forwarder != self.my_id and not self._is_msg_seen(msg):
            for topic in msg.topicIDs:
                reason = "score" if gated else "invalid"
                tracer.reject(self.my_id, msg_forwarder, topic, mid, reason)
