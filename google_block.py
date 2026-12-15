"""Remembers that Google Flights is blocking automated searches, so searches use ITA Matrix for a
while instead of asking Google again straight away.

A block is Google's "Verifying your request" or "unusual traffic" page, its CAPTCHA, or a 403/429
reply. After one, searches skip Google for COOLDOWN_MIN minutes, and each further block in a row
doubles the wait (up to MAX_COOLDOWN_MIN). The first search after the wait tries Google again, and a
Google search that works clears the record. Nothing here tries to get past a block: it only stops
asking Google while Google is refusing.

The record is a small JSON file next to this script, shared by the CLI and the MCP server. Delete it
to try Google again straight away.
"""
import json
import os
import re
import time

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".google-block.json")
COOLDOWN_MIN = 30
MAX_COOLDOWN_MIN = 12 * 60
# A block more than this long after the previous wait ended starts the doubling again.
STRIKES_RESET_S = 24 * 60 * 60

_MARKERS = ("verifying your request", "unusual traffic", "/sorry/", "captcha", "not a robot")
# fast-flights reports a non-200 reply as "<status> Result: <page>".
_BLOCK_STATUS = re.compile(r"^(403|429) result:")


class GoogleBlocked(Exception):
    """Google answered a search with a block page or a CAPTCHA."""


def is_block(exc):
    if isinstance(exc, GoogleBlocked):
        return True
    msg = str(exc).strip().lower()
    return bool(_BLOCK_STATUS.match(msg)) or any(m in msg for m in _MARKERS)


def _read():
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def active(now=None):
    """The block record while searches should skip Google, else None."""
    now = time.time() if now is None else now
    data = _read()
    until = data.get("until")
    return data if isinstance(until, (int, float)) and now < until else None


def record(reason, now=None):
    """Note a block and return the record, with "until" set to when Google may be tried again."""
    now = time.time() if now is None else now
    prev = _read()
    strikes = prev.get("strikes") if isinstance(prev.get("strikes"), int) else 0
    prev_until = prev.get("until") if isinstance(prev.get("until"), (int, float)) else 0
    if now - prev_until > STRIKES_RESET_S:
        strikes = 0
    strikes += 1
    minutes = min(COOLDOWN_MIN * 2 ** (strikes - 1), MAX_COOLDOWN_MIN)
    data = {"since": now, "until": now + minutes * 60, "strikes": strikes, "reason": str(reason)[:300]}
    tmp = f"{STATE_FILE}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, STATE_FILE)
    return data


def clear():
    try:
        os.remove(STATE_FILE)
    except FileNotFoundError:
        pass
