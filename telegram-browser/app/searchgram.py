import asyncio
import os
import re
from dataclasses import asdict, dataclass
from urllib.parse import parse_qs, urlparse

from telethon import TelegramClient
from telethon import errors as tg_errors
from telethon.errors import BotResponseTimeoutError
from telethon.tl.functions.messages import (
    GetBotCallbackAnswerRequest,
)


def _num(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


# 0015 page navigation: poll interval, total wait (unchanged 10 s) and how often (in polls) to also look for a
# newly sent result message.
NAV_POLL_SECONDS = _num("SEARCHGRAM_NAV_POLL_SECONDS", 0.3)
NAV_TIMEOUT_SECONDS = _num("SEARCHGRAM_NAV_TIMEOUT_SECONDS", 10.0)
NAV_NEW_MESSAGE_EVERY = max(1, int(_num("SEARCHGRAM_NAV_NEW_MESSAGE_EVERY", 5)))
# 0015 QA finding 3: a "no results" reply carries no buttons; the old wait (buttons only) ran into the 15 s timeout
# and a 504. A reply without buttons is now accepted as an empty page after this grace (in case SearchGram first
# sends a progress line and then the result).
# 0016 (QA stage 1: empty searches took 3.46 / 3.61 s against the 4 s line = 2 s grace + ~1.5 s): 1.5 s.
EMPTY_REPLY_GRACE_SECONDS = _num("SEARCHGRAM_EMPTY_REPLY_GRACE_SECONDS", 1.5)
# 0015 G1: the most page steps (one ⬅️/➡️ press each) used to bring a result's page back on screen.
MAX_PAGE_STEPS = max(1, int(_num("SEARCHGRAM_MAX_PAGE_STEPS", 20)))

# Telegram's refusals of a button that is not on the message's CURRENT keyboard. SearchGram's keyboard only
# holds the shown page's results plus ⬅️/➡️ (page ±1), so a result from another page, and a page button for a
# non-adjacent page, are both refused (QA 2026-10-25: DataInvalidError "Encrypted data invalid" in 0.2 s). All
# are raised at the callback stage, before anything is sent to the delivery bot.
STALE_BUTTON_ERRORS = tuple(
    getattr(tg_errors, name) for name in (
        "DataInvalidError", "MessageIdInvalidError", "ButtonDataInvalidError",
    ) if hasattr(tg_errors, name)
)


def is_callback_refusal(exc: BaseException) -> bool:
    """A refusal at the callback stage (nothing was requested from the delivery bot yet)."""
    if isinstance(exc, STALE_BUTTON_ERRORS):
        return True
    return isinstance(exc, RuntimeError) and str(exc).startswith("SearchGram callback")


class ResultNotReachable(LookupError):
    """The result's page could not be brought back on screen (or the result is gone from it)."""


def _norm_title(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def _target_page(callback_data: str) -> int | None:
    try:
        return int(callback_data.rsplit("#", 1)[1])
    except (IndexError, ValueError):
        return None


def _detach(task) -> None:
    """Leave a pending callback press running; consume its outcome so nothing is logged as unretrieved."""
    def _consume(done):
        if not done.cancelled():
            done.exception()
    if task.done():
        _consume(task)
    else:
        task.add_done_callback(_consume)


_RESULT_RE = re.compile(
    r"^\[(?P<size>[^\]]+)\]\s*(?P<title>.+)$",
    re.DOTALL,
)


@dataclass
class SearchResultItem:
    title: str
    size: str | None
    callback_data: str


@dataclass
class SearchNavigation:
    text: str
    callback_data: str


@dataclass
class SearchPage:
    query: str
    message_id: int
    total_results: int | None
    page: int | None
    total_pages: int | None
    items: list[SearchResultItem]
    navigation: list[SearchNavigation]

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "message_id": self.message_id,
            "total_results": self.total_results,
            "page": self.page,
            "total_pages": self.total_pages,
            "items": [
                asdict(item)
                for item in self.items
            ],
            "navigation": [
                asdict(item)
                for item in self.navigation
            ],
        }


@dataclass
class DeliveredMedia:
    chat_id: int
    message_id: int
    filename: str | None
    file_size: int | None


class SearchGram:
    def __init__(
        self,
        client: TelegramClient,
        search_chat_id: int,
        delivery_bots: list[str],
    ):
        self.client = client
        self.search_chat_id = (
            search_chat_id
        )
        self.delivery_bots = tuple(
            dict.fromkeys(
                bot.lstrip("@").lower()
                for bot in delivery_bots
                if bot.strip()
            )
        )

        if not self.delivery_bots:
            raise ValueError(
                "At least one SearchGram "
                "delivery bot is required"
            )

        self.search_chat = None
        self.search_peer = None

        self.delivery_entities = {}

        # SearchGram is one shared Telegram
        # conversation. Serialize interactions
        # so responses cannot cross.
        self.lock = asyncio.Lock()

    @property
    def delivery_chat_ids(
        self,
    ) -> tuple[int, ...]:
        return tuple(
            entity.id
            for entity
            in self.delivery_entities.values()
        )

    async def initialize(
        self,
    ) -> None:
        self.search_chat = (
            await self.client.get_entity(
                self.search_chat_id
            )
        )

        self.search_peer = (
            await self.client
            .get_input_entity(
                self.search_chat_id
            )
        )

        for bot in self.delivery_bots:
            self.delivery_entities[bot] = (
                await self.client.get_entity(
                    bot
                )
            )

        print(
            "SearchGram initialized: "
            f"search={self.search_chat_id}, "
            "delivery="
            + ",".join(
                f"{bot}:{entity.id}"
                for bot, entity
                in self.delivery_entities.items()
            ),
            flush=True,
        )

    async def _wait_for_search_reply(
        self,
        query_message_id: int,
        timeout: float = 15.0,
    ):
        loop = (
            asyncio.get_running_loop()
        )

        deadline = (
            loop.time()
            + timeout
        )
        empty_since = None
        empty_message = None

        while (
            loop.time()
            < deadline
        ):
            messages = (
                await self.client
                .get_messages(
                    self.search_chat,
                    limit=30,
                )
            )

            for message in messages:
                reply_to = getattr(
                    getattr(message, "reply_to", None),
                    "reply_to_msg_id",
                    None,
                )

                if (
                    not message.out
                    and reply_to
                    == query_message_id
                ):
                    if message.buttons:
                        return message
                    if empty_message is None:
                        empty_since, empty_message = loop.time(), message

            if empty_message is not None and loop.time() - empty_since >= EMPTY_REPLY_GRACE_SECONDS:
                return empty_message          # "no results": parse_page() gives an empty page

            await asyncio.sleep(
                0.4
            )

        raise TimeoutError(
            "Timed out waiting for "
            "SearchGram results"
        )

    def _button_data(
        self,
        button,
    ) -> str | None:
        data = getattr(
            button,
            "data",
            None,
        )

        if not data:
            return None

        return data.decode(
            "utf-8",
            errors="replace",
        )

    def _parse_total_results(
        self,
        text: str,
    ) -> int | None:
        match = re.search(
            r"תוצאות:\s*(\d+)",
            text,
        )

        if not match:
            return None

        return int(
            match.group(1)
        )

    def _parse_page_indicator(
        self,
        message,
    ) -> tuple[
        int | None,
        int | None,
    ]:
        for row in (
            message.buttons
            or []
        ):
            for button in row:
                text = (
                    getattr(
                        button,
                        "text",
                        "",
                    )
                    or ""
                )

                match = re.search(
                    r"עמוד\s*(\d+)\s*/\s*(\d+)",
                    text,
                )

                if match:
                    return (
                        int(
                            match.group(1)
                        ),
                        int(
                            match.group(2)
                        ),
                    )

        return (
            None,
            None,
        )

    def parse_page(
        self,
        message,
        query: str,
    ) -> SearchPage:
        items = []
        navigation = []

        for row in (
            message.buttons
            or []
        ):
            for button in row:
                callback_data = (
                    self._button_data(
                        button
                    )
                )

                if not callback_data:
                    continue

                text = (
                    getattr(
                        button,
                        "text",
                        "",
                    )
                    or ""
                ).strip()

                if callback_data.startswith(
                    "dl_"
                ):
                    match = (
                        _RESULT_RE.match(
                            text
                        )
                    )

                    if match:
                        size = (
                            match.group(
                                "size"
                            )
                            .strip()
                        )

                        title = (
                            match.group(
                                "title"
                            )
                            .strip()
                        )

                    else:
                        size = None
                        title = text

                    items.append(
                        SearchResultItem(
                            title=title,
                            size=size,
                            callback_data=(
                                callback_data
                            ),
                        )
                    )

                elif callback_data.startswith(
                    "search#"
                ):
                    navigation.append(
                        SearchNavigation(
                            text=text,
                            callback_data=(
                                callback_data
                            ),
                        )
                    )

        page, total_pages = (
            self._parse_page_indicator(
                message
            )
        )

        return SearchPage(
            query=query,
            message_id=message.id,
            total_results=(
                self._parse_total_results(
                    message.message
                    or ""
                )
            ),
            page=page,
            total_pages=total_pages,
            items=items,
            navigation=navigation,
        )

    async def _send_callback(
        self,
        *,
        message_id: int,
        callback_data: str,
    ):
        """
        Send callback data directly.

        We intentionally do NOT try to locate
        the Telegram button object again.

        SearchGram can rebuild/edit its keyboard
        between browser requests, while the
        callback payload itself is sufficient.
        """

        return await self.client(
            GetBotCallbackAnswerRequest(
                peer=self.search_peer,
                msg_id=message_id,
                data=(
                    callback_data
                    .encode(
                        "utf-8"
                    )
                ),
            )
        )

    async def search(
        self,
        query: str,
    ) -> SearchPage:
        query = query.strip()

        if not query:
            raise ValueError(
                "Search query is empty"
            )

        async with self.lock:
            sent = (
                await self.client
                .send_message(
                    self.search_chat,
                    query,
                )
            )

            result = (
                await self
                ._wait_for_search_reply(
                    sent.id
                )
            )

            return self.parse_page(
                result,
                query,
            )

    async def navigate(
        self,
        message_id: int,
        callback_data: str,
        query: str,
    ) -> SearchPage:
        """Press a page button and return the new page.

        SearchGram edits its result message (or, in some versions, sends a new one) but often never answers the
        callback query, so the GetBotCallbackAnswerRequest only ends with BOT_RESPONSE_TIMEOUT after ~16 s (Telethon's
        own MessageButton.click treats that as a normal "no answer"). 0015: the press is fired as a background task
        and the page is polled from the start; the first edit showing the requested page (or, failing that, any
        changed content) wins. The pending press is never cancelled, only detached; a real error from it (other than
        BOT_RESPONSE_TIMEOUT) is raised exactly as before. Same pages, same parsing.
        """
        if not callback_data.startswith(
            "search#"
        ):
            raise ValueError(
                "Invalid SearchGram "
                "navigation callback"
            )

        target = _target_page(callback_data)

        async with self.lock:
            before = (
                await self.client
                .get_messages(
                    self.search_chat,
                    ids=message_id,
                )
            )

            if not before:
                raise ValueError(
                    "Search result message "
                    "no longer exists"
                )

            old_signature = (
                self._message_signature(
                    before
                )
            )

            press = asyncio.ensure_future(
                self._send_callback(
                    message_id=message_id,
                    callback_data=(
                        callback_data
                    ),
                )
            )

            try:
                found = await self._poll_page_change(
                    message_id=message_id,
                    old_signature=old_signature,
                    target=target,
                    press=press,
                )
            except BaseException:
                _detach(press)
                raise

            _detach(press)

            if found is not None:
                return self.parse_page(
                    found,
                    query,
                )

            raise TimeoutError(
                "SearchGram page "
                "navigation timed out"
            )

    async def _poll_page_change(
        self,
        *,
        message_id: int,
        old_signature: tuple,
        target: int | None,
        press,
    ):
        """Poll for the edited message, or a newer result message, until NAV_TIMEOUT_SECONDS.

        Returns the message showing ``target`` as soon as one is seen; at the deadline, the last changed message
        (0012 behaviour when there is no page indicator) or None when nothing changed."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + NAV_TIMEOUT_SECONDS
        changed = None
        polls = 0

        while True:
            if press.done() and not press.cancelled():
                error = press.exception()
                if error is not None and not isinstance(error, BotResponseTimeoutError):
                    raise error

            refreshed = (
                await self.client
                .get_messages(
                    self.search_chat,
                    ids=message_id,
                )
            )

            if (
                refreshed
                and self._message_signature(refreshed) != old_signature
            ):
                if self._shows_page(refreshed, target):
                    return refreshed
                changed = refreshed

            if polls % NAV_NEW_MESSAGE_EVERY == NAV_NEW_MESSAGE_EVERY - 1:
                newer = await self._newer_result_message(message_id)
                if newer is not None and self._shows_page(newer, target):
                    return newer

            polls += 1
            if loop.time() >= deadline:
                break
            await asyncio.sleep(NAV_POLL_SECONDS)

        if changed is not None:
            return changed
        # Some SearchGram versions send a new result message instead of editing the previous one.
        newer = await self._newer_result_message(message_id)
        if newer is not None:
            return newer
        return None

    def _shows_page(self, message, target: int | None) -> bool:
        page, _total = self._parse_page_indicator(message)
        return target is None or page is None or page == target

    async def _newer_result_message(self, message_id: int):
        recent = (
            await self.client
            .get_messages(
                self.search_chat,
                limit=20,
            )
        )
        candidates = [
            message for message in recent
            if not message.out and message.buttons and message.id > message_id
            and "תוצאות חיפוש" in (message.message or "")
        ]
        return max(candidates, key=lambda item: item.id) if candidates else None

    def _message_signature(
        self,
        message,
    ) -> tuple:
        buttons = []

        for row in (
            message.buttons
            or []
        ):
            for button in row:
                buttons.append(
                    (
                        getattr(
                            button,
                            "text",
                            None,
                        ),
                        self._button_data(
                            button
                        ),
                    )
                )

        return (
            message.message,
            tuple(
                buttons
            ),
        )

    def _delivery_request_from_callback(
        self,
        callback_result,
    ) -> tuple[str, str]:
        url = getattr(
            callback_result,
            "url",
            None,
        )

        if not url:
            raise RuntimeError(
                "SearchGram callback "
                "did not return a URL"
            )

        parsed = urlparse(
            url
        )

        params = parse_qs(
            parsed.query
        )

        values = params.get(
            "start"
        )

        if not values:
            raise RuntimeError(
                "SearchGram callback URL "
                "contains no start token"
            )

        if parsed.scheme in {
            "http",
            "https",
        } and parsed.hostname in {
            "t.me",
            "telegram.me",
            "www.t.me",
            "www.telegram.me",
        }:
            bot = parsed.path.strip(
                "/"
            ).split("/", 1)[0]

        elif (
            parsed.scheme == "tg"
            and parsed.netloc == "resolve"
        ):
            domains = params.get(
                "domain"
            )
            bot = (
                domains[0]
                if domains
                else ""
            )

        else:
            bot = ""

        bot = bot.lstrip("@").lower()

        if bot not in self.delivery_entities:
            raise RuntimeError(
                "SearchGram callback selected "
                "an unapproved delivery bot"
            )

        return values[0], bot

    async def _wait_for_delivery(
        self,
        *,
        delivery_entity,
        after_message_id: int,
        timeout: float = 30.0,
    ):
        loop = (
            asyncio.get_running_loop()
        )

        deadline = (
            loop.time()
            + timeout
        )

        while (
            loop.time()
            < deadline
        ):
            messages = (
                await self.client
                .get_messages(
                    delivery_entity,
                    limit=20,
                )
            )

            candidates = [
                message
                for message in messages
                if (
                    message.id
                    > after_message_id
                    and not message.out
                    and message.file
                )
            ]

            if candidates:
                return min(
                    candidates,
                    key=lambda item:
                        item.id,
                )

            await asyncio.sleep(
                0.4
            )

        raise TimeoutError(
            "Timed out waiting for "
            "SearchGram media delivery"
        )

    # ------------------------------------------------------------------ 0015 G1: reach the result's page first
    def _has_button(self, message, callback_data: str) -> bool:
        return any(self._button_data(b) == callback_data for row in (message.buttons or []) for b in row)

    def _find_result(self, message, *, callback_data: str, title: str | None, size: str | None) -> str | None:
        """The result's button on ``message``'s current keyboard: same callback data, else same title (+size)."""
        page = self.parse_page(message, "")
        for item in page.items:
            if item.callback_data == callback_data:
                return item.callback_data
        if title:
            want = _norm_title(title)
            matches = [i for i in page.items if _norm_title(i.title) == want]
            if size and len(matches) > 1:
                matches = [i for i in matches if _norm_title(i.size) == _norm_title(size)] or matches
            if matches:
                return matches[0].callback_data
        return None

    def _step_button(self, message, direction: int) -> str | None:
        """The ⬅️/➡️ button of the CURRENT keyboard that moves one page in ``direction``."""
        page, _total = self._parse_page_indicator(message)
        if page is None:
            return None
        for nav in self.parse_page(message, "").navigation:
            if _target_page(nav.callback_data) == page + direction:
                return nav.callback_data
        return None

    async def _step_to_page(self, message, target: int, query: str):
        """Bring ``target`` on screen one page at a time, always pressing a button of the current keyboard
        (the only callbacks Telegram accepts). Returns the message showing ``target``."""
        for _ in range(MAX_PAGE_STEPS + 1):
            page, _total = self._parse_page_indicator(message)
            if page is None:
                raise ResultNotReachable("result message has no page indicator")
            if page == target:
                return message
            data = self._step_button(message, 1 if target > page else -1)
            if data is None:
                raise ResultNotReachable(f"no page button from page {page} towards {target}")
            shown = await self.navigate(message_id=message.id, callback_data=data, query=query)
            message = await self.client.get_messages(self.search_chat, ids=shown.message_id)
            if not message:
                raise ResultNotReachable("result message disappeared while paging")
        raise ResultNotReachable(f"page {target} not reached in {MAX_PAGE_STEPS} steps")

    async def request_media_at(
        self,
        *,
        message_id: int,
        callback_data: str,
        query: str | None = None,
        page: int | None = None,
        title: str | None = None,
        size: str | None = None,
    ) -> DeliveredMedia:
        """Request one result even when its page is no longer on screen (0015 G1).

        1. Its button is on the message's current keyboard (or no page is known): press it, as before.
        2. Else step from the page now shown to ``page`` with the keyboard's own ⬅️/➡️ buttons, find the result
           (same callback data, else same title) and press it.
        3. If the message is gone or stepping is refused: send the search again, page ➡️ from page 1 to ``page``
           on the fresh message and press the result there.
        Only callback-stage refusals move on to the next step, so the media is never requested twice."""
        if not callback_data.startswith("dl_"):
            raise ValueError("Invalid SearchGram download callback")
        message = await self.client.get_messages(self.search_chat, ids=message_id)
        if not query or page is None or (message and self._has_button(message, callback_data)):
            try:
                return await self.request_media(message_id=message_id, callback_data=callback_data)
            except Exception as exc:  # noqa: BLE001 - re-raised unless a stale-button refusal with a known page
                if not (query and page is not None and is_callback_refusal(exc)):
                    raise
                print(f"SearchGram result button refused ({type(exc).__name__}); reaching page {page}",
                      flush=True)
                message = await self.client.get_messages(self.search_chat, ids=message_id)
        last_error: BaseException | None = None
        if message:
            shown = data = None
            try:                              # reaching the page: nothing is requested here
                shown = await self._step_to_page(message, page, query)
                data = self._find_result(shown, callback_data=callback_data, title=title, size=size)
                if data is None:
                    raise ResultNotReachable(f"result not on page {page} any more")
            except Exception as exc:  # noqa: BLE001
                if not (isinstance(exc, (ResultNotReachable, TimeoutError, asyncio.TimeoutError))
                        or is_callback_refusal(exc)):
                    raise
                last_error, data = exc, None
                print(f"SearchGram page {page} not reachable on message {message_id} "
                      f"({type(exc).__name__}); searching again", flush=True)
            if data is not None:
                try:
                    return await self.request_media(message_id=shown.id, callback_data=data)
                except Exception as exc:  # noqa: BLE001 - only a callback-stage refusal may search again
                    if not is_callback_refusal(exc):
                        raise
                    last_error = exc
        fresh = await self.search(query)
        if not fresh.items:
            raise ResultNotReachable("the search returned no results this time") from last_error
        message = await self.client.get_messages(self.search_chat, ids=fresh.message_id)
        shown = await self._step_to_page(message, page, query)
        data = self._find_result(shown, callback_data=callback_data, title=title, size=size)
        if data is None:
            for step in (1, -1):              # results can shift by a few rows between two searches
                data_nav = self._step_button(shown, step)
                if not data_nav:
                    continue
                moved = await self.navigate(message_id=shown.id, callback_data=data_nav, query=query)
                shown = await self.client.get_messages(self.search_chat, ids=moved.message_id)
                data = self._find_result(shown, callback_data=callback_data, title=title, size=size)
                if data:
                    break
        if data is None:
            raise ResultNotReachable(f"result not found near page {page} after a new search")
        return await self.request_media(message_id=shown.id, callback_data=data)

    async def request_media(
        self,
        *,
        message_id: int,
        callback_data: str,
    ) -> DeliveredMedia:
        if not callback_data.startswith(
            "dl_"
        ):
            raise ValueError(
                "Invalid SearchGram "
                "download callback"
            )

        async with self.lock:
            search_message = (
                await self.client
                .get_messages(
                    self.search_chat,
                    ids=message_id,
                )
            )

            if not search_message:
                raise ValueError(
                    "Search result message "
                    "no longer exists"
                )

            #
            # Important:
            # send callback directly rather than
            # looking for the original button.
            #
            callback_result = (
                await self._send_callback(
                    message_id=message_id,
                    callback_data=(
                        callback_data
                    ),
                )
            )

            token, delivery_bot = (
                self
                ._delivery_request_from_callback(
                    callback_result
                )
            )

            delivery_entity = (
                self.delivery_entities[
                    delivery_bot
                ]
            )

            latest = (
                await self.client
                .get_messages(
                    delivery_entity,
                    limit=1,
                )
            )

            before_id = (
                latest[0].id
                if latest
                else 0
            )

            print(
                "SearchGram selected "
                f"{callback_data}; "
                f"delivery bot={delivery_bot}; "
                f"token={token}",
                flush=True,
            )

            sent = (
                await self.client
                .send_message(
                    delivery_entity,
                    f"/start {token}",
                )
            )

            print(
                "SearchGram delivery request "
                f"sent: message={sent.id}",
                flush=True,
            )

            media_message = (
                await self
                ._wait_for_delivery(
                    delivery_entity=(
                        delivery_entity
                    ),
                    after_message_id=(
                        before_id
                    )
                )
            )

            print(
                "SearchGram delivered media: "
                f"message={media_message.id}, "
                f"file="
                f"{media_message.file.name}",
                flush=True,
            )

            return DeliveredMedia(
                chat_id=(
                    delivery_entity.id
                ),
                message_id=(
                    media_message.id
                ),
                filename=(
                    media_message.file.name
                    if media_message.file
                    else None
                ),
                file_size=(
                    media_message.file.size
                    if media_message.file
                    else None
                ),
            )
