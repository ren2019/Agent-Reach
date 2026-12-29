"""Optional Ego Lite backend. Never pass page URLs in process arguments."""

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from agent_reach.runtime.result import (
    FINAL_CODES,
    NEED_SETUP,
    PLATFORM_BLOCKED,
    TIMEOUT,
    UPSTREAM_BROKEN,
    ReachError,
    make_item,
)


def available():
    return bool(shutil.which("ego-browser"))


def _round(script, timeout):
    try:
        proc = subprocess.run(["ego-browser", "nodejs"], input=script, capture_output=True,
                              encoding="utf-8", timeout=max(0.1, timeout))
    except OSError:
        raise ReachError(NEED_SETUP, "Ego CLI unavailable") from None
    except subprocess.TimeoutExpired:
        raise ReachError(TIMEOUT, "Ego round timed out") from None
    if proc.returncode:
        diagnostic = (proc.stderr + proc.stdout).lower()
        if any(word in diagnostic for word in ("busy", "control", "in_use", "takeover")):
            raise ReachError("BUSY", "Ego task space unavailable")
        raise ReachError(UPSTREAM_BROKEN, "Ego round failed")
    return proc.stdout + "\n" + proc.stderr


def read(action, url, timeout, limit=1, site=None):
    if not available():
        raise ReachError(NEED_SETUP, "Ego CLI unavailable")
    if timeout <= 3:
        raise ReachError(TIMEOUT, "Insufficient time for Ego")
    deadline = time.monotonic() + timeout
    name = json.dumps("Reach-" + uuid.uuid4().hex)
    args = json.dumps([action, url, limit] + ([site] if site else []))
    script = Path(__file__).with_suffix(".js").read_text(encoding="utf-8")
    keep = False
    try:
        output = _round(f"const name={name}, args={args};\n" + script, timeout - 2)
        try:
            result = json.loads(next(line[6:] for line in output.split("\n") if line.startswith("REACH:")))
        except (StopIteration, ValueError):
            raise ReachError(UPSTREAM_BROKEN, "Invalid Ego response") from None
        keep = site == "wechat" and result.get("error") == PLATFORM_BLOCKED
        if keep:
            raise ReachError(PLATFORM_BLOCKED, f"WeChat verification required in Ego {name}, page p1")
    finally:
        if not keep:
            _round(f"if ((await listTaskSpaces()).some(s=>s.name==={name})) {{"
                   f"const t=await useTaskSpace({name}); await t.finish({{keep:[]}});}}",
                   deadline - time.monotonic())
    code = result.get("error")
    if code in FINAL_CODES:
        raise ReachError(code, "Ego stopped: " + code)
    if not result.get("rows"):
        raise ReachError(UPSTREAM_BROKEN, "Ego could not verify page content")
    return [make_item(**row) for row in result["rows"]]
