"""OTLP receiver: Collector JSON → bus events and live nodes, with provenance."""

from __future__ import annotations

import asyncio

import httpx
import orjson
import pytest

from backend import main
from backend.events.types import GossipGraft, GossipMessage, GossipPrune
from backend.otel.exporter import OtlpTraceExporter
from backend.otel.ids import INSTANCE_ID
from backend.otel.metrics import GossipMetrics
from backend.telemetry.otlp import MAX_LINKS, MAX_NODES, OtlpReceiver

TOPIC = "lumina/blocks/1.0"


def attrs(**kv) -> list[dict]:
    kinds = {str: "stringValue", int: "intValue", float: "doubleValue"}
    return [
        {"key": k.replace("__", "."), "value": {kinds[type(v)]: str(v) if type(v) is int else v}}
        for k, v in kv.items()
    ]


def traces(spans: list[dict], **resource) -> dict:
    resource = {"luminar__source": "real", "service__name": "gossipsub-node", **resource}
    return {
        "resourceSpans": [
            {"resource": {"attributes": attrs(**resource)}, "scopeSpans": [{"spans": spans}]}
        ]
    }


def publish(peer: str, name: str) -> dict:
    a = attrs(topic=TOPIC, peer__id=peer, peer__name=name)
    return {"name": "gossipsub.publish", "traceId": "ab" * 16, "attributes": a}


def forward(frm: str, peer: str, to: str, **extra) -> dict:
    return {
        "name": "gossipsub.forward",
        "traceId": "ab" * 16,
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "1012500000",
        "attributes": attrs(topic=TOPIC, peer__id=peer, to=to, **{"from": frm}, **extra),
    }


def mesh_metric(name: str, size: int, **resource) -> dict:
    resource = {"luminar__source": "real", **resource}
    point = {"attributes": attrs(peer=name, topic=TOPIC), "asInt": str(size)}
    metric = {"name": "gossipsub_mesh_peer_counts", "gauge": {"dataPoints": [point]}}
    return {
        "resourceMetrics": [
            {"resource": {"attributes": attrs(**resource)}, "scopeMetrics": [{"metrics": [metric]}]}
        ]
    }


def test_spans_become_labelled_events_with_names_resolved():
    rx = OtlpReceiver("me")
    # "from" is a raw peer id: the receiving node does not know the sender's name
    events = rx.traces(
        traces([forward("12D3A", "12D3B", "oslo", hop=2), publish("12D3A", "rome")]), 7.0
    )
    hop, origin = events
    assert (hop.from_peer, hop.to_peer, hop.hops, hop.latency_ms) == (
        "real:rome",
        "real:oslo",
        2,
        12.5,
    )
    assert (origin.from_peer, origin.to_peer, origin.hops) == ("real:rome", "", 0)
    assert {e.source for e in events} == {"collector"} and {e.at for e in events} == {7.0}
    nodes = {n["peer_id"]: n for n in rx.get_nodes_as_peer_dicts()}
    assert nodes["real:oslo"]["node_name"] == "oslo"
    assert nodes["real:rome"]["source"] == "collector"
    rx.traces(traces([forward("12D3A", "12D3B", "oslo")]), 8.0)  # both ends known by now
    linked = {n["peer_id"]: n["connected_peers"] for n in rx.get_nodes_as_peer_dicts()}
    assert linked["real:oslo"] == ["real:rome"]


def test_heartbeat_events_become_graft_and_prune():
    span = {
        "name": "gossipsub.heartbeat",
        "attributes": attrs(peer__id="12D3A", peer__name="rome"),
        "events": [
            {"name": "gossipsub.graft", "attributes": attrs(to="oslo", topic=TOPIC)},
            {
                "name": "gossipsub.prune",
                "attributes": attrs(to="evil", topic=TOPIC, reason="score"),
            },
        ],
    }
    graft, prune = OtlpReceiver("me").traces(traces([span]), 1.0)
    assert isinstance(graft, GossipGraft) and graft.to_peer == "real:oslo"
    assert isinstance(prune, GossipPrune) and prune.reason == "score"


def test_a_node_appears_from_metrics_alone_and_expires(monkeypatch):
    rx = OtlpReceiver("me")
    rx.metrics(mesh_metric("tokyo", 5))
    assert [(n["peer_id"], n["mesh_size"]) for n in rx.get_nodes_as_peer_dicts()] == [
        ("real:tokyo", 5)
    ]
    import backend.telemetry.otlp as otlp

    now = otlp.time.time()
    monkeypatch.setattr(otlp.time, "time", lambda: now + 31)
    assert rx.get_nodes_as_peer_dicts() == []


def test_own_and_simulated_exports_are_ignored():
    rx = OtlpReceiver("me")
    span = [publish("12D3A", "rome")]
    assert rx.traces(traces(span, service__instance__id="me"), 0.0) == []
    assert rx.traces(traces(span, luminar__source="model"), 0.0) == []
    rx.metrics(mesh_metric("x", 1, service__instance__id="me"))
    assert rx.get_status()["nodes"] == 0


def test_a_sender_cannot_pose_as_a_local_peer_or_rename_another_node():
    rx = OtlpReceiver("me")
    rx.metrics(mesh_metric("peer-0", 3))
    rx.traces(traces([publish("12D3A", "rome")]), 0.0)
    rx.traces(traces([publish("12D3A", "impostor")]), 0.0)
    assert set(rx.get_status()["names"]) == {"real:peer-0", "real:rome"}


def test_names_expire_so_a_squatted_or_junk_name_does_not_stick(monkeypatch):
    import backend.telemetry.otlp as otlp

    rx = OtlpReceiver("me")
    rx.traces(traces([publish("12D3A", "impostor")]), 0.0)
    now = otlp.time.time()
    monkeypatch.setattr(otlp.time, "time", lambda: now + 31)
    rx.traces(traces([publish("12D3A", "rome")]), 0.0)
    assert rx.get_status()["names"] == ["real:rome"]


def test_a_malformed_span_does_not_discard_its_batch():
    rx = OtlpReceiver("me")
    numeric = publish("12D3Z", "x")
    numeric["attributes"] = attrs(topic=TOPIC, peer__id=7, peer__name=9)
    broken = {"name": "gossipsub.heartbeat", "attributes": attrs(peer__id="12D3Q"), "events": [5]}
    events = rx.traces(traces([numeric, broken, publish("12D3A", "rome")]), 0.0)
    assert [e.from_peer for e in events] == ["real:9", "real:rome"]


@pytest.mark.parametrize("bad", ["9" * 30, "1e400", "nan", "-5", "x", "9" * 5000])
def test_hostile_numbers_never_reach_a_snapshot(bad):
    rx = OtlpReceiver("me")
    body = mesh_metric("tokyo", 1)
    point = body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]["gauge"]["dataPoints"][0]
    point["asInt"] = bad
    rx.metrics(body)
    span = forward("12D3A", "12D3B", "oslo")
    span["attributes"].append({"key": "hop", "value": {"intValue": bad}})
    span["startTimeUnixNano"], span["endTimeUnixNano"] = "0", bad
    events = rx.traces(traces([span]), 0.0)
    orjson.dumps(rx.get_nodes_as_peer_dicts())
    assert 1 <= events[0].hops <= 1000 and 0 <= events[0].latency_ms <= 60_000
    assert orjson.loads(events[0].to_json())


def test_links_are_bounded_and_only_to_known_nodes():
    rx = OtlpReceiver("me")
    rx.traces(traces([forward("stranger", "12D3B", "oslo")]), 0.0)
    assert rx._nodes["real:oslo"].links == {}
    for i in range(MAX_LINKS + 10):
        rx.metrics(mesh_metric(f"n{i}", 1))
        rx.traces(traces([forward(f"n{i}", "12D3B", "oslo")]), 0.0)
    links = rx._nodes["real:oslo"].links
    assert len(links) == MAX_LINKS and "real:n0" not in links


def test_node_table_is_bounded():
    rx = OtlpReceiver("me")
    for i in range(MAX_NODES + 5):
        rx.metrics(mesh_metric(f"n{i}", 1))
    assert rx.get_status()["nodes"] == MAX_NODES


def test_received_traffic_is_not_counted_or_exported_as_ours():
    event = GossipMessage(at=1.0, topic=TOPIC, from_peer="rome", msg_id="rx-1", source="collector")
    metrics = GossipMetrics()
    before = dict(metrics.counters)
    metrics.sink(event)
    assert dict(metrics.counters) == before
    exporter = OtlpTraceExporter("http://x", 100, http_post=lambda _u, _b: 200)
    exporter.sink(event)
    assert exporter.status()["queued"] == 0
    assert event.to_dict()["source"] == "collector"
    assert "source" not in GossipMessage(at=1.0).to_dict()


@pytest.fixture
def post():
    main._trio_token = main._sim_cancel_scope = None
    main._build_simulation(3)

    def send(path: str, **kw) -> httpx.Response:
        async def go():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                return await client.post(path, **kw)

        return asyncio.run(go())

    yield send
    main.otlp_receiver._nodes.clear()


def test_routes_accept_otlp_json_and_reject_the_rest(post):
    assert post("/api/otlp/v1/metrics", json=mesh_metric("tokyo", 4)).json() == {}
    ids = [n["peer_id"] for n in main._merge_real_peers(main.engine.get_snapshot())["nodes"]]
    assert "real:tokyo" in ids
    own = mesh_metric("mine", 4, service__instance__id=INSTANCE_ID)
    assert post("/api/otlp/v1/metrics", json=own).status_code == 200
    assert "real:mine" not in main.otlp_receiver.get_status()["names"]
    protobuf = {"content-type": "application/x-protobuf"}
    assert post("/api/otlp/v1/traces", content=b"\x00", headers=protobuf).status_code == 415
    js = {"content-type": "application/json"}
    assert post("/api/otlp/v1/traces", content=b"{", headers=js).status_code == 400
    assert post("/api/otlp/v1/traces", content=b"[]", headers=js).status_code == 400
    bad = {"resourceSpans": [{"resource": 5}]}
    assert post("/api/otlp/v1/traces", json=bad).status_code == 400


def test_ingest_token_opens_only_the_otlp_routes(post, monkeypatch):
    monkeypatch.setattr(main, "_ADMIN_TOKEN", "admin")
    monkeypatch.setattr(main, "_INGEST_TOKEN", "ingest")
    body = mesh_metric("tokyo", 1)
    assert post("/api/otlp/v1/metrics", json=body).status_code == 403
    ingest = {"x-luminar-token": "ingest"}
    assert post("/api/otlp/v1/metrics", json=body, headers=ingest).status_code == 200
    assert post("/api/sim/pause", headers=ingest).status_code == 403
    forged = {**ingest, "host": "t/api/otlp/?x="}  # request.url would parse this as the path
    assert post("/api/sim/pause", headers=forged).status_code == 403
    assert post("/api/sim/pause", headers={"x-luminar-token": "admin"}).status_code == 200
