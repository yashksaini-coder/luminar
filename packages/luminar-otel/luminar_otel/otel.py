"""OpenTelemetry signals for GossipSub, built on the tracer adapter.

Trace and span ids are derived from the GossipSub message id and the receiving peer, so every
node computes the same ids on its own. Hops recorded on different machines join into one trace
with no trace context on the wire, and a trace-id ratio sampler makes the same decision for a
message everywhere.
"""

from __future__ import annotations

import hashlib
import random
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from libp2p.peer.id import ID
from libp2p.pubsub.gossipsub import GossipSub
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanProcessor
from opentelemetry.sdk.trace.id_generator import IdGenerator
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased
from opentelemetry.trace import (
    Link,
    NonRecordingSpan,
    SpanContext,
    SpanKind,
    TraceFlags,
    set_span_in_context,
)

from luminar_otel.payload import sent_ns
from luminar_otel.tracer import Tracer

SCOPE = "luminar-otel"
MAX_MESSAGES = 2000  # messages whose hop state is remembered
SCORE_BUCKETS = (0.0, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0)  # magnitudes
PROPAGATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


def trace_id(mid: str) -> int:
    return int.from_bytes(hashlib.sha256(f"gossipsub|{mid}".encode()).digest()[:16])


def span_id(mid: str, peer: ID) -> int:
    """The span in which `peer` first had this message: its publish, or its accepted delivery."""
    return int.from_bytes(hashlib.sha256(f"{mid}|{peer}".encode()).digest()[:8])


class _DerivedIds(IdGenerator):
    """Hands out the ids set by `use()`, else random ones. `use()` runs before every span: the SDK
    skips generate_trace_id when a span has a parent, which would leave a stale id behind."""

    def __init__(self) -> None:
        self._trace: int | None = None
        self._span: int | None = None

    def use(self, trace: int | None = None, span: int | None = None) -> None:
        self._trace, self._span = trace, span

    def generate_trace_id(self) -> int:
        value, self._trace = self._trace, None
        return value if value is not None else random.getrandbits(128) or 1

    def generate_span_id(self) -> int:
        value, self._span = self._span, None
        return value if value is not None else random.getrandbits(64) or 1


@dataclass
class _Message:
    hops: dict[ID, int]
    sent: dict[tuple[ID, ID], int]  # (from, to) → wall ns


class OtelTracer(Tracer):
    """Turns GossipSub callbacks into spans and metrics. Trio thread only, except the gauge."""

    def __init__(
        self,
        tracer_provider: TracerProvider,
        meter_provider: MeterProvider,
        ids: _DerivedIds,
        name_of: Callable[[ID], str] = str,
    ) -> None:
        self.name_of = name_of
        self._ids = ids
        self._sampler = tracer_provider.sampler
        self._spans = tracer_provider.get_tracer(SCOPE)
        self._messages: OrderedDict[str, _Message] = OrderedDict()
        self._churn: dict[ID, list[tuple[str, int, dict[str, Any]]]] = defaultdict(list)
        self._topics: set[str] = set()  # topics whose counter series exist
        self._mesh: dict[tuple[str, str], int] = {}  # (peer name, topic) → mesh size

        meter = meter_provider.get_meter(SCOPE)
        self._ihave = meter.create_counter("gossipsub_ihave_total", description="IHAVE frames sent")
        self._iwant = meter.create_counter("gossipsub_iwant_total", description="IWANT frames sent")
        self._mesh_churn = meter.create_counter(
            "gossipsub_mesh_churn_total", description="GRAFT and PRUNE frames sent, by reason"
        )
        self._rejected = meter.create_counter(
            "gossipsub_rejected_total", description="messages rejected, by reason"
        )
        self._duplicates = meter.create_counter(
            "gossipsub_duplicate_total", description="messages received again"
        )
        self._score = meter.create_histogram(
            "gossipsub_score",
            description="score magnitude of each neighbour per heartbeat, split by sign; "
            "component is total or p1..p7",
        )
        self._propagation = meter.create_histogram(
            "gossipsub_propagation_seconds", description="publish to accepted delivery"
        )
        meter.create_observable_gauge(
            "gossipsub_mesh_peer_counts",
            callbacks=[self._observe_mesh],
            description="mesh size per host and topic",
        )

    # ── Helpers ──

    def is_sampled(self, mid: str) -> bool:
        decision = self._sampler.should_sample(None, trace_id(mid), "")
        return decision.decision.is_sampled()

    def stopped(self, peer: ID) -> None:
        """Stop reporting a host that was shut down."""
        name = self.name_of(peer)
        self._mesh = {k: v for k, v in self._mesh.items() if k[0] != name}
        self._churn.pop(peer, None)

    def _context(self, mid: str, peer: ID) -> SpanContext:
        flags = TraceFlags(TraceFlags.SAMPLED)
        return SpanContext(trace_id(mid), span_id(mid, peer), is_remote=True, trace_flags=flags)

    def _message(self, mid: str) -> _Message:
        message = self._messages.get(mid)
        if message is None:
            message = self._messages[mid] = _Message({}, {})
            if len(self._messages) > MAX_MESSAGES:
                self._messages.popitem(last=False)
        return message

    def _message_span(
        self,
        name: str,
        mid: str,
        peer: ID,
        parent: ID | None,
        kind: SpanKind,
        start_ns: int,
        attributes: dict[str, Any],
    ) -> None:
        self._ids.use(trace_id(mid), span_id(mid, peer))
        context = Context()  # explicit: never inherit whatever span is current on this thread
        if parent is not None:
            context = set_span_in_context(NonRecordingSpan(self._context(mid, parent)), context)
        span = self._spans.start_span(
            name, context=context, kind=kind, start_time=start_ns, attributes=attributes
        )
        span.end(max(start_ns, time.time_ns()))

    # ── Messages ──

    def publish(self, peer: ID, topic: str, mid: str, data: bytes) -> None:
        self._message(mid).hops[peer] = 0
        attributes = {
            "msg.id": mid,
            "topic": topic,
            "peer.id": str(peer),
            "peer.name": self.name_of(peer),
            "msg.size": len(data),
        }
        now = time.time_ns()
        self._message_span("gossipsub.publish", mid, peer, None, SpanKind.PRODUCER, now, attributes)

    def send(self, peer: ID, to: ID, mid: str, via: str) -> None:
        self._message(mid).sent[(peer, to)] = time.time_ns()

    def deliver(self, peer: ID, frm: ID, topic: str, mid: str, data: bytes) -> None:
        message = self._message(mid)
        now = time.time_ns()
        attributes: dict[str, Any] = {
            "msg.id": mid,
            "topic": topic,
            "peer.id": str(peer),
            "from": self.name_of(frm),
            "to": self.name_of(peer),
        }
        # The hop count is not on the wire: known only if this process also hosts the sender
        if frm in message.hops:
            message.hops[peer] = attributes["hop"] = message.hops[frm] + 1
        start = message.sent.get((frm, peer), now)
        self._message_span(
            "gossipsub.forward", mid, peer, frm, SpanKind.CONSUMER, start, attributes
        )
        published = sent_ns(data)
        if published is not None:
            # Across machines this includes their clock offset
            self._propagation.record(max(0, now - published) / 1e9, {"topic": topic})

    def duplicate(self, peer: ID, frm: ID, topic: str, mid: str) -> None:
        self._duplicates.add(1, {"topic": topic})

    def reject(self, peer: ID, frm: ID, topic: str, mid: str, reason: str) -> None:
        self._rejected.add(1, {"topic": topic, "reason": reason})

    # ── Control ──

    def _gossip_span(self, name: str, peer: ID, to: ID, mids: list[str], holder: ID) -> None:
        links = [
            Link(SpanContext(trace_id(m), span_id(m, holder), True, TraceFlags(TraceFlags.SAMPLED)))
            for m in mids
            if self.is_sampled(m)
        ]
        if not links:
            return
        # Its own trace, linked to the messages it is about. The sampler sees this span's id, so
        # reuse a sampled message's trace-id tail to be kept exactly when the message is.
        self._ids.use(
            (random.getrandbits(64) << 64) | (links[0].context.trace_id & (2**64 - 1)),
            random.getrandbits(64) or 1,
        )
        attributes = {"from": self.name_of(peer), "to": self.name_of(to), "msg.count": len(mids)}
        self._spans.start_span(
            name, context=Context(), kind=SpanKind.PRODUCER, links=links, attributes=attributes
        ).end()

    def ihave(self, peer: ID, to: ID, topic: str, mids: list[str]) -> None:
        self._ihave.add(1, {"topic": topic})
        self._gossip_span("gossipsub.ihave", peer, to, mids, holder=peer)

    def iwant(self, peer: ID, to: ID, mids: list[str]) -> None:
        self._iwant.add(1)
        # The requester has no span for these messages yet, so link the peer that offered them
        self._gossip_span("gossipsub.iwant", peer, to, mids, holder=to)

    def _record_churn(self, action: str, peer: ID, to: ID, topic: str, reason: str) -> None:
        self._mesh_churn.add(1, {"topic": topic, "action": action, "reason": reason})
        attributes = {"to": self.name_of(to), "topic": topic, "reason": reason}
        self._churn[peer].append((f"gossipsub.{action}", time.time_ns(), attributes))

    def graft(self, peer: ID, to: ID, topic: str) -> None:
        self._record_churn("graft", peer, to, topic, "mesh_low")

    def prune(self, peer: ID, to: ID, topic: str, reason: str) -> None:
        self._record_churn("prune", peer, to, topic, reason)

    def heartbeat(self, peer: ID, router: GossipSub) -> None:
        """Flush the GRAFTs and PRUNEs since the last heartbeat as events on one span."""
        name = self.name_of(peer)
        events = self._churn.pop(peer, None)
        if events:
            attributes = {"peer.id": str(peer), "peer.name": name}
            self._ids.use()
            span = self._spans.start_span(
                "gossipsub.heartbeat",
                context=Context(),
                start_time=events[0][1],
                attributes=attributes,
            )
            for event_name, at, event_attributes in events:
                span.add_event(event_name, event_attributes, at)
            span.end()
        for topic, members in router.mesh.items():
            if topic not in self._topics:
                self._create_series(topic)
            self._mesh[(name, topic)] = len(members)
            for other in router.pubsub.peer_topics.get(topic, ()):
                for component, value in score_components(router, other, topic).items():
                    # OTel histograms discard negative values, so the sign is an attribute
                    sign = "negative" if value < 0 else "positive"
                    labels = {"topic": topic, "component": component, "sign": sign}
                    self._score.record(abs(value), labels)

    def _create_series(self, topic: str) -> None:
        """Start every known reason at 0: rate() cannot see the jump of a series born at 20."""
        self._topics.add(topic)
        for action, reason in (("graft", "mesh_low"), ("prune", "overflow"), ("prune", "score")):
            self._mesh_churn.add(0, {"topic": topic, "action": action, "reason": reason})
        for reason in ("invalid", "score"):
            self._rejected.add(0, {"topic": topic, "reason": reason})

    def _observe_mesh(self, _options: CallbackOptions) -> Iterable[Observation]:
        for (name, topic), size in self._mesh.copy().items():  # exporter thread
            yield Observation(size, {"peer": name, "topic": topic})


def score_components(router: GossipSub, peer: ID, topic: str) -> dict[str, float]:
    """One neighbour's score split into the terms py-libp2p's scorer adds up."""
    p, s = router.scorer.params, router.scorer.get_score_stats(peer, topic)
    behaviour = sum(
        s[k]
        for k in (
            "behavior_penalty",
            "graft_flood_penalty",
            "iwant_spam_penalty",
            "ihave_spam_penalty",
            "equivocation_penalty",
        )
    )

    def capped(key: str, param: Any) -> float:
        return param.weight * min(s[key], param.cap)

    over = max(0.0, behaviour - p.p5_behavior_penalty_threshold)
    return {
        "total": s["total_score"],
        "p1": capped("time_in_mesh", p.p1_time_in_mesh),
        "p2": capped("first_deliveries", p.p2_first_message_deliveries),
        "p3": capped("mesh_deliveries", p.p3_mesh_message_deliveries),
        "p4": 0.0 - capped("invalid_messages", p.p4_invalid_messages),
        "p5": 0.0 - over * p.p5_behavior_penalty_weight,
        "p6": s["app_specific_score"] * p.p6_appl_slack_weight,
        "p7": 0.0 - s["ip_colocation_penalty"],
    }


@dataclass
class Telemetry:
    tracer: OtelTracer
    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    sample_ratio: float

    def shutdown(self) -> None:
        self.tracer_provider.shutdown()
        self.meter_provider.shutdown()


def build(
    resource: dict[str, str | int],
    span_processor: SpanProcessor,
    metric_reader: MetricReader,
    sample_ratio: float = 1.0,
    name_of: Callable[[ID], str] = str,
) -> Telemetry:
    ids = _DerivedIds()
    res = Resource.create(resource)
    tracer_provider = TracerProvider(
        sampler=TraceIdRatioBased(sample_ratio), resource=res, id_generator=ids
    )
    tracer_provider.add_span_processor(span_processor)

    def buckets(name: str, bounds: tuple[float, ...]) -> View:
        return View(
            instrument_name=name, aggregation=ExplicitBucketHistogramAggregation(list(bounds))
        )

    meter_provider = MeterProvider(
        [metric_reader],
        resource=res,
        views=[
            buckets("gossipsub_score", SCORE_BUCKETS),
            buckets("gossipsub_propagation_seconds", PROPAGATION_BUCKETS),
        ],
    )
    tracer = OtelTracer(tracer_provider, meter_provider, ids, name_of)
    return Telemetry(tracer, tracer_provider, meter_provider, sample_ratio)


def configure(
    endpoint: str,
    resource: dict[str, str | int],
    sample_ratio: float = 1.0,
    name_of: Callable[[ID], str] = str,
    token: str | None = None,
) -> Telemetry:
    """Export traces and metrics to an OTLP/HTTP collector, e.g. http://localhost:4318.

    `token` is sent as a bearer token, for a collector that authenticates remote nodes.
    """
    headers = {"Authorization": f"Bearer {token}"} if token else None
    base = endpoint.rstrip("/")
    return build(
        {"service.name": "gossipsub-node", "luminar.source": "real", **resource},
        BatchSpanProcessor(
            OTLPSpanExporter(endpoint=f"{base}/v1/traces", headers=headers, timeout=3),
            schedule_delay_millis=1000,
        ),
        PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=f"{base}/v1/metrics", headers=headers, timeout=3),
            export_interval_millis=2000,
        ),
        sample_ratio,
        name_of,
    )
