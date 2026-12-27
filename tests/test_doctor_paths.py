"""Offline path diagnostics, without a package manager or live browser."""
import json
import subprocess
from unittest.mock import Mock

import pytest

from agent_reach.runtime import bridge, cli, dispatch, manage, state, tools
from agent_reach.runtime.result import ReachError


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
    monkeypatch.setattr(bridge, "package_info", lambda exe: ("daemon.js", version))
    rows = manage.doctor()["dependencies"]
    assert next(r for r in rows if r["program"] == "opencli")["status"] == status


@pytest.mark.parametrize("code,expected", [(None, "available"), ("NEED_LOGIN", "needs_login"),
                                           ("TIMEOUT", "broken")])
def test_ego_evidence_independent_of_opencli_and_remio(monkeypatch, capsys, code, expected):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(dispatch, "run_action", lambda *a, **k: {
        "ok": not code, "items": [] if code else [{}], "backend": "ego" if not code else None,
        "error": {"code": code, "message": "fixture"} if code else None,
        "meta": {"attempts": [{"backend": "ego", "result": code, "message": "fixture"}], "elapsed_ms": 1},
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
                "meta": {"attempts": [{"backend": only_backend, "result": code, "message": "fixture"}], "elapsed_ms": 1}}

    monkeypatch.setattr(dispatch, "run_action", fail)
    manage.run_checks(["xiaohongshu"])
    row, = manage.doctor()["recent_checks"]
    assert row["backend"] == "opencli" and row["status"] == "needs_login"
    assert "agent-reach login xiaohongshu" in row["hint"]


def test_github_check_keeps_selected_error_with_its_backend(monkeypatch):
    channel = type(manage._channel("github"))
    gh = Mock(side_effect=ReachError("TIMEOUT", "gh failure"))
    monkeypatch.setattr(channel, "_gh_search", gh)
    monkeypatch.setattr(channel, "_api_search", Mock(side_effect=ReachError("UPSTREAM_BROKEN", "api failure")))
    manage.run_checks(["github"], search_only=True)
    row, = manage.doctor()["recent_checks"]
    assert (row["backend"], row["code"]) == ("gh", "TIMEOUT")


@pytest.mark.parametrize("text", [True, False])
def test_rate_limit_then_full_check_during_cooldown(monkeypatch, capsys, text):
    gh = Mock(side_effect=ReachError("RATE_LIMITED", "slow down"))
    monkeypatch.setattr(type(manage._channel("github")), "_gh_search", gh)
    monkeypatch.setenv("AGENT_REACH_NO_CLOUD_HINT", "1")

    def run(*args):
        cli.main([*args, "--text"] if text else list(args))
        output = capsys.readouterr().out
        return output if text else json.loads(output)

    first = run("check", "github", "--search")
    doctor = run("doctor")
    second = run("check", "github")
    during = run("doctor")
    assert gh.call_count == 1
    if text:
        assert "github search [gh]" in first and "RATE_LIMITED" in first
        assert "cooldown" in next(line for line in doctor.splitlines() if "github.search/gh" in line)
        assert "[None]" not in second and "[gh]" not in second
        for action in ("search", "read"):
            assert f"SKIP  github {action} [cooldown]" in second
        assert "cooldown" in during and "github.search/" not in during
    else:
        assert first["schema_version"] == second["schema_version"] == 1
        assert first["results"][0]["backend"] == "gh"
        row, = doctor["result"]["recent_checks"]
        assert (row["backend"], row["status"], row["code"]) == ("gh", "cooldown", "RATE_LIMITED")
        assert {r["action"] for r in second["results"]} == {"search", "read"}
        for r in second["results"]:
            assert r["backend"] is None and not r["attempts"] and r["error"]["code"] == "RATE_LIMITED"
        assert not during["result"]["recent_checks"]
        assert next(c for c in during["result"]["channels"] if c["channel"] == "github")["status"] == "cooldown"


def test_native_login(monkeypatch):
    monkeypatch.setattr(tools, "present", lambda name: True)
    monkeypatch.setattr(type(manage._channel("bilibili")), "_cli_search",
                        Mock(side_effect=ReachError("NEED_LOGIN", "expired")))
    manage.run_checks(["bilibili"], search_only=True)
    result = manage.doctor()
    channel = next(c for c in result["channels"] if c["channel"] == "bilibili")
    assert "agent-reach login bilibili" in channel["hint"]
    assert "agent-reach login bilibili" in result["recent_checks"][0]["hint"]


def test_github_dependency(tmp_path):
    manage._write_copy(tmp_path, manage.render_skill("zh"))
    assert "`gh`" in (tmp_path / "references/dependencies.md").read_text("utf-8")


def test_incompatible_opencli_without_node(monkeypatch, tmp_path):
    daemon = tmp_path / "dist/src/daemon.js"
    daemon.parent.mkdir(parents=True)
    daemon.touch()
    (tmp_path / "package.json").write_text('{"version":"1.8.8"}')
    program = tmp_path / "opencli"
    program.touch(mode=0o755)
    monkeypatch.setattr(tools, "resolve", lambda name: str(program) if name == "opencli" else None)
    rows = {r["program"]: r for r in manage.doctor()["dependencies"]}
    assert rows["node"]["status"] == "missing"
    assert rows["opencli"]["status"] == "incompatible"
    assert rows["opencli"]["version"] == "1.8.8"


@pytest.mark.parametrize("message", ["Port 9222 belongs to an unmanaged browser", "private detail"])
def test_safe_setup_diagnostics(monkeypatch, capsys, message):
    channel = type(manage._channel("xiaohongshu"))
    monkeypatch.setattr(channel, "_ego_search", Mock(side_effect=ReachError("NEED_SETUP", "Ego CLI unavailable")))
    monkeypatch.setattr(channel, "_opencli_search", Mock(side_effect=ReachError("NEED_SETUP", message)))
    monkeypatch.setattr(dispatch, "_pace_browser", lambda *args: None)
    manage.run_checks(["xiaohongshu"])
    row, = manage.doctor()["recent_checks"]
    assert row["backend"] == "opencli"
    cli.main(["doctor", "--text"])
    text = capsys.readouterr().out
    for output in (row["hint"], text):
        assert "not installed" not in row["hint"] and "agent-reach doctor" not in output
        assert "private detail" not in output
        if message.startswith("Port"):
            assert "9222" in output and "configure browser-port" in output
    assert "private detail" not in json.dumps(state.load())
