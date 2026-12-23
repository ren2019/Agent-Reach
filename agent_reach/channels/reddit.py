# -*- coding: utf-8 -*-
"""Reddit browser actions supplement public web search and reading.

Public posts and some comments can be available through an agent's existing
web tools without Reddit login. A blocked anonymous JSON endpoint does not
establish a site-wide login requirement. These actions use managed browser
sessions; request authentication only when the selected path requires it.
"""

import re
from urllib.parse import quote, urlsplit

from agent_reach.backends import ego
from agent_reach.backends.opencli import opencli_call, opencli_items
from agent_reach.runtime.result import BAD_INPUT, UPSTREAM_BROKEN, ReachError
from agent_reach.utils.url import host_matches

from .base import Action, Channel, Param

_REDDIT_LOGIN_HINT = (
    "Ask the user to log in to reddit.com in the Agent Reach dedicated browser. Never log in on their behalf."
)
_SUBREDDIT_RE = re.compile(r"(?:r/)?([A-Za-z0-9_]{2,21})", re.I)
_POST_ID_RE = re.compile(r"(?:t3_)?([a-z0-9]+)", re.I)
_POST_PATH_RE = re.compile(r"^/r/([A-Za-z0-9_]{1,21})/comments/([a-z0-9]+)(?:/.*)?$", re.I)
_SHORT_POST_PATH_RE = re.compile(r"^/comments/([a-z0-9]+)(?:/.*)?$", re.I)


def _limit(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ReachError(BAD_INPUT, "limit must be a positive integer")
    return value


def _subreddit_name(name: str) -> str:
    raw = str(name or "").strip()
    if "\\" in raw or any(c.isspace() for c in raw):
        raise ReachError(BAD_INPUT, "name must be a subreddit name like python or r/python")
    match = _SUBREDDIT_RE.fullmatch(raw)
    if not match:
        raise ReachError(BAD_INPUT, "name must be a subreddit name like python or r/python")
    return match.group(1)


def _post_url(target: str) -> str:
    raw = str(target or "").strip()
    if "\\" in raw or any(c.isspace() for c in raw):
        raise ReachError(BAD_INPUT, "target must be an https Reddit post link or post id")
    bare = _POST_ID_RE.fullmatch(raw)
    if bare:
        return f"https://www.reddit.com/comments/{bare.group(1)}/"
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except (TypeError, ValueError):
        raise ReachError(BAD_INPUT, "target must be an https Reddit post link or post id") from None
    if (parsed.scheme != "https" or port not in (None, 443) or parsed.username or parsed.password
            or not host_matches(raw, "reddit.com", "redd.it")):
        raise ReachError(BAD_INPUT, "target must be an https Reddit post link or post id")
    host = (parsed.hostname or "").lower().rstrip(".")
    if host == "redd.it" or host.endswith(".redd.it"):
        short = re.fullmatch(r"/([a-z0-9]+)/?", parsed.path, re.I)
        if short:
            return f"https://www.reddit.com/comments/{short.group(1)}/"
    else:
        match = _POST_PATH_RE.match(parsed.path)
        if match:
            return f"https://www.reddit.com/r/{match.group(1)}/comments/{match.group(2)}/"
        short = _SHORT_POST_PATH_RE.match(parsed.path)
        if short:
            return f"https://www.reddit.com/comments/{short.group(1)}/"
    raise ReachError(BAD_INPUT, "target must be an https Reddit post link or post id")


def _reddit(args, timeout: float) -> list:
    items = opencli_items(opencli_call("reddit", list(args), timeout=timeout, login_hint=_REDDIT_LOGIN_HINT))
    if not items:
        raise ReachError(UPSTREAM_BROKEN, "OpenCLI finished but returned no items")
    return items


class RedditChannel(Channel):
    name = "reddit"
    description = "Reddit 帖子和评论"

    level = "optional"
    login_url = "https://www.reddit.com/login/"
    tools = ("opencli",)
    prereqs = ("node", "chrome")

    def setup_problems(self):
        from agent_reach.runtime.browser_binding import setup_problems

        return setup_problems(self.name)

    actions = (
        Action(
            "search",
            "Search Reddit posts (public web route and ego/opencli site search)",
            (
                Param("query", "what to search for"),
                Param("limit", "max results", required=False, type=int, default=5),
            ),
            (("ego", "_ego_search"), ("opencli", "_opencli_search")),
            live_test={"query": "python", "limit": 2},
            public_web=("reddit.com/r/",),
        ),
        Action(
            "read",
            "Read a post and loaded comments from the page; not a full comment tree",
            (Param("target", "post link or id"),),
            (("ego", "_ego_read"), ("opencli", "_opencli_read")),
            timeout=60,
            public_web=("reddit.com/r/", "redd.it/"),
        ),
        Action(
            "subreddit",
            "Latest posts in a subreddit",
            (
                Param("name", "subreddit name without r/, e.g. python"),
                Param("limit", "max posts", required=False, type=int, default=5),
            ),
            (("ego", "_ego_subreddit"), ("opencli", "_opencli_subreddit")),
            live_test={"name": "python", "limit": 2},
        ),
    )

    def can_handle(self, url: str) -> bool:
        from agent_reach.utils.url import host_matches

        return host_matches(url, "reddit.com", "redd.it")

    def validate_params(self, action, params):
        if action == "search":
            _limit(params["limit"])
        elif action == "subreddit":
            _subreddit_name(params["name"])
            _limit(params["limit"])
        elif action == "read":
            _post_url(params["target"])

    # ── unified entry backends ──

    def _ego_search(self, *, query, limit, timeout):
        _limit(limit)
        return ego.read("search", "https://www.reddit.com/search/?q=" + quote(query, safe="") + "&type=posts",
                        timeout, limit, site="reddit")

    def _opencli_search(self, *, query: str, limit: int, timeout: float) -> list:
        _limit(limit)
        return _reddit(["search", query, "--limit", str(limit)], timeout)[:limit]

    def _ego_read(self, *, target, timeout):
        return ego.read("read", _post_url(target), timeout, 20, site="reddit")

    def _opencli_read(self, *, target: str, timeout: float) -> list:
        t = str(target).strip()
        _post_url(t)
        items = _reddit(["read", t, "--limit", "20"], timeout)
        post, comments = items[0], items[1:]
        if comments:
            lines = [post["text"] or ""] + [f"\n@{c['author'] or ''}: {c['text'] or ''}" for c in comments]
            post["text"] = "\n".join(lines).strip()
            post["raw"] = {"post": post["raw"], "comments": [c["raw"] for c in comments],
                           "content_scope": "loaded_comments", "exhaustive": False}
        return [post]

    def _ego_subreddit(self, *, name, limit, timeout):
        sub = _subreddit_name(name)
        _limit(limit)
        return ego.read("subreddit", f"https://www.reddit.com/r/{sub}/", timeout, limit, site="reddit")

    def _opencli_subreddit(self, *, name: str, limit: int, timeout: float) -> list:
        sub = _subreddit_name(name)
        _limit(limit)
        return _reddit(["subreddit", sub, "--limit", str(limit)], timeout)[:limit]
