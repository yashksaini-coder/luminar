"""OTLP receiver — GossipSub spans and metrics from an OpenTelemetry Collector → bus events.

Real nodes on any machine export through `luminar-otel` to a Collector, which fans out to Jaeger,
Prometheus and here (`POST /api/otlp/v1/traces` and `/v1/metrics`, OTLP/JSON). Everything emitted
from this module carries `source="collector"`, and nodes appear in the snapshot with it too.

Skipped on purpose: data this process exported itself, and any simulated engine's output.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from backend.events.types import BaseEvent, GossipGraft, GossipMessage, GossipPrune
from backend.live.mainnet import GEO_SCALE
from backend.peers import is_attacker
from backend.regions import place

SOURCE = "collector"
TTL_S = 30.0  # nodes export metrics every 2 s
MAX_NODES = 512
MAX_NAMES = 4096
MAX_EVENTS = 2000  # per request
MAX_LINKS = 64
PREFIX = "real:"
MAX_TEXT = 128  # every string is re-sent in each snapshot frame


def _attrs(items: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items or ():
        value = item.get("value") or {}
        if "stringValue" in value:
            out[item["key"]] = str(value["stringValue"])[:MAX_TEXT]
        elif "intValue" in value:
            out[item["key"]] = int(_number(value["intValue"], -(2**53), 2**53))
        elif "doubleValue" in value:
            out[item["key"]] = _number(value["doubleValue"], -(2**53), 2**53)
    return out


@dataclass
class _Node:
    index: int
    service: str = ""
    last_seen: float = 0.0
    mesh_size: int = 0
    sent: int = 0
    received: int = 0
    links: dict[str, float] = field(default_factory=dict)  # other node → last delivery


def _label(value: Any) -> str:
    """Namespace a sender-chosen name, so no node can pose as a local peer or an observer."""
    name = str(value or "")[:MAX_TEXT]
    return PREFIX + name if name else ""


def _number(value: Any, low: float, high: float) -> float:
    """A sender's number, finite and in range. Out-of-range values would otherwise be stored and
    break JSON encoding of every later snapshot (orjson refuses ints over 64 bits)."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return low
    return min(high, max(low, number)) if math.isfinite(number) else low


class OtlpReceiver:
    def __init__(self, own_instance: str) -> None:
        self._own = own_instance
        self._nodes: dict[str, _Node] = {}
        self._names: dict[str, tuple[str, float]] = {}  # libp2p peer id → (node name, last heard)
        self._next_index = (
            40_000  # above telemetry (10000+), attackers (20000+), observers (30000+)
        )

    # ── Ingest ──

    def _foreign(self, groups: Any) -> Iterator[tuple[dict, dict]]:
        for group in groups or ():
            resource = _attrs((group.get("resource") or {}).get("attributes"))
            if resource.get("service.instance.id") == self._own:
                continue
            if resource.get("luminar.source") != "real":
                continue
            if "peer.id" in resource and "luminar.node" in resource:
                self._learn(resource["peer.id"], resource["luminar.node"])
            yield resource, group

    def _learn(self, peer_id: Any, name: Any) -> None:
        peer_id, name = str(peer_id), str(name)
        # First name wins while its node is heard, so a sender cannot rename a live node. Senders
        # share one collector token, so this is a safeguard between trusted nodes, not proof.
        known = self._names.get(peer_id)
        if known is not None and known[0] != name and known[1] >= time.time() - TTL_S:
            return
        if known is not None or len(self._names) < MAX_NAMES:
            self._names[peer_id] = (name, time.time())

    def _name(self, value: Any) -> str:
        text = str(value or "")
        return _label(self._names.get(text, (text,))[0])

    def _touch(self, name: str, resource: dict) -> _Node | None:
        node = self._nodes.get(name)
        if node is None:
            self._evict()
            if not name or len(self._nodes) >= MAX_NODES:
                return None
            node = self._nodes[name] = _Node(self._next_index)
            self._next_index += 1
        node.last_seen = time.time()
        node.service = str(resource.get("service.name", node.service))
        return node

    def traces(self, body: dict, at: float) -> list[BaseEvent]:
        """Map one ExportTraceServiceRequest to bus events stamped with sim time `at`."""
        spans = [
            (resource, span, _attrs(span.get("attributes")))
            for resource, group in self._foreign(body.get("resourceSpans"))
            for scope in group.get("scopeSpans") or ()
            for span in scope.get("spans") or ()
        ]
        for _, span, a in spans:  # names first: a batch can mention a node before its own span
            name = a.get("peer.name") or (
                a.get("to") if span.get("name") == "gossipsub.forward" else None
            )
            if "peer.id" in a and name:
                self._learn(str(a["peer.id"]), str(name))
        events: list[BaseEvent] = []
        for resource, span, a in spans:
            try:
                events.extend(self._span_events(resource, span, a, at))
            except (TypeError, ValueError, KeyError, AttributeError):
                continue  # one malformed span must not discard its batch
            if len(events) >= MAX_EVENTS:
                break
        return events[:MAX_EVENTS]

    def _span_events(self, resource: dict, span: dict, a: dict, at: float) -> Iterator[BaseEvent]:
        kind = span.get("name")
        topic = str(a.get("topic", ""))
        msg_id = f"rx-{str(span.get('traceId', ''))[:10]}"
        if kind == "gossipsub.publish":
            name = self._name(a.get("peer.id"))
            if (node := self._touch(name, resource)) is not None:
                node.sent += 1
                yield GossipMessage(
                    at=at, topic=topic, from_peer=name, msg_id=msg_id, source=SOURCE
                )
        elif kind == "gossipsub.forward":
            frm, to = self._name(a.get("from")), self._name(a.get("peer.id"))
            if (node := self._touch(to, resource)) is None:
                return
            node.received += 1
            if frm in self._nodes:
                node.links.pop(frm, None)  # re-insert at the end: the dict is oldest first
                node.links[frm] = node.last_seen
                if len(node.links) > MAX_LINKS:
                    del node.links[next(iter(node.links))]
            start = _number(span.get("startTimeUnixNano"), 0, 2**63)
            took_ns = _number(span.get("endTimeUnixNano"), 0, 2**63) - start
            yield GossipMessage(
                at=at,
                topic=topic,
                from_peer=frm,
                to_peer=to,
                msg_id=msg_id,
                hops=int(_number(a.get("hop"), 1, 1000)),
                latency_ms=round(_number(took_ns / 1e6, 0, 60_000), 2),
                source=SOURCE,
            )
        elif kind == "gossipsub.heartbeat":
            name = self._name(a.get("peer.id"))
            if self._touch(name, resource) is None:
                return
            for event in span.get("events") or ():
                e = _attrs(event.get("attributes"))
                link = {"from_peer": name, "to_peer": self._name(e.get("to"))}
                link["topic"] = str(e.get("topic", ""))
                if event.get("name") == "gossipsub.graft":
                    yield GossipGraft(at=at, **link, source=SOURCE)
                elif event.get("name") == "gossipsub.prune":
                    reason = str(e.get("reason", ""))
                    yield GossipPrune(at=at, **link, reason=reason, source=SOURCE)

    def metrics(self, body: dict) -> None:
        """A node's mesh gauge is its heartbeat: it shows up here before its first message."""
        for resource, group in self._foreign(body.get("resourceMetrics")):
            for scope in group.get("scopeMetrics") or ():
                for metric in scope.get("metrics") or ():
                    if metric.get("name") != "gossipsub_mesh_peer_counts":
                        continue
                    for point in (metric.get("gauge") or {}).get("dataPoints") or ():
                        name = _label(_attrs(point.get("attributes")).get("peer"))
                        if (node := self._touch(name, resource)) is not None:
                            node.mesh_size = int(
                                _number(point.get("asInt", point.get("asDouble")), 0, 10_000)
                            )

    # ── Read ──

    def _evict(self) -> None:
        cutoff = time.time() - TTL_S
        self._nodes = {k: n for k, n in self._nodes.items() if n.last_seen >= cutoff}
        self._names = {k: v for k, v in self._names.items() if v[1] >= cutoff}
        for node in self._nodes.values():
            node.links = {o: seen for o, seen in node.links.items() if seen >= cutoff}

    def get_nodes_as_peer_dicts(self) -> list[dict]:
        self._evict()
        out = []
        for name, n in self._nodes.items():
            short = name.removeprefix(PREFIX)
            at = place(short, remote=True)  # nodes do not report a location: this one is virtual
            attacker = is_attacker(short)
            links = [o for o in n.links if o in self._nodes]
            out.append(
                {
                    "peer_id": name,
                    "index": n.index,
                    "state": "attacker" if attacker else "receiving",
                    "connected_peers": links,
                    "messages_sent": n.sent,
                    "messages_received": n.received,
                    "gossip_score": 0.0,
                    "mesh_size": n.mesh_size,
                    "node_name": short,
                    "service": n.service,
                    "x": round(at["lon"] * GEO_SCALE, 1),
                    "y": round(-at["lat"] * GEO_SCALE, 1),
                    **at,
                    "is_telemetry": True,
                    "source": SOURCE,
                }
            )
        return out

    def get_status(self) -> dict:
        self._evict()
        return {"nodes": len(self._nodes), "names": sorted(self._nodes)[:64]}
