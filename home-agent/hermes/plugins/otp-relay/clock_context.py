"""clock-context (hapoalim-fix-r1, bug A): put the REAL server date and time (Asia/Jerusalem) into every LLM turn.

Why: Hermes v0.21.5 renders the date into the cached system prompt ("Conversation started: …" plus a "Today's date
(as of the last context rebuild)" line that only refreshes at a compaction). Ben's Telegram DM is a never-reset
session, so between compactions the model keeps the date of the last rebuild (2026-12-06: it believed 11.11).

How: a ``pre_llm_call`` hook. Hermes appends a hook's ``{"context": ...}`` to the CURRENT user message at API time
only (agent/turn_context.py ``_collect_pre_llm_call_context``): never the system prompt, so the prompt cache is not
touched, and history replays the bytes that were sent, so earlier turns keep their own (then-correct) clock line.
r2: shorter line (review N8); a missing tz database warns once and falls back to a labelled UTC clock (review B1).
r3 (r2 review N6): that fallback line no longer claims "= today": between 22:00 and 24:00 Israel time the UTC date is
the previous day, so it says the Israel date may be one day later (deploy stage 1 refuses an image without tzdata).
Registered from the already-enabled otp-relay plugin (no config.yaml or SOUL.md change). Off with CLOCK_CONTEXT_OFF=1.
No ids, names or message text are read or logged: only the clock.
"""
import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
TZ_NAME = "Asia/Jerusalem"
WEEKDAY_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")      # Monday=0
_tz_cache = []
_warned = []


def _tz():
    """Asia/Jerusalem, or None when the image has no tz database (r2, review B1: r1 built ZoneInfo at import, so a
    missing tzdata silently dropped the hook). Warns ONCE; the line then falls back to an explicit UTC clock."""
    if _tz_cache:
        return _tz_cache[0]
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(TZ_NAME)
    except Exception as exc:  # ZoneInfoNotFoundError, ImportError, ...
        tz = None
        if not _warned:
            _warned.append(1)
            logger.warning("clock-context: no tz database for %s (%s); clock line falls back to UTC",
                           TZ_NAME, type(exc).__name__)
    _tz_cache.append(tz)
    return tz


def clock_text(now=None):
    """r2 (review N8): ~25 tokens instead of ~100. Example: [Server clock: Sun 2026-12-06 06:15 Asia/Jerusalem
    (UTC+02:00) = today; overrides older dates]"""
    tz = _tz()
    now = now or datetime.now(timezone.utc)
    if tz is None:
        now = now.astimezone(timezone.utc)
        return (f"[Server clock: {WEEKDAY_EN[now.weekday()]} {now:%Y-%m-%d %H:%M} UTC (no tz database; Israel is "
                "UTC+2/+3, its date may be 1 day later); overrides older dates]")
    now = now.astimezone(tz)
    off = now.strftime("%z")
    off = f"{off[:3]}:{off[3:]}" if off else ""
    return (f"[Server clock: {WEEKDAY_EN[now.weekday()]} {now:%Y-%m-%d %H:%M} {TZ_NAME} (UTC{off}) = today; "
            "overrides older dates]")


def on_pre_llm_call(**_kwargs):
    if os.environ.get("CLOCK_CONTEXT_OFF", "").strip() == "1":
        return None
    try:
        return {"context": clock_text()}
    except Exception as exc:  # never break a turn over the clock line
        if len(_warned) < 2:
            _warned.append(2)
            logger.warning("clock-context failed (%s)", type(exc).__name__)
        return None


def register(ctx):
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
