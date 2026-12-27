# -*- coding: utf-8 -*-
"""Offline tests for X/Twitter's ego-first, opencli-fallback backends."""

import json
import subprocess

import pytest

from agent_reach.backends import ego
from agent_reach.channels import twitter
from agent_reach.channels.twitter import TwitterChannel
from agent_reach.runtime.dispatch import run_action
from agent_reach.runtime.result import make_item


@pytest.fixture
def ego_cli(monkeypatch):
    calls = []
    reply = {
        "rows": [make_item(url="https://x.com/OpenAI/status/123", author="OpenAI", text="hello",
                           published_at="2026-01-01T00:00:00.000Z", raw={"is_reply": False, "exhaustive": False})]
    }

    def invoke(cmd, **kwargs):
        assert cmd == ["ego-browser", "nodejs"]
        assert kwargs["timeout"] > 0
        calls.append(kwargs["input"])
        if "finish({keep:[]})" in kwargs["input"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "REACH:" + json.dumps(reply) + "\n", "")

    monkeypatch.setattr(ego, "available", lambda: True)
    monkeypatch.setattr(subprocess, "run", invoke)
    monkeypatch.setattr("agent_reach.runtime.dispatch._pace_browser", lambda *a, **k: None)
    return calls, reply


def _ego_args(script):
    head = script.split(";\n", 1)[0]
    return json.loads(head.split(", args=", 1)[1])


@pytest.mark.parametrize("action,params,expected", [
    ("search", {"query": "a&b 中文", "limit": 3},
     ("search", "https://x.com/search?q=a%26b%20%E4%B8%AD%E6%96%87&src=typed_query&f=top", 3, "twitter")),
    ("profile", {"username": "@OpenAI"}, ("profile", "https://x.com/OpenAI", 1, "twitter")),
    ("tweets", {"username": "OpenAI", "limit": 7}, ("tweets", "https://x.com/OpenAI", 7, "twitter")),
    ("thread", {"target": "https://twitter.com/someone/status/1234567890?s=20"},
     ("thread", "https://x.com/i/status/1234567890", 20, "twitter")),
    ("thread", {"target": "1234567890"}, ("thread", "https://x.com/i/status/1234567890", 20, "twitter")),
])
def test_ego_first_urls_and_order(ego_cli, action, params, expected):
    out = run_action(TwitterChannel(), action, params)
    assert out["ok"] and out["backend"] == "ego"
    assert out["items"][0]["raw"]["exhaustive"] is False
    assert _ego_args(ego_cli[0][0]) == list(expected)
    assert [a["backend"] for a in out["meta"]["attempts"]] == ["ego"]


def test_backends_declare_ego_then_opencli():
    for action in TwitterChannel.actions:
        assert [label for label, _ in action.backends] == ["ego", "opencli"]
    thread = next(a for a in TwitterChannel.actions if a.name == "thread")
    assert "loaded replies" in thread.help and "exhaustive" in thread.help


@pytest.mark.parametrize("action,params", [
    ("search", {"query": "openai", "limit": 2}),
    ("profile", {"username": "OpenAI"}),
    ("tweets", {"username": "OpenAI", "limit": 3}),
    ("thread", {"target": "1234567890"}),
])
def test_ego_empty_or_upstream_failure_falls_back_to_opencli(ego_cli, monkeypatch, action, params):
    ego_cli[1]["rows"] = []
    called = []
    monkeypatch.setattr(twitter, "opencli_call", lambda site, args, **kw: (
        called.append((site, args)) or [{"text": "from opencli", "author": "OpenAI"}]))
    out = run_action(TwitterChannel(), action, params)
    assert out["ok"] and out["backend"] == "opencli"
    assert [a["backend"] for a in out["meta"]["attempts"]] == ["ego", "opencli"]
    assert called and called[0][0] == "twitter"


@pytest.mark.parametrize("code", ["NEED_LOGIN", "PLATFORM_BLOCKED", "RATE_LIMITED", "NOT_FOUND", "BUSY"])
@pytest.mark.parametrize("action,params", [
    ("search", {"query": "openai", "limit": 2}),
    ("profile", {"username": "OpenAI"}),
    ("tweets", {"username": "OpenAI", "limit": 3}),
    ("thread", {"target": "1234567890"}),
])
def test_ego_final_codes_stop_without_opencli(ego_cli, monkeypatch, code, action, params):
    ego_cli[1].clear()
    ego_cli[1]["error"] = code
    monkeypatch.setattr(twitter, "opencli_call", lambda *a, **k: pytest.fail("opencli must not run after FINAL_CODE"))
    out = run_action(TwitterChannel(), action, params)
    assert not out["ok"] and out["error"]["code"] == code
    assert [a["backend"] for a in out["meta"]["attempts"]] == ["ego"]


@pytest.mark.parametrize("only_backend", [None, "opencli", "ego"])
@pytest.mark.parametrize("action,params", [
    ("profile", {"username": "foo.bar"}),
    ("profile", {"username": "foo/bar"}),
    ("profile", {"username": "a" * 16}),
    ("profile", {"username": "@a@b"}),
    ("profile", {"username": "https://x.com/foo"}),
    ("profile", {"username": "x.com/foo"}),
    ("profile", {"username": "foo-bar"}),
    ("profile", {"username": "用户"}),
    ("profile", {"username": "1234567890123456"}),
    ("tweets", {"username": "foo name", "limit": 2}),
    ("tweets", {"username": "OpenAI", "limit": 0}),
    ("tweets", {"username": "OpenAI", "limit": -3}),
    ("thread", {"target": "https://x.com.evil.test/a/status/123"}),
    ("thread", {"target": "https://notx.com/a/status/123"}),
    ("thread", {"target": "https://x.com@evil.test/a/status/123"}),
    ("thread", {"target": "https://user:pw@x.com/a/status/123"}),
    ("thread", {"target": "http://x.com/a/status/123"}),
    ("thread", {"target": "https://x.com:444/a/status/123"}),
    ("thread", {"target": "https://x.com/a"}),
    ("thread", {"target": "https://x.com/i/flow/login"}),
    ("thread", {"target": "abc123"}),
    ("thread", {"target": "-123"}),
    ("thread", {"target": "123.4"}),
    ("thread", {"target": "1" * 21}),
    ("thread", {"target": "123\\456"}),
    ("thread", {"target": 12345}),
])
def test_strict_params_rejected_before_ego_or_opencli(ego_cli, monkeypatch, only_backend, action, params):
    monkeypatch.setattr(twitter, "opencli_call", lambda *a, **k: pytest.fail("unexpected opencli"))
    out = run_action(TwitterChannel(), action, params, only_backend=only_backend)
    assert out["error"]["code"] == "BAD_INPUT"
    assert ego_cli[0] == []


@pytest.mark.parametrize("target,expected_id", [
    ("https://x.com/OpenAI/status/123456", "123456"),
    ("https://x.com/i/status/123456", "123456"),
    ("https://mobile.twitter.com/OpenAI/status/123456/", "123456"),
    ("https://x.com:443/OpenAI/status/123456?foo=bar", "123456"),
])
def test_opencli_thread_accepts_valid_status_urls(monkeypatch, target, expected_id):
    calls = []
    monkeypatch.setattr(twitter, "opencli_call", lambda site, args, **kw: (calls.append(args) or [{"text": "t"}]))
    out = run_action(TwitterChannel(), "thread", {"target": target}, only_backend="opencli")
    assert out["ok"] and calls == [["thread", expected_id]]


def test_opencli_fallback_args_unchanged(monkeypatch):
    calls = []
    monkeypatch.setattr(twitter, "opencli_call", lambda site, args, **kw: (
        calls.append(args) or [{"text": "t", "author": "a", "url": "https://x.com/a/status/1"}]))
    channel = TwitterChannel()
    run_action(channel, "search", {"query": "openai", "limit": 2}, only_backend="opencli")
    run_action(channel, "profile", {"username": "@OpenAI"}, only_backend="opencli")
    run_action(channel, "tweets", {"username": "@OpenAI", "limit": 4}, only_backend="opencli")
    assert calls == [
        ["search", "openai", "--limit", "2"],
        ["profile", "OpenAI"],
        ["tweets", "OpenAI", "--limit", "4"],
    ]


@pytest.mark.parametrize("backend,target", [("ego", "same Ego profile"), ("opencli", "agent-reach login twitter")])
def test_login_hint_uses_attempted_backend(ego_cli, monkeypatch, backend, target):
    from agent_reach.runtime.result import ReachError

    def login_required(**kwargs):
        raise ReachError("NEED_LOGIN", "expired", hint="wrong browser")

    monkeypatch.setattr(TwitterChannel, f"_{backend}_profile", staticmethod(login_required))
    out = run_action(TwitterChannel(), "profile", {"username": "OpenAI"}, only_backend=backend)
    hint = out["error"]["hint"]
    assert target in hint and "user confirms" in hint and "wrong browser" not in hint
    assert ("agent-reach login" in hint) == (backend == "opencli")
