# -*- coding: utf-8 -*-
"""Offline Node VM tests for ego.js Reddit/X in-page extractors.

The pure extractors are evaluated in an isolated VM context with mock DOM
trees, matching how page.evaluate() serializes them without outer scope.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_reach.backends import ego

NODE = shutil.which("node")
EGO_JS = Path(ego.__file__).with_suffix(".js")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[2], "utf8");

function extractFn(name) {
  const m = source.match(new RegExp("function " + name + "\\([\\s\\S]*?\\n\\}"));
  if (!m) throw new Error("Could not extract " + name);
  return m[0];
}
const fns = {reddit: extractFn("redditExtract"), twitter: extractFn("twitterExtract")};

function el(tag, attrs = {}, ownText = undefined, children = []) {
  const node = {
    tagName: tag.toUpperCase(), attrs, ownText, children, parent: null,
    getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; },
    querySelectorAll(sel) { return queryAll(this, sel); },
    querySelector(sel) { return queryAll(this, sel)[0] || null; },
  };
  for (const child of children) child.parent = node;
  Object.defineProperty(node, "innerText", {
    get() {
      if (this.ownText !== undefined && this.ownText !== null) return this.ownText;
      return this.children.map(c => c.innerText).filter(Boolean).join("\n");
    }
  });
  Object.defineProperty(node, "href", {
    get() { return this.attrs.href ? new URL(this.attrs.href, "https://www.reddit.com").href : ""; }
  });
  return node;
}

function fromSpec(spec) {
  return el(spec.tag, spec.attrs || {}, spec.text, (spec.children || []).map(fromSpec));
}

function matchesCompound(node, sel) {
  sel = sel.trim();
  const m = /^(?:(?:([a-zA-Z][\w-]*)|\*)\.?([\w-]+)?|(?:\.([\w-]+))|(?:#([\w-]+)))?((?:\[[^\]]+\])*)$/.exec(sel);
  if (!m) throw new Error("Unsupported selector: " + sel);
  if (m[1] && m[1] !== "*" && node.tagName !== m[1].toUpperCase()) return false;
  const cls = m[2] || m[3];
  if (cls && !(node.attrs.class || "").split(/\s+/).includes(cls)) return false;
  if (m[4] && node.attrs.id !== m[4]) return false;
  const attrs = m[5].match(/\[[^\]]+\]/g) || [];
  for (const token of attrs) {
    const a = /^\[([a-zA-Z0-9_-]+)(?:([*^$])?=(['"]?)([\s\S]*?)\3)?\]$/.exec(token);
    if (!a) throw new Error("Unsupported attr selector: " + token);
    const val = node.getAttribute(a[1]);
    if (val === null) return false;
    if (a[4] === undefined) continue;
    if (a[2] === "*" && !val.includes(a[4])) return false;
    if (a[2] === "^" && !val.startsWith(a[4])) return false;
    if (a[2] === "$" && !val.endsWith(a[4])) return false;
    if (!a[2] && val !== a[4]) return false;
  }
  return true;
}

function matches(node, selector) {
  return selector.split(",").some(s => matchesCompound(node, s));
}

function queryAll(root, selector) {
  const out = [];
  const visit = node => {
    for (const child of node.children || []) {
      if (matches(child, selector)) out.push(child);
      visit(child);
    }
  };
  visit(root);
  return out;
}

function makeDoc(spec) {
  const root = el("body", {}, undefined, (spec.children || []).map(fromSpec));
  const doc = {
    children: [root], title: spec.title || "", body: root,
    querySelectorAll(sel) { return queryAll(doc, sel); },
    querySelector(sel) { return queryAll(doc, sel)[0] || null; },
  };
  return doc;
}

function locFor(raw) {
  const u = new URL(raw);
  return {href: u.href, hostname: u.hostname, origin: u.origin, pathname: u.pathname};
}

async function runFull(spec) {
  const doc = makeDoc(spec);
  const currentUrl = spec.landed_url || spec.url;
  const sandbox = {document: doc, location: locFor(currentUrl), URL};
  const runInPage = (fn, arg) => vm.runInNewContext("(" + fn.toString() + ")", sandbox)(arg);
  const mockPage = {
    cdp: async (method, params) => {
      if (method === "Network.getResponseBody") {
        const body = (spec.bodies || {})[params.requestId];
        if (body === undefined) throw new Error("no body");
        return {body, base64Encoded: false};
      }
      return {};
    },
    goto: async (url, opts) => {
      if (spec.goto_error) throw new Error(spec.goto_error);
      if (spec.args[3] && (!opts || opts.waitUntil !== "domcontentloaded")) {
        throw new Error("expected domcontentloaded waitUntil");
      }
      return {};
    },
    url: async () => currentUrl,
    title: async () => spec.title || "",
    events: async () => spec.events || [],
    waitForFunction: async (fn, arg) => {
      runInPage(fn, arg);
      return true;
    },
    evaluate: runInPage,
  };
  const lines = [];
  const scriptSandbox = {
    args: spec.args, name: "test-space", URL,
    console: {log: line => lines.push(String(line))},
    profiles: async () => [{id: "p-default", isDefault: true}],
    createTaskSpace: async () => ({page: () => mockPage}),
  };
  await vm.runInNewContext("(async () => {\n" + source + "\n})()", scriptSandbox);
  const line = lines.find(l => l.startsWith("REACH:"));
  if (!line) throw new Error("No REACH line printed: " + lines.join("\n"));
  return JSON.parse(line.slice(6));
}

const specs = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
(async () => {
  const results = [];
  for (const spec of specs) {
    if (spec.full) { results.push(await runFull(spec)); continue; }
    const doc = makeDoc(spec);
    const location = locFor(spec.url);
    const fn = vm.runInNewContext("(" + fns[spec.site] + ")", {document: doc, location, URL});
    results.push(fn(spec.args));
  }
  console.log(JSON.stringify(results));
})().catch(err => { console.error(err); process.exit(1); });
"""


def run_cases(tmp_path, cases):
    harness = tmp_path / "harness.js"
    payload = tmp_path / "cases.json"
    harness.write_text(HARNESS, encoding="utf-8")
    payload.write_text(json.dumps(cases), encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(EGO_JS), str(payload)],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def E(tag, attrs=None, text=None, *children):
    return {"tag": tag, "attrs": attrs or {}, "text": text,
            "children": [c for c in children if c is not None]}


def reddit_post(href, title, author="alice", body=None, pid="t3_abc123"):
    return E("shreddit-post",
             {"permalink": href, "author": author, "post-id": pid,
              "subreddit-prefixed-name": "r/python", "created-timestamp": "2026-01-02T03:04:05Z"},
             None,
             E("a", {"slot": "title", "href": href}, title),
             E("div", {"slot": "text-body"}, body) if body else None)


def tweet_article(user, tid, text, host="x.com", dt="2026-03-01T12:00:00.000Z", extra_children=None):
    status_path = f"/{user}/status/{tid}"
    children = [
        E("div", {"data-testid": "User-Name"}, f"Display {user}\n@{user}"),
        E("a", {"href": f"https://{host}{status_path}"},
          None, E("time", {"datetime": dt}, "12h")),
        E("a", {"href": f"https://{host}{status_path}/photo/1"}, "photo"),
    ]
    if text is not None:
        children.append(E("div", {"data-testid": "tweetText"}, text))
    children.extend(extra_children or [])
    return E("article", {"data-testid": "tweet"}, None, *children)


def test_ego_js_syntax_and_no_cookie_access():
    source = EGO_JS.read_text(encoding="utf-8")
    proc = subprocess.run([NODE, "--input-type=module", "--check"],
                          input=source, capture_output=True, encoding="utf-8", timeout=15)
    assert proc.returncode == 0, proc.stderr
    for forbidden in ("document.cookie", "getCookies", "Network.getCookies", "Storage.getCookies"):
        assert forbidden not in source


def test_reddit_search_dedupes_and_scopes_external_links(tmp_path):
    good = reddit_post("/r/python/comments/abc123/title/", "Title A", body="body A")
    dup = reddit_post("/r/python/comments/abc123/other-slug/", "Title A duplicate")
    other = reddit_post("https://evil.example.com/r/python/comments/zzz/bad/", "External")
    out = run_cases(tmp_path, [
        {"site": "reddit", "url": "https://www.reddit.com/search/?q=x&type=posts",
         "args": ["search", "https://www.reddit.com/search/?q=x&type=posts", 5],
         "children": [good, dup, other]},
        {"site": "reddit", "url": "https://www.reddit.com/r/python/",
         "args": ["subreddit", "https://www.reddit.com/r/python/", 1],
         "children": [good, reddit_post("/r/python/comments/def456/second/", "Second", pid="t3_def456")]},
    ])
    rows, gate = out[0]["rows"], out[0]["gate"]
    assert gate is None and len(rows) == 1
    assert rows[0]["url"] == "https://www.reddit.com/r/python/comments/abc123/"
    assert rows[0]["title"] == "Title A" and rows[0]["author"] == "alice"
    assert rows[0]["text"] == "body A" and rows[0]["published_at"] == "2026-01-02T03:04:05Z"
    assert rows[0]["raw"] == {"post_id": "t3_abc123", "subreddit": "r/python",
                              "content_scope": "search_results", "exhaustive": False}
    sub = out[1]["rows"]
    assert len(sub) == 1 and sub[0]["title"] == "Title A"
    assert sub[0]["raw"]["content_scope"] == "subreddit_listing"


def test_reddit_search_post_unit_fallback_container(tmp_path):
    unit = E("div", {"data-testid": "search-post-unit"},
             None, E("a", {"href": "/r/python/comments/u1/post/"}, "Unit post"))
    out = run_cases(tmp_path, [
        {"site": "reddit", "url": "https://www.reddit.com/search/?q=x",
         "args": ["search", "https://www.reddit.com/search/?q=x", 2],
         "children": [unit]},
    ])
    assert out[0]["gate"] is None and out[0]["rows"][0]["title"] == "Unit post"


def test_reddit_read_combines_loaded_comments_with_limit(tmp_path):
    post = reddit_post("/r/python/comments/abc123/slug/", "Main title", author="op", body="Post body")
    comments = [
        E("shreddit-comment", {"author": "c1", "comment-id": "t1_1"},
          None, E("div", {"slot": "comment"}, "first comment")),
        E("shreddit-comment", {"author": "c2", "comment-id": "t1_2"},
          None, E("div", {"slot": "comment"}, "second comment")),
        E("shreddit-comment", {"author": "c3"}, None, E("div", {"slot": "comment"}, "   ")),
    ]
    cases = [
        {"site": "reddit", "url": "https://www.reddit.com/r/python/comments/abc123/slug/",
         "args": ["read", "https://www.reddit.com/r/python/comments/abc123/", limit],
         "children": [post, *comments]}
        for limit in (10, 1)
    ]
    full, one = run_cases(tmp_path, cases)
    item = full["rows"][0]
    assert item["title"] == "Main title" and item["url"] == "https://www.reddit.com/r/python/comments/abc123/"
    assert "Post body" in item["text"] and "@c1: first comment" in item["text"] and "@c2: second comment" in item["text"]
    assert "c3" not in item["text"]
    assert item["raw"]["exhaustive"] is False and item["raw"]["comments_returned"] == 2
    assert item["raw"]["content_scope"] == "loaded_comments"
    assert "@c2" not in one["rows"][0]["text"] and one["rows"][0]["raw"]["comments_returned"] == 1


def test_reddit_gates_and_public_post_with_login_link(tmp_path):
    base = "https://www.reddit.com"
    cases = [
        {"site": "reddit", "url": base + "/login/", "title": "Log in", "args": ["search", base + "/login/", 5],
         "children": [E("form", {"action": "/login"}, "Log in")]},
        {"site": "reddit", "url": base + "/search/?q=x", "args": ["search", base + "/search/?q=x", 5],
         "children": [E("div", {}, "You've been blocked by network security. To continue...")]},
        {"site": "reddit", "url": base + "/search/?q=x", "args": ["search", base + "/search/?q=x", 5],
         "children": [E("div", {}, "Too many requests. Please slow down.")]},
        {"site": "reddit", "url": base + "/r/python/comments/gone/x/",
         "args": ["read", base + "/r/python/comments/gone/", 20],
         "children": [E("div", {}, "Sorry, this post was deleted by the person who originally posted it.")]},
        {"site": "reddit", "url": base + "/r/python/comments/abc/t/",
         "args": ["read", base + "/r/python/comments/abc/", 20],
         "children": [E("h1", {}, "Reddit"), E("p", {}, "Generic shell page without post content")]},
        {"site": "reddit", "url": base + "/r/python/comments/abc/t/",
         "args": ["read", base + "/r/python/comments/abc/", 20],
         "children": [
             reddit_post("/r/python/comments/abc/t/", "Blocked?", body="I got 'You've been blocked by network security.'"),
             E("a", {"href": "/login/"}, "Log In"),
         ]},
    ]
    out = run_cases(tmp_path, cases)
    assert out[0] == {"rows": [], "gate": "NEED_LOGIN"}
    assert out[1] == {"rows": [], "gate": "PLATFORM_BLOCKED"}
    assert out[2] == {"rows": [], "gate": "RATE_LIMITED"}
    assert out[3] == {"rows": [], "gate": "NOT_FOUND"}
    assert out[4] == {"rows": [], "gate": None}
    assert out[5]["gate"] is None and len(out[5]["rows"]) == 1


def test_twitter_search_extracts_canonical_tweets_and_skips_bad_links(tmp_path):
    quoted = E("div", {"data-testid": "tweetText"}, "QUOTED TEXT SHOULD NOT REPLACE MAIN")
    first = tweet_article("alice", "111", "main tweet text", host="twitter.com", extra_children=[quoted])
    bad = E("article", {"data-testid": "tweet"}, None,
            E("a", {"href": "https://evil.example.com/u/status/999"}, "external"),
            E("time", {}, "x"), E("div", {"data-testid": "tweetText"}, "fake"))
    spec_url = "https://x.com/search?q=hello&src=typed_query&f=top"
    limited = run_cases(tmp_path, [
        {"site": "twitter", "url": spec_url, "args": ["search", spec_url, 1],
         "children": [first, tweet_article("bob", "222", "second")]},
    ])[0]["rows"]
    rows = run_cases(tmp_path, [
        {"site": "twitter", "url": spec_url, "args": ["search", spec_url, 5], "children": [first, bad]},
    ])[0]["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["url"] == "https://x.com/alice/status/111" and row["author"] == "alice"
    assert row["text"] == "main tweet text" and "QUOTED" not in row["text"]
    assert row["published_at"] == "2026-03-01T12:00:00.000Z"
    assert row["raw"]["tweet_id"] == "111" and row["raw"]["content_scope"] == "search_results"
    assert row["raw"]["exhaustive"] is False
    assert len(limited) == 1


def test_twitter_profile_extracts_header_and_handles_missing_fields(tmp_path):
    profile_url = "https://x.com/OpenAI"
    children = [
        E("div", {"data-testid": "UserName"}, "OpenAI\n@OpenAI"),
        E("div", {"data-testid": "UserDescription"}, "Bio text here"),
        E("div", {"data-testid": "UserLocation"}, "San Francisco"),
        E("a", {"data-testid": "UserUrl", "href": "https://openai.com"}, "openai.com"),
        E("a", {"href": "/OpenAI/followers"}, "100M Followers"),
        E("a", {"href": "/OpenAI/following"}, "500 Following"),
        E("div", {"data-testid": "UserJoinDate"}, None, E("time", {"datetime": "2015-06-01T00:00:00.000Z"}, "Joined June 2015")),
    ]
    empty_bio = [E("div", {"data-testid": "UserName"}, "OnlyName\n@OnlyName")]
    out = run_cases(tmp_path, [
        {"site": "twitter", "url": profile_url, "args": ["profile", profile_url, 1], "children": children},
        {"site": "twitter", "url": "https://x.com/OnlyName", "args": ["profile", "https://x.com/OnlyName", 1],
         "children": empty_bio},
        {"site": "twitter", "url": "https://x.com/SomeoneElse", "args": ["profile", profile_url, 1],
         "children": [E("div", {"data-testid": "UserName"}, "SomeoneElse\n@SomeoneElse")]},
    ])
    p = out[0]["rows"][0]
    assert out[0]["gate"] is None
    assert p["title"] == "OpenAI" and p["author"] == "OpenAI" and p["url"] == "https://x.com/OpenAI"
    assert p["text"] == "Bio text here" and p["published_at"] == "2015-06-01T00:00:00.000Z"
    assert p["raw"]["website"] == "https://openai.com" and p["raw"]["location"] == "San Francisco"
    assert p["raw"]["followers_text"] == "100M Followers" and p["raw"]["following_text"] == "500 Following"
    assert out[1]["rows"][0]["title"] == "OnlyName" and out[1]["rows"][0]["text"] is None
    assert out[2]["rows"] == [] and out[2]["gate"] is None


def test_twitter_thread_returns_focal_plus_loaded_replies_only(tmp_path):
    thread_url = "https://x.com/i/status/100"
    children = [
        tweet_article("bob", "200", "a reply"),
        tweet_article("alice", "100", "root tweet"),
        tweet_article("carol", "300", "second reply"),
    ]
    out = run_cases(tmp_path, [
        {"site": "twitter", "url": thread_url, "args": ["thread", thread_url, 2], "children": children},
        {"site": "twitter", "url": thread_url, "args": ["thread", thread_url, 20],
         "children": [tweet_article("bob", "200", "reply without root")]},
    ])
    rows = out[0]["rows"]
    assert [r["raw"]["tweet_id"] for r in rows] == ["100", "200"]
    assert [r["raw"]["is_reply"] for r in rows] == [False, True]
    assert all(r["raw"]["exhaustive"] is False and r["raw"]["content_scope"] == "loaded_replies" for r in rows)
    assert out[1] == {"rows": [], "gate": None}


def test_twitter_login_risk_rate_limit_and_not_found_gates(tmp_path):
    cases = [
        {"site": "twitter", "url": "https://x.com/i/flow/login?redirect_after_login=/search",
         "args": ["search", "https://x.com/search?q=x", 5], "children": []},
        {"site": "twitter", "url": "https://x.com/search?q=x", "args": ["search", "https://x.com/search?q=x", 5],
         "children": [E("main", {}, "Don't miss what's happening"), E("button", {"data-testid": "loginButton"}, "Log in")]},
        {"site": "twitter", "url": "https://x.com/alice", "args": ["tweets", "https://x.com/alice", 5],
         "children": [E("main", {}, "Rate limit exceeded. Try again later.")]},
        {"site": "twitter", "url": "https://x.com/no_such_user_zz", "args": ["profile", "https://x.com/no_such_user_zz", 1],
         "children": [E("main", {}, "This account doesn't exist")]},
        {"site": "twitter", "url": "https://x.com/account/suspended", "args": ["profile", "https://x.com/account/suspended", 1],
         "children": [E("main", {}, "Account suspended")]},
        {"site": "twitter", "url": "https://x.com/search?q=x", "args": ["search", "https://x.com/search?q=x", 5],
         "children": [E("iframe", {"src": "https://arkose.example/frame"})]},
        {"site": "twitter", "url": "https://x.com/alice", "args": ["tweets", "https://x.com/alice", 5],
         "children": [E("main", {}, "Something went wrong. Try reloading.")]},
        {"site": "twitter", "url": "https://x.com/alice", "args": ["tweets", "https://x.com/alice", 5],
         "children": [tweet_article("alice", "555", None)]},
        {"site": "twitter", "url": "https://x.com/search?q=x", "args": ["search", "https://x.com/search?q=x", 5],
         "children": [E("main", {}, "No results for \"doesn't exist\"")]},
    ]
    out = run_cases(tmp_path, cases)
    assert [o.get("gate") for o in out] == [
        "NEED_LOGIN", "NEED_LOGIN", "RATE_LIMITED", "NOT_FOUND", "NOT_FOUND",
        "PLATFORM_BLOCKED", None, None, None,
    ]
    assert out[6]["rows"] == []
    assert out[7]["rows"][0]["url"] == "https://x.com/alice/status/555"


def test_ego_js_full_script_routing_and_status_checks(tmp_path):
    post = reddit_post("/r/python/comments/abc123/title/", "Main title", body="Body text")
    base = "https://www.reddit.com"
    xhs_title = E("div", {"id": "detail-title"}, "XHS note title")
    xhs_desc = E("div", {"id": "detail-desc"}, "XHS note body")
    cases = [
        # Third-party iframe 403 must not be misclassified as a platform block.
        {
            "full": True, "url": base + "/r/python/comments/abc123/title/",
            "args": ["read", base + "/r/python/comments/abc123/title/", 20, "reddit"],
            "children": [post],
            "events": [{"method": "Network.responseReceived",
                        "params": {"type": "Document", "response": {"url": "https://ads.example.com/frame", "status": 403}}}],
        },
        # Main Reddit document 403 is a platform block, even with post markup.
        {
            "full": True, "url": base + "/search/?q=x",
            "args": ["search", base + "/search/?q=x", 5, "reddit"],
            "children": [],
            "events": [{"method": "Network.responseReceived",
                        "params": {"type": "Document", "response": {"url": base + "/search/?q=x", "status": 403}}}],
        },
        # NOT_FOUND thrown from page gate survives the outer catch mapping.
        {
            "full": True, "url": "https://x.com/no_such_user_zz",
            "args": ["profile", "https://x.com/no_such_user_zz", 1, "twitter"],
            "children": [E("main", {}, "This account doesn't exist")],
        },
        # Redirect to X login flow returns NEED_LOGIN via the REACH error envelope.
        {
            "full": True, "url": "https://x.com/search?q=x",
            "landed_url": "https://x.com/i/flow/login?redirect_after_login=%2Fsearch%3Fq%3Dx",
            "args": ["search", "https://x.com/search?q=x", 5, "twitter"],
            "children": [],
        },
        # Existing XHS path (no site argument) is unchanged.
        {
            "full": True, "url": "https://www.xiaohongshu.com/explore/abc",
            "args": ["read", "https://www.xiaohongshu.com/explore/abc", 1],
            "children": [xhs_title, xhs_desc],
        },
    ]
    out = run_cases(tmp_path, cases)
    assert "error" not in out[0] and out[0]["rows"][0]["title"] == "Main title"
    assert out[1] == {"error": "PLATFORM_BLOCKED"}
    assert out[2] == {"error": "NOT_FOUND"}
    assert out[3] == {"error": "NEED_LOGIN"}
    assert "error" not in out[4] and out[4]["rows"] == [
        {"title": "XHS note title", "text": "XHS note body", "url": "https://www.xiaohongshu.com/explore/abc"}
    ]


def test_goto_load_timeout_after_commit_still_extracts_dom(tmp_path):
    nav_err = ("PageNavigationTimeoutError: page.goto timed out after 15000ms waiting for load; "
               "navigation committed at target with document.readyState=interactive")
    cases = [
        {
            "full": True, "url": "https://www.reddit.com/search/?q=python&type=posts",
            "goto_error": nav_err,
            "args": ["search", "https://www.reddit.com/search/?q=python&type=posts", 3, "reddit"],
            "children": [
                E("shreddit-post", {"permalink": "/r/python/comments/p1/t/"},
                  None,
                  E("a", {"href": "https://www.reddit.com/user/realauthor/"}, "u/realauthor"),
                  E("a", {"slot": "title", "href": "/r/python/comments/p1/t/"}, "Real post")),
            ],
        },
        {
            "full": True, "url": "https://x.com/OpenAI",
            "goto_error": nav_err,
            "args": ["profile", "https://x.com/OpenAI", 1, "twitter"],
            "children": [
                E("div", {"data-testid": "UserName"}, "OpenAI\n@OpenAI"),
                E("div", {"data-testid": "UserDescription"}, "Bio"),
            ],
        },
        {
            "full": True, "url": "https://www.reddit.com/search/?q=python",
            "goto_error": "Error: net::ERR_NAME_NOT_RESOLVED",
            "args": ["search", "https://www.reddit.com/search/?q=python", 3, "reddit"],
            "children": [],
        },
    ]
    out = run_cases(tmp_path, cases)
    assert "error" not in out[0]
    assert out[0]["rows"][0]["author"] == "realauthor"
    assert "error" not in out[1] and out[1]["rows"][0]["title"] == "OpenAI"
    assert out[2] == {"error": "UNKNOWN"}


def test_twitter_gate_text_ignores_sidebar_outside_primary_column(tmp_path):
    out = run_cases(tmp_path, [
        {
            "site": "twitter", "url": "https://x.com/search?q=noresultterm",
            "args": ["search", "https://x.com/search?q=noresultterm", 5],
            "children": [
                E("main", {}, None,
                  E("div", {"data-testid": "primaryColumn"}, "No results for this query yet"),
                  E("div", {"data-testid": "sidebarColumn"}, "Someone posted about rate limit or account suspended here")),
            ],
        },
    ])
    assert out[0] == {"rows": [], "gate": None}


def test_reddit_sdui_search_post_unit_fields(tmp_path):
    unit = E("div", {"data-testid": "search-post-unit"},
             None,
             E("span", {"data-testid": "search-author"}, "u/sd_author\n· 5h"),
             E("time", {"datetime": "2026-12-22T10:00:00Z"}, "5h"),
             E("a", {"href": "/r/Python/"}, "r/Python"),
             E("a", {"href": "https://www.reddit.com/r/Python/comments/sdui1/hello/", "data-testid": "post-title"},
               "SDUI post title"))
    out = run_cases(tmp_path, [
        {"site": "reddit", "url": "https://www.reddit.com/search/?q=python&type=posts",
         "args": ["search", "https://www.reddit.com/search/?q=python&type=posts", 3],
         "children": [unit]},
    ])
    rows = out[0]["rows"]
    assert len(rows) == 1
    r = rows[0]
    assert r["title"] == "SDUI post title"
    assert r["url"] == "https://www.reddit.com/r/Python/comments/sdui1/"
    assert r["author"] == "sd_author"
    assert r["published_at"] == "2026-12-22T10:00:00Z"
    assert r["raw"]["subreddit"] == "r/Python"
    assert r["raw"]["content_scope"] == "search_results"


def test_twitter_graphql_errors_classified_only_for_primary_op_and_no_rows(tmp_path):
    search_url = "https://x.com/search?q=openai"
    base_case = {
        "full": True, "url": search_url,
        "args": ["search", search_url, 3, "twitter"],
        "children": [E("main", {}, None, E("div", {"data-testid": "primaryColumn"}, "Something went wrong. Try reloading."))],
    }
    gql = "https://x.com/i/api/graphql/abc123/"

    def ev(rid, op, status):
        return [{"method": "Network.responseReceived",
                 "params": {"type": "XHR", "requestId": rid,
                            "response": {"url": gql + op, "status": status, "mimeType": "application/json"}}}]

    cases = [
        {**base_case, "events": ev("r1", "SearchTimeline", 429)},
        {**base_case, "events": ev("r1", "SearchTimeline", 200),
         "bodies": {"r1": json.dumps({"errors": [{"code": 88, "message": "Rate limit exceeded"}]})}},
        {**base_case, "events": ev("r1", "SearchTimeline", 200),
         "bodies": {"r1": json.dumps({"errors": [{"code": 32, "message": "Could not authenticate you"}]})}},
        {**base_case, "events": ev("r1", "SearchTimeline", 200),
         "bodies": {"r1": json.dumps({"errors": [{"code": 0, "message": "Generic failure"}]})}},
        # Sidebar GraphQL failure is not the primary op and must not become a platform block.
        {**base_case, "events": ev("r1", "SidebarUserRecommendations", 403)},
        # Real extracted tweets win even if another primary request later failed.
        {**base_case, "events": ev("r1", "SearchTimeline", 403),
         "children": [tweet_article("alice", "777", "loaded tweet")]},
    ]
    out = run_cases(tmp_path, cases)
    assert out[0] == {"error": "RATE_LIMITED"}
    assert out[1] == {"error": "RATE_LIMITED"}
    assert out[2] == {"error": "NEED_LOGIN"}
    assert out[3] == {"rows": []}
    assert out[4] == {"rows": []}
    assert "error" not in out[5] and out[5]["rows"][0]["raw"]["tweet_id"] == "777"
