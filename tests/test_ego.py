"""Synthetic Ego CLI rounds. Never open a browser during tests."""

import json
import subprocess

import pytest

from agent_reach.backends import ego
from agent_reach.channels.bilibili import BilibiliChannel
from agent_reach.channels.xiaohongshu import XiaoHongShuChannel
from agent_reach.runtime.dispatch import run_action


@pytest.fixture
def rounds(monkeypatch):
    calls = []
    reply = {"rows": [{"text": "sample"}]}

    def invoke(cmd, **kwargs):
        assert cmd == ["ego-browser", "nodejs"]
        assert kwargs["timeout"] > 0
        calls.append(kwargs["input"])
        return subprocess.CompletedProcess(cmd, 0, "", "REACH:" + json.dumps(reply) + "\n[closed]")

    monkeypatch.setattr(ego, "available", lambda: True)
    monkeypatch.setattr(subprocess, "run", invoke)
    return calls, reply


@pytest.mark.parametrize("action,params", [
    ("search", {"query": 'a&"b'}),
    ("read", {"target": "https://www.xiaohongshu.com/explore/example"}),
    ("comments", {"target": "https://www.xiaohongshu.com/explore/example"}),
    ("subtitle", {"target": "BV0000000000"}),
])
def test_ego_first(rounds, action, params):
    channel = BilibiliChannel() if action == "subtitle" else XiaoHongShuChannel()
    out = run_action(channel, action, params)
    assert out["backend"] == "ego" and out["items"][0]["text"] == "sample"
    script, cleanup = rounds[0]
    assert "createTaskSpace" in script and "finish({keep:[]})" in cleanup
    if action == "search":
        assert "a%26%22b" in script


@pytest.mark.parametrize("code", ["NEED_LOGIN", "PLATFORM_BLOCKED", "RATE_LIMITED", "BUSY"])
def test_gate_stops(rounds, code):
    rounds[1]["error"] = code
    out = run_action(BilibiliChannel(), "subtitle", {"target": "BV0000000000"})
    assert out["error"]["code"] == code
    assert len(out["meta"]["attempts"]) == 1


@pytest.mark.parametrize("only", [None, "ego", "bili-cli"])
def test_empty_and_explicit(rounds, monkeypatch, only):
    rounds[1]["rows"] = []
    channel = BilibiliChannel()
    monkeypatch.setattr(channel, "_cli_subtitle", lambda **kw: [{"text": "fallback"}])
    out = run_action(channel, "subtitle", {"target": "BV0000000000"}, only_backend=only)
    if only == "ego":
        assert out["error"]["code"] == "UPSTREAM_BROKEN"
    else:
        assert out["backend"] == "bili-cli"
    assert len(rounds[0]) == (0 if only == "bili-cli" else 2)


def test_xhs_fallback(rounds, monkeypatch):
    channel = XiaoHongShuChannel()
    rounds[1]["rows"] = []
    monkeypatch.setattr(channel, "_opencli_read", lambda **kw: [{"text": "fallback"}])
    out = run_action(channel, "read", {"target": "https://www.xiaohongshu.com/explore/example"})
    assert out["backend"] == "opencli"


def test_timeout_cleanup(rounds, monkeypatch):
    def timed(cmd, **kw):
        if "finish(" not in kw["input"]:
            raise subprocess.TimeoutExpired(cmd, 1)
        rounds[0].append(kw["input"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", timed)
    out = run_action(BilibiliChannel(), "subtitle", {"target": "BV0000000000"}, only_backend="ego")
    assert out["error"]["code"] == "TIMEOUT"
    assert len(rounds[0]) == 1
