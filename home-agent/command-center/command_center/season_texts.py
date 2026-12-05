"""All Telegram/web-facing wording of the 0015 season flow, in ONE place (UX spec: hidur/season-flow-ux/SPEC.md).

Rules from the spec: cards are plain text (no MarkdownV2), ≤ 700 UTF-16 units, every Latin/mixed token is wrapped
in LRI…PDI (``ltr``), ranges use an en-dash, and "no subs" is never said: a Latin-only name without a marker is
"לא ידוע". Hermes never restates the numbers; the card is rendered here from Command Center data.
"""
import re

LRI, PDI = "\u2066", "\u2069"
_LATIN = re.compile(r"[A-Za-z]")
# A Latin/mixed run: starts and ends with a Latin letter or digit, may contain spaces/dots/()+×/-; must contain
# at least one Latin letter (checked separately). Hebrew text and plain numbers stay outside the isolates.
_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .:+×/()_\-]*[A-Za-z0-9)]|[A-Za-z]")


def ltr(text):
    """Wrap one Latin/mixed token in an LTR isolate (idempotent)."""
    text = str(text)
    if not text or (text.startswith(LRI) and text.endswith(PDI)):
        return text
    return f"{LRI}{text}{PDI}"


def bidi(text):
    """Isolate every Latin run inside ``text`` (already-isolated spans are left alone)."""
    out, pos = [], 0
    for span in re.finditer(f"{LRI}[^{PDI}]*{PDI}", text):
        out.append(_bidi_plain(text[pos:span.start()]))
        out.append(span.group(0))
        pos = span.end()
    out.append(_bidi_plain(text[pos:]))
    return "".join(out)


def _bidi_plain(text):
    return _RUN.sub(lambda m: ltr(m.group(0)) if _LATIN.search(m.group(0)) else m.group(0), text)


def size(mb):
    if not mb:
        return "?"
    mb = float(mb)
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb:.0f} MB"


def ranges(eps):
    eps = sorted({int(e) for e in eps or []})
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


def utf16_len(text):
    return len(text.encode("utf-16-le")) // 2


HEB_TAG = {"marker": "ת.מ", "name": "ע׳", "none": "?"}
LEGEND = "ע׳ = שם בעברית · ת.מ = מסומן תרגום · ? = לא ידוע"
FOOTER = "(קוד {code} · אישור רק בכפתור)"


def footer(code):
    return FOOTER.format(code=ltr(code))


def res_label(res):
    return f"{res}p" if res else "לא מסומן"


# --------------------------------------------------------------------------- the season card (§1.2)
def _title_line(card):
    name = card.get("show") or "עונה"
    head = name if re.search(r"[\u0590-\u05FF]", name) else ltr(name)
    if card.get("show_en") and not re.search(r"[\u0590-\u05FF]", card["show_en"]) and card["show_en"] != name:
        head += f" {ltr('(' + card['show_en'] + ')')}" if re.search(r"[\u0590-\u05FF]", name) else ""
    line = f"📺 {head} · עונה {card.get('season')}"
    return line + (" · עודכן" if card.get("updated") else "")


def quality_text(card):
    """Dominant quality of the selection: never '?×22' (spec §1.2)."""
    raw = card.get("res_mix") or []
    mix = dict(raw.items()) if isinstance(raw, dict) else {(int(r) if r else None): n for r, n in raw}
    n = sum(mix.values()) or 1
    known = {k: v for k, v in mix.items() if k}
    if not known:
        txt = "איכות לא מסומנת" + (f" (~{ltr(format(card['mb_per_min'], 'g') + ' MB')} לדקה)" if card.get("mb_per_min") else "")
    else:
        top, top_n = max(known.items(), key=lambda kv: (kv[1], kv[0]))
        if top_n / n >= 0.8 and len(mix) == 1:
            txt = ltr(f"{top}p")
        else:
            parts = [f"{ltr(str(k) + 'p')}×{v}" for k, v in sorted(known.items(), key=lambda kv: -kv[0])]
            if mix.get(None):
                parts.append(f"לא מסומן×{mix[None]}")
            txt = " + ".join(parts)
            if card.get("unmarked_eps") and len(card["unmarked_eps"]) <= 4:
                txt += f" (פ׳ {ranges(card['unmarked_eps'])}: אין {ltr(str(top) + 'p')})"
    if card.get("likely_sd"):
        txt += " · כנראה SD"
    if card.get("searched_english"):
        txt += " · חיפשתי גם באנגלית"
    return txt


def subs_text(card):
    """Ben's rule: marker or Hebrew name = subs; Latin-only without marker = לא ידוע (never 'אין')."""
    if card.get("hebrew_original"):
        return "דובר עברית"
    unknown = card.get("heb_unknown_eps") or []
    total = card.get("episodes_selected") or 0
    if not unknown:
        return "כתוביות עברית ✓"
    return f"כתוביות עברית {total - len(unknown)}/{total} · פ׳ {ranges(unknown)} לא ידוע"


def card_lines(card):
    """The approval-card body (≤ 6 lines). ``card`` comes from season_card.card_data()."""
    status_emoji = "✅" if not card.get("missing") else "🟡"
    size_txt = ltr(size(card.get("total_mb")))
    if card.get("prev_total_mb") and abs(card["prev_total_mb"] - (card.get("total_mb") or 0)) > 1:
        size_txt += f" (היה {ltr(size(card['prev_total_mb']))})"
    lines = [_title_line(card),
             f"{status_emoji} {card.get('episodes_selected')}/{card.get('episodes_expected')} פרקים · {size_txt}",
             f"🎞️ {quality_text(card)} · 💬 {subs_text(card)}"]
    if card.get("missing"):
        lines.append(f"🕳️ חסרים: {ranges(card['missing'])}")
    extras = []
    if card.get("extras") and not card.get("include_extras"):
        note = card.get("numbering_note")
        if note:      # QA 2026-10-25 Firefly: files 1–14 (DVD order) vs TMDb 11 (broadcast order)
            extras.append(f"קבצים {ranges(card['extras'])} מעבר ל-{note['tmdb']} של {ltr('TMDb')} (לא ייכנסו) · "
                          f"ייתכן סדר {ltr('DVD')}: מספר קובץ ≠ מספר פרק ב-{ltr('TMDb')}")
        else:
            extras.append(f"פרקים {ranges(card['extras'])} מעבר לרשימה הרשמית (לא ייכנסו)")
    if card.get("extras") and card.get("include_extras"):
        extras.append(f"כולל פרקים {ranges(card['extras'])} מעבר לרשימה")
    if card.get("pack_mb") and not card.get("pack_selected"):
        extras.append(f"חבילת עונה {ltr(size(card['pack_mb']))}")
    if extras:
        lines.append("➕ " + " · ".join(extras))
    alt = card.get("alternative")
    if alt:
        tag = " ת.מ" if alt.get("marker") else ""
        grp = f" ({bidi(alt['group'])})" if alt.get("group") else ""
        lines.append(f"💡 יש {ltr(str(alt['res']) + 'p')}{tag} לפרקים {ranges(alt['eps'])}{grp} · סה״כ "
                     f"{ltr(size(alt['total_mb']))}")
    return "\n".join(lines)


def approve_label(card):
    n, total = card.get("episodes_selected"), card.get("episodes_expected")
    s = size(card.get("total_mb"))
    return f"⬇️ הורד את ה-{n} · {s}" if card.get("missing") and n != total else f"⬇️ הורד כמוצע · {s}"


ALT_LABEL = "🔀 בחר חלופות"
DENY_LABEL = "✖️ בטל"
FILES_LABEL = "📄 הצג קבצים"
EXTRAS_LABEL = "➕ הוסף גם {eps}"
EXTRAS_OFF_LABEL = "➖ בלי {eps}"
CANCEL_DL_LABEL = "✖️ בטל הורדה"
STATUS_LABEL = "📊 מצב"
RESEARCH_LABEL = "🔄 חפש שוב"
BACK_CARD_LABEL = "↩️ לכרטיס"
BACK_LABEL = "↩️ חזרה"
BY_EP_LABEL = "🔢 לפי פרק"
ALL_EPS_LABEL = "↩️ לכל הפרקים"

# --------------------------------------------------------------------------- decided / expired states (§2.4)
def running_text(card):
    return f"⏳ מאושר · מכניס להורדה {card.get('episodes_selected')} פרקים ({ltr(size(card.get('total_mb')))})…"


def queued_text(card, delivered, total, failed_eps):
    head = f"✅ נכנסו להורדה {delivered}/{total} · {ltr(size(card.get('total_mb')))}"       # spec §2.4
    if failed_eps or delivered < total:
        head = f"⚠️ נכנסו {delivered}/{total} · {total - delivered} לא הגיעו למוריד" + \
               (f" (פ׳ {ranges(failed_eps)})" if failed_eps else "")
    return head


DENIED_TEXT = "❌ בוטל · לא הורד כלום"
EXPIRED_TEXT = "⌛ פג תוקף — לא הורד כלום"
EXPIRED_TOAST = "פג תוקף — לחץ 🔄 חפש שוב"
SUPERSEDED_TEXT = "🔁 הוחלף בכרטיס חדש ↓"
STALE_TOAST = "הכרטיס הזה ישן — השתמש בחדש ↓"
NUDGE_TEXT = "כדי להוריד לחץ ⬇️ בכרטיס — אישור הורדה רק בכפתור."

# --------------------------------------------------------------------------- chooser (§3.2)
PRESET_LABEL = {"s": "⚡ הכי קטן", "720": "🎞️ 720p איפה שיש", "1080": "🎞️ 1080p איפה שיש",
                "g": "👥 קבוצה אחת", "m": "💬 מסומן ת.מ"}


def chooser_text(card, preset_names):
    return (f"🔀 בחירת גרסה · {card.get('show')} עונה {card.get('season')}\n"
            f"עכשיו: {preset_names} · {ltr(size(card.get('total_mb')))}")


def preset_button(labels, total_mb, n_changed_of, current):
    text = " · ".join(labels) + f" · {size(total_mb)}" + (f" ({n_changed_of})" if n_changed_of else "")
    return ("✓ " if current else "") + text


def episode_list_text(ep, n):
    return f"פרק {ep} · {n} גרסאות"


def candidate_button(c, picked):
    bits = [res_label(c.get("res")), size(c.get("size_mb")), HEB_TAG.get(c.get("heb_source") or "none", "?")]
    if c.get("group"):
        bits.append(str(c["group"]))
    return ("✓ " if picked else "") + " · ".join(bits)


def episode_grid_label(ep, n_alts, res, overridden):
    if overridden:
        return f"{ep}·✓"
    q = "HD" if (res or 0) >= 720 else ("SD" if res else "?")
    return f"{ep}·{q}" if n_alts <= 1 else f"{ep}·{n_alts}"


# --------------------------------------------------------------------------- file list (§5.2)
def files_text(card, groups, duplicates_hidden, first=True):
    lines = [f"📄 קבצים · {card.get('show')} עונה {card.get('season')}"]
    for g in groups[:6]:
        mark = "✓" if g.get("picked") else "  "
        lines.append(f"{mark} פ׳ {g['eps']} · {bidi(g['label'])} · {ltr(g['size'])} · {HEB_TAG.get(g['heb'], '?')}")
    if len(groups) > 6:
        lines.append(f"   ועוד {len(groups) - 6} קבוצות")
    if duplicates_hidden:
        lines.append(f"   {duplicates_hidden} כפולים הוסתרו")
    if first:
        lines.append(LEGEND)
    return "\n".join(lines)


# --------------------------------------------------------------------------- cancel (§4)
def cancel_card(card, counts, eps, held=True, can_cancel_running=False):
    lines = [("⏸️ עצרתי שליחות חדשות · " if held else "✖️ ביטול · ") + f"{card.get('show')} עונה {card.get('season')}"]
    if counts.get("completed"):
        lines.append(f"✔️ הושלמו: {counts['completed']} (פ׳ {ranges(eps['completed'])}) — נשארים בספרייה")
    if counts.get("running"):
        tail = "" if can_cancel_running else " — יסתיימו (אי אפשר לעצור באמצע עדיין)"
        lines.append(f"⬇️ בהורדה עכשיו: {counts['running']} (פ׳ {ranges(eps['running'])}){tail}")
    if counts.get("not_started"):
        lines.append(f"⏳ עוד לא התחילו: {counts['not_started']} (פ׳ {ranges(eps['not_started'])})")
    if counts.get("failed"):
        lines.append(f"⚠️ נכשלו: {counts['failed']} (פ׳ {ranges(eps['failed'])})")
    if counts.get("cancelled"):
        lines.append(f"✖️ בוטלו קודם: {counts['cancelled']} (פ׳ {ranges(eps['cancelled'])})")
    return "\n".join(lines)


CANCEL_NOT_STARTED_LABEL = "⏳ בטל את מה שלא התחיל ({n})"
CONTINUE_LABEL = "↩️ המשך הורדה"
REQUEUE_LABEL = "🔁 הורד בכל זאת את {eps}"
RESUMED_TEXT = "▶️ ממשיך · שליחות חדשות חזרו לפעול"


def cancelled_text(n, eps, completed, running):
    out = f"✖️ בוטלו {n} פרקים" + (f" (פ׳ {ranges(eps)})" if eps else "")
    if completed:
        out += f" · {completed} הושלמו ונשארו"
    if running:
        out += f" · {running} יסתיימו"
    return out


# --------------------------------------------------------------------------- status
STATUS_HE = {"waiting": "ממתין לשליחה", "held": "בהמתנה (עצרתי)", "in_delivery": "בשליחה", "queued": "בתור",
             "downloading": "בהורדה", "available": "הורד", "failed": "נכשל", "cancelled": "בוטל",
             "retry_wait": "ניסיון חוזר", "processing": "בעיבוד", "unknown": "לא ידוע"}
_STATUS_ORDER = ["available", "processing", "downloading", "queued", "in_delivery", "waiting", "held",
                 "retry_wait", "failed", "cancelled", "unknown"]


def status_line(counts, total):
    parts = [f"{STATUS_HE[k]} {counts[k]}" for k in _STATUS_ORDER if counts.get(k)]
    return f"{total} קבצים: " + " · ".join(parts) if parts else "אין הורדות לחיפוש הזה."


def status_screen(card, counts, total, eps_by_state):
    lines = [f"📊 {card.get('show')} עונה {card.get('season')} · {status_line(counts, total)}"]
    for k in _STATUS_ORDER:
        if eps_by_state.get(k) and k != "available":
            lines.append(f"{STATUS_HE[k]}: פ׳ {ranges(eps_by_state[k])}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- statuses without a card (§6)
def status_reply(out):
    """A ready Hebrew reply for find statuses that have no card (Hermes may send it as is)."""
    st = out.get("status")
    show = (out.get("show") or {}).get("name") or ""
    season = out.get("season")
    if st == "NO_SUCH_SEASON":
        avail = out.get("seasons_available") or []
        if avail:
            return (f"🤔 לפי {ltr('TMDb')} ל{show} יש {len(avail)} עונות ({ranges(avail)}) — עונה {season} "
                    f"לא קיימת. לא חיפשתי כלום.")
        return f"🤔 לפי {ltr('TMDb')} עונה {season} של {show} לא קיימת. לא חיפשתי כלום."
    if st == "NEEDS_HEBREW_TITLE":
        en = show or ""
        return f"לא מצאתי שם עברי ל{ltr(en)}. איך קוראים לה בעברית? או שאחפש באנגלית?"
    if st == "ALREADY_HAVE":
        return f"כל עונה {season} כבר בספרייה ✓"
    if st == "SEARCH_FAILED":
        return "החיפוש נכשל, נסה שוב בעוד כמה דקות"
    if st == "NOT_FOUND":
        return f"לא מצאתי קבצים מתאימים לעונה {season}."
    if st == "NOT_AIRED":
        return f"עונה {season} עוד לא שודרה."
    return None


# --------------------------------------------------------------------------- search language (§7)
ENGLISH_TRIGGERS = ("באנגלית", "גם באנגלית", "חפש באנגלית", "תחפש באנגלית", "בשם האנגלי", "in english",
                    "search english", "search in english")


def english_requested(text):
    """True only when the user ASKED to search in English in this request (spec §7). An English title alone
    ("The Mentalist season 6") is not a request."""
    t = " ".join(re.sub(r"[^\w\s\u0590-\u05FF]", " ", str(text or "").lower()).split())
    if any(trig in t for trig in ("באנגלית", "בשם האנגלי", "in english", "search english", "search in english")):
        return True
    # bare "english" (spec §7) counts unless another Latin word follows it, i.e. unless it starts a title
    # ("English Teacher season 1"): "the mentalist season 6 english" -> True
    return bool(re.search(r"(^|\s)english(?!\s+[a-z])", t))


# --------------------------------------------------------------------------- Hermes instructions (English)
PROPOSE_INSTRUCTION = ("Nothing is queued. Reply with at most ONE short sentence (do not restate the numbers: "
                       "the card shows them) and append [[CC_APPROVAL:{approval_id}]] on its own line. Only the "
                       "user's ⬇️ button tap queues; a text reply can never approve.")
REPLACED_TOOL = ("queue_season_candidates was replaced: you cannot queue. Call season_propose_queue(search_id, "
                 "...) and emit its [[CC_APPROVAL:<id>]] marker; only the user's button tap queues.")
