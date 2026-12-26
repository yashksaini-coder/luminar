#!/usr/bin/env python3
"""Round-trip smoke: Luminar → Collector → Jaeger, for whichever engine the backend runs.

The model needs 2 spans of one message in Jaeger; ENGINE=real needs a trace at least 3 hops deep,
and its metrics in Prometheus. CI runs both (.github/workflows/ci.yml, otel-smoke).

make otel-up
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 make backend   # in another shell
make otel-smoke   # LUMINAR_OTLP_TRACE_PCT=100 on the backend for an instant result
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = "http://localhost:8000"
JAEGER = "http://localhost:16686"
PROM = "http://localhost:9090"


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read())


def _token_header() -> dict[str, str]:
    """Admin token (if the backend has one) as a header; REST needs it like the socket does."""
    token = os.environ.get("LUMINAR_ADMIN_TOKEN")
    return {"X-Luminar-Token": token} if token else {}


def _post(url: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(body or {}).encode(),
        headers={"Content-Type": "application/json", **_token_header()},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def main() -> int:
    status = _get(f"{BASE}/api/otel/status")
    if not status.get("enabled"):
        print(
            "FAIL: exporter disabled — start the backend with OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318"
        )
        return 1
    source, pct = status["source"], status["sample_pct"]
    _post(f"{BASE}/api/sim/play")
    # Peers publish after a random 5-15 sim-second wait and only `pct` % of messages are traced:
    # poll until a traced message has travelled far enough (~2 msg/s at 1x, so 60 s is ample).
    min_hops = 3 if source == "real" else 1
    deadline = time.time() + 60
    trace = None
    while trace is None and time.time() < deadline:
        for item in _get(f"{BASE}/api/trace/recent?limit=50")["traces"]:
            if item["max_hops"] >= min_hops:
                detail = _get(f"{BASE}/api/trace/{item['msg_id']}")
                if detail.get("sampled"):
                    trace = detail
                    break
        time.sleep(0.5)
    if trace is None:
        print(f"FAIL: no traced message reached {min_hops} hops in 60 s (sample_pct={pct})")
        return 1
    tid = trace["trace_id"]
    depth = 0
    for _ in range(15):  # exporter, collector and Jaeger each batch for up to a second
        spans = _spans(tid)
        depth = _depth(spans)
        if depth >= min_hops:
            names = sorted({s["name"] for s in spans})
            print(f"OK: {source} {trace['msg_id']}: {len(spans)} spans, {depth} hops: {names}")
            print(f"    {JAEGER}/trace/{tid}")
            return 0 if source == "model" else _check_metrics()
        time.sleep(1)
    print(f"FAIL: Jaeger shows {depth} hops for {tid}, want {min_hops}; exporter: {status}")
    return 1


def _spans(tid: str) -> list[dict]:
    try:
        res = _get(f"{JAEGER}/api/v3/traces/{tid}")  # the stable, OTLP-shaped API
    except OSError:
        return []  # not ingested yet
    return [
        s
        for rs in res.get("result", {}).get("resourceSpans", [])
        for ss in rs["scopeSpans"]
        for s in ss["spans"]
    ]


def _depth(spans: list[dict]) -> int:
    """Hops on the longest publish → forward → forward chain that is fully present."""
    parent = {s["spanId"]: s.get("parentSpanId") for s in spans}
    best = 0
    for sid in parent:
        hops = 0
        while parent.get(sid) in parent:
            sid, hops = parent[sid], hops + 1
        if not parent.get(sid):  # reached the publish root, not a gap
            best = max(best, hops)
    return best


def _check_metrics() -> int:
    query = urllib.parse.quote('sum by (source) (gossipsub_mesh_churn_total{source="real"})')
    for _ in range(20):
        found = _get(f"{PROM}/api/v1/query?query={query}")["data"]["result"]
        if found and float(found[0]["value"][1]) > 0:
            print(f"OK: Prometheus has {found[0]['value'][1]} real GRAFT/PRUNE frames")
            return 0
        time.sleep(1)
    print("FAIL: no source=real churn in Prometheus")
    return 1


if __name__ == "__main__":
    sys.exit(main())
