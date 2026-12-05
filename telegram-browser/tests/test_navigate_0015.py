"""0015 navigate(): the page press is fired without waiting for the bot's callback answer (SearchGram usually never
answers -> BOT_RESPONSE_TIMEOUT after ~16 s) and the page is polled. Fake Telethon client, real SearchGram code."""

import asyncio
import time
from types import SimpleNamespace

import pytest
from telethon import errors as tg_errors

from app import searchgram as sgm

CHAT = object()


def btn(text, data):
    return SimpleNamespace(text=text, data=data.encode())


def page_msg(mid, page, total=3, query="q"):
    rows = [[btn(f"[350 MB] item {page}.{i}", f"dl_{mid}_{page}_{i}")] for i in range(3)]
    nav = [btn(f"עמוד {page}/{total}", "noop")]
    if page < total:
        nav.append(btn("➡️", f"search#{query}#{page + 1}"))
    if page > 1:
        nav.insert(0, btn("⬅️", f"search#{query}#{page - 1}"))
    rows.append(nav)
    return SimpleNamespace(id=mid, out=False, message="תוצאות חיפוש עבור q", buttons=rows, date=None,
                           reply_markup=None)


class FakeClient:
    """``script(fake)`` runs as the bot's reaction to a press; answer_after / answer_error model the callback."""

    def __init__(self, script, answer_after=16.0, answer_error=None):
        self.messages = {100: page_msg(100, 1)}
        self.script = script
        self.answer_after = answer_after
        self.answer_error = answer_error
        self.presses = 0

    async def get_messages(self, chat, ids=None, limit=None):
        if ids is not None:
            return self.messages.get(ids)
        return sorted(self.messages.values(), key=lambda m: -m.id)[:limit]

    async def __call__(self, request):
        self.presses += 1
        asyncio.get_running_loop().create_task(self.script(self))
        await asyncio.sleep(self.answer_after)
        if self.answer_error is not None:
            raise self.answer_error
        if self.answer_after >= 16.0:
            raise tg_errors.BotResponseTimeoutError(request=None)
        return SimpleNamespace(message=None, url=None)


def service(client):
    s = sgm.SearchGram.__new__(sgm.SearchGram)
    s.client, s.search_chat, s.search_peer, s.lock = client, CHAT, None, asyncio.Lock()
    return s


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(sgm, "NAV_POLL_SECONDS", 0.01)
    monkeypatch.setattr(sgm, "NAV_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(sgm, "NAV_NEW_MESSAGE_EVERY", 3)


def nav(client, cb="search#q#2"):
    async def go():
        started = time.monotonic()
        page = await service(client).navigate(message_id=100, callback_data=cb, query="q")
        return page, time.monotonic() - started
    return asyncio.run(go())


def edit_after(delay, page, mid=100):
    async def script(fake):
        await asyncio.sleep(delay)
        fake.messages[mid] = page_msg(mid, page)
    return script


def test_no_answer_bot_that_edits_returns_on_the_edit_not_after_16s():
    page, took = nav(FakeClient(edit_after(0.05, 2), answer_after=16.0))
    assert page.page == 2 and page.message_id == 100 and took < 0.3


def test_bot_that_sends_a_new_message():
    page, took = nav(FakeClient(edit_after(0.05, 2, mid=105), answer_after=16.0))
    assert page.page == 2 and page.message_id == 105 and took < 0.5


def test_bot_that_answers_the_callback():
    page, took = nav(FakeClient(edit_after(0.02, 2), answer_after=0.01))
    assert page.page == 2 and took < 0.3


def test_last_page_or_no_change_raises_timeout_instead_of_returning_the_old_page():
    async def nothing(fake):
        return None
    with pytest.raises(TimeoutError):
        nav(FakeClient(nothing, answer_after=16.0))


def test_slow_edit_and_intermediate_wrong_page_are_waited_out():
    async def script(fake):
        await asyncio.sleep(0.05)
        fake.messages[100] = page_msg(100, 3)          # an intermediate/other page first
        await asyncio.sleep(0.2)
        fake.messages[100] = page_msg(100, 2)
    page, took = nav(FakeClient(script, answer_after=16.0))
    assert page.page == 2 and 0.2 < took < 0.5


def test_a_real_press_error_still_propagates():
    async def nothing(fake):
        return None
    with pytest.raises(tg_errors.DataInvalidError):
        nav(FakeClient(nothing, answer_after=0.01, answer_error=tg_errors.DataInvalidError(request=None)))


def test_pending_press_is_detached_not_cancelled():
    client = FakeClient(edit_after(0.02, 2), answer_after=0.3)

    async def go():
        await service(client).navigate(message_id=100, callback_data="search#q#2", query="q")
        await asyncio.sleep(0.4)                        # the press finishes in the background without errors
        return client.presses
    assert asyncio.run(go()) == 1
