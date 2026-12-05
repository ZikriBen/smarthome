"""shabbat-r1: the ONE door from the Shabbat features to Web Push. Gated, default OFF, never raises.

push-r1 (live, r1.4) only knows shopping-list pushes; the typed event queue that can carry other kinds is push-r1.5, NOT released.
This module therefore does not send anything itself and does not reimplement push. It builds the event (CONTRACT.md §3) and hands it to
a sink that push-r1.5 (or a later glue patch) registers at startup with set_sink(fn). Delivery happens only when BOTH:
  - SHABBAT_PUSH_ENABLED=1 in CC's env (default off), and
  - a sink is registered.
Otherwise: one log line "[shabbat] push skip reason=disabled|no_sink event=<name> date=<YYYY-MM-DD>" and the caller records the outcome
(so a Friday is never retried into a burst). The sink gets a dict and returns a short outcome string; it decides the audience
("household" = every signed-in user who opted in to the shabbat kind; Ben + Partner per Ben's decision, mapping = open question).
No item text other than the fixed Hebrew title/body below, no user ids, no names.
"""

import os
import re
import threading

KIND = "shabbat"
EVENTS = ("friday_times", "shabbat_shalom")
_OUT_RX = re.compile(r"[a-z0-9_:.-]{1,40}")
_lock = threading.Lock()
_sink = {"fn": None}


def log(*a):
    print("[shabbat]", *a, flush=True)


def set_sink(fn):
    """push-r1.5 glue: fn(event: dict) -> outcome str (e.g. 'queued'). None unregisters."""
    with _lock:
        _sink["fn"] = fn


def enabled():
    return os.environ.get("SHABBAT_PUSH_ENABLED", "0") == "1"


def event(name, date, title, body, renotify=False):
    if name not in EVENTS:
        raise ValueError("event")
    return {"v": 1, "kind": KIND, "event": name, "date": date, "title": str(title)[:80], "body": str(body)[:240],
            "tag": f"shabbat-{date}", "url": "/#home", "lang": "he", "dir": "rtl", "renotify": bool(renotify),
            "audience": "household", "id": f"shabbat:{name}:{date}"}


def emit(name, date, title, body, renotify=False):
    """-> outcome: 'disabled' | 'no_sink' | <sink outcome> | 'error'. Never raises."""
    try:
        ev = event(name, date, title, body, renotify)
        with _lock:
            fn = _sink["fn"]
        if not enabled():
            out = "disabled"
        elif fn is None:
            out = "no_sink"
        else:
            r = fn(ev)
            out = r if isinstance(r, str) and _OUT_RX.fullmatch(r) else "sent"
        if out in ("disabled", "no_sink"):
            log(f"push skip reason={out} event={name} date={date}")
        else:
            log(f"push {out} event={name} date={date}")
        return out
    except Exception as exc:   # noqa: BLE001 (a push problem never breaks the list or the scheduler)
        log("push error", type(exc).__name__, f"event={name}")
        return "error"
