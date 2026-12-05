"""0015 season UX (hidur/season-flow-ux/SPEC.md): drafts + presets, the season card (an approval rendered by
Command Center), the one-call file manifest, the deterministic ``sq:`` callbacks (no LLM), hold and cancel.

Hard rule (Ben): nothing is queued unless the user taps ⬇️ on a ``season_queue`` card. Hermes can only PROPOSE
(season_propose_queue); the approval handler (season._execute_queue) runs the frozen candidate_ids. Wording lives
in season_texts. The callback data is ``sq:<search_id18>:<v>:<op>[:<a>[:<b>]]`` (ASCII, ≤ 64 bytes).
"""
import collections
import re
import time

from . import searchgram, season_texts as T

_HEB = re.compile(r"[\u0590-\u05FF]")
# Command Center-side fallback for sessions created before telegram-browser sent heb_source.
_MARKER = re.compile(r"(?:^|[\s_.\-])ת\.?מ(?:$|[\s_.\-])|מתורגם|תרגום|כתוביות|hebsub|heb-?sub|hebrew|"
                     r"(?<![a-z])heb(?![a-z])", re.I)
PRESETS = ("s", "720", "1080", "g", "m")
CARDABLE = {"COMPLETE", "COMPLETE_WITH_EXTRAS", "PARTIAL", "UNKNOWN_EPISODE_LIST"}
GRID_PAGE = 24
GRID_ROW = 6
MAX_EP_CANDS = 6
OPS = {"o", "r", "e", "p", "b", "f", "x", "R", "C", "H", "K", "S", "Q"}
DRAFT_OPS = {"o", "r", "e", "p", "b", "f", "x"}          # carry the draft version; stale v -> toast only
_SID = re.compile(r"[0-9a-f]{18}")


def _ap():
    """The approvals module season.py uses (one registry for production and tests)."""
    return _season().approvals


def _season():
    from . import season                                   # season imports this module lazily too
    return season


def _mb(c):
    try:
        return float((c or {}).get("size_mb") or 0)
    except (TypeError, ValueError):
        return 0.0


def _num(cid):
    try:
        return int(str(cid).lstrip("c"))
    except ValueError:
        return 10 ** 9


def heb_src(c):
    src = (c or {}).get("heb_source")
    if src in ("marker", "name", "none"):
        return src
    title = str((c or {}).get("title") or "")
    if _MARKER.search(title):
        return "marker"
    if _HEB.search(title):
        return "name"
    return "marker" if (c or {}).get("heb") else "none"


def sq(sid, v, op, a=None, b=None):
    data = f"sq:{sid}:{int(v)}:{op}" + (f":{a}" if a is not None else "") + (f":{b}" if b is not None else "")
    if len(data.encode("ascii")) > 64:
        raise ValueError("callback data too long")
    return data


def _btn(label, data):
    return {"label": label, "data": data}


# --------------------------------------------------------------------------- selection
def ep_cands(data, ep, pick=None):
    """Distinct (title, size) files covering ``ep`` (packs excluded); the pick first, then by size."""
    seen, out = set(), []
    rows = [c for c in data["candidates"].values() if c.get("kind") != "pack" and ep in (c.get("episodes") or [])]
    rows.sort(key=lambda c: (c["id"] != pick, _num(c["id"])))
    for c in rows:
        key = (str(c.get("title") or ""), round(_mb(c)))
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    head, rest = out[:1] if out and out[0]["id"] == pick else [], out[1:] if out and out[0]["id"] == pick else out
    return head + sorted(rest, key=lambda c: (-(c.get("res") or 0), _mb(c)))


def majority_group(data):
    cover = collections.Counter()
    for c in data["candidates"].values():
        if c.get("group") and c.get("kind") != "pack":
            for e in c.get("episodes") or []:
                cover[(c["group"], e)] = 1
    per_group = collections.Counter(g for g, _e in cover)
    if not per_group:
        return None
    group, n = per_group.most_common(1)[0]
    return group if n >= 2 else None


def preset_selection(data, preset):
    picks = data["picks"]
    sel = dict(picks)
    if preset == "s":
        return sel
    cands = data["candidates"]
    group = majority_group(data) if preset == "g" else None
    if preset == "g" and not group:
        return sel
    for ep_s, pid in picks.items():
        opts = ep_cands(data, int(ep_s), pid)
        if preset in ("720", "1080"):
            ok = [c for c in opts if (c.get("res") or 0) >= int(preset) and c.get("kind") == "episode"]
        elif preset == "g":
            ok = [c for c in opts if c.get("group") == group]
        else:  # "m": explicit ת.מ marker
            if heb_src(cands.get(pid)) == "marker":
                continue
            ok = [c for c in opts if heb_src(c) == "marker"]
        if ok:
            sel[ep_s] = min(ok, key=_mb)["id"]
    return sel


def files_of(data, sel, extras=False):
    ids = []
    for ep in sorted(sel, key=int):
        if sel[ep] not in ids:
            ids.append(sel[ep])
    if extras:
        for x in (data["output"].get("extras") or []):
            if x.get("id") in data["candidates"] and x["id"] not in ids:
                ids.append(x["id"])
    return ids


def total_mb(data, ids):
    return round(sum(_mb(data["candidates"].get(i)) for i in dict.fromkeys(ids)), 1)


def available_presets(data):
    """[(keys, selection, total_mb)]: presets that change the selection; identical ones merged (spec §3.1)."""
    out = []
    for p in PRESETS:
        sel = preset_selection(data, p)
        if p != "s" and sel == data["picks"]:
            continue
        same = next((o for o in out if o[1] == sel), None)
        if same:
            same[0].append(p)
        else:
            out.append([[p], sel, total_mb(data, files_of(data, sel))])
    return out


def best_alternative(data, sel):
    for res in (1080, 720):
        alt = preset_selection(data, str(res))
        changed = sorted(int(e) for e in alt if alt[e] != sel.get(e))
        if not changed or alt == sel:
            continue
        new = [data["candidates"][alt[str(e)]] for e in changed]
        groups = {c.get("group") for c in new}
        return {"res": res, "eps": changed, "marker": all(heb_src(c) == "marker" for c in new),
                "group": next(iter(groups)) if len(groups) == 1 and None not in groups else None,
                "total_mb": total_mb(data, files_of(data, alt))}
    return None


def card_data(data, sel, ids, *, extras=False, preset="s"):
    out, cands = data["output"], data["candidates"]
    eps_sel = sorted(int(e) for e in sel)
    chosen = {e: cands[sel[str(e)]] for e in eps_sel}
    mix = collections.Counter(c.get("res") for c in chosen.values())
    known = [r for r in mix if r]
    rates = [c.get("mb_per_min") for c in {c["id"]: c for c in chosen.values()}.values() if c.get("mb_per_min")]
    expected = out.get("episode_count") or (len(data["picks"]) + len(out.get("missing") or []))
    extras_eps = [x["ep"] for x in out.get("extras") or []]
    q = out.get("quality") or {}
    card = {
        "show": (out.get("show") or {}).get("name"), "show_en": (data.get("args") or {}).get("title_en"),
        "season": out.get("season"), "episodes_selected": len(eps_sel), "episodes_expected": expected,
        "total_mb": total_mb(data, ids), "res_mix": [[r, n] for r, n in mix.items()],
        "unmarked_eps": [e for e, c in chosen.items() if not c.get("res")] if known else [],
        "heb_unknown_eps": [e for e, c in chosen.items() if heb_src(c) == "none"],
        "hebrew_original": bool(q.get("hebrew_original")),
        "likely_sd": bool(eps_sel) and all(c.get("likely_sd") for c in chosen.values()),
        "mb_per_min": round(sum(rates) / len(rates)) if rates else None,
        "searched_english": out.get("search_language") == "he+en",
        "missing": list(out.get("missing") or []), "extras": extras_eps, "include_extras": bool(extras),
        "pack_mb": _mb(cands.get((out.get("pack") or {}).get("id"))) if out.get("pack") else None,
        "preset": preset,
    }
    if extras_eps and out.get("episode_source"):
        card["numbering_note"] = {"tmdb": expected, "files_max": max(extras_eps)}
    if preset in ("s", "custom", "m", "g"):
        alt = best_alternative(data, sel)
        if alt and abs(alt["total_mb"] - card["total_mb"]) > 1:
            card["alternative"] = alt
    return card


def _file_entry(c):
    return {"id": c["id"], "episodes": c.get("episodes") or [], "title": c.get("title"), "size": c.get("size"),
            "size_mb": c.get("size_mb"), "res": c.get("res"), "kind": c.get("kind"), "query": c.get("query") or "",
            "message_id": c.get("message_id"), "callback_data": c.get("callback_data"),
            "page_callback": c.get("page_callback"), "page": c.get("page")}


# --------------------------------------------------------------------------- propose (the only MCP entry)
def _validate_eps(name, value):
    if not isinstance(value, list) or not value or not all(isinstance(e, int) and not isinstance(e, bool)
                                                           for e in value):
        raise ValueError(f"{name} must be a non-empty list of episode numbers")
    return list(dict.fromkeys(value))


def propose(search_id, preset=None, res=None, episodes=None, overrides=None, include_extras=None, allow_pack=False,
            *, data=None, from_draft=False, draft_override=None):
    """Create (or return) the pending season_queue card. Never queues anything."""
    S = _season()
    data = data if data is not None else S._load(search_id)
    out = data["output"]
    if out.get("status") not in CARDABLE:
        raise ValueError(f"nothing to queue for this search (status {out.get('status')})")
    for name, value in (("allow_pack", allow_pack),):
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be true or false")
    if include_extras is not None and not isinstance(include_extras, bool):
        raise ValueError("include_extras must be true or false")
    draft = dict(data.get("draft") or {"v": 0, "preset": "s", "extras": False})
    if draft_override:
        draft.update(draft_override)
    cands = data["candidates"]
    if from_draft:
        sel, used, extras = dict(draft.get("sel") or data["picks"]), draft.get("preset", "s"), draft.get("extras")
    else:
        if res is not None:
            if res not in (720, 1080):
                raise ValueError("res must be 720 or 1080")
            preset = preset or str(res)
        if preset is not None:
            preset = str(preset)
            if preset not in PRESETS:
                raise ValueError(f"preset must be one of {list(PRESETS)}")
            sel, used = preset_selection(data, preset), preset
        elif draft.get("sel"):
            sel, used = dict(draft["sel"]), draft.get("preset", "s")
        else:
            sel, used = dict(data["picks"]), "s"
        if overrides:
            if not isinstance(overrides, dict):
                raise ValueError("overrides must be an object {episode: candidate_id}")
            for ep_s, cid in overrides.items():
                try:
                    ep = int(ep_s)
                except (TypeError, ValueError):
                    raise ValueError(f"bad episode in overrides: {ep_s!r}") from None
                c = cands.get(cid) if isinstance(cid, str) else None
                if c is None:
                    raise ValueError(f"unknown candidate id for this search: {cid!r} (see media_season_manifest)")
                if ep not in (c.get("episodes") or []) or c.get("kind") == "pack":
                    raise ValueError(f"{cid} is not a file of episode {ep}")
                sel[str(ep)] = cid
            used = "custom"
        if episodes is not None:
            episodes = _validate_eps("episodes", episodes)
            missing = [e for e in episodes if str(e) not in sel]
            if missing:
                raise ValueError(f"no file for episodes {missing}; see the find result's missing list")
            sel = {str(e): sel[str(e)] for e in episodes}
        extras = draft.get("extras", False) if include_extras is None else include_extras
    if allow_pack:
        pack = out.get("pack")
        if not pack or pack.get("id") not in cands:
            raise ValueError("this search found no season pack")
        ids = [pack["id"]]
        sel = {str(e): pack["id"] for e in (cands[pack["id"]].get("episodes") or []) if str(e) in data["picks"]}
    else:
        ids = files_of(data, sel, extras)
    queued = data.get("queued") or {}
    ids_new = [i for i in ids if i not in queued]
    if not ids_new:
        return {"status": "no_change", "text": "כל הקבצים שנבחרו כבר בתור.", "already_queued": len(ids)}
    sel = {e: c for e, c in sel.items() if c in ids_new}
    pending = draft.get("approval_id")
    _payload, pending_status = _ap().payload_of(pending) if pending else (None, None)
    if pending_status == "pending" and draft.get("ids") == ids_new and draft.get("extras") == extras:
        view = _ap().get(pending)
        return _propose_result(pending, view, draft, sel, ids_new, used, superseded=None)
    superseded = pending if pending_status == "pending" and _ap().supersede(pending) else None
    card = card_data(data, sel, ids_new, extras=extras, preset=used)
    if superseded and draft.get("total_mb") and abs(draft["total_mb"] - card["total_mb"]) > 1:
        card["prev_total_mb"] = draft["total_mb"]
    card["updated"] = bool(superseded)
    v = int(draft.get("v", 0)) + 1
    files = [_file_entry(cands[i]) for i in ids_new]
    eps = sorted({e for f in files for e in f["episodes"]})
    payload = {"search_id": search_id, "v": v, "candidate_ids": ids_new, "episodes": eps,
               "total_mb": card["total_mb"], "label_he": T.PRESET_LABEL.get(used, "בחירה ידנית"),
               "button_only": True, "show": card["show"], "season": card["season"], "files": files, "card": card}
    aid = _ap().create("season_queue", payload)
    draft.update(v=v, sel=sel, preset=used, extras=bool(extras), approval_id=aid, ids=ids_new,
                 total_mb=card["total_mb"])
    data["draft"] = draft
    data["touched"] = int(time.time())
    S._store(search_id, data)
    return _propose_result(aid, _ap().get(aid), draft, sel, ids_new, used, superseded=superseded)


def _propose_result(aid, view, draft, sel, ids, used, superseded):
    return {"status": "pending_approval", "approval_id": aid, "card_he": view.get("summary"),
            "total": T.size(draft.get("total_mb")),
            "selection": {"preset": used, "candidate_ids": ids, "episodes": sorted(int(e) for e in sel)},
            "supersedes": superseded, "v": draft.get("v"),
            "instruction": T.PROPOSE_INSTRUCTION.format(approval_id=aid)}


# --------------------------------------------------------------------------- approval controls (view)
def queue_controls(p, ident, status):
    card, sid, v = p.get("card") or {}, p.get("search_id"), p.get("v", 0)
    keyboard = [[_btn(T.approve_label(card), f"cc:a:{ident}")],
                [_btn(T.ALT_LABEL, sq(sid, v, "o")), _btn(T.DENY_LABEL, f"cc:d:{ident}")]]
    if card.get("extras"):
        label = T.EXTRAS_OFF_LABEL if card.get("include_extras") else T.EXTRAS_LABEL
        keyboard.append([_btn(label.format(eps=T.ranges(card["extras"])), sq(sid, v, "x"))])
    keyboard.append([_btn(T.FILES_LABEL, sq(sid, v, "f", 0))])
    after = [[_btn(T.CANCEL_DL_LABEL, sq(sid, v, "C")), _btn(T.STATUS_LABEL, sq(sid, v, "S"))]]
    return {"button_only": True, "keyboard": keyboard, "search_id": sid, "v": v,
            "keyboards": {"running": after, "executed": after, "failed": [[_btn(T.STATUS_LABEL, sq(sid, v, "S"))]],
                          "expired": [[_btn(T.RESEARCH_LABEL, sq(sid, v, "R"))]]},
            "display": {"running": T.running_text(card), "denied": T.DENIED_TEXT, "expired": T.EXPIRED_TEXT,
                        "superseded": T.SUPERSEDED_TEXT},
            "toasts": {"expired": T.EXPIRED_TOAST, "superseded": T.STALE_TOAST},
            "footer": T.footer(ident[:4])}


def cancel_controls(p, ident, status):
    sid, v = p.get("search_id"), p.get("v", 0)
    keyboard = []
    if p.get("not_started"):
        keyboard.append([_btn(T.CANCEL_NOT_STARTED_LABEL.format(n=p["not_started"]), sq(sid, v, "K", "n"))])
    keyboard.append([_btn(T.CONTINUE_LABEL, sq(sid, v, "H")), _btn(T.STATUS_LABEL, sq(sid, v, "S"))])
    still = [[_btn(T.CONTINUE_LABEL, sq(sid, v, "H")), _btn(T.STATUS_LABEL, sq(sid, v, "S"))]]
    return {"button_only": True, "keyboard": keyboard, "search_id": sid, "v": v,
            "keyboards": {"expired": still},
            "display": {"denied": T.RESUMED_TEXT,
                        "expired": "⌛ פג תוקף — לא בוטל כלום (השליחות עדיין עצורות; ↩️ המשך להמשיך)"},
            "toasts": {"expired": "פג תוקף — ההורדות עדיין עצורות"},
            "footer": T.footer(ident[:4])}


# --------------------------------------------------------------------------- manifest (§5)
def _size_range(sizes):
    lo, hi = min(sizes), max(sizes)
    if T.size(lo) == T.size(hi):
        return T.size(lo)
    a, b = T.size(lo), T.size(hi)
    if a.split(" ")[1] == b.split(" ")[1]:
        return f"{a.split(' ')[0]}–{b}"
    return f"{a}–{b}"


def manifest(search_id, episodes=None, view="groups"):
    S = _season()
    data = S._load_any(search_id) if isinstance(search_id, str) and search_id else None
    if data is None:
        raise ValueError("unknown season search; call media_find_season again")
    if view not in ("groups", "episodes"):
        raise ValueError("view must be groups or episodes")
    if episodes is not None:
        episodes = _validate_eps("episodes", episodes)
    out, cands = data["output"], data["candidates"]
    draft = data.get("draft") or {}
    sel = draft.get("sel") or data["picks"]
    groups, seen, dup = {}, set(), 0
    for c in sorted(cands.values(), key=lambda c: _num(c["id"])):
        if c.get("kind") == "pack":
            continue
        key2 = (str(c.get("title") or ""), round(_mb(c)))
        if key2 in seen:
            dup += 1
            continue
        seen.add(key2)
        eps_c = [e for e in c.get("episodes") or [] if episodes is None or e in episodes]
        if not eps_c:
            continue
        key = (c.get("group"), c.get("res"), heb_src(c), c.get("kind"))
        g = groups.setdefault(key, {"eps": set(), "sizes": [], "picked": set()})
        g["eps"].update(eps_c)
        if _mb(c):
            g["sizes"].append(_mb(c))
        g["picked"].update(e for e in eps_c if sel.get(str(e)) == c["id"])
    rows = []
    for (group, res, heb, kind), g in groups.items():
        label = " · ".join(x for x in (f"{res}p" if res else (None if group else "לא מסומן"), group) if x)
        row = {"eps": T.ranges(g["eps"]), "label": label, "res": res, "heb": heb,
               "size": _size_range(g["sizes"]) if g["sizes"] else "?", "picked": g["picked"] == g["eps"]}
        if g["picked"] and g["picked"] != g["eps"]:
            row["picked_eps"] = T.ranges(g["picked"])
        if kind == "multi":
            row["multi"] = True
        rows.append((-(len(g["picked"])), -len(g["eps"]), row))
    rows.sort(key=lambda r: (r[0], r[1]))
    result = {"search_id": search_id, "v": draft.get("v", 0), "status": out.get("status"),
              "show": {"name": (out.get("show") or {}).get("name"), "season": out.get("season"),
                       "expected": out.get("episode_count")},
              "selection": {"preset": draft.get("preset", "s"),
                            "total": T.size(total_mb(data, files_of(data, sel)))},
              "groups": [r[2] for r in rows[:8]], "duplicates_hidden": dup,
              "extras": [x["ep"] for x in out.get("extras") or []],
              "pack": ({"size": (out.get("pack") or {}).get("size")} if out.get("pack") else None),
              "missing": out.get("missing") or []}
    if len(rows) > 8:
        result["more_groups"] = len(rows) - 8
    if view == "episodes" or episodes is not None:
        wanted = episodes or sorted(int(e) for e in data["picks"])
        lst = []
        for ep in wanted:
            pick = sel.get(str(ep))
            alts = [c for c in ep_cands(data, ep, pick) if c["id"] != pick][:5]
            row = {"ep": ep, "pick": pick,
                   "alts": [[c["id"], c.get("res"), T.size(_mb(c)), heb_src(c), c.get("group")] for c in alts]}
            if view == "episodes" and len(wanted) <= 6:
                row["title"] = (cands.get(pick) or {}).get("title")
            lst.append(row)
        result["episodes"] = lst
    return result


# --------------------------------------------------------------------------- hold / status / cancel (§4)
def is_held(extra):
    sid = (extra or {}).get("season_search_id")
    if not sid:
        return False
    data = _season()._load_any(sid)
    return bool(data and data.get("held"))


def _set_hold(search_id, held):
    S = _season()
    data = S._load_any(search_id)
    if data is None:
        raise ValueError("unknown season search")
    data["held"] = bool(held)
    S._store(search_id, data)
    return data


def hold(search_id):
    """Pause the season's deliveries that have not started (no new SearchGram sends). Instant, reversible, no
    approval. Running/finished downloads are untouched."""
    _set_hold(search_id, True)
    st = _season().season_status(search_id)
    return {"held": True, "text": "⏸️ עצרתי שליחות חדשות. קבצים שכבר בהורדה ממשיכים.", "status": st["line_he"]}


def _buckets(search_id):
    st = _season().season_status(search_id)
    m = {"available": "completed", "processing": "running", "downloading": "running", "in_delivery": "running",
         "retry_wait": "running", "waiting": "not_started", "held": "not_started", "queued": "not_started",
         "failed": "failed", "cancelled": "cancelled"}
    eps = collections.defaultdict(list)
    ids = collections.defaultdict(list)
    for it in st["items"]:
        b = m.get(it["state"], "unknown")
        eps[b] += list(it.get("episodes") or [])
        ids[b].append(it)
    counts = {k: len(v) for k, v in ids.items()}
    return st, counts, eps, ids


def cancel_card(search_id, episodes=None):
    """Hold, then create the season_cancel card (button_only). Nothing is cancelled before a tap."""
    S = _season()
    data = _set_hold(search_id, True)
    if episodes is not None:
        episodes = _validate_eps("episodes", episodes)
    st, counts, eps, ids = _buckets(search_id)
    if episodes is not None:
        counts = {k: sum(1 for it in v if set(it.get("episodes") or []) & set(episodes)) for k, v in ids.items()}
        eps = {k: [e for it in v for e in it.get("episodes") or [] if e in episodes] for k, v in ids.items()}
    card = {"show": (data["output"].get("show") or {}).get("name"), "season": data["output"].get("season")}
    text = T.cancel_card(card, counts, eps, held=True, can_cancel_running=False)
    old = (data.get("cancel") or {}).get("approval_id")
    if old:
        _ap().supersede(old)
    v = int((data.get("draft") or {}).get("v", 0))
    aid = _ap().create("season_cancel", {"search_id": search_id, "v": v, "episodes": episodes,
                                             "not_started": counts.get("not_started", 0), "card_text": text,
                                             "button_only": True})
    data = S._load_any(search_id)
    data["cancel"] = {"approval_id": aid, "episodes": episodes}
    S._store(search_id, data)
    return aid, counts, eps


def execute_cancel(search_id, episodes=None):
    """Cancel what has not started (waiting / held in Command Center, QUEUED in the downloader). Completed files
    are never touched; files already downloading finish (the downloader cancels QUEUED jobs only)."""
    S = _season()
    _st, counts, eps, ids = _buckets(search_id)
    targets = [it for it in ids.get("not_started", [])
               if episodes is None or set(it.get("episodes") or []) & set(episodes)]
    data = S._load_any(search_id)
    audit_of = {cid: a for cid, a in (data.get("queued") or {}).items()}
    by_audit = {a: cid for cid, a in audit_of.items()}
    wanted = [audit_of[it["id"]] for it in targets if it["id"] in audit_of]
    results = searchgram.cancel_deliveries(wanted) if wanted else []
    done = [r for r in results if r["outcome"] in ("cancelled", "cancelled_in_downloader", "already_cancelled")]
    data = S._load_any(search_id)
    cancelled_eps = []
    for r in done:
        cid = by_audit.get(r["audit_id"])
        if cid and cid in data.get("queued", {}):
            data.setdefault("cancelled", {})[cid] = data["queued"].pop(cid)
            cancelled_eps += list((data["candidates"].get(cid) or {}).get("episodes") or [])
    S._store(search_id, data)
    text = T.cancelled_text(len(done), cancelled_eps, counts.get("completed", 0), counts.get("running", 0))
    return {"cancelled": len(done), "episodes": sorted(cancelled_eps), "text": text, "results": results}


def season_cancel(search_id, scope="not_started", episodes=None, dry_run=True):
    """MCP: prepare the cancel card. Executing is button-only (the card's ⏳ button)."""
    if dry_run is not True:
        raise ValueError("cancelling runs only from the card's button: call with dry_run=true and emit the marker")
    if scope not in ("not_started", "remaining", "episodes"):
        raise ValueError("scope must be not_started, remaining or episodes")
    if scope == "episodes" and not episodes:
        raise ValueError("scope=episodes needs episodes=[...]")
    aid, counts, eps = cancel_card(search_id, episodes if scope == "episodes" or episodes else None)
    note = "files already downloading cannot be stopped midway; they finish" if scope == "remaining" else None
    return {"status": "pending_approval", "held": True, "approval_id": aid, "counts": counts,
            "by_episode": {k: sorted(v) for k, v in eps.items()},
            "card_he": _ap().get(aid).get("summary"), "note": note,
            "instruction": ("Deliveries that had not started are paused (held). Reply with at most one short "
                            f"sentence and append [[CC_APPROVAL:{aid}]] on its own line. Only the card's button "
                            "cancels; completed files always stay.")}


# --------------------------------------------------------------------------- sq: callbacks (§3.4)
def _card_response(aid, superseded=None, toast=None):
    view = _ap().get(aid)
    text = f"{view.get('summary')}\n{view.get('footer') or T.footer(aid[:4])}"
    return {"text": text, "keyboard": view.get("keyboard") or [], "attach": aid, "approval": view,
            "superseded": [superseded] if superseded else [], "toast": toast}


def _screen(text, keyboard, toast=None, resolved=None):
    return {"text": text, "keyboard": keyboard, "attach": None, "toast": toast, "resolved": resolved or []}


def _chooser(data, sid):
    draft = data.get("draft") or {"v": 0, "preset": "s"}
    v, sel = draft.get("v", 0), draft.get("sel") or data["picks"]
    rows = []
    current_names = []
    for keys, psel, tot in available_presets(data):
        n_changed = sum(1 for e in psel if psel[e] != data["picks"].get(e))
        labels = [T.PRESET_LABEL[k] for k in keys]
        current = psel == sel
        if current:
            current_names = labels
        hint = f"{n_changed}/{len(psel)}" if n_changed and n_changed < len(psel) else None
        rows.append([_btn(T.preset_button(labels, tot, hint, current), sq(sid, v, "r", keys[0]))])
    rows.append([_btn(T.BY_EP_LABEL, sq(sid, v, "e", 0)), _btn(T.BACK_LABEL, sq(sid, v, "b"))])
    card = card_data(data, sel, files_of(data, sel, draft.get("extras")), extras=draft.get("extras"))
    name = " · ".join(current_names) if current_names else "בחירה ידנית"
    return _screen(T.chooser_text(card, name), rows)


def _grid(data, sid, page):
    draft = data.get("draft") or {"v": 0}
    v, sel = draft.get("v", 0), draft.get("sel") or data["picks"]
    eps = sorted(int(e) for e in data["picks"])
    pages = max(1, -(-len(eps) // GRID_PAGE))
    page = max(0, min(int(page), pages - 1))
    chunk = eps[page * GRID_PAGE:(page + 1) * GRID_PAGE]
    buttons = []
    for ep in chunk:
        pick = sel.get(str(ep))
        opts = ep_cands(data, ep, pick)
        res = (data["candidates"].get(pick) or {}).get("res")
        buttons.append(_btn(T.episode_grid_label(ep, len(opts), res, pick != data["picks"].get(str(ep))),
                            sq(sid, v, "p", ep)))
    rows = [buttons[i:i + GRID_ROW] for i in range(0, len(buttons), GRID_ROW)]
    nav = []
    if page > 0:
        nav.append(_btn("◀", sq(sid, v, "e", page - 1)))
    if page < pages - 1:
        nav.append(_btn("▶", sq(sid, v, "e", page + 1)))
    rows.append(nav + [_btn(T.BACK_LABEL, sq(sid, v, "o"))])
    show = data["output"].get("show") or {}
    return _screen(f"🔢 בחירה לפי פרק · {show.get('name')} עונה {data['output'].get('season')}", rows)


def _ep_list(data, sid, ep):
    draft = data.get("draft") or {"v": 0}
    v, sel = draft.get("v", 0), draft.get("sel") or data["picks"]
    pick = sel.get(str(ep))
    opts = ep_cands(data, ep, pick)[:MAX_EP_CANDS]
    rows = [[_btn(T.candidate_button(c, c["id"] == pick), sq(sid, v, "p", ep, _num(c["id"])))] for c in opts]
    eps = sorted(int(e) for e in data["picks"])
    page = eps.index(ep) // GRID_PAGE if ep in eps else 0
    rows.append([_btn(T.ALL_EPS_LABEL, sq(sid, v, "e", page))])
    return _screen(T.episode_list_text(ep, len(opts)), rows)


def _files(data, sid, page):
    draft = data.get("draft") or {"v": 0}
    m = manifest(sid)
    card = {"show": m["show"]["name"], "season": m["show"]["season"]}
    v = draft.get("v", 0)
    return _screen(T.files_text(card, m["groups"], m["duplicates_hidden"], first=not draft.get("legend_seen")),
                   [[_btn(T.BY_EP_LABEL, sq(sid, v, "e", 0)), _btn(T.BACK_CARD_LABEL, sq(sid, v, "b"))]])


def _status_screen(sid):
    st, _counts, _eps, ids = _buckets(sid)
    data = _season()._load_any(sid)
    card = {"show": (data["output"].get("show") or {}).get("name"), "season": data["output"].get("season")}
    by_state = collections.defaultdict(list)
    for it in st["items"]:
        by_state[it["state"]] += list(it.get("episodes") or [])
    v = int((data.get("draft") or {}).get("v", 0))
    kb = [[_btn(T.CANCEL_DL_LABEL, sq(sid, v, "C")), _btn("🔄 רענן", sq(sid, v, "S"))]]
    if data.get("held"):
        kb.insert(0, [_btn(T.CONTINUE_LABEL, sq(sid, v, "H"))])
    return _screen(T.status_screen(card, st["counts"], st["total"], by_state), kb)


def _bump(data, sid, **changes):
    draft = dict(data.get("draft") or {"v": 0, "preset": "s", "extras": False})
    draft.update(changes)
    draft["v"] = int(draft.get("v", 0)) + 1
    data["draft"] = draft
    data["touched"] = int(time.time())
    _season()._store(sid, data)
    return data


def handle_callback(search_id, v, op, a=None, b=None, actor="", via="button"):
    """POST /v1/media/season-card: one deterministic screen per tap (no LLM). Returns
    {text, keyboard, toast?, attach?, approval?, superseded?, resolved?}."""
    S = _season()
    if not isinstance(search_id, str) or not _SID.fullmatch(search_id):
        raise ValueError("bad search id")
    if op not in OPS:
        raise ValueError("unknown op")
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise ValueError("bad version") from None
    data = S._load_any(search_id)
    if data is None:
        return {"toast": "החיפוש הזה כבר לא קיים — חפש שוב", "text": None}
    draft = data.get("draft") or {"v": 0, "preset": "s", "extras": False}
    if op in DRAFT_OPS:
        if v != int(draft.get("v", 0)):
            return {"toast": T.STALE_TOAST, "text": None}
        if not S._fresh(data):
            return {"toast": T.EXPIRED_TOAST, "text": None}
    if op == "o":
        return _chooser(data, search_id)
    if op == "r":
        if a not in PRESETS or not any(a in keys for keys, _s, _t in available_presets(data)):
            return {"toast": "האפשרות הזו לא זמינה", "text": None}
        data = _bump(data, search_id, sel=preset_selection(data, a), preset=a)
        return _chooser(data, search_id)
    if op == "e":
        return _grid(data, search_id, int(a or 0))
    if op == "p":
        ep = int(a)
        if str(ep) not in data["picks"]:
            return {"toast": "פרק לא ברשימה", "text": None}
        if b is None:
            return _ep_list(data, search_id, ep)
        cid = f"c{int(b)}"
        c = data["candidates"].get(cid)
        if c is None or ep not in (c.get("episodes") or []) or c.get("kind") == "pack":
            return {"toast": "הקובץ הזה לא שייך לפרק", "text": None}
        sel = dict(draft.get("sel") or data["picks"])
        sel[str(ep)] = cid
        data = _bump(data, search_id, sel=sel, preset="custom")
        return _ep_list(data, search_id, ep)
    if op == "f":
        resp = _files(data, search_id, int(a or 0))
        if not draft.get("legend_seen"):        # the legend is shown once; not a draft change (v unchanged)
            data["draft"] = dict(draft, legend_seen=True)
            S._store(search_id, data)
        return resp
    if op in ("b", "x"):
        override = {"extras": not draft.get("extras", False)} if op == "x" else None
        res = propose(search_id, data=data, from_draft=True, draft_override=override)
        if res.get("status") != "pending_approval":
            return _screen(res.get("text") or "", [])
        return _card_response(res["approval_id"], superseded=res.get("supersedes"))
    if op == "R":
        args = dict(data.get("args") or {})
        if not args:
            return {"toast": "לא אפשר לחפש שוב מכאן — בקש מחדש בצ׳אט", "text": None}
        out = S.find_season(**args)
        if out.get("status") in CARDABLE and out.get("search_id"):
            res = propose(out["search_id"])
            return _card_response(res["approval_id"])
        return _screen(T.status_reply(out) or out.get("status"), [])
    if op == "C":
        aid, _counts, _eps = cancel_card(search_id)
        return _card_response(aid)
    if op == "H":
        _set_hold(search_id, False)
        cancel_aid = (data.get("cancel") or {}).get("approval_id")
        resolved = []
        if cancel_aid and _ap().close(cancel_aid, "deny", via=via, actor=actor, text=T.RESUMED_TEXT):
            resolved.append({"approval_id": cancel_aid, "status": "denied"})
        v_now = int(draft.get("v", 0))
        return _screen(T.RESUMED_TEXT, [[_btn(T.CANCEL_DL_LABEL, sq(search_id, v_now, "C")),
                                         _btn(T.STATUS_LABEL, sq(search_id, v_now, "S"))]], resolved=resolved)
    if op == "K":
        cancel = data.get("cancel") or {}
        state = _ap().get(cancel["approval_id"])["status"] if cancel.get("approval_id") else "unknown"
        if state != "pending":                  # an old ⏳ tap: the cancel card was resolved or expired
            return {"toast": {"executed": "כבר בוטל", "denied": "ההורדה ממשיכה — הכרטיס סגור",
                              "expired": "פג תוקף — פתח ⏹️ ביטול מחדש"}.get(state, T.STALE_TOAST), "text": None}
        res = execute_cancel(search_id, cancel.get("episodes"))
        resolved = []
        if cancel.get("approval_id") and _ap().close(cancel["approval_id"], "approve", via=via, actor=actor,
                                                         text=res["text"]):
            resolved.append({"approval_id": cancel["approval_id"], "status": "executed"})
        v_now = int(draft.get("v", 0))
        kb = [[_btn(T.STATUS_LABEL, sq(search_id, v_now, "S"))]]
        if res["episodes"]:
            kb.insert(0, [_btn(T.REQUEUE_LABEL.format(eps=T.ranges(res["episodes"])), sq(search_id, v_now, "Q"))])
        return _screen(res["text"], kb, resolved=resolved)
    if op == "S":
        return _status_screen(search_id)
    if op == "Q":
        eps = sorted({e for cid in (data.get("cancelled") or {}) for e in
                      (data["candidates"].get(cid) or {}).get("episodes") or []})
        if not eps:
            return {"toast": "אין פרקים שבוטלו", "text": None}
        sel = draft.get("sel") or data["picks"]
        eps = [e for e in eps if str(e) in sel]
        res = propose(search_id, data=data, episodes=eps)
        if res.get("status") != "pending_approval":
            return _screen(res.get("text") or "", [])
        return _card_response(res["approval_id"], superseded=res.get("supersedes"))
    raise ValueError("unknown op")
