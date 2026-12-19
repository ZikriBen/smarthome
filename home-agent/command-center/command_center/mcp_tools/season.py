def register(mcp, client):
    @mcp.tool()
    def media_find_season(title: str, season: int, title_en: str | None = None, tmdb_id: int | None = None,
                          tvmaze_id: int | None = None, year: int | None = None, skip_in_jellyfin: bool = True,
                          refresh: bool = False, force_scan: bool = False, search_english: bool = False) -> dict:
        """Find a FULL SEASON in one call (show + episode list, skips episodes in Jellyfin, one media search scan,
        one ranked pick per episode). Call it ONCE per request. ALWAYS pass title_en (the English/original title)
        when you know it, and tmdb_id when known: both are used ONLY to identify the show (TMDb), never as a
        search query. The media search is in HEBREW ONLY (the user's spelling, then TMDb's Hebrew spelling);
        set search_english=true ONLY if the user said "באנגלית" / "גם באנגלית" / "in English" in THIS request -
        an English title or title_en alone is not such a request. NO_SUCH_SEASON: no search ran; force_scan=true only if the user
        insists. NEEDS_HEBREW_TITLE: ask for the Hebrew title or whether to search in English. For statuses with a
        ready `reply_he`, send it as is. For COMPLETE / COMPLETE_WITH_EXTRAS / PARTIAL follow next_action
        (season_propose_queue). Read-only."""
        return client.request("POST", "/media/find-season", {
            "title": title, "season": season, "title_en": title_en, "tmdb_id": tmdb_id, "tvmaze_id": tvmaze_id,
            "year": year, "skip_in_jellyfin": skip_in_jellyfin, "refresh": refresh, "force_scan": force_scan,
            "search_english": search_english},
            timeout=240)

    @mcp.tool()
    def season_propose_queue(search_id: str, preset: str | None = None, res: int | None = None,
                             episodes: list[int] | None = None, overrides: dict[str, str] | None = None,
                             include_extras: bool | None = None, allow_pack: bool = False) -> dict:
        """Create the season DOWNLOAD CARD (an approval with the exact files frozen). Queues NOTHING by itself.
        If this channel renders the [[CC_APPROVAL:<approval_id>]] marker as a card (e.g. Telegram, the web app):
        reply with at most ONE short sentence plus that marker, never restate the numbers; only the user's own
        ⬇️ button tap on the rendered card queues, and a plain "yes" text reply never approves it there.
        If this channel CANNOT render cards (e.g. WhatsApp): show the returned `card_he` summary as plain text
        instead of the marker, and only after the user's explicit, unambiguous confirmation in this conversation,
        call confirm_approval(approval_id) to queue it.
        No arguments = the current selection (calling again with the same selection returns the same card).
        Edits: "720p"/"HD" -> preset="720"; "1080" -> "1080"; "רק של <קבוצה>" -> preset="g"; "מסומן ת.מ" ->
        preset="m"; "הכי קטן" -> preset="s"; "פרקים 3–5" -> episodes=[3,4,5]; one episode's other file ->
        overrides={"7": "c47"} (ids from media_season_manifest only); "גם 12–14" -> include_extras=true; the season
        pack only with allow_pack=true after the user chose it."""
        return client.request("POST", "/media/season-propose", {
            "search_id": search_id, "preset": preset, "res": res, "episodes": episodes, "overrides": overrides,
            "include_extras": include_extras, "allow_pack": allow_pack})

    @mcp.tool()
    def media_season_manifest(search_id: str, episodes: list[int] | None = None, view: str = "groups") -> dict:
        """The season's files in ONE call, collapsed into runs (episodes, release group, resolution, Hebrew-subs
        source: marker = ת.מ, name = Hebrew name, none = unknown, size range; picked = in the current selection).
        Use it for "what files" / "file names" questions and paste its few lines. view="episodes" (or episodes=[])
        adds per-episode alternatives with candidate ids (raw titles for <= 6 episodes). Never call
        media_season_candidates per episode. Read-only."""
        return client.request("POST", "/media/season-manifest",
                              {"search_id": search_id, "episodes": episodes, "view": view})

    @mcp.tool()
    def media_season_candidates(search_id: str, episode: int | None = None,
                                episodes: list[int] | None = None) -> dict:
        """Compatibility: alternatives of a media_find_season search. Prefer media_season_manifest. At most ONE
        call per turn; empty episode/episodes = every episode in one call. Read-only."""
        return client.request("POST", "/media/season-candidates",
                              {"search_id": search_id, "episode": episode, "episodes": episodes})

    @mcp.tool()
    def media_season_status(search_id: str) -> dict:
        """Status of ALL downloads of one season in ONE call (waiting / held / in delivery / queued / downloading
        / available / failed / cancelled, counts and a ready Hebrew line_he). Never per-file status calls.
        Read-only."""
        return client.request("POST", "/media/season-status", {"search_id": search_id})

    @mcp.tool()
    def season_hold(search_id: str) -> dict:
        """PAUSE a season's deliveries that have not started (no new media search sends). Instant, reversible, no
        approval; downloads already running and finished files are untouched. Call it AT ONCE when the user says
        stop / cancel / "לא רוצה להוריד" / "רק לבדוק" after a season was queued, then call season_cancel."""
        return client.request("POST", "/media/season-hold", {"search_id": search_id})

    @mcp.tool()
    def season_cancel(search_id: str, scope: str = "not_started", episodes: list[int] | None = None,
                      dry_run: bool = True) -> dict:
        """Prepare the season CANCEL CARD (also holds). Nothing is cancelled by this call: only the card's button
        cancels. scope: not_started (default) | episodes (with episodes=[...], e.g. "בטל מפרק 17" -> 17..last).
        Completed files are never deleted; files already downloading finish. dry_run must stay true. Reply with at
        most one short sentence plus the returned [[CC_APPROVAL:<approval_id>]] marker."""
        return client.request("POST", "/media/season-cancel", {"search_id": search_id, "scope": scope,
                                                               "episodes": episodes, "dry_run": dry_run})
