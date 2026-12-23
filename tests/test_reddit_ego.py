# -*- coding: utf-8 -*-
"""Offline tests for Reddit's ego-first, opencli-fallback backends."""

import json
import subprocess

import pytest

from agent_reach.backends import ego
from agent_reach.channels import reddit
from agent_reach.channels.reddit import RedditChannel
from agent_reach.runtime.dispatch import run_action
from agent_reach.runtime.result import make_item


@pytest.fixture
def ego_cli(monkeypatch):
    calls = []
    reply = {
        "rows": [make_item(title="Post", url="https://www.reddit.com/r/python/comments/abc/post/",
                           author="alice", text="body", raw={"exhaustive": False})]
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
    ("search", {"query": 'a&"b/中文', "limit": 3}, ("search", "https://www.reddit.com/search/?q=a%26%22b%2F%E4%B8%AD%E6%96%87&type=posts", 3, "reddit")),
    ("subreddit", {"name": "r/Python", "limit": 4}, ("subreddit", "https://www.reddit.com/r/Python/", 4, "reddit")),
    ("read", {"target": "https://old.reddit.com/r/python/comments/AbC123/title/?utm_source=x"},
     ("read", "https://www.reddit.com/r/python/comments/AbC123/", 20, "reddit")),
])
def test_ego_first_urls_and_order(ego_cli, action, params, expected):
    channel = RedditChannel()
    out = run_action(channel, action, params)
    assert out["ok"] and out["backend"] == "ego"
    assert out["items"][0]["raw"] == {"exhaustive": False}
    assert _ego_args(ego_cli[0][0]) == list(expected)
    assert [a["backend"] for a in out["meta"]["attempts"]] == ["ego"]


@pytest.mark.parametrize("target,expected", [
    ("abc123", "https://www.reddit.com/comments/abc123/"),
    ("t3_abc123", "https://www.reddit.com/comments/abc123/"),
    ("https://redd.it/AbC123", "https://www.reddit.com/comments/AbC123/"),
    ("https://www.reddit.com/comments/abc123", "https://www.reddit.com/comments/abc123/"),
    ("https://reddit.com:443/r/a/comments/abc123", "https://www.reddit.com/r/a/comments/abc123/"),
])
def test_ego_read_canonicalizes_valid_targets(ego_cli, target, expected):
    out = run_action(RedditChannel(), "read", {"target": target}, only_backend="ego")
    assert out["ok"] and _ego_args(ego_cli[0][0])[1] == expected


def test_backends_declare_ego_then_opencli():
    by_name = {a.name: a for a in RedditChannel.actions}
    for name in ("search", "read", "subreddit"):
        labels = [label for label, _ in by_name[name].backends]
        assert labels == ["ego", "opencli"]
    assert by_name["search"].public_web and by_name["read"].public_web


@pytest.mark.parametrize("action,params", [
    ("search", {"query": "python", "limit": 3}),
    ("subreddit", {"name": "python", "limit": 2}),
    ("read", {"target": "https://www.reddit.com/r/python/comments/abc/t/"}),
])
def test_ego_retryable_or_empty_falls_back_to_opencli(ego_cli, monkeypatch, action, params):
    ego_cli[1]["rows"] = []
    called = []
    monkeypatch.setattr(reddit, "opencli_call", lambda site, args, **kw: (
        called.append((site, args)) or [{"title": "from opencli", "text": "fallback"}]))
    out = run_action(RedditChannel(), action, params)
    assert out["ok"] and out["backend"] == "opencli"
    assert [a["backend"] for a in out["meta"]["attempts"]] == ["ego", "opencli"]
    assert called and called[0][0] == "reddit"


@pytest.mark.parametrize("code", ["NEED_LOGIN", "PLATFORM_BLOCKED", "RATE_LIMITED", "NOT_FOUND", "BUSY"])
@pytest.mark.parametrize("action,params", [
    ("search", {"query": "python", "limit": 2}),
    ("subreddit", {"name": "python", "limit": 2}),
    ("read", {"target": "https://www.reddit.com/r/python/comments/abc/t/"}),
])
def test_ego_final_codes_stop_without_opencli(ego_cli, monkeypatch, code, action, params):
    ego_cli[1].clear()
    ego_cli[1]["error"] = code
    monkeypatch.setattr(reddit, "opencli_call", lambda *a, **k: pytest.fail("opencli must not run after FINAL_CODE"))
    out = run_action(RedditChannel(), action, params)
    assert not out["ok"] and out["error"]["code"] == code
    assert [a["backend"] for a in out["meta"]["attempts"]] == ["ego"]


@pytest.mark.parametrize("only_backend", [None, "opencli"])
@pytest.mark.parametrize("action,params", [
    ("read", {"target": "https://reddit.com.evil.test/r/a/comments/abc/"}),
    ("read", {"target": "https://reddit.com@evil.test/r/a/comments/abc/"}),
    ("read", {"target": "https://user:pw@reddit.com/r/a/comments/abc/"}),
    ("read", {"target": "http://www.reddit.com/r/a/comments/abc/"}),
    ("read", {"target": "https://reddit.com:8443/r/a/comments/abc/"}),
    ("read", {"target": "https://www.reddit.com/r/python/"}),
    ("read", {"target": "https://www.reddit.com/user/alice"}),
    ("read", {"target": "https://www.reddit.com/r/a/comments/"}),
    ("read", {"target": "https://www.reddit.com\\@evil.test/r/a/comments/abc/"}),
    ("read", {"target": "t1_commentid"}),
    ("subreddit", {"name": "python/sub"}),
    ("subreddit", {"name": "https://reddit.com/r/python"}),
    ("subreddit", {"name": "r/python/new"}),
    ("subreddit", {"name": "a"}),
    ("subreddit", {"name": "a" * 22}),
    ("subreddit", {"name": "bad.name"}),
    ("subreddit", {"name": "python x"}),
    ("subreddit", {"name": "-python"}),
    ("subreddit", {"name": "python", "limit": 0}),
    ("search", {"query": "python", "limit": -2}),
])
def test_invalid_params_never_touch_browser_backends(ego_cli, monkeypatch, only_backend, action, params):
    monkeypatch.setattr(reddit, "opencli_call", lambda *a, **k: pytest.fail("unexpected opencli"))
    out = run_action(RedditChannel(), action, params, only_backend=only_backend)
    assert out["error"]["code"] == "BAD_INPUT"
    assert ego_cli[0] == []


def test_opencli_fallback_args_and_scope_preserved(monkeypatch):
    calls = []
    rows = [
        {"title": "T", "text": "body", "author": "op", "url": "https://www.reddit.com/r/python/comments/abc/t/"},
        {"text": "first comment", "author": "c1"},
    ]
    monkeypatch.setattr(reddit, "opencli_call", lambda site, args, **kw: (calls.append(args) or rows))
    channel = RedditChannel()
    search = run_action(channel, "search", {"query": "python", "limit": 1}, only_backend="opencli")
    assert search["ok"] and search["items"][0]["text"] == "body" and len(search["items"]) == 1
    sub = run_action(channel, "subreddit", {"name": "r/Python", "limit": 2}, only_backend="opencli")
    assert sub["ok"]
    read = run_action(channel, "read", {"target": "https://www.reddit.com/r/python/comments/abc/t/"}, only_backend="opencli")
    assert read["ok"] and "first comment" in read["items"][0]["text"]
    assert read["items"][0]["raw"]["exhaustive"] is False
    assert calls == [
        ["search", "python", "--limit", "1"],
        ["subreddit", "Python", "--limit", "2"],
        ["read", "https://www.reddit.com/r/python/comments/abc/t/", "--limit", "20"],
    ]
