"""A Telethon-level fake of the SearchGram bot, faithful to what QA measured live on 2026-10-25:

* one result message per search, edited in place per page; its keyboard holds ONLY the shown page's results and
  ⬅️ / "עמוד p/N" / ➡️ (page ±1);
* GetBotCallbackAnswerRequest for a button that is not on the CURRENT keyboard -> DataInvalidError (0.2 s live),
  so a result from another page and a non-adjacent page button are both refused;
* a page press edits the message but is never answered (BOT_RESPONSE_TIMEOUT, ~16 s live);
* a search with no results gets a reply WITHOUT buttons;
* a result press is answered with a t.me/<bot>?start=<token> URL; "/start <token>" to that bot delivers the file.
"""
import asyncio
import itertools

from telethon import errors as tg_errors
from telethon.tl.functions.messages import GetBotCallbackAnswerRequest

PER_PAGE = 10


class Btn:
    def __init__(self, text, data):
        self.text, self.data = text, data.encode()


class Reply:
    def __init__(self, mid):
        self.reply_to_msg_id = mid


class File:
    def __init__(self, name, size):
        self.name, self.size = name, size


class Msg:
    def __init__(self, mid, *, out=False, text="", buttons=None, reply_to=None, file=None):
        self.id, self.out, self.message, self.buttons = mid, out, text, buttons
        self.reply_to = Reply(reply_to) if reply_to else None
        self.file = file


class Entity:
    def __init__(self, ident):
        self.id = ident


class Answer:
    def __init__(self, url=None):
        self.url, self.message = url, None


class FakeSearchGramBot:
    def __init__(self, results_by_query, *, stable_data=True, nav_answer_delay=0.05):
        self.results = results_by_query               # query -> [(title, size)]
        self.search_chat, self.delivery = Entity(1), Entity(777)
        self.msgs = {}                                # search chat: id -> Msg
        self.state = {}                               # result message id -> (query, page, search_no)
        self.delivered_msgs = []
        self.ids = itertools.count(100)
        self.tokens = {}
        self.stable_data = stable_data
        self.nav_answer_delay = nav_answer_delay
        self.log = []                                 # ("search", q) / ("nav", mid, page) / ("press", ...)
        self.searches = 0

    # ---- helpers
    def data_for(self, query, index, search_no):
        return f"dl_{abs(hash((query, index))) % 10**8}" + ("" if self.stable_data else f"x{search_no}")

    def keyboard(self, query, page, search_no):
        items = self.results[query]
        total = max(1, -(-len(items) // PER_PAGE))
        rows = [[Btn(f"[{size}] {title}", self.data_for(query, i, search_no))]
                for i, (title, size) in enumerate(items) if (page - 1) * PER_PAGE <= i < page * PER_PAGE]
        nav = []
        if page > 1:
            nav.append(Btn("⬅️", f"search#{query}#{page - 1}"))
        nav.append(Btn(f"עמוד {page}/{total}", "noop"))
        if page < total:
            nav.append(Btn("➡️", f"search#{query}#{page + 1}"))
        return rows + [nav]

    def render(self, mid):
        query, page, search_no = self.state[mid]
        m = self.msgs[mid]
        m.buttons = self.keyboard(query, page, search_no)
        m.message = f"תוצאות חיפוש עבור {query}\nתוצאות: {len(self.results[query])}"

    def item_at(self, mid, data):
        query, page, search_no = self.state[mid]
        for i, (title, size) in enumerate(self.results[query]):
            if self.data_for(query, i, search_no) == data:
                return title, size, i // PER_PAGE + 1
        return None

    def on_page(self, mid, page):
        """Leave a result message on ``page`` (what the season scan does)."""
        q, _p, n = self.state[mid]
        self.state[mid] = (q, page, n)
        self.render(mid)

    # ---- Telethon client surface used by app.searchgram.SearchGram
    async def get_messages(self, entity, ids=None, limit=None):
        if entity is self.delivery:
            return sorted(self.delivered_msgs, key=lambda m: -m.id)[: limit or 20]
        if ids is not None:
            return self.msgs.get(ids)
        return sorted(self.msgs.values(), key=lambda m: -m.id)[: limit or 20]

    async def send_message(self, entity, text):
        if entity is self.delivery:
            token = text.split(" ", 1)[1]
            title = self.tokens.pop(token)                # a token works once
            sent = Msg(next(self.ids), out=True, text=text)
            media = Msg(next(self.ids), file=File(title, 1))
            self.delivered_msgs += [sent, media]
            self.log.append(("start", title))
            return sent
        query = text
        self.searches += 1
        self.log.append(("search", query))
        sent = Msg(next(self.ids), out=True, text=query)
        self.msgs[sent.id] = sent
        reply = Msg(next(self.ids), reply_to=sent.id)
        self.msgs[reply.id] = reply
        if self.results.get(query):
            self.state[reply.id] = (query, 1, self.searches)
            self.render(reply.id)
        else:
            reply.message, reply.buttons = "לא נמצאו תוצאות", None
        return sent

    async def __call__(self, request):
        assert isinstance(request, GetBotCallbackAnswerRequest)
        mid, data = request.msg_id, request.data.decode()
        m = self.msgs.get(mid)
        if m is None:
            raise tg_errors.MessageIdInvalidError(request=None)
        on_keyboard = any(b.data.decode() == data for row in (m.buttons or []) for b in row)
        if not on_keyboard:
            self.log.append(("refused", mid, data[:24]))
            raise tg_errors.DataInvalidError(request=None)
        if data.startswith("search#"):
            q, _p, n = self.state[mid]
            target = int(data.rsplit("#", 1)[1])
            self.state[mid] = (q, target, n)
            self.render(mid)
            self.log.append(("nav", mid, target))
            await asyncio.sleep(self.nav_answer_delay)
            raise tg_errors.BotResponseTimeoutError(request=None)   # SearchGram never answers page presses
        title, size, page = self.item_at(mid, data)
        token = f"t{len(self.tokens) + len(self.log)}"
        self.tokens[token] = title
        self.log.append(("press", title, page))
        return Answer(f"https://t.me/deliverybot?start={token}")

    # ---- what the service needs at startup
    def service(self):
        from app.searchgram import SearchGram
        sg = SearchGram(self, 1, ["deliverybot"])
        sg.search_chat, sg.search_peer = self.search_chat, self.search_chat
        sg.delivery_entities = {"deliverybot": self.delivery}
        return sg
