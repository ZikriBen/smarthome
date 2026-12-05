"""pkg-0026-r5: Ben's sugar rule = Rami Levy brand, Rami Levy chain only (r26b-2/3); picked[].alternatives (v1.7)."""
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from shopping_helpers import JsonStoreMixin, g, shopping  # noqa: F401,E402
from command_center import shopping_web as sw  # noqa: E402
from grocery import picker as P  # noqa: E402
from grocery.cli import make_adapter  # noqa: E402
from grocery.defaults import load_defaults  # noqa: E402
from grocery.model import Item  # noqa: E402
from grocery.sites import base as SB  # noqa: E402

CC = HERE.parent
FX = HERE / "fixtures"
NUC = FX / "rami-golden-0026" / "nuc-1333-20261026"
D = load_defaults(str(CC / "grocery-defaults.yaml"), None)
RL_SUGAR, SHTUDEN, BADATZ = "7290113460607", "9007829022023", "7290019245315"
SUGAR_TERMS = ("סוכר", "סוכר לבן")


class Filtered:
    """Replays the 1333 capture (size 30) without some product barcodes."""
    def __init__(self, inner, drop=()):
        self.inner, self.drop = inner, set(drop)

    def search(self, term, size=None):
        return [r for r in self.inner.search(term)[: (size or SB.SEARCH_SIZE)] if str(r.get("barcode")) not in self.drop]


def rl_pick(item, drop=()):
    ad, _ = make_adapter("rami_levy", SimpleNamespace(delay=0, size=SB.SEARCH_SIZE, crawl_delay=None, deep_size=None),
                         None, str(NUC), lambda m: None)
    ad.searcher = Filtered(ad.searcher, drop)
    return P.Picker(ad, produce_defaults=D.produce).pick(item)


def typed(term):
    return Item(name=term, terms=[term], source="text")


def picked(p, site="rami_levy"):
    return sw.link_parts(P.build_plan([p], site, "1333", {})["lines"], ["l1"])[1][0]


def all_sugar_items():
    return [("list " + t, D.resolve(t)) for t in SUGAR_TERMS] + [("typed " + t, typed(t)) for t in SUGAR_TERMS]


class R5SugarRamiLevyBrand(unittest.TestCase):
    """Ben 23:26 «סוכר לבן רמי לוי 1 ק"ג, הראשון בסניף»: the store's first 1 kg exact match of brand רמי לוי."""
    def test_real_capture_rami_levy_1kg_auto_first(self):
        for label, it in all_sugar_items():
            x = picked(rl_pick(it))
            self.assertEqual((x["barcode"], x["chosen_by"], x["auto_picked"], x["substituted"]),
                             (RL_SUGAR, "auto_first", True, False), label)

    def test_brand_beats_store_order(self):
        """שטודן listed first: still the Rami Levy 1 kg (brand), never the store's first other brand."""
        ad, _ = make_adapter("rami_levy", SimpleNamespace(delay=0, size=SB.SEARCH_SIZE, crawl_delay=None,
                                                          deep_size=None), None, str(NUC), lambda m: None)
        inner = Filtered(ad.searcher)

        def swapped(t, size=None):
            rows = inner.search(t, size)
            return [r for r in rows if str(r.get("barcode")) == SHTUDEN] + \
                   [r for r in rows if str(r.get("barcode")) != SHTUDEN]
        ad.searcher = SimpleNamespace(search=swapped)
        for label, it in all_sugar_items():
            self.assertEqual(P.Picker(ad, produce_defaults=D.produce).pick(it).chosen.p.link_code, RL_SUGAR, label)

    def test_rami_levy_name_first_then_rami_levy_brand(self):
        """Without the 'רמי לוי' named product, the next Rami Levy-brand 1 kg (בד"ץ, brand רמי לוי שיווק) wins."""
        x = picked(rl_pick(D.resolve("סוכר"), drop=[RL_SUGAR]))
        self.assertEqual((x["barcode"], x["chosen_by"], x["auto_picked"]), (BADATZ, "auto_first", True))

    def test_no_rami_levy_brand_falls_back_to_first_1kg_as_substitute(self):
        for label, it in all_sugar_items():
            p = rl_pick(it, drop=[RL_SUGAR, BADATZ])
            x = picked(p)
            self.assertEqual((x["barcode"], x["chosen_by"], x["auto_picked"], x["substituted"]),
                             (SHTUDEN, "substitute", False, True), label)
            self.assertEqual((x["substitute_for"]["name"], x["substitute_for"]["size"], x["substitute_for"]["size_source"]),
                             ('סוכר לבן רמי לוי 1 ק"ג', '1 ק"ג', "rule"), label)
            self.assertTrue(any(f.startswith(P.SUBST_FLAG) for f in p.flags), label)

    def test_a_pin_still_wins(self):
        it = D.resolve("סוכר")
        it.pinned = {"rami_levy": str(json.loads((NUC / "s25.json").read_text(encoding="utf-8"))["data"][1]["id"])}
        self.assertEqual(picked(rl_pick(it))["chosen_by"], "pinned")


# ---- r26b-3: other chains keep their r3 behaviour (synthetic rows in each chain's real response format) ----
SUGAR_ROWS = [   # store order; prices make price-choice and store-order differ
    ("סוכר לבן 1 ק\"ג סוגת", 3.90), ("סוכר לבן 1 ק\"ג", 2.90), ("סוכר לבן 2 ק\"ג", 5.00),
    ("סוכר לבן 1 ק\"ג רמי לוי", 3.30), ("סוכר חום 1 ק\"ג", 9.00)]


def shufersal_fx(td):
    tpl = json.load(open(FX / "grocery-real-20261020" / "shufersal" / "q01.json", encoding="utf-8"))["results"][0]
    rows = []
    for i, (name, price) in enumerate(SUGAR_ROWS):
        r = copy.deepcopy(tpl)
        r.update({"code": f"P_99{i:05d}", "name": name, "description": name, "manufacturer": "",
                  "unitDescription": "", "effectivePrice": None, "promotionMsg": None,
                  "price": dict(tpl["price"], value=price, formattedValue=f"{price} ₪")})
        rows.append(r)
    return _write(td, "shufersal", {"results": rows})


def super_hist_fx(td):
    tpl = json.load(open(FX / "super-hist" / "search_snacks.json", encoding="utf-8"))["data"][0]
    rows = []
    for i, (name, price) in enumerate(SUGAR_ROWS):
        r = dict(tpl, product_id=str(990000 + i), name=name, price=f"₪{price:.2f}", price_number=f"{price:.4f}",
                 special=False, tax=f"₪{price:.2f}", bgfnribbon_text=False, href="", thumb="")
        rows.append(r)
    return _write(td, "super_hist", {"data": rows})


def _write(td, site, body):
    d = os.path.join(td, site)
    os.makedirs(d)
    json.dump(body, open(os.path.join(d, "q.json"), "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({t: "q.json" for t in SUGAR_TERMS}, open(os.path.join(d, "index.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    return d


def chain_picks(site, fx):
    out = {}
    for label, it in all_sugar_items():
        ad, _ = make_adapter(site, SimpleNamespace(delay=0, size=10, crawl_delay=None, deep_size=None), None, fx,
                             lambda m: None)
        p = P.Picker(ad, produce_defaults=D.produce).pick(it)
        out[label] = p.chosen.p.link_code if p.chosen else None
    return out


# Picks of the SAME scenario recorded on e642a59 AND r3 (74fb023) with work/chain_sugar_r3.py: identical on both
# (best unit price = the 2 kg bag). r4 changed them to the store's first row (r26b-3); r5 restores them.
R3_CHAIN = {
    "shufersal": {k: "P_9900002" for k in ("list סוכר", "list סוכר לבן", "typed סוכר", "typed סוכר לבן")},
    "super_hist": {k: "990002" for k in ("list סוכר", "list סוכר לבן", "typed סוכר", "typed סוכר לבן")},
}


class R5SugarRuleOnlyOnRamiLevy(unittest.TestCase):
    def test_rule_is_scoped_to_rami_levy(self):
        self.assertEqual({k: v["site"] for k, v in P.STORE_FIRST.items()}, {"סוכר": "rami_levy", "סוכר לבן": "rami_levy"})

    def test_shufersal_sugar_as_r3(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(chain_picks("shufersal", shufersal_fx(td)), R3_CHAIN["shufersal"])

    def test_super_hist_sugar_as_r3(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(chain_picks("super_hist", super_hist_fx(td)), R3_CHAIN["super_hist"])


class R5Alternatives(unittest.TestCase):
    """בודק UX note: picked[].alternatives = how many OTHER same-size exact candidates there were (badge if > 0)."""
    def test_sugar_has_other_same_size_exact_candidates(self):
        x = picked(rl_pick(D.resolve("סוכר")))
        self.assertIsInstance(x["alternatives"], int)
        self.assertGreaterEqual(x["alternatives"], 2)          # שטודן, בד"ץ, … 1 ק"ג
        self.assertEqual(x["chosen_by"], "auto_first")        # chosen_by meaning unchanged

    def test_by_weight_and_unique_have_zero(self):
        self.assertEqual(picked(rl_pick(D.resolve("עגבניות")))["alternatives"], 0)

    def test_every_picked_line_has_it_and_old_lines_default_to_zero(self):
        for t in ("חלב", "שמנת מתוקה", "אורז"):
            x = picked(rl_pick(typed(t)))
            self.assertIsInstance(x["alternatives"], int, t)
            self.assertGreaterEqual(x["alternatives"], 0, t)
        line = dict(P.build_plan([rl_pick(D.resolve("חלב"))], "rami_levy", "1333", {})["lines"][0])
        line.pop("same_size_alternatives", None)   # a plan line from before r5
        self.assertEqual(sw.link_parts([line], ["l1"])[1][0]["alternatives"], 0)


if __name__ == "__main__":
    unittest.main()
