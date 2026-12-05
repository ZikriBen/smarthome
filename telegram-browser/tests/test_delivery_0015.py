"""0015 G1 replay: the LIVE Mentalist S6 session (sanitized fixture) scanned by the real season code against the
strict fake SearchGram bot (only buttons of the CURRENT keyboard are accepted, page buttons are ±1, page presses
are never answered), then every pick delivered through the real /api/search/download endpoint with the body
Command Center sends. Live on 0014 this delivered 6/22 (16 x DataInvalidError -> 502)."""
import asyncio

import pytest
from fastapi.testclient import TestClient

import app.web as web
from app import season_search as ss
from app import searchgram as sgmod
from tests import season_cases as sc
from tests.fake_searchgram_bot import FakeSearchGramBot


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(ss, "PAGE_DELAY_SECONDS", 0)
    monkeypatch.setattr(ss, "PAGE_DELAY_JITTER_SECONDS", 0)       # 0016
    monkeypatch.setattr(ss, "PAGE_MIN_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(sgmod, "NAV_POLL_SECONDS", 0.005)
    monkeypatch.setattr(sgmod, "NAV_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(sgmod, "EMPTY_REPLY_GRACE_SECONDS", 0.05)


@pytest.fixture()
def client(monkeypatch):
    sent = []

    async def fake_post(path, payload):
        sent.append((path, payload))
        return 202, {"status": "queued"}
    monkeypatch.setattr(web, "downloader_post", fake_post)
    c = TestClient(web.app)
    c.enqueued = sent
    return c


def _bot_for(case):
    results = {}
    for query, pages in case["pages"].items():
        results[query] = [(it["title"], it["size"]) for page in pages for it in page["items"]]
    return FakeSearchGramBot(results)


def _scan(bot, case, search_english=False):
    service = bot.service()
    out = asyncio.run(ss.find_season(service, titles=case["titles"], season=case["season"],
                                     episodes=case["episodes"], search_english=search_english))
    return service, out


def _deliver(client, out, order):
    by_id = {c["id"]: c for c in out["candidates"]}
    picks = sorted(out["picks"], key=lambda p: order(p, by_id[p["id"]]))
    codes = []
    for p in picks:
        c = by_id[p["id"]]
        body = {"message_id": c["message_id"], "callback_data": c["callback_data"], "query": c["query"],
                "page_callback": c.get("page_callback"), "page": c.get("page"), "title": c["title"],
                "size": c.get("size")}
        codes.append((p["ep"], client.post("/api/search/download", json=body).status_code))
    return codes


ORDERS = {
    "Command Center order (per message, page descending)": lambda p, c: (c["message_id"], -(c.get("page") or 0)),
    "episode order (0014 order)": lambda p, c: p["ep"],
}


@pytest.mark.parametrize("name", list(ORDERS))
def test_live_mentalist_replay_delivers_all_22(client, monkeypatch, name):
    case = sc.mentalist_s6()
    bot = _bot_for(case)
    service, out = _scan(bot, case)
    monkeypatch.setattr(web, "searchgram", service)
    by_id = {c["id"]: c for c in out["candidates"]}
    pages = sorted({by_id[p["id"]].get("page") for p in out["picks"]})
    assert len(out["picks"]) == 22 and len(pages) >= 4, pages      # picks span several pages
    codes = _deliver(client, out, ORDERS[name])
    assert [c for _e, c in codes] == [200] * 22, codes
    starts = [e for e in bot.log if e[0] == "start"]
    assert len(starts) == 22 and len({s[1] for s in starts}) == 22   # each file requested exactly once
    assert len(client.enqueued) == 22
    refused = [e for e in bot.log if e[0] == "refused"]
    if name.startswith("Command Center"):
        assert not refused                                          # stepping first: no refusal at all


def test_0014_delivery_reproduces_the_live_failure(client, monkeypatch):
    """Control: the 0014 path (press the stored callback, fallback only for RuntimeError) on the same replay."""
    case = sc.mentalist_s6()
    bot = _bot_for(case)
    service, out = _scan(bot, case)

    async def old_fallback(service_, *, message_id, callback_data, query, page_callback=None, **_kw):
        try:
            return await service_.request_media(message_id=message_id, callback_data=callback_data)
        except RuntimeError as exc:
            if not (query and page_callback and str(exc).startswith("SearchGram callback")):
                raise
        await service_.navigate(message_id=message_id, callback_data=page_callback, query=query)
        return await service_.request_media(message_id=message_id, callback_data=callback_data)
    monkeypatch.setattr(web, "searchgram", service)
    monkeypatch.setattr(web, "_request_media_page_fallback", old_fallback)
    codes = _deliver(client, out, ORDERS["episode order (0014 order)"])
    ok = [e for e, c in codes if c == 200]
    by_id = {c["id"]: c for c in out["candidates"]}
    # only files on the page each message was left on arrive (live: E17-E21 on page 6 + E22 from the targeted
    # message = 6/22 -> the 16 x 502 of 07:37)
    assert 0 < len(ok) < 22
    assert all(by_id[p["id"]]["page"] in {max(c["page"] for c in out["candidates"]
                                              if c["message_id"] == by_id[p["id"]]["message_id"])}
               for p in out["picks"] if p["ep"] in ok)
