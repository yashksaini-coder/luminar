"""Virtual regions: stable placement and a complete, symmetric latency matrix."""

from __future__ import annotations

import pytest

from backend.regions import NAMES, REGIONS, one_way_ms, place, region_of, rtt_ms
from backend.simulation.engine import SimulationEngine


def test_every_pair_has_a_symmetric_round_trip():
    for a in NAMES:
        for b in NAMES:
            assert rtt_ms(a, b) == rtt_ms(b, a) > 0


def test_placement_is_labelled_near_its_region_and_distinct():
    spots = [place(f"peer-{i}") for i in range(50)]
    for i, spot in enumerate(spots):
        assert spot["region"] == region_of(f"peer-{i}") == NAMES[i % len(NAMES)]
        assert abs(spot["lat"] - REGIONS[spot["region"]][0]) <= 7
    assert len({(s["lat"], s["lon"]) for s in spots}) == 50
    remote = [place(f"peer-{i}", remote=True) for i in range(50)]
    assert len({(s["lat"], s["lon"]) for s in spots + remote}) == 100
    assert place("tokyo-node") == place("tokyo-node")


def test_one_way_is_half_the_round_trip():
    assert one_way_ms("peer-0", "peer-1") == rtt_ms("us-east", "frankfurt") / 2


def test_snapshot_places_nodes_but_the_model_adds_no_region_latency():
    snap = SimulationEngine(n_nodes=2, region_latency=True).get_snapshot()
    assert snap["region_latency"] is False
    assert snap["nodes"][1]["region"] == "frankfurt"


async def test_real_hosts_wait_for_the_region_latency():
    pytest.importorskip("libp2p")
    from tests.test_real_engine import network

    async with network(2) as net:
        net.gossip.base_delay_ms = one_way_ms  # us-east → frankfurt, 45 ms one way
        msg_id = await net.publish("peer-0")
        await net.until(lambda: len(net.delivered(msg_id)) == 2)
        assert 45 <= net.gossip.get_trace(msg_id)["hops"][1]["latency_ms"] < 200
