import json
import logging
import os
import time
from pathlib import Path

STATE = Path(__file__).resolve().parent / ".debug-state.json"


def debug_enabled():
    if os.environ.get("DEBUG", "0").lower() in ("1", "true", "yes"):
        return True

    try:
        return float(json.loads(STATE.read_text())["until"]) > time.time()
    except (OSError, ValueError, KeyError, TypeError):
        return False


def set_debug(enabled):
    until = time.time() + 1800 if enabled else 0
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps({"until": until}))
    temporary.replace(STATE)
    return debug_enabled()


def debug_status():
    try:
        until = float(json.loads(STATE.read_text())["until"])
    except (OSError, ValueError, KeyError, TypeError):
        until = 0

    return {
        "enabled": debug_enabled(),
        "remaining": max(0, int(until - time.time()))
    }


def debug_print(*args, **kwargs):
    if debug_enabled():
        print(*args, **kwargs)


class RequestFilter(logging.Filter):
    def filter(self, record):
        if debug_enabled() or record.levelno >= logging.WARNING:
            return True

        return False
