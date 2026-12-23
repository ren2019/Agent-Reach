# -*- coding: utf-8 -*-
"""Twitter/X — optional Ego Lite first, OpenCLI fallback (experimental)."""

import re
from urllib.parse import quote, urlsplit

from agent_reach.backends import ego
from agent_reach.backends.opencli import opencli_call, opencli_items
from agent_reach.runtime.result import BAD_INPUT, UPSTREAM_BROKEN, ReachError
from agent_reach.utils.url import host_matches

from .base import Action, Channel, Param

_TWITTER_LOGIN_HINT = (
    "Ask the user to log in to x.com in the Agent Reach dedicated browser. Never log in on their behalf."
)
_USERNAME_RE = re.compile(r"[A-Za-z0-9_]{1,15}")
_STATUS_PATH_RE = re.compile(r"^/(?:[A-Za-z0-9_]{1,15}|i)/status/([0-9]{1,20})(?:/.*)?$")


def _limit(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ReachError(BAD_INPUT, "limit must be a positive integer")
    return value


def _username(username: str) -> str:
    raw = str(username or "").strip()
    if raw.startswith("@"):
        raw = raw[1:]
    if not _USERNAME_RE.fullmatch(raw):
        raise ReachError(BAD_INPUT, "username must be an X handle of 1-15 letters, digits, or underscores")
    return raw


def _tweet_ref(target: str) -> tuple[str, str]:
    raw = str(target or "").strip()
    bad = ReachError(BAD_INPUT, "target must be a numeric tweet id or an https x.com/twitter.com status link")
    if "\\" in raw or any(c.isspace() for c in raw):
        raise bad
    if re.fullmatch(r"[0-9]{1,20}", raw):
        return raw, f"https://x.com/i/status/{raw}"
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except (TypeError, ValueError):
        raise bad from None
    if (parsed.scheme != "https" or port not in (None, 443) or parsed.username or parsed.password
            or not host_matches(raw, "x.com", "twitter.com")):
        raise bad
    match = _STATUS_PATH_RE.match(parsed.path)
    if not match:
        raise bad
    tweet_id = match.group(1)
    return tweet_id, f"https://x.com/i/status/{tweet_id}"


def _x(args, timeout: float) -> list:
    items = opencli_items(opencli_call("twitter", list(args), timeout=timeout, login_hint=_TWITTER_LOGIN_HINT))
    if not items:
        raise ReachError(UPSTREAM_BROKEN, "OpenCLI finished but returned no items")
    return items


class TwitterChannel(Channel):
    name = "twitter"
    description = "Twitter/X 推文"

    # twitter-cli is not used here: even with explicit credentials it re-reads
    # browser cookies whenever verification fails.
    level = "experimental"
    login_url = "https://x.com/i/flow/login"
    tools = ("opencli",)
    prereqs = ("node", "chrome")

    def setup_problems(self):
        from agent_reach.runtime.browser_binding import setup_problems

        return setup_problems(self.name)

    actions = (
        Action(
            "search",
            "Search tweets",
            (
                Param("query", "what to search for"),
                Param("limit", "max results", required=False, type=int, default=5),
            ),
            (("ego", "_ego_search"), ("opencli", "_opencli_search")),
            timeout=60,
            live_test={"query": "openai", "limit": 2},
            public_web=("x.com/", "twitter.com/"),
        ),
        Action(
            "profile",
            "A user's profile",
            (Param("username", "handle without @"),),
            (("ego", "_ego_profile"), ("opencli", "_opencli_profile")),
            live_test={"username": "OpenAI"},
        ),
        Action(
            "tweets",
            "A user's recent tweets",
            (
                Param("username", "handle without @"),
                Param("limit", "max tweets", required=False, type=int, default=5),
            ),
            (("ego", "_ego_tweets"), ("opencli", "_opencli_tweets")),
            timeout=60,
        ),
        Action(
            "thread",
            "A tweet with its loaded replies; not an exhaustive reply stream",
            (Param("target", "tweet id or link"),),
            (("ego", "_ego_thread"), ("opencli", "_opencli_thread")),
            timeout=60,
        ),
    )

    def can_handle(self, url: str) -> bool:
        return host_matches(url, "x.com", "twitter.com")

    def validate_params(self, action, params):
        if action == "search":
            _limit(params["limit"])
        elif action == "profile":
            _username(params["username"])
        elif action == "tweets":
            _username(params["username"])
            _limit(params["limit"])
        elif action == "thread":
            _tweet_ref(params["target"])

    # ── unified entry backends ──

    def _ego_search(self, *, query, limit, timeout):
        _limit(limit)
        url = "https://x.com/search?q=" + quote(query, safe="") + "&src=typed_query&f=top"
        return ego.read("search", url, timeout, limit, site="twitter")

    def _opencli_search(self, *, query: str, limit: int, timeout: float) -> list:
        _limit(limit)
        return _x(["search", query, "--limit", str(limit)], timeout)[:limit]

    def _ego_profile(self, *, username, timeout):
        handle = _username(username)
        return ego.read("profile", f"https://x.com/{handle}", timeout, 1, site="twitter")

    def _opencli_profile(self, *, username: str, timeout: float) -> list:
        handle = _username(username)
        return _x(["profile", handle], timeout)[:1]

    def _ego_tweets(self, *, username, limit, timeout):
        handle = _username(username)
        _limit(limit)
        return ego.read("tweets", f"https://x.com/{handle}", timeout, limit, site="twitter")

    def _opencli_tweets(self, *, username: str, limit: int, timeout: float) -> list:
        handle = _username(username)
        _limit(limit)
        return _x(["tweets", handle, "--limit", str(limit)], timeout)[:limit]

    def _ego_thread(self, *, target, timeout):
        _, url = _tweet_ref(target)
        return ego.read("thread", url, timeout, 20, site="twitter")

    def _opencli_thread(self, *, target: str, timeout: float) -> list:
        tweet_id, _ = _tweet_ref(target)
        return _x(["thread", tweet_id], timeout)
