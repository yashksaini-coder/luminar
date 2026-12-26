"""luminar-otel: real hosts → OpenTelemetry spans and metrics, checked in memory."""

from __future__ import annotations

import pytest

pytest.importorskip("libp2p")

from luminar_otel import payload
from luminar_otel.otel import build, span_id, trace_id
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.test_real_engine import TOPIC, network


def instrument(net, ratio: float = 1.0):
    spans, reader = InMemorySpanExporter(), InMemoryMetricReader()
    telemetry = build({}, SimpleSpanProcessor(spans), reader, ratio, net.gossip.name_of)
    net.gossip.tracer.tracers.append(telemetry.tracer)
    return telemetry, spans, reader


def points(reader) -> dict[str, list]:
    out: dict[str, list] = {}
    for resource in reader.get_metrics_data().resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                out[metric.name] = list(metric.data.data_points)
    return out


async def test_one_message_is_one_trace_with_a_span_per_hop():
    line = [("peer-0", "peer-1"), ("peer-1", "peer-2"), ("peer-2", "peer-3")]
    async with network(4, line) as net:
        _, spans, reader = instrument(net)
        msg_id = await net.publish("peer-0")
        await net.until(lambda: len(net.delivered(msg_id)) == 4)
        mid = net.gossip.get_trace(msg_id)["wire_id"]
        chain = [s for s in spans.get_finished_spans() if s.context.trace_id == trace_id(mid)]
        assert [s.name for s in chain] == ["gossipsub.publish"] + ["gossipsub.forward"] * 3
        root, *hops = chain
        assert root.parent is None
        assert root.attributes["peer.name"] == "peer-0" and root.attributes["msg.size"] > 0
        previous = root
        for i, span in enumerate(hops, 1):
            assert span.parent.span_id == previous.context.span_id
            assert (span.attributes["to"], span.attributes["hop"]) == (f"peer-{i}", i)
            assert span.context.span_id == span_id(mid, net.gossip._peers[f"peer-{i}"].id)
            assert span.start_time <= span.end_time
            previous = span
        assert net.gossip.tracer.errors == 0
        seconds = points(reader)["gossipsub_propagation_seconds"][0]
        assert seconds.count == 3 and 0 < seconds.sum < 3


async def test_unsampled_messages_leave_no_spans_but_still_count():
    async with network(3) as net:
        telemetry, spans, reader = instrument(net, ratio=0.0)
        msg_id = await net.publish("peer-0")
        await net.until(lambda: len(net.delivered(msg_id)) == 3)
        assert not telemetry.tracer.is_sampled(net.gossip.get_trace(msg_id)["wire_id"])
        assert spans.get_finished_spans() == ()
        assert points(reader)["gossipsub_propagation_seconds"][0].count == 2


async def test_sybil_shows_up_in_churn_rejections_and_scores():
    async with network(6) as net:
        _, spans, reader = instrument(net)
        await net.faults.inject_sybil(1, TOPIC)

        def pruned():
            return [
                event.attributes
                for s in spans.get_finished_spans()
                if s.name == "gossipsub.heartbeat"
                for event in s.events
                if event.name == "gossipsub.prune" and event.attributes["reason"] == "score"
            ]

        await net.until(lambda: len(pruned()) >= 4)
        assert {a["to"] for a in pruned()} == {"sybil-0"}
        found = points(reader)
        churn = {
            (p.attributes["action"], p.attributes["reason"]): p.value
            for p in found["gossipsub_mesh_churn_total"]
        }
        assert churn[("prune", "score")] >= 4
        assert {p.attributes["reason"]: p.value > 0 for p in found["gossipsub_rejected_total"]} == {
            "invalid": True,
            "score": False,
        }
        scores = {
            (p.attributes["component"], p.attributes["sign"]): p for p in found["gossipsub_score"]
        }
        assert {c for c, _ in scores} == {"total", *(f"p{i}" for i in range(1, 8))}
        assert scores[("p4", "negative")].max > 1
        assert scores[("total", "negative")].count >= 4
        assert {p.attributes["peer"] for p in found["gossipsub_mesh_peer_counts"]} >= {"peer-0"}


async def test_gossip_spans_link_to_the_message():
    async with network(12) as net:
        _, spans, _ = instrument(net)
        msg_id = await net.publish("peer-0")
        mid = net.gossip.get_trace(msg_id)["wire_id"]

        def ihave():
            return [s for s in spans.get_finished_spans() if s.name == "gossipsub.ihave"]

        await net.until(ihave)
        assert ihave()[0].links[0].context.trace_id == trace_id(mid)
        assert ihave()[0].context.trace_id != trace_id(mid)


@pytest.mark.parametrize(
    "data", [b"", b"spam", b"[]", b'{"id": 5}', b"[" * 4000, b'{"id": "x", "pad": "' + b"a" * 5000]
)
def test_hostile_payloads_are_rejected_not_raised(data):
    assert payload.decode(data) is None
    assert payload.sent_ns(data) is None


def test_payload_round_trip():
    data = payload.encode("msg-1", "peer-0")
    assert payload.decode(data)["id"] == "msg-1" and payload.sent_ns(data) > 0
