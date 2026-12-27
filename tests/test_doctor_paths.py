"""Offline path diagnostics, without a package manager or live browser."""
import json
import subprocess

import pytest

from agent_reach.runtime import bridge, cli, dispatch, manage, state, tools


def test_empty_path_is_read_only(monkeypatch, capsys):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("process started"))
    monkeypatch.setattr(bridge, "status", lambda: pytest.fail("network probe"))
    assert cli.main(["doctor"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["schema_version"] == 1 and out["ok"]
    result = out["result"]
    assert {"channels", "tools", "version", "capability_summary"} <= result.keys()
    rows = {r["program"]: r for r in result["dependencies"]}
    assert rows["remio"] == {"program": "remio", "status": "missing", "affects": ["xiaohongshu.video/companion"]}
    assert rows["opencli"]["status"] == "missing"
    assert "xiaohongshu.read/ego" not in rows["opencli"]["affects"]
    assert not state.exists()


@pytest.mark.parametrize("version,status", [("1.8.6", "incompatible"), ("1.8.8", "incompatible"),
                                            ("2.0.3", "unverified"), ("unknown", "broken")])
def test_offline_opencli_metadata(monkeypatch, version, status):
    import sys

    monkeypatch.setattr(tools, "resolve", lambda name: sys.executable)
    monkeypatch.setattr(bridge, "launch_spec", lambda: ([], version))
    rows = manage.doctor()["dependencies"]
    assert next(r for r in rows if r["program"] == "opencli")["status"] == status


@pytest.mark.parametrize("code,expected", [(None, "available"), ("NEED_LOGIN", "needs_login"),
                                           ("TIMEOUT", "broken")])
def test_ego_evidence_independent_of_opencli_and_remio(monkeypatch, capsys, code, expected):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(dispatch, "run_action", lambda *a, **k: {
        "ok": not code, "items": [] if code else [{}], "backend": "ego" if not code else None,
        "error": {"code": code, "message": "fixture"} if code else None,
        "meta": {"attempts": [{"backend": "ego"}], "elapsed_ms": 1},
    })
    manage.run_checks(["xiaohongshu"], search_only=True)
    row, = manage.doctor()["recent_checks"]
    assert row["status"] == expected and row["backend"] == "ego"
    assert cli.main(["doctor", "--text"]) == 0
    text = capsys.readouterr().out
    assert "xiaohongshu.search/ego" in text and expected in text
    if code == "NEED_LOGIN":
        assert "same Ego profile" in text and "agent-reach login xiaohongshu" not in text
    data = state.load()
    data["checks"]["xiaohongshu"]["evidence"]["search"]["at"] = "2000-01-01T00:00:00Z"
    state.save(data)
    assert not manage.doctor()["recent_checks"]


def test_login_matches_last_failed_backend(monkeypatch):
    def fail(*args, only_backend, **kwargs):
        code = "TIMEOUT" if only_backend == "ego" else "NEED_LOGIN"
        return {"ok": False, "items": [], "error": {"code": code, "message": "fixture"},
                "meta": {"attempts": [{"backend": only_backend}], "elapsed_ms": 1}}

    monkeypatch.setattr(dispatch, "run_action", fail)
    manage.run_checks(["xiaohongshu"])
    row, = manage.doctor()["recent_checks"]
    assert row["backend"] == "opencli" and row["status"] == "needs_login"
    assert "agent-reach login xiaohongshu" in row["hint"]
