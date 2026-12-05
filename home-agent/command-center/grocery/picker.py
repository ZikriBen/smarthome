"""Shared search -> filter -> score -> pick logic (site-agnostic, works on SiteAdapter + Product)."""
from __future__ import annotations

import dataclasses
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import normalize as N
from . import pin_sizes as PS
from . import relevance as R
from .http import CloudflareBlocked, HttpError, RobotsDisallowed, SessionExpired
from .model import Item, Product

W_NAME, W_PRICE, W_CAT, W_BRAND, W_PREFER = 50.0, 35.0, 15.0, 10.0, 6.0
PEN_UNIT_MISMATCH, PEN_SIZE, PEN_NO_UNITPRICE = 25.0, 30.0, 10.0
W_RANK = 4.0            # free-text items: the site's own relevance order (first hit +4 .. 10th +0.4)
CLOSE_PTS = 3.0         # free-text partial match: a different product this close -> needs_choice
MIN_AUTO = 0.6          # free-text: below this name match the code asks instead of auto-picking
N_CHOICES = 8
W_LOOSE = 30.0          # 0026: by-weight product whose whole name IS the searched word ('מלפפון' code 101)

# 0026 singular retry (free text only, never defaults items): Rami Levy's search for a plural often misses the
# loose produce ('מלפפונים' -> pickles only, 'עגבניות' -> cherry/canned; בודק-1). Irregular forms are explicit;
# NO_SINGULAR words are sold under the plural (or are not plurals), so they are never "singularized".
IRREGULAR_PLURALS = {"ביצים": "ביצה", "עגבניות": "עגבניה", "תפוחים": "תפוח", "תפוחי": "תפוח", "בננות": "בננה",
                     "לחמניות": "לחמניה", "פיתות": "פיתה", "אגסים": "אגס", "שזיפים": "שזיף"}
NO_SINGULAR = {"מים", "ענבים", "אטריות", "שמרים", "חיים", "פתיתים", "עדשים", "גרעינים", "צימוקים", "פירות",
               "ירקות", "חטיפים", "תבלינים", "שקדים", "בוטנים", "אגוזים", "צנימים", "קרקרים", "דגנים"}
FINAL_FORMS = {"כ": "ך", "מ": "ם", "נ": "ן", "פ": "ף", "צ": "ץ"}
# 0026: generic words with several very different products and no household default -> always ask
AMBIGUOUS_TERMS = {"ביצים"}   # r1: only eggs still ask when typed with no household default
# r1 (Ben, 26.10: "תיקחו את הראשון/הנמכר ביותר בסניף ותראו לי מה נבחר"): these bare free-text terms take the
# FIRST product in the site's own result order for the configured store (the catalog API returns no sales or
# popularity field: `preference` is empty in every captured row), marked auto_picked. Extra search terms per term.
AUTO_FIRST = {"יוגורט": [], "חומוס": [], "אורז": [], "פסטה": [], "קפה שחור": ["קפה טורקי"]}
EQUIV_SIZE_TOL = 0.05     # r1: "same size" = same unit and pack amount within 5%
SUBST_FLAG = "שווה ערך באותו גודל"   # r2: prefix of the flag on a pinned-missing equivalent


def _final(w: str) -> str:
    return w[:-1] + FINAL_FORMS.get(w[-1], w[-1]) if w else w


def _singular_word(t: str) -> Optional[str]:
    if t in NO_SINGULAR:
        return None
    if t in IRREGULAR_PLURALS:
        return IRREGULAR_PLURALS[t]
    if len(t) >= 5 and t.endswith("ים"):
        return _final(t[:-2])
    if len(t) >= 5 and t.endswith("ות"):
        return t[:-2] + "ה"
    return None


def auto_first_terms(item) -> List[str]:
    return list(AUTO_FIRST.get(N.norm_text(item.name), []))


# r4/r5 (Ben 26.10 23:26, via בלבוסטע: «סוכר לבן רמי לוי 1 ק"ג, הראשון בסניף»): for these items the household
# default does NOT choose by price. Code-side so it holds without touching defaults.user.yaml. Only on its `site`
# (r26b-3: other chains keep their e642a59/r3 behaviour), list and free text alike, unless pinned:
#   among the exact matches containing `phrase`, of `size` (else any size), the store's first whose NAME has the brand, else
#   whose BRAND field has it (r26b-2) -> chosen_by auto_first;
#   none of that brand -> the store's first of that size, marked a same-size substitute for `want`.
_SUGAR = {"site": "rami_levy", "size": ("kg", 1.0), "brand": ("רמי לוי", "רמילוי"), "want": 'סוכר לבן רמי לוי 1 ק"ג',
          "phrase": "סוכר לבן"}   # the name must contain the phrase (typed 'סוכר' also matches 'סוכר חום …')
STORE_FIRST = {"סוכר": _SUGAR, "סוכר לבן": _SUGAR}


def store_first_rule(item, site):
    r = STORE_FIRST.get(N.norm_text(item.name))
    return r if r and r["site"] == site else None


def _has_brand(text, brands) -> bool:
    t = N.norm_text(text or "")
    return any(N.norm_text(b) in t for b in brands)


def is_auto_first(item) -> bool:
    return N.norm_text(item.name) in {N.norm_text(t) for t in AUTO_FIRST}


def size_matches(p, unit, amount) -> bool:
    pk = p.pack
    if p.by_weight or not pk.amount or not amount or pk.unit != unit:
        return False
    return abs(pk.amount - amount) <= EQUIV_SIZE_TOL * max(pk.amount, amount)


def same_size(a, b) -> bool:
    return size_matches(a.p, b.p.pack.unit, b.p.pack.amount)


def no_price_key(order):
    """r2: rank same-size equivalents without the price part; ties -> the store's own result order."""
    return lambda c: (round(c.score - c.price_pts, 1), tuple(-x for x in order(c)))   # score is 2-dp rounded


def singular_variants(term: str) -> List[str]:
    """'מלפפונים' -> ['מלפפון']; 'עגבניות' -> ['עגבניה', 'עגבנייה']; 'תפוחי אדמה' -> ['תפוח אדמה']; [] if none.
    Only the first pluralizable Hebrew word changes; at most 2 variants (each costs one search)."""
    toks = (term or "").split()
    for i, t in enumerate(toks):
        w = _singular_word(t)
        if not w:
            continue
        forms = [w] + ([w[:-2] + "ייה"] if w.endswith("יה") and not w.endswith("ייה") else [])
        out = [" ".join(toks[:i] + [f] + toks[i + 1:]) for f in forms]
        return [v for v in out if v != term][:2]
    return []


@dataclass
class Candidate:
    p: Product
    found_by: str
    name_score: float = 0.0
    score: float = 0.0
    reasons: List[str] = field(default_factory=list)
    rank: int = 99                     # position in the site's results for the search that found it
    hits: int = 0                      # free-text: typed tokens found in the name
    price_pts: float = 0.0             # r2: the price part of `score` (never decides among same-size equivalents)

    def __getattr__(self, k):          # convenience: c.id, c.name, c.price, c.pack ...
        if k.startswith("__") or "p" not in self.__dict__:
            raise AttributeError(k)
        return getattr(self.__dict__["p"], k)

    def short(self) -> str:
        p = self.p
        if p.price is None:
            return f"{p.name} ({p.id})"
        return f"{p.name} ({p.id}) ₪{p.price:.2f} · {N.unit_price_label(p.unit_price, p.pack.unit)}"


@dataclass
class Pick:
    item: Item
    chosen: Optional[Candidate]
    alternatives: List[Candidate]
    qty: Optional[float]
    confidence: str                 # high | medium | low | none
    flags: List[str]
    terms_used: List[str]
    stats: Dict[str, int]
    site: str = ""
    notes: List[str] = field(default_factory=list)   # always shown (e.g. pack-preference fallback)
    error: Optional[str] = None     # a search for this item failed (network/HTTP) and nothing was found
    needs_choice: bool = False      # code not confident: Hermes chooses among `choices` (see relevance.py)
    choices: List[Candidate] = field(default_factory=list)
    auto_picked: bool = False       # r1: bare AUTO_FIRST term -> the site's first result, chosen without asking
    # r2: {product_id, name, barcode, size} of the PINNED product this same-size equivalent stands in for (the pin is
    # missing from the store). Never set because of price.
    substitute_for: Optional[dict] = None
    chosen_by: Optional[str] = None   # r4: pinned | substitute | exact | auto_first | default_price | best_value
    same_size_alternatives: int = 0   # r5: other available exact-name candidates of the same size

    @property
    def to_check(self) -> bool:
        """'לבדיקה': no priced product -> NOT in the total; must be shown explicitly, never dropped silently."""
        return self.chosen is None or self.chosen.p.price is None or not self.qty

    @property
    def check_reason(self) -> str:
        if self.error:
            return f"שגיאת אחזור ({self.error})"
        if self.chosen is None:
            pid = self.item.pinned_for(self.site)
            return f"מוצר נעוץ {pid} לא נמצא" if pid else "לא נמצא מוצר מתאים"
        if self.chosen.p.price is None:
            return "אין מחיר"
        return "אין כמות"


def name_score(name: str, phrases: List[str]) -> float:
    """Best fraction of phrase tokens present in the product name (0..1)."""
    n = N.norm_text(name)
    best = 0.0
    for ph in phrases:
        toks = [t for t in N.norm_text(ph).split() if t]
        if toks:
            best = max(best, sum(1 for t in toks if t in n) / len(toks))
    return best


def category_check(p: Product, f: Dict[str, List[str]]):
    """Unknown category (None — e.g. Shufersal search results) passes; only known ids are filtered."""
    for key in ("departments", "groups", "sub_groups"):
        v = p.cats.get(key)
        if v is None:
            continue
        if v in f.get("exclude_" + key, []):
            return False, f"{key} {v} excluded"
        if f.get(key) and v not in f[key]:
            return False, f"{key} {v} not in {f[key]}"
    return True, ""


def word_filter(p: Product, item: Item):
    """Hard name/attr filters, same for every site. Returns (passes, reason).
    require/exclude match the product name, brand, OR Product.attrs tags (פרווה/חלבי/…)."""
    nm = N.norm_text(p.name)
    hay = N.norm_text(p.name + " " + (p.brand or "") + " " + " ".join(sorted(p.attrs or ())))
    for w in item.exclude_words:
        if N.norm_text(w) in hay:
            return False, f"excluded word {w!r}"
    if item.require_any:
        if not any(N.norm_text(w) in hay for w in item.require_any):
            return False, f"none of {item.require_any}"
    return True, ""


def has_word(word: str, text: str) -> bool:
    """Whole-word match (a stray Latin 'L' inside another token doesn't count)."""
    import re
    w = re.escape(N.norm_text(word))
    return re.search(r"(?<![\w])" + w + r"(?![\w])", N.norm_text(text)) is not None


FRACTIONAL_KG_SITES = {"rami_levy"}   # weighed qty = exact kg (2 decimals, min MIN_KG), no site step
MIN_KG = 0.1


def resolve_qty(item: Item, p: Product, produce_defaults: dict) -> (float, List[str]):
    """Final cart quantity for the chosen product + explanatory flags. See README 'Quantities'."""
    flags = []
    uw = item.unit_weight_kg or produce_defaults.get("unit_weight_kg", 0.15)
    if p.by_weight:
        if item.qty is None:
            # produce: default units × weight per unit (Ben: 5 × 0.15 = 0.75 kg, then the site's step);
            # other weighed goods (deli etc.): produce_defaults.kg
            kg = produce_defaults.get("units", 5) * uw if item.produce else produce_defaults.get("kg", 0.5)
        elif item.qty_unit == "kg":
            kg = item.qty
        elif item.qty_unit == "unit" or item.produce:
            kg = item.qty * uw
            flags.append(f"{item.qty:g} יח' ≈ {kg:g} ק\"ג (משקל יחידה {uw:g})")
        else:
            kg = item.qty
        if p.site in FRACTIONAL_KG_SITES:
            # Rami Levy basket link takes any kg amount (Ben verified 101,1 and 101,0.75 on 19.10.2026)
            q = max(MIN_KG, round(kg, 2))
        else:
            q = N.round_qty(kg, True, p.step)
        if abs(q - kg) > 1e-9:
            flags.append(f"כמות עוגלה ל-{q:g} ק\"ג" + ("" if p.site in FRACTIONAL_KG_SITES
                                                           else f" (צעד {p.step or 0.5:g})"))
        return q, flags
    if item.qty is None:
        n = produce_defaults.get("units", 5) if item.produce else 1
    elif item.qty_unit == "kg":
        if p.pack.unit == "kg" and p.pack.amount:
            n = math.ceil(item.qty / p.pack.amount - 1e-9)
        else:
            n = math.ceil(item.qty / uw - 1e-9)
        flags.append(f"{item.qty:g} ק\"ג → {n} יח'")
    else:
        n = item.qty
    return N.round_qty(n, False), flags


PACK_TOL_REL = 0.05        # weights/volumes/lengths: ±5% (e.g. "1030 גרם" vinegar matches 1000 ml)


def pack_matches(amount: Optional[float], target: float, unit: Optional[str]) -> bool:
    if amount is None:
        return False
    if unit == "unit":
        return abs(amount - target) < 0.5            # counts must match exactly
    return abs(amount - target) <= PACK_TOL_REL * target


def pref_term_label(v: float, unit: Optional[str]) -> str:
    """pack_preference value (as written: units / grams / ml / meters) -> search suffix ("30", "1 ק\"ג")."""
    if unit == "kg":
        return f"{v / 1000:g} ק\"ג" if v >= 1000 else f"{v:g} גרם"
    if unit == "l":
        return f"{v / 1000:g} ליטר" if v >= 1000 else f"{v:g} מ\"ל"
    if unit == "m":
        return f"{v:g} מטר"
    return f"{v:g}"


def pack_search_plan(item: Item) -> List[tuple]:
    """Ordered extra searches for a pack_preference item: [(term, size_index or None)].
    Auto term for the top size first ("ביצים 30"), then the item's explicit extra_terms, then auto terms
    for the remaining sizes. The caller stops as soon as the top size is found and caps the count."""
    if not item.pack_preference:
        return []
    base = item.terms[0] if item.terms else item.name
    auto = [(f"{base} {pref_term_label(v, item.unit)}", i) for i, v in enumerate(item.pack_preference)]
    seq = auto[:1] + [(t, None) for t in item.extra_terms] + auto[1:]
    seen, out = set(item.terms), []
    for t, i in seq:
        if t not in seen:
            seen.add(t)
            out.append((t, i))
    return out


def fmt_pack(v: float, unit: Optional[str]) -> str:
    if unit in ("kg", "l"):
        return f"{v * 1000:g}" + (" גרם" if unit == "kg" else " מ\"ל")
    if unit == "m":
        return f"{v:g} מטר"
    return f"{v:g}"


def apply_pack_preference(ranked: List["Candidate"], item: Item):
    """Ordered pack-size preference. Returns (chosen or None, flags, fallback_used).
    Relevant = name score >= 0.5 and not sold by weight. The first preferred size that exists wins;
    inside that size the cheapest unit price wins (score breaks ties). None found -> (None, flag, True)."""
    prefs = item.pack_preference_base()
    if not prefs:
        return None, [], False
    unit = item.unit
    relevant = [c for c in ranked if c.name_score >= 0.5 and not c.p.by_weight
                and (unit is None or c.p.pack.unit == unit)]
    labels = [fmt_pack(v, unit) for v in prefs]
    for i, target in enumerate(prefs):
        hits = [c for c in relevant if pack_matches(c.p.pack.amount, target, c.p.pack.unit)]
        if hits:
            # within the preferred size the cheapest per unit wins; score only breaks ties
            best = min(hits, key=lambda c: (c.p.unit_price if c.p.unit_price is not None else float("inf"), -c.score))
            flags = []
            if i > 0:
                flags.append(f"אין מארז {'/'.join(labels[:i])}, נבחר {labels[i]}")
            return best, flags, False
    return None, [f"אף גודל מועדף ({'/'.join(labels)}) לא נמצא — נבחר לפי הלוגיקה הרגילה"], True


class Picker:
    SITE_FATAL = (CloudflareBlocked, SessionExpired, RobotsDisallowed)   # stop the whole site, don't hammer

    def __init__(self, adapter, log: Callable[[str], None] = None, n_alternatives: int = 3,
                 produce_defaults: Optional[dict] = None, deep_size: Optional[int] = None,
                 max_extra_searches: int = 2):
        """deep_size: page size for pack_preference items (default adapter.deep_size, 40).
        max_extra_searches: cap on extra pack searches per pack_preference item (so <= 1 + 2 requests)."""
        self.adapter = adapter
        self.deep_size = deep_size if deep_size is not None else getattr(adapter, "deep_size", None)
        self.max_extra = max_extra_searches
        self.errors: Dict[str, str] = {}      # term -> short error text
        self.site = adapter.name
        self.log = log or (lambda m: None)
        self.n_alt = n_alternatives
        self.produce = produce_defaults or {"units": 5, "kg": 0.5, "unit_weight_kg": 0.15}
        self._cache: Dict[str, List[dict]] = {}
        self.search_count = 0

    def _search(self, term: str, size: Optional[int] = None) -> List[dict]:
        if term not in self._cache:
            self.log(f"[{self.site}] search: {term}" + (f" (size {size})" if size else ""))
            self.search_count += 1
            try:
                self._cache[term] = self.adapter.search(term, size=size) if size else self.adapter.search(term)
            except self.SITE_FATAL:
                raise
            except HttpError as e:
                # one failed search must not kill the run: the item becomes 'לבדיקה' (to check)
                self.errors[term] = str(e)[:120]
                self.log(f"[{self.site}] search FAILED: {term}: {self.errors[term]}")
                self._cache[term] = []
        return self._cache[term]

    def _gather(self, item: Item, terms: List[str], tag: str, stats: Counter,
                size: Optional[int] = None) -> List[Candidate]:
        f = item.site_filters(self.site)
        out: Dict[str, Candidate] = {}
        for t in terms:
            for pos, raw in enumerate(self._search(t, size)):
                p = self.adapter.normalize(raw, item.unit)
                if p is None:
                    continue
                stats["seen"] += 1
                if not p.available:
                    stats["not_in_store"] += 1
                    continue
                ok, _ = category_check(p, f)
                if not ok:
                    stats["wrong_category"] += 1
                    continue
                ok, _ = word_filter(p, item)
                if not ok:
                    stats["excluded_word"] += 1
                    continue
                out.setdefault(p.id, Candidate(p, f"{tag}:{t}", rank=pos))
        return self._food_sane(item, list(out.values()), stats)

    @staticmethod
    def _food_sane(item: Item, cands: List[Candidate], stats: Counter) -> List[Candidate]:
        """Food query: drop cosmetics/hair/cleaning/disposables, but only if some food product remains."""
        if not cands or R.item_is_nonfood(item.name):
            return cands
        food = [c for c in cands if not R.product_is_nonfood(c.p)]
        if food and len(food) < len(cands):
            stats["nonfood"] += len(cands) - len(food)
            return food
        return cands

    @staticmethod
    def free_text(item: Item) -> bool:
        return item.source in ("text", "unknown")

    def score(self, cands: List[Candidate], item: Item) -> None:
        has_filter = any(item.site_filters(self.site).get(k) for k in ("departments", "groups", "sub_groups"))
        free = self.free_text(item)
        for c in cands:
            if free:
                c.name_score, _core, c.hits = max(R.rel_score(c.p.name, t)
                                                  for t in [item.name] + singular_variants(item.name)
                                                  + auto_first_terms(item))
            else:
                c.name_score = name_score(c.p.name, item.match_words)
        unit = item.unit
        if not unit:
            pool = [c.p.pack.unit for c in cands if c.p.pack.unit and c.name_score >= 0.5] or \
                   [c.p.pack.unit for c in cands if c.p.pack.unit]
            unit = Counter(pool).most_common(1)[0][0] if pool else None
        # 0026: compare unit prices within the best name tier only (30 results bring in half-name matches such as
        # 'שמן חמניות 3L x6' for 'שמן קנולה'; they must not set the price bar or win on price)
        top = max((c.name_score for c in cands), default=0.0)
        tier = 0.99 if top >= 0.99 else 0.5
        comparable = [c.p.unit_price for c in cands
                      if c.p.unit_price and c.p.pack.unit == unit and c.name_score >= tier]
        best_up = min(comparable) if comparable else None
        brands = [N.norm_text(b) for b in item.brands]
        exact = {N.norm_text(t) for t in [item.name] + list(item.terms) + singular_variants(item.name) if t}
        for c in cands:
            p = c.p
            s = W_NAME * c.name_score
            c.reasons = [f"name {c.name_score:.2f}"]
            s += W_CAT if has_filter else W_CAT / 2
            if has_filter:
                c.reasons.append("category ok")
            if p.unit_price and best_up and p.pack.unit == unit:
                c.price_pts = W_PRICE * min(1.0, best_up / p.unit_price)   # 0026: capped
                s += c.price_pts
                c.reasons.append(f"unit price ×{p.unit_price / best_up:.2f} of best")
            elif p.unit_price is None:
                s -= PEN_NO_UNITPRICE
                c.reasons.append("no unit price")
            if unit and p.pack.unit and p.pack.unit != unit:
                s -= PEN_UNIT_MISMATCH
                c.reasons.append(f"unit {p.pack.unit}≠{unit}")
            if p.pack.amount and not p.by_weight and (
                    (item.size_min is not None and p.pack.amount < item.size_min) or
                    (item.size_max is not None and p.pack.amount > item.size_max)):
                s -= PEN_SIZE
                c.reasons.append("pack size out of range")
            if brands:
                hay = N.norm_text(p.name + " " + p.brand)
                if any(b in hay for b in brands):
                    s += W_BRAND
                    c.reasons.append("preferred brand")
            if item.prefer_words:
                hits = sum(1 for w in item.prefer_words if has_word(w, p.name))
                if hits:
                    s += W_PREFER * hits / len(item.prefer_words)
                    c.reasons.append(f"attributes {hits}/{len(item.prefer_words)}")
            if free and c.rank < 10:
                s += W_RANK * (1 - c.rank / 10)
                c.reasons.append(f"site rank {c.rank + 1}")
            if p.by_weight and N.norm_text(p.name) in exact:
                s += W_LOOSE
                c.name_score = max(c.name_score, 1.0)
                c.reasons.append("exact loose produce")
            c.score = round(s, 2)

    @staticmethod
    def _weak(cands: List[Candidate], item: Item) -> bool:
        """r4: the typed text's own search is weak when no product is named exactly as typed (e.g. 'מלפפונים'
        returns only 'מלפפונים במלח …', 'קפה שחור' only 'קפה טורקי …') -> then try the singular / extra terms."""
        want = N.norm_text(item.name)
        return not any(N.norm_text(c.p.name) == want for c in cands)

    @staticmethod
    def _confidence(c: Optional[Candidate], from_fallback: bool, n: int, item: Item):
        if c is None:
            return "none", ["לא נמצא מוצר מתאים"]
        flags = []
        if c.name_score >= 0.99:
            conf = "high"
        elif c.name_score >= 0.5:
            conf, _ = "medium", flags.append("התאמת שם חלקית")
        else:
            conf, _ = "low", flags.append("שם המוצר לא תואם את החיפוש")
        if c.p.unit_price is None:
            flags.append("אין מחיר ליחידה")
            conf = "medium" if conf == "high" else "low"
        if from_fallback:
            flags.append("נמצא רק במונח חלופי")
            conf = "medium" if conf == "high" else conf
        if item.source == "text":
            flags.append("אין ברירת מחדל לפריט — חיפוש חופשי")
            conf = "medium" if conf == "high" else conf
        if n == 1 and conf == "high":
            flags.append("מועמד יחיד")
        return conf, flags

    def _pref_found(self, cands: List[Candidate], item: Item, idx: int) -> bool:
        target = item.pack_preference_base()[idx]
        return any(c.name_score >= 0.5 and not c.p.by_weight and (item.unit is None or c.p.pack.unit == item.unit)
                   and pack_matches(c.p.pack.amount, target, c.p.pack.unit) for c in cands)

    def _pack_searches(self, item: Item, cands: List[Candidate], stats: Counter, size) -> List[str]:
        """Extra searches until the top preferred pack shows up (max self.max_extra). Merged by product id."""
        done: List[str] = []
        for term, idx in pack_search_plan(item):
            if len(done) >= self.max_extra or self._pref_found(cands, item, 0):
                break
            if idx is not None and self._pref_found(cands, item, idx):
                continue            # that size is already in the results
            done.append(term)
            known = {c.p.id for c in cands}
            cands += [c for c in self._gather(item, [term], "pack", stats, size) if c.p.id not in known]
            self.score(cands, item)
        return done

    def pick(self, item: Item) -> Pick:
        pick = self._pick(item)
        errs = [f"{t}: {self.errors[t]}" for t in pick.terms_used if t in self.errors]
        if errs:
            if pick.chosen is None:
                pick.error = "; ".join(errs)
                pick.flags = [f"שגיאת אחזור — לבדיקה ({pick.error})"]
                pick.confidence = "none"
            else:
                pick.flags.append("חלק מהחיפושים נכשלו: " + "; ".join(errs))
        return pick

    def _pick(self, item: Item) -> Pick:
        stats = Counter()
        retry_terms: List[str] = []
        if self.free_text(item) and not item.pinned_for(self.site):
            # r4 (r26-5): singular / AUTO_FIRST extra searches run only after a miss or a weak first result
            extra = [v for t in item.terms for v in singular_variants(t) if v not in item.terms]
            extra += [t for t in auto_first_terms(item) if t not in item.terms and t not in extra]   # r1
            retry_terms = list(dict.fromkeys(extra))
        terms_used = list(item.terms)
        size = self.deep_size if item.pack_preference and not item.pinned_for(self.site) else None
        cands = self._gather(item, item.terms, "term", stats, size)
        if not cands:   # stray Latin/noise tokens can empty a search ('שמנת מתוקה x' on Rami Levy)
            retry = [h for h in (R.hebrew_only(t) for t in item.terms) if h and h not in item.terms]
            if retry:
                terms_used += retry
                cands = self._gather(item, retry, "clean", stats, size)
        attr_miss = False
        if not cands and (item.require_any or item.exclude_words) and not item.pinned_for(self.site):
            # Attribute constraint matched nothing: pick the best unconstrained product and flag it.
            saved_req, saved_exc = item.require_any, item.exclude_words
            item.require_any, item.exclude_words = [], []
            try:
                cands = self._gather(item, item.terms, "term", Counter(), size)
            finally:
                item.require_any, item.exclude_words = saved_req, saved_exc
            attr_miss = bool(cands)
        relaxed = False
        if not cands and stats.get("wrong_category") and any(item.site_filters(self.site).values()):
            # category ids may be stale/wrong: retry without the site filter, but flag it
            saved = item.filters.pop(self.site, None)
            try:
                cands = self._gather(item, item.terms, "term", Counter())
            finally:
                if saved is not None:
                    item.filters[self.site] = saved
            relaxed = bool(cands)
        self.score(cands, item)
        if retry_terms and self._weak(cands, item):
            terms_used += retry_terms
            known = {c.p.id for c in cands}
            cands += [c for c in self._gather(item, retry_terms, "retry", stats, size) if c.p.id not in known]
            cands = self._food_sane(item, cands, stats)
            self.score(cands, item)
        if self.free_text(item) and not any(c.name_score >= 0.5 for c in cands):
            # nothing matched the core noun: shorter searches ('יין לקידוש', 'יין קדם'), max 2
            extra = [t for t in R.relaxed_terms(item.name) if t not in terms_used][:2]
            if extra:
                terms_used += extra
                known = {c.p.id for c in cands}
                cands += [c for c in self._gather(item, extra, "relaxed", stats, size) if c.p.id not in known]
                cands = self._food_sane(item, cands, stats)
                self.score(cands, item)
        if size and cands:
            terms_used += self._pack_searches(item, cands, stats, size)
        ranked = sorted(cands, key=lambda c: c.score, reverse=True)
        from_fallback = False
        best = ranked[0] if ranked and ranked[0].name_score >= 0.5 else None
        if best is None and item.fallback_terms:
            terms_used += item.fallback_terms
            known = {c.p.id for c in cands}
            cands += [c for c in self._gather(item, item.fallback_terms, "fallback", stats) if c.p.id not in known]
            self.score(cands, item)
            ranked = sorted(cands, key=lambda c: c.score, reverse=True)
            best = ranked[0] if ranked else None
            from_fallback = bool(best and best.found_by.startswith("fallback"))
        # never take the top result just because it ranks first: nothing matched -> needs_choice
        needs_choice, choices = False, []
        if best is None and ranked and not item.pinned_for(self.site):
            choices = self._choices(item, ranked)
            needs_choice = bool(choices)
        elif best is not None and self.free_text(item) and not item.pinned_for(self.site):
            close = [c for c in ranked if c is not best and c.name_score >= best.name_score
                     and c.score >= best.score - CLOSE_PTS and N.norm_text(c.p.name) != N.norm_text(best.p.name)]
            if best.name_score < 0.99 and (best.name_score < MIN_AUTO or close):
                needs_choice, choices = True, self._choices(item, ranked)

        if (not needs_choice and ranked and self.free_text(item) and not item.pinned_for(self.site)
                and N.norm_text(item.name) in {N.norm_text(t) for t in AMBIGUOUS_TERMS}):
            # 0026: 'יוגורט' / 'חומוס' / 'ביצים' typed with no household default: never auto-pick
            needs_choice, choices = True, self._choices(item, ranked)
            ambiguous = True
        else:
            ambiguous = False
        pinned_id = item.pinned_for(self.site)
        auto, subst = False, None      # r1

        def site_order(c):     # r1: (which search found it, position in that search's results)
            t = c.found_by.split(":", 1)[-1]
            return (terms_used.index(t) if t in terms_used else len(terms_used), c.rank)
        kosher_flag = None
        from . import kashrut as K
        if K.enabled() and item.kashrut and not item.produce and not pinned_id and ranked:
            ranked, kosher_flag, filtered = K.apply(ranked, item.kashrut)
            if filtered:
                best = ranked[0]
        pref_flags: List[str] = []
        if pinned_id:
            pinned = next((c for c in cands if c.p.id == pinned_id), None)
            if pinned is None:   # maybe filtered by category/words but in store
                for t in terms_used:
                    for raw in self._search(t):
                        p = self.adapter.normalize(raw, item.unit)
                        if p and p.id == pinned_id and p.available:
                            pinned = Candidate(p, f"pinned:{t}", name_score(p.name, item.match_words))
                            break
                    if pinned:
                        break
            size, size_src = item.pinned_size.get(self.site), "defaults"
            if pinned is not None and not pinned.p.by_weight and pinned.p.pack.amount:
                PS.put(self.site, pinned_id, pinned.p.pack.unit, pinned.p.pack.amount)   # r3: remember its size
            if pinned is None and not size:
                size, size_src = PS.get(self.site, pinned_id), "cache"                  # r3: last seen size
            if pinned is None and size:
                # r2 (Ben 26.10): the pinned product is not in this store -> a same-size equivalent, marked
                pool = [c for c in ranked if c.p.available and c.name_score >= 0.5 and size_matches(c.p, *size)]
                top = [c for c in pool if c.name_score >= 0.99] or pool
                if top:
                    best = max(top, key=no_price_key(site_order))
                    label = N.Pack(size[0], size[1]).label()
                    subst = {"product_id": str(pinned_id), "name": None, "barcode": None, "size": label,
                             "size_source": size_src}
                    conf, flags = self._confidence(best, False, len(cands), item)
                    flags.append(f"{SUBST_FLAG} ({label}) במקום מוצר נעוץ {pinned_id} שלא קיים בסניף")
            if pinned is None and subst is None:
                q = item.qty if item.qty is not None else 1
                return Pick(item, None, ranked[: self.n_alt], N.round_qty(q, False), "low",
                            [f"product_id {pinned_id} נעוץ אך לא נמצא בתוצאות/בסניף — ייכלל כמו שהוא"],
                            terms_used, dict(stats), self.site)
            if pinned is not None:
                best, conf, flags = pinned, "high", [("נבחר מתוך המועמדים" if self.site in item.chosen_sites
                                                      else "מוצר נעוץ (product_id)")]
        else:
            pref_fallback = False
            exact = [c for c in ranked if c.name_score >= 0.99]
            free_unpinned = self.free_text(item) and not pinned_id
            if free_unpinned and is_auto_first(item) and exact:
                best = min(exact, key=site_order)           # r1: Ben's rule, no needs_choice
                needs_choice, choices, ambiguous, auto = False, [], False, True
            sf = store_first_rule(item, self.site)
            rule_sub = None
            if sf and exact and not auto:
                # r4/r5: Ben's sugar rule (STORE_FIRST) -- brand, then store order, never price
                white = [c for c in exact if N.norm_text(sf["phrase"]) in N.norm_text(c.p.name)] or exact
                pool = [c for c in white if size_matches(c.p, *sf["size"])] or white
                mine = ([c for c in pool if _has_brand(c.p.name, sf["brand"])]
                        or [c for c in pool if _has_brand(c.p.brand, sf["brand"])])
                best = min(mine or pool, key=site_order)
                needs_choice, choices, ambiguous = False, [], False
                if mine:
                    auto = True
                else:
                    label = N.Pack(*sf["size"]).label()
                    subst = {"product_id": None, "name": sf["want"], "barcode": None, "size": label,
                             "size_source": "rule"}
                    rule_sub = f"{SUBST_FLAG} ({label}) במקום {sf['want']} שלא נמצא בסניף"
            if item.pack_preference and ranked:
                chosen, pref_flags, pref_fallback = apply_pack_preference(ranked, item)
                if chosen is not None:
                    best = chosen
            if (free_unpinned and not auto and not rule_sub and best is not None and not needs_choice and best.name_score >= 0.99
                    and exact and not from_fallback and not kosher_flag and not item.pack_preference):
                # r2, free text only: never pick another brand of the SAME size because it is cheaper: among
                # same-size exact matches the price part is ignored and the store's own order breaks ties (typed
                # 'סוכר' -> רמי לוי 1 ק"ג, not the cheaper שטודן 1 ק"ג). A different size still competes on unit
                # price. Household defaults keep their own rules (eggs: cheapest per egg in the 30-pack, kashrut
                # order, deployed baselines); for them "the default product" is a pin (+ pinned_size).
                same = [c for c in exact if same_size(c, best)]
                if same:
                    best = max(same, key=no_price_key(site_order))
            conf, flags = self._confidence(best, from_fallback, len(cands), item)
            if auto:
                flags.append("נבחר אוטומטית — הראשון בתוצאות הסניף")
            if rule_sub:
                flags.append(rule_sub)
            if best is not None:
                flags += pref_flags
                if pref_fallback:
                    conf = {"high": "medium", "medium": "low"}.get(conf, conf)
        if attr_miss and best is not None:
            miss = " / ".join(item.require_any or item.exclude_words[:1] or ["העדפה"])
            flags.append(f"לא נמצא {miss}")
            conf = "low" if conf != "none" else conf
        if needs_choice:
            flags = [f for f in flags if f != "לא נמצא מוצר מתאים"]
            flags.append("❓ לבחירה — " + (f"מונח עמום ללא ברירת מחדל (ambiguous), {len(choices)} מועמדים"
                                            if ambiguous else
                                            f"{len(choices)} מועמדים, ההתאמה לא חד-משמעית" if best is not None
                                            else f"אין התאמה בטוחה, {len(choices)} מועמדים"))
            conf = "low" if best is not None else "none"
        if kosher_flag and best is not None:
            flags.append(kosher_flag)
            if kosher_flag.startswith("לא נמצא"):
                conf = "low" if conf != "none" else conf
        if relaxed and best is not None:
            flags.append("סינון הקטגוריה הסיר הכל — נבחר בלי סינון")
            conf = "low" if conf != "none" else conf
        alts = [c for c in ranked if best is None or c.p.id != best.p.id][: self.n_alt]
        qty = None
        if best:
            qty, qflags = resolve_qty(item, best.p, self.produce)
            flags += qflags
        notes = [f for f in flags if f in pref_flags] if not pinned_id else []
        chosen_by = None
        if best is not None and not needs_choice:
            # r4 transparency: how this product was chosen (CONTRACT v1.6 picked[].chosen_by)
            names = {N.norm_text(t) for t in [item.name] + list(item.terms) + singular_variants(item.name) if t}
            ex = [c for c in ranked if c.name_score >= 0.99]
            first = min(ex, key=site_order) if ex else None
            if subst:
                chosen_by = "substitute"
            elif pinned_id:
                chosen_by = "pinned"
            elif N.norm_text(best.p.name) in names:
                chosen_by = "exact"
            elif auto or (self.free_text(item) and first is not None and best.p.id == first.p.id):
                chosen_by = "auto_first"
                if not auto:
                    flags.append("נבחר אוטומטית — הראשון בתוצאות הסניף")
            elif self.free_text(item):
                chosen_by = "best_value"
            else:
                chosen_by = "default_price"
        n_same = 0
        if best is not None and not needs_choice and not best.p.by_weight:
            # r5 (CONTRACT v1.7): how many OTHER available exact-name candidates have the same size
            n_same = len({c.p.id for c in ranked if c.p.id != best.p.id and c.p.available
                          and c.name_score >= 0.99 and same_size(c, best)})
        return Pick(item, best, alts, qty, conf, flags, terms_used, dict(stats), self.site, notes,
                    needs_choice=needs_choice, choices=choices, auto_picked=chosen_by == "auto_first",
                    substitute_for=subst, chosen_by=chosen_by, same_size_alternatives=n_same)

    def _choices(self, item: Item, ranked: List[Candidate]) -> List[Candidate]:
        """Top candidates for Hermes: food-sane (already), at least one typed word in the name."""
        if self.free_text(item):
            pool = [c for c in ranked if c.hits > 0]
        else:
            pool = [c for c in ranked if c.name_score > 0]
        return pool[:N_CHOICES]


def build_plan(picks: List[Pick], site: str, store, meta: dict) -> dict:
    cart: Dict[str, float] = {}
    sell: Dict[str, str] = {}
    lines = []
    for p in picks:
        pid = p.chosen.p.id if p.chosen else p.item.pinned_for(site)
        line = {"item": p.item.name, "input": p.item.raw_text, "source": p.item.source, "product_id": pid,
                "qty": p.qty, "confidence": p.confidence, "flags": p.flags, "terms": p.terms_used,
                "to_check": p.to_check, "error": p.error, "needs_choice": p.needs_choice,
                "stats": dict(p.stats or {}), "brand_wanted": list(p.item.brands or []),
                "auto_picked": bool(p.auto_picked),                                     # r1
                "chosen_by": p.chosen_by,                                               # r4
                "same_size_alternatives": int(p.same_size_alternatives or 0),           # r5
                "match": round(p.chosen.name_score, 2) if p.chosen else None,          # r3: name match 0..1
                "substitute_for": dict(p.substitute_for) if p.substitute_for else None}   # r2: the pinned product
        if p.chosen:
            c = p.chosen.p
            line.update({"product_name": c.name, "brand": c.brand, "price": c.price, "shelf_price": c.shelf_price,
                         "pack": c.pack.label(), "unit": c.pack.unit, "unit_price": c.unit_price,
                         "by_weight": c.by_weight, "promo": c.promo_note, "link_code": c.link_code,
                         "link_qty": p.qty,
                         "alternatives": [{"id": a.p.id, "name": a.p.name, "price": a.p.price,
                                           "unit_price": a.p.unit_price, "unit": a.p.pack.unit}
                                          for a in p.alternatives]})
            sell[c.id] = c.sell_method
        lines.append(line)
        if pid and p.qty:
            cart[pid] = round(cart.get(pid, 0) + p.qty, 3)
    est = sum((l.get("price") or 0) * (l.get("qty") or 0) for l in lines if l.get("price"))
    to_check = [{"item": p.item.name, "reason": p.check_reason, "error": p.error} for p in picks if p.to_check]
    return {"site": site, "store": str(store) if store else None, "cart": cart, "sell_methods": sell,
            "estimated_total": round(est, 2),
            "to_check": to_check,                       # NOT in estimated_total; always shown in reports
            "fetch_errors": [t["item"] for t in to_check if t["error"]],
            "unresolved": [l["item"] for l in lines if not l["product_id"]],
            "low_confidence": [l["item"] for l in lines if l["confidence"] in ("low", "none")],
            "lines": lines, "meta": meta}
