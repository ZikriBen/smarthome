"""0026 Rami Levy matcher + cart response (ilui-1 fixes 1-7). Offline: real cached responses trimmed into
tests/fixtures/rami-golden-0026 (NUC read-only captures 19-20.10.2026, and nuc-1333-20261026 = 22 golden terms,
store 1333, size 30, captured 26.10.2026), no network."""
import ast
import json
import os
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shopping_helpers import JsonStoreMixin, g, shopping  # noqa: F401,E402  (fake database)
from command_center import shopping_web as sw  # noqa: E402
from grocery import picker as P  # noqa: E402
from grocery.cli import make_adapter  # noqa: E402
from grocery.defaults import load_defaults  # noqa: E402
from grocery.model import Item  # noqa: E402
from grocery.sites import rami_levy as RL  # noqa: E402
from grocery.sites import base as SB  # noqa: E402

HERE = Path(__file__).resolve().parent
CC = HERE.parent
FX = HERE / "fixtures" / "rami-golden-0026"
D = load_defaults(str(CC / "grocery-defaults.yaml"), None)


def picker(fx):
    ad, _ = make_adapter("rami_levy", SimpleNamespace(delay=0, size=SB.SEARCH_SIZE, crawl_delay=None, deep_size=None),
                         None, str(FX / fx), lambda m: None)
    return P.Picker(ad, produce_defaults=D.produce)


class FakeClient:
    def __init__(self):
        self.calls = []

    def request_json(self, method, url, headers, body=None):
        self.calls.append((method, url, body))
        return {"data": []}


# ---------------------------------------------------------------- fix 1: one store, one place
class StoreConfig(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.pop("GROCERY_STORE", None)

    def tearDown(self):
        os.environ.pop("GROCERY_STORE", None)
        if self.old is not None:
            os.environ["GROCERY_STORE"] = self.old

    def test_store_config_default_and_env(self):
        self.assertEqual(RL.store_config(), (RL.STORE_DEFAULT, "default"))
        self.assertEqual(RL.STORE_DEFAULT, RL.BEN_STORE)          # Ben's store, confirmed 26.10
        os.environ["GROCERY_STORE"] = "412"
        self.assertEqual(RL.store_config(), ("412", "env"))
        self.assertEqual(RL.RamiLevyAdapter().store, "412")

    def test_search_stock_and_link_use_the_same_store(self):
        os.environ["GROCERY_STORE"] = "412"
        ad = RL.RamiLevyAdapter()
        fc = FakeClient()
        ad.make_live_searcher(fc).search("חלב")
        self.assertEqual(fc.calls[0][2]["store"], "412")
        raw = {"id": 1, "name": "חלב", "price": {"price": 5}, "available_in": [412], "barcode": "1"}
        self.assertTrue(ad.normalize(raw).available)
        self.assertFalse(ad.normalize(dict(raw, available_in=[1333])).available)

    def test_no_hard_coded_store_ids_outside_the_config_line(self):
        hits = []
        for root in (CC / "grocery", CC / "command_center"):
            for f in root.rglob("*.py"):
                text = f.read_text(encoding="utf-8")
                tree = ast.parse(text)
                doc_end = tree.body[0].end_lineno if tree.body and isinstance(tree.body[0], ast.Expr) and \
                    isinstance(getattr(tree.body[0], "value", None), ast.Constant) else 0   # module docstring = history
                for n, line in enumerate(text.splitlines(), 1):
                    if n <= doc_end or line.lstrip().startswith("#"):
                        continue
                    if re.search(r"(?<!\d)(1333|331)(?!\d)", line) and "BEN_STORE =" not in line \
                            and "GUEST_STORE =" not in line:
                        hits.append(f"{f.relative_to(CC)}:{n}")
        self.assertEqual(hits, [])


# ---------------------------------------------------------------- fix 3: page size 30
class SearchSize(unittest.TestCase):
    def test_default_size_is_30(self):
        self.assertEqual(SB.SEARCH_SIZE, 30)
        fc = FakeClient()
        RL.RamiLevyAdapter(store="1").make_live_searcher(fc).search("חלב")
        self.assertEqual(fc.calls[0][2]["size"], 30)

    def test_cc_runs_use_the_adapter_size(self):
        src = (CC / "grocery" / "api.py").read_text(encoding="utf-8")
        self.assertNotIn("size=10", src)                      # CC runs leave the page size to the adapter
        self.assertEqual(RL.RamiLevyAdapter.search_size, 30)
        ad, mode = make_adapter("rami_levy", SimpleNamespace(delay=0, size=None, crawl_delay=None, deep_size=None),
                                "1", None, lambda m: None)    # live searcher object only; nothing is requested
        self.assertEqual((mode, ad.searcher.size), ("live", 30))


# ---------------------------------------------------------------- fix 2: singular retry (free text only)
class Singular(unittest.TestCase):
    def test_variants(self):
        sv = P.singular_variants
        self.assertEqual(sv("מלפפונים"), ["מלפפון"])
        self.assertEqual(sv("בצלים"), ["בצל"])
        self.assertEqual(sv("תפוחי אדמה"), ["תפוח אדמה"])
        self.assertEqual(sv("ביצים"), ["ביצה"])            # irregular, never 'ביץ'
        self.assertEqual(sv("עגבניות")[:2], ["עגבניה", "עגבנייה"])
        for word in ("חלב", "מים", "ענבים", "אטריות", "שמרים"):
            self.assertEqual(sv(word), [], word)

    def test_plural_free_text_finds_fresh_cucumber(self):
        p = picker("331-search").pick(Item(name="מלפפונים", terms=["מלפפונים"], source="text"))
        self.assertIsNotNone(p.chosen)
        self.assertEqual(p.chosen.p.link_code, "101")
        self.assertIn("מלפפון", p.terms_used)

    def test_defaults_items_are_not_singularized(self):
        it = D.resolve("ביצים")
        self.assertEqual(it.source, "defaults")
        p = picker("1333").pick(it)
        self.assertNotIn("ביצה", p.terms_used)
        self.assertNotIn("ביץ", p.terms_used)


# ---------------------------------------------------------------- fix 4: exact loose produce
class LooseProduce(unittest.TestCase):
    def test_exact_loose_name_wins_over_pickles(self):
        pk = picker("331-search")
        p = pk.pick(Item(name="מלפפון", terms=["מלפפון"], source="text"))
        self.assertEqual(p.chosen.p.link_code, "101")
        self.assertTrue(any("exact loose produce" in r for r in p.chosen.reasons))


# ---------------------------------------------------------------- fix 5: ambiguity defaults
class FakeSearcher:
    def __init__(self, rows):
        self.rows = rows

    def search(self, term, size=None):
        return self.rows


def _row(i, name, price):
    return {"id": i, "barcode": str(9000 + i), "name": name, "price": {"price": price}, "available_in": [7],
            "department_id": 50, "gs": {"BrandName": "x"}}


class Ambiguity(unittest.TestCase):
    def _pick(self, text):
        ad = RL.RamiLevyAdapter(searcher=FakeSearcher([_row(1, f"{text} טבעי 200 גרם", 3.0),
                                                       _row(2, f"{text} מארז 8 יח", 12.0)]), store="7")
        return P.Picker(ad, produce_defaults=D.produce).pick(D.resolve(text))

    def test_yogurt_and_hummus_auto_pick_the_first_store_result(self):
        """r1, Ben 26.10: bare יוגורט/חומוס -> no needs_choice; the site's first result, marked auto_picked."""
        for t in ("יוגורט", "חומוס"):
            p = self._pick(t)
            self.assertFalse(p.needs_choice, t)
            self.assertTrue(p.auto_picked, t)
            self.assertEqual(p.chosen.p.link_code, "9001", t)          # first in site order, not the cheapest

    def test_bare_eggs_without_a_default_still_ask(self):
        ad = RL.RamiLevyAdapter(searcher=FakeSearcher([_row(1, "ביצים 12 יח", 18.0), _row(2, "ביצים 30 יח", 32.0)]),
                                store="7")
        p = P.Picker(ad).pick(Item(name="ביצים", terms=["ביצים"], source="text"))
        self.assertTrue(p.needs_choice)
        self.assertFalse(p.auto_picked)

    def test_eggs_follow_bens_default_30_pack(self):
        p = picker("1333").pick(D.resolve("ביצים"))
        self.assertFalse(p.needs_choice)
        self.assertEqual(p.chosen.p.link_code, "742259241949")      # ביצים 30יח בינוני M (store 1333 capture)


# ---------------------------------------------------------------- fixes 6 + 7 + picked: web shape
class Shape(unittest.TestCase):
    def line(self, **kw):
        base = {"item": "חלב", "input": "חלב", "product_id": "1", "product_name": "חלב 3%", "brand": "רמי לוי",
                "price": 7.1, "qty": 2, "confidence": "high", "flags": [], "to_check": False, "needs_choice": False,
                "pack": "1 ליטר", "unit_price": 7.1, "link_code": "7290001794852", "link_qty": 2, "stats": {}}
        base.update(kw)
        return base

    def result(self):
        lines = [self.line(),
                 self.line(item="יוגורט", needs_choice=True, confidence="low", link_code="1", product_name="יוגורט"),
                 self.line(item="קולה", product_id=None, price=None, product_name=None, link_code=None,
                           confidence="none", to_check=True, stats={"seen": 5}),
                 self.line(item="ביצים", product_id=None, price=None, product_name=None, link_code=None,
                           confidence="none", to_check=True, stats={"seen": 10, "not_in_store": 9}),
                 self.line(item="פטריות", confidence="low"),
                 self.line(item="שמנת", product_id=None, price=None, product_name=None, link_code=None,
                           confidence="none", to_check=True, error="HTTP 429"),
                 self.line(item="שמנת מתוקה", brand="השף הלבן", brand_wanted=["יטבתה"], product_name="שמנת השף הלבן",
                           link_code="7290004125738", price=6.5)]
        r = {"items": len(lines), "site_errors": {}, "blocked": {}, "urls": {}, "result": {}, "lines": {"rami_levy": lines}}
        ids = [f"L{i}" for i in range(len(lines))]
        return sw.build_result(r, ["rami_levy"], {}, {}, line_ids=ids)

    def test_skipped_lists_every_excluded_line_with_a_closed_reason(self):
        _res, carts = self.result()
        sk = carts["rami_levy"]["all"]["skipped"]
        got = {x["line_id"]: x["reason_code"] for x in sk}
        self.assertEqual(got, {"L1": "ambiguous", "L2": "not_found", "L3": "out_of_stock", "L4": "low_confidence",
                               "L5": "limit"})
        self.assertTrue(set(got.values()) <= set(sw.SKIP_REASONS))
        self.assertTrue(all(x["text"] and "reason" in x for x in sk))
        url = carts["rami_levy"]["all"]["urls"][0]
        self.assertNotIn("items=1,", url.replace("?", "&").replace(";", "&"))   # the ambiguous guess is NOT linked
        self.assertIn("7290001794852,2", url)

    def test_picked_exposes_the_chosen_product(self):
        _res, carts = self.result()
        pk = carts["rami_levy"]["all"]["picked"]
        self.assertEqual([x["line_id"] for x in pk], ["L0", "L6"])
        milk = pk[0]
        self.assertEqual(milk, {"line_id": "L0", "text": "חלב", "name": "חלב 3%", "barcode": "7290001794852",
                                "brand": "רמי לוי", "size": "1 ליטר", "price_agorot": 710, "qty": 2,
                                "substituted": False, "auto_picked": False, "substitute_for": None,   # r1 keys
                                "by_weight": False, "unit": "unit", "low_confidence": False,      # r3 keys
                                "chosen_by": "default_price", "alternatives": 0})                   # r4, r5 keys
        self.assertTrue(pk[1]["substituted"])
        self.assertNotIn("image", json.dumps(pk))

    def test_rami_cart_replaces(self):       # r6: Ben's report 2026-10-27 (was: does not claim replace)
        res, _ = self.result()
        self.assertIs(res["sites"]["rami_levy"]["cart"]["replaces_cart"], True)


class CartResponse(JsonStoreMixin, unittest.TestCase):
    """The /v1/shopping/cart dict for a Rami Levy link (handler function, stored job extra)."""

    def test_cart_fields(self):
        _res, carts = Shape().result()
        extra = {"web": {"sites": {"rami_levy": {"status": "ok"}}}, "web_carts": carts}
        with mock.patch.object(sw, "_enabled", lambda: None), \
                mock.patch.object(sw, "_row", lambda j: {"job_id": j}), \
                mock.patch.object(sw, "_run", lambda j: ("done", None, {"extra": extra})):
            j = sw.cart({"job_id": "a" * 12, "site": "rami_levy"}, {})
        self.assertIs(j["replaces_cart"], True)                         # r6: Ben's report 2026-10-27
        self.assertEqual(j["warning_code"], "replaces_existing_cart")
        self.assertEqual(j["warning"], sw.RAMI_REPLACE_WARNING)
        self.assertEqual(j["warning"], R6_WARNING)
        self.assertNotRegex(j["warning"], r"(?<![א-ת])(רוקן|פתח|התחבר|בחר)(?![א-ת])")
        self.assertEqual(j["note"], sw.RAMI_REPLACE_WARNING)           # old field kept, same text
        for k in ("urls", "parts", "items_in_link", "not_in_link", "skipped", "picked", "store", "store_source"):
            self.assertIn(k, j)
        self.assertEqual(j["items_in_link"], 2)
        self.assertEqual(len(j["skipped"]), 5)


# ---------------------------------------------------------------- golden (cached real cases)
GOLDEN = [  # (term, fixture set, accepted barcodes)
    ("חלב", "1333", {"7290001794852", "7290004131074"}),
    ("ביצים", "1333", {"742259241949", "742259241956"}),               # Ben's default: 30-pack (M or L)
    ("גבינה לבנה", "1333", {"7290000048185", "7290004127800"}),
    ("שמנת מתוקה", "1333", {"7290105368904", "7290104728310", "7290004125738"}),   # cheaper equivalent, exposed
    ("חלב", "331-search", {"7290001794852", "7290004131074"}),
    ("מלפפונים", "331-search", {"101"}),
    ("סוכר", "331-search", {"7290113460607"}),
    ("חלב", "331", {"7290001794852", "7290004131074"}),
    ("ביצים", "331", {"742259241949", "742259241932"}),              # no 30 in this capture: Ben's 18 fallback
    ("ביצים", "331-search", {"742259241949", "742259241901"}),       # no 30/18 in this capture: 12 fallback
    ("גבינה לבנה", "331", {"7290000048185", "7290004127800"}),
    ("שמנת מתוקה", "331", {"7290105368904", "7290104728310"}),
]


class Golden(unittest.TestCase):
    def test_cached_golden_cases(self):
        from grocery import weekly as W
        passed, report = 0, []
        for term, fx, ok in GOLDEN:
            p = picker(fx).pick(D.resolve(term))
            bc = p.chosen.p.link_code if p.chosen else None
            hit = bc in ok and W.usable(p)
            passed += hit
            report.append((term, fx, bc, hit))
        self.assertEqual(passed, len(GOLDEN), report)


# ---------------------------------------------------------------- real 1333 capture (26.10): size-30 regressions
NUC = "nuc-1333-20261026"


class Trunc:
    """Replays the capture truncated to the requested size, like the live site."""
    def __init__(self, inner, default):
        self.inner, self.default = inner, default

    def search(self, term, size=None):
        return self.inner.search(term)[: (size or self.default)]


def nuc_pick(term):
    pk = picker(NUC)
    pk.adapter.searcher = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)
    return pk.pick(Item(name=term, terms=[term], source="text"))


class RealCapture1333(unittest.TestCase):
    def test_fixture_is_the_1333_capture(self):
        idx = json.loads((FX / NUC / "index.json").read_text(encoding="utf-8"))
        self.assertEqual((idx["_store"], idx["_size"]), ("1333", 30))
        self.assertEqual(len([k for k in idx if not k.startswith("_")]), 25)     # r1: + s23-s25

    def test_prefix_strip_needs_a_word_start(self):
        """'במבה' must not match 'עמבה' through the ב-prefix strip ('מבה' is mid-word there)."""
        p = nuc_pick("במבה")
        self.assertEqual(p.chosen.p.link_code, "7290000066318", p.chosen.p.name)

    def test_unit_price_compared_within_the_best_name_tier(self):
        """30 results bring in 'שמן חמניות 3L x6': a half-name match must not win on price over canola."""
        p = nuc_pick("שמן קנולה")
        self.assertIsNotNone(p.chosen)
        self.assertIn("קנולה", p.chosen.p.name)
        self.assertFalse(p.needs_choice)

    def test_eggs_ben_default_30_pack_from_the_1333_capture(self):
        from grocery import weekly as W
        pk = picker(NUC)
        pk.adapter.searcher = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)
        p = pk.pick(D.resolve("ביצים"))
        self.assertEqual(p.chosen.p.link_code, "742259241949")
        self.assertTrue(W.usable(p))

    def test_picked_from_the_capture_exposes_the_exact_product(self):
        pk = picker(NUC)
        pk.adapter.searcher = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)
        plan = P.build_plan([pk.pick(D.resolve(t)) for t in ("חלב", "יוגורט", "קפה נמס זהב")],
                            "rami_levy", "1333", {})
        _use, picked, skipped = sw.link_parts(plan["lines"], ["l1", "l2", "l3"])
        self.assertEqual([(x["line_id"], x["barcode"], x["price_agorot"], x["brand"]) for x in picked[:1]],
                         [("l1", "7290001794852", 710, "רמי לוי שיווק השקמה")])        # brand trimmed
        self.assertEqual((picked[1]["line_id"], picked[1]["auto_picked"]), ("l2", True))   # r1: Ben's rule
        self.assertEqual([(x["line_id"], x["reason_code"]) for x in skipped], [("l3", "not_found")])  # not captured


# ---------------------------------------------------------------- r1: Ben's decisions 26.10 (auto-pick, equivalents)
class AutoFirst(unittest.TestCase):
    FIRST = {"יוגורט": "7290102395231", "חומוס": "7290120860155", "אורז": "7290017406367",
             "פסטה": "7290019246114", "קפה שחור": "7290018711095"}

    def test_bare_terms_take_the_first_result_in_store_order(self):
        from grocery import weekly as W
        for term, bc in self.FIRST.items():
            p = nuc_pick(term)
            self.assertEqual(p.chosen.p.link_code if p.chosen else None, bc, term)
            self.assertFalse(p.needs_choice, term)
            self.assertTrue(p.auto_picked, term)
            self.assertTrue(W.usable(p), term)

    def test_black_coffee_also_searches_turkish(self):
        p = nuc_pick("קפה שחור")
        self.assertIn("קפה טורקי", p.terms_used)
        self.assertIn("טורקי", p.chosen.p.name)

    def test_auto_picked_is_exposed_in_picked(self):
        plan = P.build_plan([nuc_pick("אורז"), nuc_pick("חלב")], "rami_levy", "1333", {})
        _use, picked, _sk = sw.link_parts(plan["lines"], ["l1", "l2"])
        # r4: typed (free-text) חלב = the store's first exact match -> auto_first too; list-flow חלב is not
        self.assertEqual([(x["line_id"], x["auto_picked"]) for x in picked], [("l1", True), ("l2", True)])
        lst = sw.link_parts(P.build_plan([nuc_item_pick(D.resolve("חלב"))], "rami_levy", "1333", {})["lines"], ["l3"])
        self.assertEqual((lst[1][0]["auto_picked"], lst[1][0]["chosen_by"]), (False, "default_price"))


class NoPriceSubstitution(unittest.TestCase):
    """r2 (Ben: «אם המוצר שביקשת לא קיים… מותג שווה ערך באותו גודל בסדר»): never substitute because of price.
    Among same-size exact matches the store's first one wins; a different size still competes on unit price."""
    FIRST = {"שמן קנולה": "7290020080059", "סוכר": "7290113460607", "טחינה": "7290016781045",
             "שמנת מתוקה": "7290004125738"}

    def test_same_size_cheaper_brand_does_not_beat_the_first_exact_match(self):
        for term, bc in self.FIRST.items():
            p = nuc_pick(term)
            self.assertEqual(p.chosen.p.link_code, bc, term)
            self.assertIsNone(p.substitute_for, term)

    def test_list_sugar_default_rami_levy_1kg_wins_over_cheaper_shtuden(self):
        """The default product exists in 1333 -> it wins; no substitution, whatever the price."""
        import tempfile
        from grocery import learn as L
        rl_id = str(json.loads((FX / NUC / "s25.json").read_text(encoding="utf-8"))["data"][0]["id"])
        with tempfile.TemporaryDirectory() as td:
            user = os.path.join(td, "defaults.user.yaml")
            L.learn_preference("סוכר", {"pin": {"rami_levy": rl_id}, "pin_size": {"rami_levy": "1 ק\"ג"}},
                               defaults_path=str(CC / "grocery-defaults.yaml"), user_path=user, today="2026-10-26")
            p = nuc_item_pick(load_defaults(str(CC / "grocery-defaults.yaml"), user).resolve("סוכר"))
        self.assertEqual(p.chosen.p.link_code, "7290113460607")          # not שטודן 9007829022023 (2.90)
        x = sw.link_parts(P.build_plan([p], "rami_levy", "1333", {})["lines"], ["l1"])[1][0]
        self.assertEqual((x["substituted"], x["substitute_for"]), (False, None))

    def test_list_sugar_without_a_default_product_is_never_marked_a_substitute(self):
        p = nuc_item_pick(D.resolve("סוכר"))
        self.assertIsNone(p.substitute_for)
        x = sw.link_parts(P.build_plan([p], "rami_levy", "1333", {})["lines"], ["l1"])[1][0]
        self.assertEqual((x["substituted"], x["substitute_for"]), (False, None))

    def test_a_different_size_still_competes_on_unit_price(self):
        self.assertEqual(nuc_pick("במבה").chosen.p.link_code, "7290000066318")   # 80g, not the 10*25g first


def canola_item(**kw):
    return Item(name="שמן קנולה", terms=["שמן קנולה"], keywords=["שמן קנולה"], source="defaults", **kw)


def nuc_item_pick(item):
    pk = picker(NUC)
    pk.adapter.searcher = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)
    return pk.pick(item)


class PinnedSize(unittest.TestCase):
    """r2: a pinned product that is missing from the store -> same-size equivalent only if its size is stored."""
    def test_pinned_missing_with_a_stored_size_takes_a_same_size_equivalent(self):
        p = nuc_item_pick(canola_item(pinned={"rami_levy": "999999"}, pinned_size={"rami_levy": ("l", 1.0)}))
        self.assertIsNotNone(p.chosen)
        self.assertEqual((p.chosen.p.pack.unit, p.chosen.p.pack.amount), ("l", 1.0))
        self.assertEqual(p.chosen.p.link_code, "7290020080059")           # first exact 1L canola in store order
        self.assertEqual(p.substitute_for["product_id"], "999999")
        plan = P.build_plan([p], "rami_levy", "1333", {})
        use, picked, skipped = sw.link_parts(plan["lines"], ["l1"])
        self.assertEqual(skipped, [])
        self.assertTrue(picked[0]["substituted"])
        self.assertEqual(picked[0]["substitute_for"]["product_id"], "999999")
        self.assertEqual(picked[0]["substitute_for"]["size"], "1 ליטר")

    def test_pinned_missing_without_a_size_is_skipped_as_before(self):
        p = nuc_item_pick(canola_item(pinned={"rami_levy": "999999"}))
        self.assertIsNone(p.chosen)
        self.assertIsNone(p.substitute_for)
        plan = P.build_plan([p], "rami_levy", "1333", {})
        _use, picked, skipped = sw.link_parts(plan["lines"], ["l1"])
        self.assertEqual((picked, [x["reason_code"] for x in skipped]), ([], ["not_found"]))

    def test_pinned_present_wins_even_when_a_cheaper_same_size_exists(self):
        pid = str(json.loads((FX / NUC / "s25.json").read_text(encoding="utf-8"))["data"][0]["id"])  # RL 1kg
        it = Item(name="סוכר", terms=["סוכר לבן"], keywords=["סוכר לבן"], source="defaults",
                  pinned={"rami_levy": pid}, pinned_size={"rami_levy": ("kg", 1.0)})
        p = nuc_item_pick(it)
        self.assertEqual(p.chosen.p.link_code, "7290113460607")
        self.assertIsNone(p.substitute_for)

    def test_schema_pinned_size_parses_text_and_mapping(self):
        from grocery.listfile import ListError, parse_intent
        self.assertEqual(parse_intent({"pinned_size": {"rami_levy": "1 ליטר"}}, "t")["pinned_size"],
                         {"rami_levy": ("l", 1.0)})
        self.assertEqual(parse_intent({"pinned_size": {"rami_levy": {"amount": 500, "unit": "g"}}}, "t")["pinned_size"],
                         {"rami_levy": ("kg", 0.5)})
        with self.assertRaises(ListError):
            parse_intent({"pinned_size": {"rami_levy": "גדול"}}, "t")
        it = D.resolve("סוכר")
        self.assertEqual(it.pinned_size, {})                           # backward compatible: absent = {}

    def test_learn_pin_size_is_stored_with_the_pin(self):
        import tempfile
        from grocery import learn as L
        with tempfile.TemporaryDirectory() as td:
            user = os.path.join(td, "defaults.user.yaml")
            L.learn_preference("סוכר", {"pin": {"rami_levy": "351639"}, "pin_size": {"rami_levy": "1 ק\"ג"}},
                               defaults_path=str(CC / "grocery-defaults.yaml"), user_path=user, today="2026-10-26")
            d = load_defaults(str(CC / "grocery-defaults.yaml"), user)
            it = d.resolve("סוכר")
            self.assertEqual((it.pinned_for("rami_levy"), it.pinned_size), ("351639", {"rami_levy": ("kg", 1.0)}))
            L.learn_preference("סוכר", {"unpin": ["rami_levy"]}, defaults_path=str(CC / "grocery-defaults.yaml"),
                               user_path=user, today="2026-10-26")
            self.assertEqual(load_defaults(str(CC / "grocery-defaults.yaml"), user).resolve("סוכר").pinned_size, {})


class Loose1333(unittest.TestCase):
    """r1: s23-s25 (עגבניה / מלפפון / סוכר לבן at 1333): loose produce over baby cucumbers and pickles."""
    def _list(self, term):
        pk = picker(NUC)
        pk.adapter.searcher = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)
        return pk.pick(D.resolve(term))

    def test_list_tomatoes_and_cucumbers_take_the_loose_produce(self):
        from grocery import weekly as W
        for term, code in (("עגבניות", "100"), ("מלפפונים", "101"), ("עגבניה", "100"), ("מלפפון", "101")):
            p = self._list(term)
            self.assertEqual(p.chosen.p.link_code if p.chosen else None, code, term)
            self.assertTrue(p.chosen.p.by_weight, term)
            self.assertTrue(W.usable(p), term)

    def test_typed_plural_retries_the_singular_and_takes_the_loose_produce(self):
        for term, code in (("עגבניות", "100"), ("מלפפונים", "101")):
            p = nuc_pick(term)
            self.assertEqual(p.chosen.p.link_code if p.chosen else None, code, (term, p.flags))


# ---------------------------------------------------------------- r3: by_weight / unit / low_confidence, size cache
class PickedR3Fields(unittest.TestCase):
    def _picked(self, picks):
        plan = P.build_plan(picks, "rami_levy", "1333", {})
        return sw.link_parts(plan["lines"], [f"l{i}" for i in range(len(picks))])[1]

    def test_loose_produce_is_by_weight_in_kg(self):
        pk = picker(NUC)
        pk.adapter.searcher = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)
        tom, milk = self._picked([pk.pick(D.resolve("עגבניות")), pk.pick(D.resolve("חלב"))])
        self.assertEqual((tom["barcode"], tom["by_weight"], tom["unit"]), ("100", True, "kg"))
        self.assertEqual((milk["by_weight"], milk["unit"], milk["low_confidence"]), (False, "unit", False))
        self.assertIn(tom["unit"], sw.PICKED_UNITS)

    def test_low_confidence_rule(self):
        line = Shape().line
        lc = sw._low_confidence
        self.assertFalse(lc(line(match=1.0, confidence="high")))
        self.assertFalse(lc(line(match=1.0, confidence="medium")))     # free text, exact name: not low
        self.assertTrue(lc(line(match=0.5, confidence="medium")))      # partial name match
        self.assertTrue(lc(line(match=1.0, confidence="low")))
        self.assertFalse(lc(line(confidence="high")))                  # old plans without `match`

    def test_exact_free_text_pick_is_not_low_confidence(self):
        (x,) = self._picked([nuc_pick("שמן קנולה")])
        self.assertFalse(x["low_confidence"])


class PinSizeCache(unittest.TestCase):
    """r3: a pinned product seen in the store has its size cached in CC's own state (not defaults.user.yaml);
    when the pin is later missing, the cached size allows a same-size equivalent."""
    def setUp(self):
        import tempfile
        self.td = tempfile.mkdtemp()
        self.old = os.environ.get("GROCERY_STATE_DIR")
        os.environ["GROCERY_STATE_DIR"] = self.td
        self.rl_id = str(json.loads((FX / NUC / "s25.json").read_text(encoding="utf-8"))["data"][0]["id"])

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)
        if self.old is None:
            os.environ.pop("GROCERY_STATE_DIR", None)
        else:
            os.environ["GROCERY_STATE_DIR"] = self.old

    def sugar(self):
        return Item(name="סוכר", terms=["סוכר לבן"], keywords=["סוכר לבן"], source="defaults",
                    pinned={"rami_levy": self.rl_id})

    def test_found_pin_caches_its_size_and_a_later_miss_uses_it(self):
        from grocery import pin_sizes as PS
        p = nuc_item_pick(self.sugar())
        self.assertEqual(p.chosen.p.link_code, "7290113460607")
        self.assertEqual(PS.get("rami_levy", self.rl_id), ("kg", 1.0))
        self.assertTrue(os.path.isfile(os.path.join(self.td, PS.FILENAME)))
        pk = picker(NUC)                                   # same store, the pinned row is gone
        inner = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)
        pk.adapter.searcher = SimpleNamespace(search=lambda t, size=None: [
            r for r in inner.search(t, size) if str(r.get("id")) != self.rl_id])
        q = pk.pick(self.sugar())
        self.assertEqual(q.chosen.p.link_code, "9007829022023")          # the other white sugar 1 ק"ג
        self.assertEqual((q.substitute_for["product_id"], q.substitute_for["size_source"]), (self.rl_id, "cache"))
        x = sw.link_parts(P.build_plan([q], "rami_levy", "1333", {})["lines"], ["l1"])[1][0]
        self.assertTrue(x["substituted"])
        self.assertEqual(x["substitute_for"]["size_source"], "cache")

    def test_defaults_size_wins_over_the_cache_and_no_state_dir_means_no_cache(self):
        from grocery import pin_sizes as PS
        PS.put("rami_levy", "999999", "l", 2.0)
        it = Item(name="שמן קנולה", terms=["שמן קנולה"], keywords=["שמן קנולה"], source="defaults",
                  pinned={"rami_levy": "999999"}, pinned_size={"rami_levy": ("l", 1.0)})
        p = nuc_item_pick(it)
        self.assertEqual((p.substitute_for["size"], p.substitute_for["size_source"]), ("1 ליטר", "defaults"))
        os.environ.pop("GROCERY_STATE_DIR", None)
        self.assertIsNone(PS.get("rami_levy", "999999"))
        PS.put("rami_levy", "1", "kg", 1.0)                              # silently disabled, never raises
        self.assertIsNone(PS.get("rami_levy", "1"))


# ---------------------------------------------------------------- r4 (גבאי r26-2..6, בודק-2)
# r6: the r4 conditional merge text is replaced (Ben's report 2026-10-27: the link replaces the existing cart)
R6_WARNING = "פתיחת הקישור תחליף את העגלה הקיימת"


class R4Warning(unittest.TestCase):
    def test_one_text_in_api_and_report(self):
        from grocery import report
        self.assertEqual(sw.RAMI_REPLACE_WARNING, R6_WARNING)
        self.assertEqual(report.LINK_TEXT["rami_levy"][1], R6_WARNING)
        for t in (sw.RAMI_REPLACE_WARNING, report.LINK_TEXT["rami_levy"][1]):
            self.assertNotIn("לרוקן", t)
        self.assertEqual(sw.WARNING_REPLACES, "replaces_existing_cart")


class R4PinSizesHardening(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.td = tempfile.mkdtemp()
        self.old = os.environ.get("GROCERY_STATE_DIR")
        os.environ["GROCERY_STATE_DIR"] = self.td

    def tearDown(self):
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)
        if self.old is None:
            os.environ.pop("GROCERY_STATE_DIR", None)
        else:
            os.environ["GROCERY_STATE_DIR"] = self.old

    def _write(self, obj):
        from grocery import pin_sizes as PS
        with open(os.path.join(self.td, PS.FILENAME), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def test_wrong_shapes_are_treated_as_empty(self):
        from grocery import pin_sizes as PS
        for bad in ({"rami_levy": ["a"]}, {"rami_levy": {"1": ["x"]}}, {"rami_levy": {"1": {"unit": "kg"}}},
                    ["a"], {"rami_levy": {"1": {"unit": "kg", "amount": "nan"}}}, "x"):
            self._write(bad)
            self.assertIsNone(PS.get("rami_levy", "1"), bad)
            PS.put("rami_levy", "2", "kg", 1.0)                       # never raises, repairs the site map
            self.assertEqual(PS.get("rami_levy", "2"), ("kg", 1.0), bad)

    def test_written_with_mode_0640_atomically(self):
        import stat
        from grocery import pin_sizes as PS
        old = os.umask(0o022)
        try:
            PS.put("rami_levy", "1", "l", 1.0)
        finally:
            os.umask(old)
        path = os.path.join(self.td, PS.FILENAME)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
        self.assertEqual(sorted(os.listdir(self.td)), [PS.FILENAME])   # no tmp left behind


CHOSEN = {"עגבניות": "exact", "חלב": "default_price", "סוכר": "auto_first"}   # r4: סוכר per Ben 23:26


class R4ChosenBy(unittest.TestCase):
    """r4 transparency: every picked[] line says how it was chosen (closed enum sw.CHOSEN_BY)."""
    def _list(self, term):
        return nuc_item_pick(D.resolve(term))

    def _picked(self, p):
        return sw.link_parts(P.build_plan([p], "rami_levy", "1333", {})["lines"], ["l1"])[1][0]

    def test_list_flow(self):
        for term, how in CHOSEN.items():
            x = self._picked(self._list(term))
            self.assertEqual(x["chosen_by"], how, term)
            self.assertIn(x["chosen_by"], sw.CHOSEN_BY)
        self.assertEqual(self._picked(self._list("סוכר"))["barcode"], "7290113460607")  # store first, flagged

    def test_free_text_store_first_is_auto_picked(self):
        for term in ("אורז", "שמנת מתוקה", "שמן קנולה"):
            x = self._picked(nuc_pick(term))
            self.assertEqual((x["chosen_by"], x["auto_picked"]), ("auto_first", True), term)
        x = self._picked(nuc_pick("במבה"))                               # another size won on unit price
        self.assertEqual((x["chosen_by"], x["auto_picked"]), ("best_value", False))

    def test_pinned_and_substitute(self):
        rl_id = str(json.loads((FX / NUC / "s25.json").read_text(encoding="utf-8"))["data"][0]["id"])
        pinned = Item(name="סוכר", terms=["סוכר לבן"], keywords=["סוכר לבן"], source="defaults",
                      pinned={"rami_levy": rl_id})
        self.assertEqual(self._picked(nuc_item_pick(pinned))["chosen_by"], "pinned")
        sub = canola_item(pinned={"rami_levy": "999999"}, pinned_size={"rami_levy": ("l", 1.0)})
        x = self._picked(nuc_item_pick(sub))
        self.assertEqual((x["chosen_by"], x["substituted"]), ("substitute", True))


class R4SingularOnlyOnWeak(unittest.TestCase):
    """r26-5: the singular search runs only after a miss / weak plural result."""
    class Rec:
        def __init__(self, by_term):
            self.by_term, self.calls = by_term, []

        def search(self, term, size=None):
            self.calls.append(term)
            return self.by_term.get(term, [])

    def _pick(self, by_term, text):
        rec = self.Rec(by_term)
        ad = RL.RamiLevyAdapter(searcher=rec, store="7")
        p = P.Picker(ad).pick(Item(name=text, terms=[text], source="text"))
        return p, rec.calls

    def test_plural_with_an_exact_product_does_not_search_the_singular(self):
        p, calls = self._pick({"פטריות": [_row(1, "פטריות", 6.0), _row(2, "פטריות חתוכות 250 גרם", 5.0)]}, "פטריות")
        self.assertEqual(calls, ["פטריות"])
        self.assertIsNotNone(p.chosen)

    def test_weak_plural_searches_the_singular(self):
        p, calls = self._pick({"מלפפונים": [_row(1, "מלפפונים במלח 10-12", 8.4)],
                               "מלפפון": [dict(_row(2, "מלפפון", 4.9), prop={"by_kilo": 1})]}, "מלפפונים")
        self.assertEqual(calls[0], "מלפפונים")
        self.assertIn("מלפפון", calls)

    def test_real_capture_typed_plurals_still_take_the_loose_produce(self):
        for term, code in (("עגבניות", "100"), ("מלפפונים", "101")):
            self.assertEqual(nuc_pick(term).chosen.p.link_code, code, term)


if __name__ == "__main__":
    unittest.main()


RL_SUGAR, SHTUDEN = "7290113460607", "9007829022023"


class R4SugarStoreFirst(unittest.TestCase):
    """Ben 26.10 23:26 (via בלבוסטע): «סוכר לבן רמי לוי 1 ק"ג, הראשון בסניף». The household default must not
    choose by price; list and free text give the same product, visibly flagged auto_first."""
    def _picked(self, p):
        return sw.link_parts(P.build_plan([p], "rami_levy", "1333", {})["lines"], ["l1"])[1][0]

    def test_list_and_free_text_agree_on_rami_levy_1kg(self):
        for label, p in (("list סוכר", nuc_item_pick(D.resolve("סוכר"))),
                         ("list סוכר לבן", nuc_item_pick(D.resolve("סוכר לבן"))),
                         ("typed סוכר", nuc_pick("סוכר")), ("typed סוכר לבן", nuc_pick("סוכר לבן"))):
            x = self._picked(p)
            self.assertEqual((x["barcode"], x["chosen_by"], x["auto_picked"], x["substituted"]),
                             (RL_SUGAR, "auto_first", True, False), label)
            self.assertIn("נבחר אוטומטית — הראשון בתוצאות הסניף", p.flags, label)

    def test_store_order_not_price_decides(self):
        """r5 (r26b-2): the Rami Levy 1 kg wins even when listed last -- brand first, then order, never price."""
        pk = picker(NUC)
        inner = Trunc(pk.adapter.searcher, SB.SEARCH_SIZE)

        def swapped(t, size=None):
            rows = list(inner.search(t, size))
            rl = [r for r in rows if str(r.get("barcode")) == RL_SUGAR]
            return [r for r in rows if r not in rl] + rl
        pk.adapter.searcher = SimpleNamespace(search=swapped)
        self.assertEqual(pk.pick(D.resolve("סוכר")).chosen.p.link_code, RL_SUGAR)

    def test_rule_is_code_side_and_only_for_sugar(self):
        self.assertEqual(set(P.STORE_FIRST), {"סוכר", "סוכר לבן"})
        self.assertEqual(self._picked(nuc_item_pick(D.resolve("חלב")))["chosen_by"], "default_price")
