"""0015 G1 (QA 2026-10-25 finding 1): every pick is delivered whatever page it is on, against a fake SearchGram
bot that - like the real one - only accepts the buttons of the message's CURRENT keyboard (results of the shown
page + ⬅️/➡️). Re-opening a far page with its own callback is refused, exactly as measured live."""
import asyncio
import time

import pytest
from telethon import errors as tg_errors

from app import searchgram as sgmod
from tests.fake_searchgram_bot import FakeSearchGramBot

Q = "המנטליסט עונה 6"


def mentalist_results():
    """65 results / 7 pages like the live query: episode N at a fixed row, noise around it."""
    rows = []
    for i in range(65):
        ep = i - 18 + 1
        rows.append((f"המנטליסט עונה 6 פרק {ep}", f"{340 + ep} MB") if 1 <= ep <= 22 else
                    (f"המנטליסט עונה {1 + i % 5} פרק {i}", f"{300 + i} MB"))
    return {Q: rows}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(sgmod, "NAV_POLL_SECONDS", 0.005)
    monkeypatch.setattr(sgmod, "NAV_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(sgmod, "EMPTY_REPLY_GRACE_SECONDS", 0.05)


def _picks(bot, mid):
    """What the season scan stored for each episode: message id, its callback, page, title, size."""
    out = []
    q, _page, n = bot.state[mid]
    for i, (title, size) in enumerate(bot.results[q]):
        if title.startswith("המנטליסט עונה 6 פרק "):
            out.append({"ep": int(title.rsplit(" ", 1)[1]), "message_id": mid,
                        "callback_data": bot.data_for(q, i, n), "page": i // 10 + 1, "title": title, "size": size})
    return out


def _scan_then_deliver(bot, order, *, delete_message=False):
    sg = bot.service()

    async def run():
        first = await sg.search(Q)
        mid = first.message_id
        bot.on_page(mid, 7)                        # the scan leaves the message on its last page (live: 7/7)
        picks = sorted(_picks(bot, mid), key=order)
        if delete_message:
            bot.msgs.pop(mid)
        results = []
        for p in picks:
            try:
                media = await sg.request_media_at(message_id=p["message_id"], callback_data=p["callback_data"],
                                                  query=Q, page=p["page"], title=p["title"], size=p["size"])
                results.append((p["ep"], media.filename))
            except Exception as exc:  # noqa: BLE001
                results.append((p["ep"], type(exc).__name__))
        return picks, results
    return asyncio.run(run())


def test_fake_bot_refuses_a_far_page_button_like_live():
    """Control (QA stale check): pressing 'page 2' while the message shows page 7 is refused."""
    bot = FakeSearchGramBot(mentalist_results())
    sg = bot.service()

    async def run():
        first = await sg.search(Q)
        bot.on_page(first.message_id, 7)
        with pytest.raises(tg_errors.DataInvalidError):
            await sg.navigate(message_id=first.message_id, callback_data=f"search#{Q}#2", query=Q)
    asyncio.run(run())


@pytest.mark.parametrize("name,order", [
    ("episode order (worst: page 2 first)", lambda p: p["ep"]),
    ("reverse", lambda p: -p["ep"]),
    ("page descending from the shown page (Command Center order)", lambda p: (-p["page"], p["ep"])),
])
def test_all_22_delivered_from_every_page_exactly_once(name, order):
    bot = FakeSearchGramBot(mentalist_results())
    picks, results = _scan_then_deliver(bot, order)
    assert sorted({p["page"] for p in picks}) == [2, 3, 4]       # this layout: rows 18-39 -> pages 2-4
    assert [r[1] for r in results] == [p["title"] for p in picks], results
    starts = [e for e in bot.log if e[0] == "start"]
    assert len(starts) == 22 and len({s[1] for s in starts}) == 22    # every file requested exactly once
    assert bot.searches == 1                                         # stepping on the same message sufficed


def test_page_descending_order_needs_one_step_per_page_change():
    bot = FakeSearchGramBot(mentalist_results())
    picks, _ = _scan_then_deliver(bot, lambda p: (-p["page"], p["ep"]))
    navs = [e for e in bot.log if e[0] == "nav"]
    assert len(navs) == 5                    # 7 -> 6 -> 5 -> 4 (picks start) -> 3 -> 2: one ⬅️ each


def test_message_gone_falls_back_to_a_new_search_and_pages_forward():
    bot = FakeSearchGramBot(mentalist_results())
    picks, results = _scan_then_deliver(bot, lambda p: p["ep"], delete_message=True)
    assert all(not r[1].endswith("Error") and r[1] != "ResultNotReachable" for r in results), results
    assert len([e for e in bot.log if e[0] == "start"]) == 22
    assert bot.searches >= 2                 # a fresh search replaced the deleted message


def test_new_search_with_new_callback_data_matches_by_title():
    bot = FakeSearchGramBot(mentalist_results(), stable_data=False)
    picks, results = _scan_then_deliver(bot, lambda p: p["ep"], delete_message=True)
    assert [r[1] for r in results] == [p["title"] for p in picks]


def test_old_reopen_once_design_fails_on_far_pages():
    """The first 0015 draft re-opened the page with its own search#q#p callback: refused for non-adjacent pages."""
    bot = FakeSearchGramBot(mentalist_results())
    sg = bot.service()

    async def run():
        first = await sg.search(Q)
        bot.on_page(first.message_id, 7)
        ok = 0
        for p in sorted(_picks(bot, first.message_id), key=lambda p: p["ep"]):
            try:
                await sg.request_media(message_id=p["message_id"], callback_data=p["callback_data"])
                ok += 1
                continue
            except tg_errors.DataInvalidError:
                pass
            try:
                await sg.navigate(message_id=p["message_id"], callback_data=f"search#{Q}#{p['page']}", query=Q)
                await sg.request_media(message_id=p["message_id"], callback_data=p["callback_data"])
                ok += 1
            except tg_errors.DataInvalidError:
                pass
        return ok
    assert asyncio.run(run()) == 0           # pages 2-4 are never adjacent to page 7


def test_errors_after_the_callback_stage_are_not_retried(monkeypatch):
    """A failure after '/start' was sent (e.g. delivery timeout) must never trigger a second request."""
    bot = FakeSearchGramBot(mentalist_results())
    sg = bot.service()

    async def boom(**_kw):
        raise TimeoutError("Timed out waiting for SearchGram media delivery")
    monkeypatch.setattr(sg, "_wait_for_delivery", boom)

    async def run():
        first = await sg.search(Q)
        p = _picks(bot, first.message_id)[0]                 # page 2 is on screen right after the search? no: 1
        with pytest.raises(TimeoutError):
            await sg.request_media_at(message_id=p["message_id"], callback_data=p["callback_data"], query=Q,
                                      page=p["page"], title=p["title"], size=p["size"])
    asyncio.run(run())
    assert len([e for e in bot.log if e[0] == "start"]) == 1


def test_search_without_results_returns_an_empty_page_at_once():
    """QA finding 3: a 'no results' reply has no buttons; it used to wait 15-20 s and return 504."""
    bot = FakeSearchGramBot({})
    sg = bot.service()
    t0 = time.monotonic()
    page = asyncio.run(sg.search("כנופיית בירמינגהאם עונה 1"))
    assert page.items == [] and page.navigation == []
    assert time.monotonic() - t0 < 2.0


def test_reply_with_buttons_after_a_progress_line_still_wins(monkeypatch):
    """Grace: a first reply without buttons followed by the real result inside the grace returns the result."""
    monkeypatch.setattr(sgmod, "EMPTY_REPLY_GRACE_SECONDS", 1.0)
    bot = FakeSearchGramBot(mentalist_results())
    sg = bot.service()
    real_send = bot.send_message

    async def send(entity, text):
        sent = await real_send(entity, text)
        reply_id = max(bot.msgs)
        real = bot.msgs.pop(reply_id)
        progress = type(real)(reply_id, text="מחפש…", reply_to=sent.id)
        bot.msgs[reply_id] = progress

        async def later():
            await asyncio.sleep(0.3)
            bot.msgs[reply_id] = real
        asyncio.ensure_future(later())
        return sent
    bot.send_message = send
    page = asyncio.run(sg.search(Q))
    assert len(page.items) == 10
