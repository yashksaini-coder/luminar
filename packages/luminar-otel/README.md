# luminar-otel

A tracer adapter for py-libp2p's GossipSub. py-libp2p has no pubsub tracer hook, so
`TracedPubsub` and `TracedGossipSub` subclass the router and wrap the points where messages and
control frames are sent, accepted and rejected.

```python
from luminar_otel.tracer import TracedGossipSub, TracedPubsub, Tracer

router = TracedGossipSub(tracer=MyTracer(), protocols=["/meshsub/1.1.0"], degree=6, degree_low=4, degree_high=8)
pubsub = TracedPubsub(host, router)
```

`TracedGossipSub` changes one behaviour: it prunes a mesh peer whose score is negative on the next
heartbeat, as the GossipSub v1.1 spec requires. py-libp2p 0.8.3 only prunes when the mesh is over
`degree_high`.

## OpenTelemetry

```python
from luminar_otel.otel import configure

telemetry = configure("http://localhost:4318", {"luminar.node": "tokyo-1"}, sample_ratio=0.1)
router = TracedGossipSub(tracer=telemetry.tracer, ...)
telemetry.shutdown()  # flushes
```

| GossipSub event | signal | name |
|---|---|---|
| publish | root span | `gossipsub.publish` |
| accepted delivery | child span per hop | `gossipsub.forward` (`from`, `to`, `hop` when known) |
| IHAVE / IWANT | linked span + counter | `gossipsub.ihave`, `gossipsub.iwant` · `gossipsub_ihave_total`, `gossipsub_iwant_total` |
| GRAFT / PRUNE | event on `gossipsub.heartbeat` + counter | `gossipsub_mesh_churn_total{action, reason}` |
| mesh size | gauge | `gossipsub_mesh_peer_counts{peer, topic}` |
| neighbour score | histogram | `gossipsub_score{component, sign}`, component `total` or `p1`..`p7` |
| propagation | histogram | `gossipsub_propagation_seconds` |
| rejected / repeated message | counter | `gossipsub_rejected_total{reason}`, `gossipsub_duplicate_total` |

- **Trace ids come from the message id**, so hops recorded on different machines join one trace with
  nothing added to the wire, and the ratio sampler makes the same choice for a message everywhere.
- **Scores are magnitudes with a `sign` attribute**, because OpenTelemetry histograms discard
  negative values. P1–P7 are the `component` attribute, not seven numeric attributes.
- **Propagation compares two clocks** when publisher and receiver are on different machines.

## A node on another machine

```bash
# on the machine running Luminar: also accept OTLP on :4319, with a token
export OTEL_TOKEN=$(openssl rand -hex 32)
make otel-up-remote

# on the other machine, from a checkout of this repo, with the same OTEL_TOKEN
OTEL_TOKEN=... uv run --project packages/luminar-otel python -m luminar_otel.node --name tokyo-1 \
    --listen /ip4/0.0.0.0/tcp/4001 --otlp http://<collector-host>:4319
```

The node prints its multiaddr. Pass it to the next node's `--connect`, with `0.0.0.0` replaced by the
machine's address. It shows up in Luminar within a few seconds.
