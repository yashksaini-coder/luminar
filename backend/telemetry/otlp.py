"""OTLP receiver — GossipSub spans and metrics from an OpenTelemetry Collector → bus events.

Real nodes on any machine export through `luminar-otel` to a Collector, which fans out to Jaeger,
Prometheus and here (`POST /api/otlp/v1/traces` and `/v1/metrics`, OTLP/JSON). Everything emitted
from this module carries `source="collector"`, and nodes appear in the snapshot with it too.

Skipped on purpose: data this process exported itself, and any simulated engine's output.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from backend.events.types import BaseEvent, GossipGraft, GossipMessage, GossipPrune
from backend.telemetry.manager import _geo_to_canvas

SOURCE = "collector"
TTL_S = 30.0  # nodes export metrics every 2 s
MAX_NODES = 512
MAX_NAMES = 4096
MAX_EVENTS = 2000  # per request
MAX_TEXT = 128  # every string is re-sent in each snapshot frame


def _attrs(items: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items or ():
        value = item.get("value") or {}
        if "stringValue" in value:
            out[item["key"]] = str(value["stringValue"])[:MAX_TEXT]
        elif "intValue" in value:
            out[item["key"]] = int(value["intValue"])
        elif "doubleValue" in value:
            out[item["key"]] = float(value["doubleValue"])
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


class OtlpReceiver:
    def __init__(self, own_instance: str) -> None:
        self._own = own_instance
        self._nodes: dict[str, _Node] = {}
        self._names: dict[str, str] = {}  # libp2p peer id → node name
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

    def _learn(self, peer_id: str, name: str) -> None:
        if peer_id in self._names or len(self._names) < MAX_NAMES:
            self._names[peer_id] = name

    def _name(self, value: Any) -> str:
        text = str(value or "")
        return self._names.get(text, text)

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
            events.extend(self._span_events(resource, span, a, at))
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
            node.links[frm] = node.last_seen
            took_ns = int(span.get("endTimeUnixNano", 0)) - int(span.get("startTimeUnixNano", 0))
            yield GossipMessage(
                at=at,
                topic=topic,
                from_peer=frm,
                to_peer=to,
                msg_id=msg_id,
                hops=max(1, int(a.get("hop", 1))),
                latency_ms=round(max(0, took_ns) / 1e6, 2),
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
                        name = str(_attrs(point.get("attributes")).get("peer", ""))
                        if (node := self._touch(name, resource)) is not None:
                            node.mesh_size = int(point.get("asInt", point.get("asDouble", 0)))

    # ── Read ──

    def _evict(self) -> None:
        cutoff = time.time() - TTL_S
        self._nodes = {k: n for k, n in self._nodes.items() if n.last_seen >= cutoff}

    def get_nodes_as_peer_dicts(self) -> list[dict]:
        self._evict()
        out = []
        cutoff = time.time() - TTL_S
        for name, n in self._nodes.items():
            x, y = _geo_to_canvas(None, None, name)
            links = [o for o, seen in n.links.items() if seen >= cutoff and o in self._nodes]
            out.append(
                {
                    "peer_id": name,
                    "index": n.index,
                    "state": "receiving",
                    "connected_peers": links,
                    "messages_sent": n.sent,
                    "messages_received": n.received,
                    "gossip_score": 0.0,
                    "mesh_size": n.mesh_size,
                    "node_name": name,
                    "service": n.service,
                    "x": x,
                    "y": y,
                    "is_telemetry": True,
                    "source": SOURCE,
                }
            )
        return out

    def get_status(self) -> dict:
        self._evict()
        return {"nodes": len(self._nodes), "names": sorted(self._nodes)[:64]}
