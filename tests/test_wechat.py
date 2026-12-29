import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_reach.backends import ego
from agent_reach.channels.web import WebChannel, is_wechat_article
from agent_reach.runtime.dispatch import run_action
from agent_reach.runtime.manage import render_skill
from agent_reach.runtime.result import ReachError

URL = "https://mp.weixin.qq.com/s/test_abc-123"


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_trigger(lang):
    skill = render_skill(lang)
    assert "mp.weixin.qq.com" in skill.split("---")[1]
    assert "ego-browser-use" in skill and "#js_content" in skill


@pytest.mark.parametrize("target", [URL, "https://mp.weixin.qq.com/s?mid=1&idx=2"])
def test_same_page(monkeypatch, target):
    calls = []

    def invoke(script, timeout):
        calls.append(script)
        return 'REACH:{"error":"PLATFORM_BLOCKED"}'

    monkeypatch.setattr(ego, "available", lambda: True)
    monkeypatch.setattr(ego, "_round", invoke)
    result = run_action(WebChannel(), "read", {"target": target})
    assert result["error"]["code"] == "PLATFORM_BLOCKED"
    assert len(calls) == 1 and target in calls[0]
    assert "Reach-" in result["error"]["message"]
    assert len(result["meta"]["attempts"]) == 1


def test_no_ego(monkeypatch):
    monkeypatch.setattr(ego, "available", lambda: False)
    result = run_action(WebChannel(), "read", {"target": URL})
    assert result["error"]["code"] == "NEED_SETUP"
    assert len(result["meta"]["attempts"]) == 1


@pytest.mark.parametrize("text", ["环境异常", "完成验证后即可继续访问", ""])
def test_jina(monkeypatch, text):
    channel = WebChannel()
    monkeypatch.setattr(channel, "_fetch_jina", lambda *a, **kw: "Title: test\nMarkdown Content:\n" + text)
    result = run_action(channel, "read", {"target": URL}, only_backend="jina")
    assert result["error"]["code"] == ("PLATFORM_BLOCKED" if text else "BAD_INPUT")


@pytest.mark.parametrize("url", [URL.replace(".com", ".com.example.org"), URL.replace("/s/", "/other/")])
def test_other(url):
    assert not is_wechat_article(url)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_extract():
    script = Path(ego.__file__).with_suffix(".js").read_text(encoding="utf-8")
    extract = script[script.index("function wechatExtract"):script.index("async function run()")]
    code = extract + """
const location = new URL('https://mp.weixin.qq.com/s/example');
const article = {innerText:'文'.repeat(1750), querySelectorAll: () => [
  {dataset:{src:'https://example.org/a'}}, {dataset:{},src:'https://example.org/b'}, {dataset:{}}]};
const document = {body:{innerText:''}, querySelector: s =>
  s === '#js_content' ? article : {innerText:'Title'}};
console.log(JSON.stringify(wechatExtract('url')));
location.pathname = '/other';
console.log(JSON.stringify(wechatExtract('url')));
location.pathname = '/s';
location.search = '?mid=1';
article.innerText = ' ';
console.log(JSON.stringify(wechatExtract('url')));
document.body.innerText = '环境异常';
console.log(JSON.stringify(wechatExtract('url')));
location.hostname = 'example.org';
console.log(JSON.stringify(wechatExtract('url')));
location.hostname = 'mp.weixin.qq.com';
location.pathname = '/mp/wappoc_appmsgcaptcha';
document.body.innerText = '安全验证';
console.log(JSON.stringify(wechatExtract('url')));
"""
    output = subprocess.check_output(["node", "-e", code], encoding="utf-8")
    full, other, empty, blocked, external, captcha = map(json.loads, output.splitlines())
    row = full["rows"][0]
    assert len(row["text"]) == 1750 and row["title"] == "Title"
    assert row["raw"]["image_count"] == 3 and row["raw"]["missing_image_urls"] == 1
    assert (other, empty, external, captcha) == ({"rows": []}, {"rows": []}, {"rows": []}, blocked)
    assert blocked == {"gate": "PLATFORM_BLOCKED"}


@pytest.mark.parametrize("args", [["read", URL], ["web", "read", URL, "--backend", "ego"]])
def test_cli(monkeypatch, capsys, args):
    from agent_reach.runtime import cli

    def read(action, url, timeout, site):
        assert (action, url, site) == ("read", URL, "wechat")
        return [{"title": "Title", "text": "正文"}]

    monkeypatch.setattr(ego, "read", read)
    cli.main(args)
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["backend"] == "ego"


@pytest.mark.parametrize("suffix", [".com./s", ".com/./s", ".com/x/../s", ".com/x/%2e./s", ".com/%73"])
def test_noncanonical_never_sent(monkeypatch, suffix):
    target = "https://mp.weixin.qq" + suffix + "?mid=1"
    channel = WebChannel()
    sent = []

    def capture(*args, **kwargs):
        sent.append(True)
        return "unexpected"

    monkeypatch.setattr(channel, "_fetch_jina", capture)
    monkeypatch.setattr("agent_reach.channels.web._exa_call", capture)
    for backend in (None, "jina", "exa"):
        result = run_action(channel, "read", {"target": target}, only_backend=backend)
        assert not sent
        assert result["error"]["code"] == "BAD_INPUT"
    with pytest.raises(ReachError):
        channel.read(target)
    assert not sent


@pytest.mark.parametrize("host", ["mp。weixin.qq.com", "ｍp.weixin.qq.com", "ｍp｡weixin．qq.com。", "m\u200bp.weixin.qq.com"])
@pytest.mark.parametrize("entry", ["read", "web", "legacy", "jina", "exa", "fallback"])
def test_equivalent_hosts_never_sent(monkeypatch, capsys, host, entry):
    from agent_reach.runtime import cli

    target = f"https://{host}/s?mid=1"
    sent = []

    def capture(*args, **kwargs):
        sent.append(True)
        raise RuntimeError("offline")

    monkeypatch.setattr(WebChannel, "_fetch_jina", capture)
    monkeypatch.setattr("agent_reach.channels.web._exa_call", capture)
    if entry in ("read", "web"):
        cli.main(["read", target] if entry == "read" else ["web", "read", target])
        result = json.loads(capsys.readouterr().out)
    elif entry == "legacy":
        with pytest.raises(ReachError):
            WebChannel().read(target)
        assert not sent
        return
    else:
        result = run_action(WebChannel(), "read", {"target": target},
                            only_backend=None if entry == "fallback" else entry)
    assert not sent
    assert result["error"]["code"] == "BAD_INPUT"


def test_unrelated_idn_preserves_fallback(monkeypatch):
    target = "https://例子.测试/s?mid=1"
    calls = []

    def fail(url, timeout):
        calls.append(url)
        raise RuntimeError("offline")

    def answer(tool, arguments, timeout):
        calls.extend(arguments["urls"])
        return "article"

    monkeypatch.setattr(WebChannel, "_fetch_jina", staticmethod(fail))
    monkeypatch.setattr("agent_reach.channels.web._exa_call", answer)
    result = run_action(WebChannel(), "read", {"target": target})
    assert result["ok"] and result["backend"] == "exa"
    assert calls == [target, target]
