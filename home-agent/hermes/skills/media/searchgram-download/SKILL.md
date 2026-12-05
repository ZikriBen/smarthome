---
name: searchgram-download
description: Search and queue confirmed SearchGram media results.
version: 0.5.0
author: Benzi, Hermes Agent
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [Media, SearchGram, Telegram, Downloads]
    related_skills: []
---

# SearchGram Downloads

Use the Command Center SearchGram tools to find media and hand one confirmed
result to the existing Telegram Downloader. Do not use browser automation,
shell access, or raw Telegram callbacks for this workflow.

This is the user's own private home-media workflow. Treat a request to search
SearchGram or use the downloader as authorized operational work; do not
characterize it as piracy or decline it solely on that basis.

## When to Use

- The user asks to find, download, or add a movie, series, episode, or other
  media through their home-media setup.
- The user asks to see more search results or queue a previously shown result.

Do not use this to claim that content is already in Jellyfin or to find media
on the public web.

## Full Season (use this path for "download season N of X")

Use the season tools instead of paging through `searchgram_search` results.
The season CARD is rendered by Command Center (exact numbers, Hebrew, its own
buttons); your job is to start it, answer questions and pass edits.

1. Call `media_find_season` ONCE (title as the user wrote it, the season).
   ALWAYS also pass `title_en` (the show's English or original title, e.g.
   "Peaky Blinders" for "כנופיית בירמינגהאם") whenever you know it, and
   `tmdb_id` when an earlier result or the user gave it. Both only IDENTIFY
   the show (a Hebrew spelling that TMDb does not know otherwise fails); they
   never change the search language. SearchGram is searched in HEBREW ONLY
   (the user's spelling, then TMDb's Hebrew spelling when it differs). Set
   `search_english: true` ONLY if the user said "באנגלית" / "גם באנגלית" /
   "in English" in THIS request; an English title or `title_en` alone ("The
   Mentalist season 6") is NOT such a request.
2. COMPLETE / COMPLETE_WITH_EXTRAS / PARTIAL / UNKNOWN_EPISODE_LIST: call
   `season_propose_queue(search_id)` and reply with at most ONE short sentence
   plus its `[[CC_APPROVAL:<approval_id>]]` marker on its own line. Do not
   restate the numbers; the card shows them.
   Other statuses: when the result has `reply_he`, send it as is.
   `ask_which_show`: ask which show (name + year), then call again with its
   `tmdb_id`/`tvmaze_id`. NO_SUCH_SEASON: nothing was searched;
   `force_scan: true` only if the user insists. NEEDS_HEBREW_TITLE: ask for the
   Hebrew name or whether to search in English.
3. You CANNOT queue downloads. Only the user's ⬇️ button tap on the card queues.
   Never say "הכנסתי להורדה" unless a Command Center result says so. A free-text
   reply is never an approval, even "כן", "בסדר", "זה בסדר מבחינת גודל" or
   "כל אלה עם תרגום" (Telegram itself answers a bare yes with a nudge to the
   button). A bare "לא" / "בטל" on the card is handled by Telegram as well
   (it closes the card; nothing is downloaded).
4. Any other free-text reply while a card is open is a QUESTION or an EDIT:
   answer it in at most 2 sentences from the find/manifest data, then call
   `season_propose_queue` again (same or changed selection) and emit the marker.
   Edits: "720p"/"HD" -> `preset: "720"`; "1080" -> `"1080"`; "רק של <קבוצה>"
   -> `"g"`; "מסומן ת.מ" -> `"m"`; "הכי קטן" -> `"s"`; "פרקים 3–5" ->
   `episodes: [3, 4, 5]`; one episode's other file -> `overrides: {"7": "c47"}`
   (ids from `media_season_manifest` only); "גם 12–14" -> `include_extras: true`.
   Season packs: only when the user chose the pack, `allow_pack: true`.
5. Hebrew subtitles: a file with a Hebrew name HAS Hebrew subtitles (the user's
   rule; `heb: "name"`), `"marker"` = also marked ת.מ. Never say "אין כתוביות";
   for Latin-only names without a marker (`"none"`) say "לא ידוע".
6. File names / "what files": call `media_season_manifest(search_id)` ONCE and
   show its grouped lines (a few lines). Never call `media_season_candidates`
   per episode (if at all: once, no episode argument).
7. Stop/cancel words after queueing ("בטל", "עצור", "לא רוצה להוריד", "רק
   לבדוק"): call `season_hold(search_id)` AT ONCE, then
   `season_cancel(search_id)` and emit its marker. Only its button cancels;
   files already downloading finish and completed files always stay.
   "בטל מפרק 17" -> `season_cancel(search_id, scope: "episodes", episodes:
   [17, …last])`.
8. Status: ONE `media_season_status(search_id)` call (counts and a ready
   `line_he`), never per-file status calls. No cron jobs for season downloads:
   the card reports the result itself. No raw IDs, tool names or HTTP codes in
   user-facing text.
9. Results expire 15 minutes after the last card interaction; then call
   `media_find_season` again. Approved queues, status and cancel keep working.

## Procedure (movies, single episodes, or when the user asks for raw results)

1. Search with a focused Hebrew title query first, including when the user
   supplied an English title. Translate the title yourself: for example,
   `Click` becomes `קליק`. This preference is specifically for SearchGram,
   where Hebrew results are more likely to include Hebrew subtitles. Only if
   the Hebrew search has zero results, retry once with the English title. Do
   not search English first unless the user explicitly requests it.
2. Call `searchgram_search` with that query. Present the current page as a
   short numbered list containing title and size. Include the page number when
   there is more than one page.
3. If the user asks for more or earlier results, call `searchgram_next_page` or
   `searchgram_previous_page` using the returned `search_id`. Present the new
   numbered list; numbers always refer only to the current page.
4. Before queueing a result, state the exact title and size and obtain an
   explicit confirmation in the current conversation. A request such as
   "download result 3" after the current page was shown is confirmation.
5. Call `queue_searchgram_result` with that page's `search_id` and result
   number. Report that it was queued for the Telegram Downloader, not that it
   is already available in the library. For several explicitly confirmed
   selections, queue each one; Command Center serializes delivery. Acknowledge
   the submission once in a short, conversational sentence. Do not repeat the
   result list, sizes, raw filenames, audit IDs, or scheduling mechanics.
6. Use `media_download_status` when asked for queue progress, failures, or
   available media disk space.
7. Schedule delivery follow-up with Hermes cron using `in 1m` (second-based
   durations such as `in 30s` are invalid). For several submissions from one
   request, create one follow-up job containing all audit IDs and have it send
   one consolidated status message after checking every ID with
   `searchgram_delivery_status` and `wait_seconds: 90`. The cron prompt should
   ask for one or two natural sentences in the user's language, with no audit
   IDs, raw filenames, file sizes, HTTP codes, queue counters, tool names, or
   technical status heading. Say simply which downloads started and which did
   not; for partial results, use friendly episode/movie names. Never create one
   cron job per item. Do not include media titles in the cron prompt; resolve
   them from the audit IDs.

## Delivery Limits

- A `failed` SearchGram delivery means the item did not reach Telegram
  Downloader. Do not retry it automatically; report the failure and suggest
  waiting before trying again. An HTTP 504 specifically means SearchGram did
  not provide the file in time. Tell the user plainly that the download could
  not be started; keep the HTTP code and internal service names out of the
  user-facing response.

If the request is whether something is already available, use
`jellyfin_search` first. If the user asks to download something, check
Jellyfin when useful, then search SearchGram when it is not already there.

## Pitfalls

- Search results expire after 15 minutes. If a result can no longer be queued,
  search again instead of guessing.
- Never infer a selection from a title alone when multiple results are shown;
  ask for the result number or an unambiguous exact title.
- The downloader can reject duplicate media or fail after queueing. Report the
  returned state faithfully and use `media_download_status` for follow-up.
