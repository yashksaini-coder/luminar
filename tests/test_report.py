"""Benchmark report: metric definitions, determinism and the `luminar run` command."""

from __future__ import annotations

import orjson
import pytest

from backend import cli, report
from backend.events.types import GossipGraft, GossipPrune
from backend.headless import HeadlessRun


def test_percentile_is_nearest_rank():
    assert report.percentile([], 50) is None
    assert report.percentile([3.0], 95) == 3.0
    assert report.percentile([4, 1, 3, 2], 50) == 2
    assert report.percentile(list(range(1, 101)), 95) == 95


def test_arrival_sums_latency_along_the_path_and_skips_pulls():
    hops = [
        {"peer": "a", "from": None, "via": "origin", "latency_ms": 0.0},
        {"peer": "b", "from": "a", "via": "mesh", "latency_ms": 10.0},
        {"peer": "c", "from": "b", "via": "mesh", "latency_ms": 5.0},
        {"peer": "d", "from": "c", "via": "iwant", "latency_ms": 0.0},
    ]
    assert report.arrival_ms(hops) == [10.0, 15.0]


def test_prune_time_runs_to_the_last_honest_holder():
    def graft(at, a, b):
        return GossipGraft(at=at, from_peer=a, to_peer=b)

    def prune(at, a, b):
        return GossipPrune(at=at, from_peer=a, to_peer=b, reason="score")

    events = [
        graft(10.0, "peer-1", "sybil-0"),  # the model grafts from the victim's side
        graft(10.0, "sybil-0", "peer-2"),  # real sybils graft themselves in
        graft(10.0, "peer-3", "sybil-1"),
        prune(11.0, "peer-1", "sybil-0"),
        prune(12.5, "peer-2", "sybil-0"),
    ]
    run = HeadlessRun(None, None, [], events)
    assert report.sybil_prune_times(run) == {"sybil-0": 2.5, "sybil-1": None}


def test_run_writes_a_reproducible_report(tmp_path, capsys):
    reports = []
    for name in ("a", "b"):
        out = tmp_path / name
        argv = ["run", "--scenario", "sybil_eclipse", "--seed", "4", "--out", str(out)]
        assert cli.main(argv) == 0
        reports.append(orjson.loads((out / "sybil_eclipse-model-seed4.json").read_bytes()))
    assert reports[0]["metrics"] == reports[1]["metrics"]
    metrics, config = reports[0]["metrics"], reports[0]["config"]
    assert metrics["sybils"] == metrics["sybils_pruned"] == 5
    assert metrics["time_to_prune_sybil_s"]["max"] < 5
    assert 0 < metrics["propagation_ms"]["p50"] <= metrics["propagation_ms"]["p95"]
    assert config["seed"] == 4 and config["nodes"] == 20 and config["commit"]
    markdown = (tmp_path / "a" / "sybil_eclipse-model-seed4.md").read_text()
    assert "Seed: 4" in markdown and reports[0]["machine"]["cpu"] in markdown
    assert "Delivery ratio under attack" in capsys.readouterr().out


def test_run_writes_a_reel(tmp_path):
    reel = tmp_path / "r.jsonl"
    argv = ["run", "--scenario", "free_play", "--duration", "5", "--out", str(tmp_path)]
    cli.main([*argv, "--reel", str(reel)])
    frames = [orjson.loads(line) for line in reel.read_bytes().splitlines()]
    kinds = [f["frame"].get("type") or f["frame"]["event_type"] for f in frames]
    assert kinds[:3] == ["edges", "scenario", "snapshot"]
    assert "GossipMessage" in kinds and "analytics" in kinds
    times = [f["t"] for f in frames]
    assert times == sorted(times)
    assert frames[2]["frame"]["seed"] == 1 and frames[2]["frame"]["engine"] == "model"


def test_run_rejects_bad_arguments():
    for extra in (
        ["--nodes", "1"],
        ["--engine", "real", "--nodes", "500"],
        ["--duration", "0"],
        ["--duration", "nan"],
        ["--duration", "inf"],
        ["--out", "/proc/x"],
    ):
        with pytest.raises(SystemExit):
            cli.main(["run", "--scenario", "free_play", *extra])
