import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_reach.backends import ego
from agent_reach.channels.web import WebChannel, is_wechat_article
from agent_reach.runtime.dispatch import run_action
from agent_reach.runtime.manage import render_skill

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
    script = Path(ego.__file__).with_suffix(".js").read_text()
    extract = script[script.index("function wechatExtract"):script.index("async function run()")]
    code = extract + """
const location = {hostname: 'mp.weixin.qq.com'};
const article = {innerText:'文'.repeat(1750), querySelectorAll: () => [
  {dataset:{src:'https://example.org/a'}}, {dataset:{},src:'https://example.org/b'}, {dataset:{}}]};
const document = {body:{innerText:''}, querySelector: s =>
  s === '#js_content' ? article : {innerText:'Title'}};
console.log(JSON.stringify(wechatExtract('url')));
article.innerText = ' ';
console.log(JSON.stringify(wechatExtract('url')));
document.body.innerText = '环境异常';
console.log(JSON.stringify(wechatExtract('url')));
"""
    output = subprocess.check_output(["node", "-e", code], text=True)
    full, empty, blocked = map(json.loads, output.splitlines())
    row = full["rows"][0]
    assert len(row["text"]) == 1750 and row["title"] == "Title"
    assert row["raw"]["image_count"] == 3 and row["raw"]["missing_image_urls"] == 1
    assert empty == {"rows": []}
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
