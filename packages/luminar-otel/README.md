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
