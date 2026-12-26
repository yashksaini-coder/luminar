"""Tests for the NodeEngine seam: engine selection by ENGINE and the snapshot label."""

from __future__ import annotations

import inspect
import sys

import pytest

from backend.gossip.base import NodeEngine, engine_kind
from backend.gossip.engine import ModelEngine
from backend.simulation.engine import SimulationEngine


def test_engine_kind_defaults_to_model(monkeypatch):
    monkeypatch.delenv("ENGINE", raising=False)
    assert engine_kind() == "model"
    monkeypatch.setenv("ENGINE", " Real ")
    assert engine_kind() == "real"
    monkeypatch.setenv("ENGINE", "rust")
    with pytest.raises(ValueError, match="model, real"):
        engine_kind()


def test_model_engine_implements_the_protocol():
    wanted = {n for n, f in vars(NodeEngine).items() if inspect.isfunction(f) and n[0] != "_"}
    for name in wanted:
        want = list(inspect.signature(getattr(NodeEngine, name)).parameters)
        assert list(inspect.signature(getattr(ModelEngine, name)).parameters) == want, name


def test_real_engine_implements_the_protocol():
    real = pytest.importorskip("backend.gossip.real")
    for name, f in vars(NodeEngine).items():
        if inspect.isfunction(f) and name[0] != "_":
            want = list(inspect.signature(f).parameters)
            assert list(inspect.signature(getattr(real.Py2pEngine, name)).parameters) == want, name


def test_snapshot_names_its_engine():
    sim = SimulationEngine(n_nodes=2)
    assert isinstance(sim.node_pool.gossip, ModelEngine)
    assert sim.get_snapshot()["engine"] == "model"


def test_real_engine_without_the_extra_says_how_to_install_it(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "backend.gossip.real", None
    )  # what a missing import looks like
    with pytest.raises(RuntimeError, match="uv sync --extra real"):
        SimulationEngine(n_nodes=2, engine_kind="real")
