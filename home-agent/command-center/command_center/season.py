"""Full-season finder: media_find_season / season_propose_queue (card) / media_season_manifest / hold / cancel.

One call identifies the show and its episode list (season_sources.py), runs ONE season-level SearchGram scan in
telegram-browser (POST /api/search/season: query variants, bounded paging, parse + rank) and returns a compact,
ranked pick per needed episode with an explicit ``next_action``. Queuing goes through the existing SearchGram
audit + serialized delivery path (searchgram.start_delivery), is idempotent per search and never queues a
season pack unless the caller passes allow_pack=true after the user chose the pack.
Idea credit: branch feature/searchgram-season-candidates (9cea2f9); fresh implementation.

0014: NO_SUCH_SEASON (TMDb authoritative, no scan; ``force_scan=true`` overrides), COMPLETE_WITH_EXTRAS (every
listed episode found and files numbered beyond the list exist; ``complete: true`` and next_action
confirm_then_queue as for COMPLETE; extras are never queued unless asked by candidate id), a per-season
``quality`` summary with a Hebrew one-liner (``quality.line_he``) and the targeted follow-up report.
0016: title_en / tmdb_id identify the show only (TMDb search incl. Hebrew spelling variants, season_sources); the
SearchGram queries stay Hebrew. A user spelling with 0 results is retried with TMDb's Hebrew name.
"""
import collections

import json
import os
import threading
import time

from . import approvals, searchgram, season_card, season_sources, season_texts
from .config import BROWSER_URL
from .database import approval_lock, connection

SESSION_TTL = 900
SEARCH_TIMEOUT = 200          # telegram-browser's own scan budget is 150 s

connection.execute("CREATE TABLE IF NOT EXISTS season_sessions (id TEXT PRIMARY KEY, key TEXT NOT NULL, "
                   "data TEXT NOT NULL, created INTEGER NOT NULL)")
connection.commit()
_queue_lock = threading.Lock()

INSTRUCTIONS = {
    "confirm_then_queue": "Call season_propose_queue(search_id) now and reply with at most ONE short sentence plus "
                          "its [[CC_APPROVAL:<id>]] marker. The card shows every number; do not restate them. You "
                          "cannot queue: only the user's button tap does.",
    "ask_about_missing": "Call season_propose_queue(search_id) now (the card says which episodes are missing) and "
                         "reply with at most ONE short sentence plus its marker. A season pack only with "
                         "allow_pack=true after the user chose it.",
    "ask_episode_count": "The season's episode list is unknown. Call season_propose_queue(search_id) and reply with "
                         "one short sentence plus its marker; the card shows what was found.",
    "ask_which_show": "Several shows match. Ask the user which one (name + year), then call media_find_season again "
                      "with its tmdb_id (or tvmaze_id).",
    "tell_already_have": "Tell the user these episodes are already in the library. Nothing to queue.",
    "tell_not_aired": "Tell the user the season has not aired yet (episode count unknown). Nothing to queue.",
    "ask_hebrew_title": "No Hebrew title is known for this show and the search runs in Hebrew only. Ask the user "
                        "for the Hebrew title (then call media_find_season again with it), or whether to search in "
                        "English (then call again with search_english=true).",
    "tell_no_such_season": "Tell the user this show has no such season (seasons_available lists the seasons TMDb "
                           "knows). Do not search. Only if the user insists the season exists (different numbering), "
                           "call media_find_season again with force_scan=true.",
    "tell_not_found": "Tell the user nothing suitable was found for this season. Do not retry automatically.",
    "tell_search_failed": "Tell the user the search could not run right now. Do not retry automatically.",
}


EXTRAS_NOTE = ("Files numbered beyond the official episode list also exist (extras: {eps}); mention them in one "
               "short phrase. They are NOT included in the picks; queue them only if the user asks, with their "
               "candidate_ids.")


def _res_label(res):
    return f"{res}p" if res else "?"


def _quality(picks, cands, missing, extras, season_group=None, hebrew_original=False):
    """Compact per-season quality summary for Hermes (structured + a Hebrew one-liner)."""
    by_ep = [(p["ep"], cands[p["id"]]) for p in picks]
    n_found, n_total = len(by_ep), len(by_ep) + len(missing)
    res_mix = collections.Counter(_res_label(c.get("res")) for _e, c in by_ep)
    order = sorted(res_mix, key=lambda k: (k == "?", -int(k[:-1]) if k != "?" else 0))
    res_mix = {k: res_mix[k] for k in order}
    uniq = {c["id"]: c for _e, c in by_ep}.values()
    total_mb = sum(c.get("size_mb") or 0 for c in uniq)
    rates = [c["mb_per_min"] for c in uniq if c.get("mb_per_min")]
    avg = round(sum(rates) / len(rates), 1) if rates else None
    heb = sum(1 for _e, c in by_ep if c.get("heb"))
    groups = collections.Counter(c.get("group") for _e, c in by_ep if c.get("group"))
    main, main_n = (groups.most_common(1)[0] if groups else (None, 0))
    consistent = bool(main) and main_n == n_found and n_found > 1
    low = [e for e, c in by_ep if c.get("tier") == "low"]
    likely_sd = [e for e, c in by_ep if c.get("likely_sd")]
    size_txt = (f"{total_mb / 1024:.1f}GB" if total_mb >= 1024 else f"{total_mb:.0f}MB") if total_mb else "?"
    bits = [f"{n_found}/{n_total} פרקים" if n_total else "0 פרקים", size_txt,
            ", ".join(f"{k}×{v}" for k, v in res_mix.items()) or "-"]
    if avg is not None:
        bits.append(f"~{avg:g}MB/דקה")
    if hebrew_original:
        bits.append("דובר עברית")
    elif n_found:
        bits.append(f"כתוביות עברית {heb}/{n_found}")
    if consistent:
        bits.append(f"קבוצת שחרור אחת ({main})")
    elif len(groups) > 1:
        bits.append(f"{len(groups)} קבוצות שחרור")
    if likely_sd:
        bits.append("כנראה SD (" + _ep_ranges(likely_sd) + ")" if len(likely_sd) < n_found else "כנראה SD")
    elif low:
        bits.append("איכות נמוכה: " + _ep_ranges(low))
    if missing:
        bits.append("חסרים: " + _ep_ranges(missing))
    if extras:
        bits.append("קבצים נוספים מעבר לרשימה: " + _ep_ranges([x["ep"] for x in extras]))
    return {"episodes_found": n_found, "episodes_total": n_total, "res_mix": res_mix,
            "total_size": size_txt, "avg_mb_per_min": avg, "heb_subs": f"{heb}/{n_found}",
            "hebrew_original": hebrew_original,
            "release_group": {"main": main, "share": f"{main_n}/{n_found}", "consistent": consistent,
                              "season_group_applied": bool(season_group)},
            "low_quality_episodes": low, "likely_sd_episodes": likely_sd, "missing": list(missing),
            "extras": [x["ep"] for x in extras], "line_he": " · ".join(bits)}


def _ep_ranges(eps):
    eps = sorted(set(eps))
    out, start, prev = [], None, None
    for e in eps + [None]:
        if start is None:
            start = prev = e
        elif e is not None and e == prev + 1:
            prev = e
        else:
            out.append(f"{start}" if start == prev else f"{start}–{prev}")
            start = prev = e
    return ", ".join(out)


def _clean_titles(*values):
    out = []
    for value in values:
        value = " ".join(str(value or "").split())
        if value and (season_sources.has_hebrew(value) or season_sources.has_latin(value)):
            if season_sources.title_key(value) not in {season_sources.title_key(t) for t in out}:
                out.append(value)
    return out


def _session_key(titles, season, tmdb_id, tvmaze_id, skip):
    return json.dumps([sorted(season_sources.title_key(t) for t in titles), season, tmdb_id, tvmaze_id, skip])


def _save(session_id, key, data):
    with approval_lock:          # one shared connection: serialize writes with the delivery threads
        connection.execute("INSERT OR REPLACE INTO season_sessions VALUES (?,?,?,?)",
                           (session_id, key, json.dumps(data), data.get("created", int(time.time()))))
        connection.commit()


def _fresh(data):
    """A session is usable for new cards for SESSION_TTL after its last card interaction (0015 ``touched``)."""
    return int(time.time()) - max(int(data.get("created") or 0), int(data.get("touched") or 0)) <= SESSION_TTL


def _load(session_id):
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("a season search_id is required")
    row = connection.execute("SELECT data,created FROM season_sessions WHERE id=?", (session_id,)).fetchone()
    if not row:
        raise ValueError("unknown season search; call media_find_season again")
    data = json.loads(row[0])
    data["created"] = row[1]                                  # the row's creation time is authoritative
    if not _fresh(data):
        raise ValueError("season search expired; call media_find_season again")
    return data


def _reuse(key):
    row = connection.execute("SELECT id,data,created FROM season_sessions WHERE key=? ORDER BY created DESC LIMIT 1",
                             (key,)).fetchone()
    if row and int(time.time()) - row[2] <= SESSION_TTL:
        return json.loads(row[1])
    return None


def _total(picks, cands):
    seen, total = set(), 0.0
    for p in picks:
        c = cands[p["id"]]
        if p["id"] not in seen and c.get("size_mb"):
            seen.add(p["id"])
            total += c["size_mb"]
    return f"{total / 1024:.1f} GB" if total >= 1024 else f"{total:.0f} MB"


def _validate_int(name, value, low, high, optional=True):
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer {low}..{high}")
    return value


def _retry_tmdb_spelling(result, payload, show, out):
    """0016 (QA stage 1, Peaky): the user's Hebrew spelling gave NO results and TMDb's Hebrew name (he-IL) was not
    searched (an older telegram-browser, or the query cap): search once more with TMDb's spelling only. Still
    Hebrew only; Latin titles stay in the payload for ranking (telegram-browser sends them only with
    search_english)."""
    tmdb_he = show.get("name") if season_sources.has_hebrew(show.get("name")) else None
    if result.get("candidates") or not tmdb_he or not isinstance(result.get("queries_attempted"), list):
        return result
    tried = [str(q) for q in result["queries_attempted"]]
    if any(q == tmdb_he or q.startswith(tmdb_he + " ") for q in tried):
        return result
    titles = _clean_titles(tmdb_he, *(t for t in payload["titles"] if not season_sources.has_hebrew(t)))
    try:
        again = searchgram.internal_json("POST", BROWSER_URL, "/api/search/season", dict(payload, titles=titles),
                                         timeout=SEARCH_TIMEOUT)
    except Exception as exc:
        out["notes"] = out["notes"] + [f"spelling_retry_{type(exc).__name__}"]
        return result
    out["notes"] = out["notes"] + ["retried_tmdb_hebrew_spelling"]
    return again if again.get("candidates") else result


def find_season(title, season, title_en=None, tmdb_id=None, tvmaze_id=None, year=None, skip_in_jellyfin=True,
                refresh=False, force_scan=False, search_english=False):
    season = _validate_int("season", season, 0, 99, optional=False)
    tmdb_id = _validate_int("tmdb_id", tmdb_id, 1, 10**9)
    tvmaze_id = _validate_int("tvmaze_id", tvmaze_id, 1, 10**9)
    year = _validate_int("year", year, 1900, 2100)
    user_titles = _clean_titles(title, title_en)
    if not user_titles:
        raise ValueError("title is empty")
    if not isinstance(force_scan, bool):
        raise ValueError("force_scan must be true or false")
    if not isinstance(search_english, bool):
        raise ValueError("search_english must be true or false")
    key = (_session_key(user_titles, season, tmdb_id, tvmaze_id, bool(skip_in_jellyfin))
           + ("|force" if force_scan else "") + ("|en" if search_english else ""))
    if not refresh:
        cached = _reuse(key)
        if cached:
            return dict(cached["output"], reused=True)

    src = season_sources.resolve(user_titles, season, tmdb_id=tmdb_id, tvmaze_id=tvmaze_id, year=year)
    show = src["show"]
    out = {"season": season, "show": {"name": show.get("name"), "year": show.get("year"),
                                      "tmdb_id": show.get("tmdb"), "tvmaze_id": show.get("tvmaze"),
                                      "in_library": show.get("in_library", False)},
           "episode_source": src.get("source"), "episode_count": src.get("episode_count"),
           "have": src.get("have", []), "unaired": src.get("unaired", []), "notes": src.get("notes", [])}

    def finish(status, action, **extra):
        out.update(status=status, next_action=action, instruction=INSTRUCTIONS[action], **extra)
        reply = season_texts.status_reply(out)
        if reply and status not in season_card.CARDABLE:
            out["reply_he"] = reply                 # ready Hebrew wording (UX spec §6); send as is
        return out

    if src["status"] == "ambiguous":
        return finish("AMBIGUOUS_SHOW", "ask_which_show", candidates=src["candidates"])
    if src["status"] == "no_such_season":
        if not force_scan:
            return finish("NO_SUCH_SEASON", "tell_no_such_season", seasons_available=src.get("seasons_available"))
        src = dict(src, status="unknown", source=None)
        out.update(episode_source=None)
        out["notes"] = out["notes"] + ["force_scan_despite_tmdb"]

    episodes = src.get("episodes") if src.get("count_known") else None
    known = src.get("known_episodes")
    if src.get("source") and not src.get("episodes") and (src.get("count_known") or not known):
        return finish("NOT_AIRED", "tell_not_aired")
    have = set(src.get("have", [])) if skip_in_jellyfin else set()
    if episodes is not None and episodes and all(e["n"] in have for e in episodes):
        return finish("ALREADY_HAVE", "tell_already_have")

    search_titles = _clean_titles(*(t for t in user_titles if season_sources.has_hebrew(t)),
                                  show.get("name") if season_sources.has_hebrew(show.get("name")) else None,
                                  *(t for t in user_titles if not season_sources.has_hebrew(t)),
                                  show.get("english_name"), show.get("original_name"),
                                  show.get("name") if not season_sources.has_hebrew(show.get("name")) else None)
    out["search_language"] = "he+en" if search_english else "he"
    if not search_english and not any(season_sources.has_hebrew(t) for t in search_titles):
        return finish("NEEDS_HEBREW_TITLE", "ask_hebrew_title")
    payload = {"titles": search_titles, "season": season, "episodes": episodes, "have": sorted(have)}
    if search_english:
        payload["search_english"] = True          # omitted by default: an older telegram-browser keeps working
    try:
        result = searchgram.internal_json("POST", BROWSER_URL, "/api/search/season", payload,
                                          timeout=SEARCH_TIMEOUT)
    except Exception as exc:
        out["notes"] = out["notes"] + [f"search_{type(exc).__name__}"]
        return finish("SEARCH_FAILED", "tell_search_failed")
    result = _retry_tmdb_spelling(result, payload, show, out)

    cands = {c["id"]: c for c in result.get("candidates") or []}
    picks = result.get("picks") or []
    pack = result.get("pack")
    out.update(picks=[{"ep": p["ep"], "id": p["id"], "size": cands[p["id"]].get("size"),
                       "res": cands[p["id"]].get("res"), "why": p["why"]} for p in picks],
               total_size=_total(picks, cands), missing=result.get("missing") or [],
               pack=({"id": pack["id"], "size": pack["size"], "covers": pack["covers"]} if pack else None),
               truncated=bool(result.get("truncated")))
    extras = [{"ep": x["ep"], "id": x["id"], "size": cands[x["id"]].get("size"), "res": cands[x["id"]].get("res")}
              for x in result.get("extras") or [] if x.get("id") in cands and x["ep"] > max(known or [0])]
    if extras:
        out["extras"] = extras
    if result.get("targeted"):
        t = result["targeted"]
        out["targeted_search"] = {"episodes": t.get("episodes"), "found": t.get("found"),
                                  "queries": len(t.get("queries") or [])}
    if picks:
        out["quality"] = _quality(picks, cands, out["missing"], extras, result.get("season_group"),
                                  hebrew_original=season_sources.has_hebrew(show.get("original_name")))
    if result.get("empty_spellings"):
        out["notes"] = out["notes"] + ["hebrew_spelling_without_results:" + ", ".join(result["empty_spellings"][:3])]
    if result.get("outside_list"):
        out["notes"] = out["notes"] + [f"results_numbered_outside_list:{result['outside_list'][:10]}"]
    if episodes is None:
        out["observed"] = result.get("observed") or []
        out["known_episodes"] = known or []
        status, action = ("UNKNOWN_EPISODE_LIST", "ask_episode_count") if picks else ("NOT_FOUND", "tell_not_found")
    elif not picks and not pack:
        status, action = "NOT_FOUND", "tell_not_found"
    elif out["missing"]:
        status, action = "PARTIAL", "ask_about_missing"
    else:
        status, action = ("COMPLETE_WITH_EXTRAS" if extras else "COMPLETE"), "confirm_then_queue"
        out["complete"] = True
    finish(status, action)
    if extras:
        out["instruction"] += " " + EXTRAS_NOTE.format(eps=_ep_ranges([x["ep"] for x in extras]))
    session_id = os.urandom(9).hex()
    out["search_id"] = session_id
    if picks and all(cands[p["id"]].get("likely_sd") or cands[p["id"]].get("tier") == "low" for p in picks) \
            and not search_english:
        out["notes"] = out["notes"] + ["all_picks_low_hebrew_only"]   # English only if the user asks (Ben's rule)
    _save(session_id, key, {"created": int(time.time()), "output": out, "candidates": cands,
                            "picks": {str(p["ep"]): p["id"] for p in picks},
                            "have": sorted(have), "queued": {},
                            "args": {"title": title, "season": season, "title_en": title_en, "tmdb_id": tmdb_id,
                                     "tvmaze_id": tvmaze_id, "year": year, "skip_in_jellyfin": skip_in_jellyfin,
                                     "force_scan": force_scan, "search_english": search_english}})
    return out


def _load_any(session_id):
    """A season session regardless of its TTL (approved queues / cancel / status outlive the 15 min search)."""
    row = connection.execute("SELECT data FROM season_sessions WHERE id=?", (session_id,)).fetchone()
    return json.loads(row[0]) if row else None


def _store(session_id, data):
    with approval_lock:
        connection.execute("UPDATE season_sessions SET data=? WHERE id=?", (json.dumps(data), session_id))
        connection.commit()


def queue_season_candidates(*_args, **_kwargs):
    """0015: REPLACED. Hermes cannot queue: season_propose_queue creates the card and only a button tap queues.
    Kept as a refusing shim for an old MCP client / allowlist (the apply script removes it from the allowlist)."""
    raise ValueError(season_texts.REPLACED_TOOL)


QUEUE_POLL_SECONDS = 5.0
# Hermes follows a background approval for 30 min; finish a little earlier so the card always gets the result.
QUEUE_FOLLOW_SECONDS = 28 * 60


def _execute_queue(payload, approval_id):
    """season_queue approval handler (background): runs ONLY after a button approve, with the FROZEN files of the
    card. Every audit row is created first (status / cancel see them as waiting), then the files are delivered one
    by one, per result message from the page now on screen backwards (one ⬅️ step per page change in
    telegram-browser). Idempotent per search: a file already queued is never delivered twice."""
    search_id = payload.get("search_id")
    files = payload.get("files") or []
    if not files:
        raise ValueError("nothing to queue")
    card = payload.get("card") or {}

    def order(f):
        return (f.get("message_id") or 0, -(f.get("page") or 0), (f.get("episodes") or [0])[0])

    def work():
        rows, failed = [], []
        try:
            with _queue_lock:
                data = _load_any(search_id) or {"queued": {}}
                if data.get("held"):
                    data["held"] = False          # a new approval resumes this search
                for f in sorted(files, key=order):
                    if f["id"] in data.get("queued", {}):
                        continue
                    extra = {"season_search_id": search_id, "episodes": f.get("episodes") or [],
                             "season_approval_id": approval_id}
                    try:
                        audit_id, body = searchgram.create_delivery(
                            query=f.get("query") or "", title=f.get("title"), size=f.get("size"),
                            message_id=f["message_id"], callback_data=f["callback_data"],
                            page_callback=f.get("page_callback"), page=f.get("page"), extra=extra)
                    except Exception as exc:  # noqa: BLE001 - reported in the result text
                        failed.append({"id": f["id"], "episodes": f.get("episodes"), "error": str(exc)[:200]})
                        continue
                    data.setdefault("queued", {})[f["id"]] = audit_id
                    rows.append((f, audit_id, body, extra))
                if _load_any(search_id) is not None:
                    _store(search_id, data)
            for f, audit_id, body, extra in rows:
                outcome = searchgram.run_delivery(audit_id, body, extra)
                if outcome == "failed":
                    failed.append({"id": f["id"], "episodes": f.get("episodes")})
            delivered = sum(1 for _f, a, _b, _e in rows if (searchgram._audit_rows([a]).get(a) or ({}, ""))[1]
                            == "executed")
            total = len(files)
            failed_eps = sorted({e for x in failed for e in x.get("episodes") or []})
            approvals.finish_background(approval_id, delivered > 0 or not failed,
                                        season_texts.queued_text(card, delivered, total, failed_eps))
        except Exception as exc:  # noqa: BLE001
            approvals.finish_background(approval_id, False, f"queue failed: {exc}"[:300])

    threading.Thread(target=work, daemon=True).start()
    return {"files": len(files)}


def _execute_cancel(payload, _approval_id=None):
    """season_cancel approved from a non-Telegram surface (web button): cancel what has not started."""
    return season_card.execute_cancel(payload["search_id"], payload.get("episodes"))


def register_actions():
    approvals.register_action("season_queue", _execute_queue, background=True)
    approvals.register_action("season_cancel", _execute_cancel)
    approvals.register_controls("season_queue", season_card.queue_controls)
    approvals.register_controls("season_cancel", season_card.cancel_controls)
    searchgram.HOLD_CHECK = season_card.is_held


def _delivery_state(status, detail, job, held=False):
    if status == "cancelled":
        return "cancelled"
    if status == "failed":
        return "failed"
    if status == "processing":
        return "in_delivery" if detail.get("delivery_started") else ("held" if held else "waiting")
    return {"QUEUED": "queued", "DOWNLOADING": "downloading", "PROCESSING": "processing", "AVAILABLE": "available",
            "FAILED": "failed", "RETRY_WAIT": "retry_wait", "CANCELLED": "cancelled"}.get(job, "unknown")


def season_status(search_id):
    """0015 batch status: every delivery of one season search in ONE call (Command Center audit state + the
    telegram-downloader job), with per-state counts and a ready Hebrew line. Read-only."""
    data = _load_any(search_id) if isinstance(search_id, str) and search_id else None
    if data is None:
        raise ValueError("unknown season search")
    queued = dict(data.get("queued", {}))
    for cid, audit_id in (data.get("cancelled") or {}).items():
        queued.setdefault(cid, audit_id)          # cancelled and not re-queued: still reported (as cancelled)
    ids = list(queued.values())
    jobs = searchgram.downloader_jobs(ids) if ids else {}
    rows = searchgram._audit_rows(ids)
    cands = data.get("candidates", {})
    items, counts = [], collections.Counter()
    for cid, audit_id in queued.items():
        row = rows.get(audit_id)
        detail, status = row if row else ({}, None)
        state = _delivery_state(status, detail, jobs.get(audit_id), bool(data.get("held")))
        counts[state] += 1
        items.append({"id": cid, "episodes": (cands.get(cid) or {}).get("episodes") or detail.get("episodes"),
                      "size": (cands.get(cid) or {}).get("size"), "state": state,
                      "error": detail.get("delivery_error")})
    items.sort(key=lambda i: (i["episodes"] or [10**6])[0])
    done = counts["available"] + counts["failed"] + counts["cancelled"]
    return {"search_id": search_id, "total": len(items), "counts": dict(counts), "items": items,
            "held": bool(data.get("held")),
            "all_done": bool(items) and done == len(items),
            "line_he": season_texts.status_line(counts, len(items))}


def season_candidates(search_id, episode=None, episodes=None):
    """Alternatives per episode. 0015 batch: no episode = every episode (top 3 each) in ONE call."""
    data = _load(search_id)
    if episode is not None:
        wanted = [_validate_int("episode", episode, 0, 999, optional=False)]
    elif episodes is not None:
        if not isinstance(episodes, list) or not all(isinstance(e, int) and not isinstance(e, bool) for e in episodes):
            raise ValueError("episodes must be a list of episode numbers")
        wanted = list(dict.fromkeys(episodes))
    else:
        wanted = sorted({e for c in data["candidates"].values() for e in (c.get("episodes") or [])
                         if c.get("kind") != "pack"})
    limit = 8 if len(wanted) == 1 else 3

    def rows_for(ep):
        pick = data["picks"].get(str(ep))
        rows = [c for c in data["candidates"].values() if ep in (c.get("episodes") or [])]
        rows.sort(key=lambda c: (c["id"] != pick, c.get("tier") or "z", c.get("size_mb") or 1e12))
        return pick, [{"id": c["id"], "title": c["title"], "size": c.get("size"), "res": c.get("res"),
                       "tier": c.get("tier"), "kind": c.get("kind"), "heb": c.get("heb")} for c in rows[:limit]]

    if episode is not None:
        pick, rows = rows_for(wanted[0])
        return {"search_id": search_id, "episode": wanted[0], "pick": pick, "candidates": rows}
    out = []
    for ep in wanted:
        pick, rows = rows_for(ep)
        out.append({"episode": ep, "pick": pick, "candidates": rows})
    return {"search_id": search_id, "episodes": out}


def register_routes(router):
    router.post("/v1/media/find-season", lambda p, _q: find_season(
        p.get("title"), p.get("season"), p.get("title_en"), p.get("tmdb_id"), p.get("tvmaze_id"), p.get("year"),
        p.get("skip_in_jellyfin", True), p.get("refresh", False), p.get("force_scan", False),
        p.get("search_english", False)))
    router.post("/v1/media/queue-season", lambda p, _q: queue_season_candidates(**p))      # refusing shim
    router.post("/v1/media/season-propose", lambda p, _q: season_card.propose(
        p.get("search_id"), p.get("preset"), p.get("res"), p.get("episodes"), p.get("overrides"),
        p.get("include_extras"), p.get("allow_pack", False)))
    router.post("/v1/media/season-manifest", lambda p, _q: season_card.manifest(
        p.get("search_id"), p.get("episodes"), p.get("view") or "groups"))
    router.post("/v1/media/season-candidates", lambda p, _q: season_candidates(
        p.get("search_id"), p.get("episode"), p.get("episodes")))
    router.post("/v1/media/season-status", lambda p, _q: season_status(p.get("search_id")))
    router.post("/v1/media/season-hold", lambda p, _q: season_card.hold(p.get("search_id")))
    router.post("/v1/media/season-cancel", lambda p, _q: season_card.season_cancel(
        p.get("search_id"), p.get("scope") or "not_started", p.get("episodes"), p.get("dry_run", True)))
    router.post("/v1/media/season-card", lambda p, _q: season_card.handle_callback(
        p.get("search_id"), p.get("v"), p.get("op"), p.get("a"), p.get("b"), str(p.get("actor") or ""),
        p.get("via") if p.get("via") in ("button", "web") else "button"))
