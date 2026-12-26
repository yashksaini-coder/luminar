"""Seeded headless runs: same seed, same event sequence, faster than real time."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from backend.events.types import GossipPrune
from backend.headless import run_scenario
from backend.peers import is_attacker

ROOT = Path(__file__).parent.parent


def _lines(run) -> list[bytes]:
    return [e.to_json() for e in run.events]


def test_same_seed_same_events_twice():
    a, b = (_lines(run_scenario("demo_sybil_eclipse", seed=7, duration=30)) for _ in range(2))
    assert len(a) > 500
    assert a == b


def test_different_seed_differs():
    a, b = (_lines(run_scenario("free_play", seed=s, duration=10)) for s in (1, 2))
    assert a != b


def test_same_seed_across_processes():
    """Salted string hashing differs per process, so set order must never reach the output."""
    code = (
        "import hashlib;from backend.headless import run_scenario;"
        "r=run_scenario('demo_sybil_eclipse',seed=7,duration=30);"
        "print(hashlib.sha256(b''.join(e.to_json() for e in r.events)).hexdigest())"
    )
    digests = set()
    for salt in ("1", "2"):
        out = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": salt},
            capture_output=True,
            text=True,
            check=True,
        )
        digests.add(out.stdout.strip())
    here = b"".join(_lines(run_scenario("demo_sybil_eclipse", seed=7, duration=30)))
    assert digests == {hashlib.sha256(here).hexdigest()}


def test_sybil_eclipse_is_fast_and_prunes_attackers():
    start = time.perf_counter()
    run = run_scenario("sybil_eclipse", seed=1)
    assert time.perf_counter() - start < 30
    assert run.sim.clock.time >= 60
    pruned = [e for e in run.events if isinstance(e, GossipPrune) and is_attacker(e.to_peer)]
    assert pruned
    assert all(e.reason == "score" for e in pruned)


def test_no_module_level_random_calls():
    """Every random draw must come from the seeded instance."""
    bad = re.compile(r"(?<![\w.])random\.(?!Random\b|SystemRandom\b)\w+\(")
    hits = [
        f"{p.relative_to(ROOT)}:{i}"
        for p in (ROOT / "backend").rglob("*.py")
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if bad.search(line)
    ]
    assert hits == []
