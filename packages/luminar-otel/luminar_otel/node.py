"""One instrumented GossipSub node, for running real peers on other machines.

    python -m luminar_otel.node --name tokyo-1 --listen /ip4/0.0.0.0/tcp/4001 \\
        --connect /ip4/10.0.0.5/tcp/4001/p2p/12D3Koo... --otlp http://10.0.0.5:4319

OTEL_TOKEN is sent to the collector as a bearer token (an environment variable, so it stays out of
the process list).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os

import trio
from libp2p import new_host
from libp2p.crypto.ed25519 import create_new_key_pair
from libp2p.peer.id import ID
from libp2p.peer.peerinfo import info_from_p2p_addr
from libp2p.tools.anyio_service.context import background_trio_service
from multiaddr import Multiaddr

from luminar_otel import payload
from luminar_otel.otel import configure
from luminar_otel.tracer import TracedGossipSub, TracedPubsub

TOPIC = "lumina/blocks/1.0"


async def run(args: argparse.Namespace) -> None:
    seed = hashlib.sha256(args.key.encode()).digest() if args.key else None
    host = new_host(key_pair=create_new_key_pair(seed))
    me = host.get_id()

    def name_of(peer: ID) -> str:
        return args.name if peer == me else str(peer)

    telemetry = configure(
        args.otlp,
        {"luminar.node": args.name, "peer.id": str(me), "service.instance.id": str(me)},
        args.sample,
        name_of,
        os.environ.get("OTEL_TOKEN"),
    )
    router = TracedGossipSub(
        protocols=["/meshsub/1.1.0"],
        degree=6,
        degree_low=4,
        degree_high=8,
        heartbeat_interval=1,
        tracer=telemetry.tracer,
    )
    pubsub = TracedPubsub(host, router)
    try:
        async with (
            host.run([Multiaddr(args.listen)]),
            background_trio_service(pubsub),
            background_trio_service(router),
        ):
            await pubsub.wait_until_ready()
            pubsub.set_topic_validator(
                args.topic, lambda _peer, msg: payload.decode(msg.data) is not None, False
            )
            subscription = await pubsub.subscribe(args.topic)
            for addr in host.get_addrs():
                print(addr, flush=True)  # hand one of these to the next node's --connect
            async with trio.open_nursery() as nursery:
                nursery.start_soon(_drain, subscription)
                nursery.start_soon(_keep_connected, host, args.connect)
                if args.publish_every > 0:
                    nursery.start_soon(_publish, pubsub, args)
    finally:
        telemetry.shutdown()


async def _drain(subscription) -> None:
    while True:
        await subscription.get()


async def _keep_connected(host, addrs: list[str]) -> None:
    infos = [info_from_p2p_addr(Multiaddr(a)) for a in addrs]
    while True:
        for info in infos:
            if info.peer_id not in host.get_connected_peers():
                try:
                    with trio.move_on_after(5):
                        await host.connect(info)
                except Exception as exc:
                    print(f"dial {info.peer_id} failed: {exc}", flush=True)
        await trio.sleep(2)


async def _publish(pubsub, args: argparse.Namespace) -> None:
    n = 0
    while True:
        await trio.sleep(args.publish_every)
        n += 1
        await pubsub.publish(args.topic, payload.encode(f"{args.name}-{n}", args.name))


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m luminar_otel.node", description=__doc__)
    p.add_argument("--name", required=True, help="label shown in Luminar, Jaeger and Grafana")
    p.add_argument("--listen", default="/ip4/127.0.0.1/tcp/0")
    p.add_argument("--connect", action="append", default=[], metavar="MULTIADDR")
    p.add_argument("--otlp", default="http://localhost:4318", help="OTLP/HTTP collector")
    p.add_argument("--topic", default=TOPIC)
    p.add_argument("--publish-every", type=float, default=5.0, help="seconds; 0 = only relay")
    p.add_argument("--sample", type=float, default=1.0, help="share of messages traced, 0..1")
    p.add_argument("--key", help="any text; fixes the peer id across restarts (demo use only)")
    args = p.parse_args()
    with contextlib.suppress(KeyboardInterrupt):
        trio.run(run, args)


if __name__ == "__main__":
    main()
