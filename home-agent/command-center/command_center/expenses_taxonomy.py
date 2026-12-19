"""0028 expenses taxonomy (API-r5 §2 + r6 §2) and the keyword matcher (API-r6 §8, port of proto/keywords_r6.py sha 9bf66949…).

Groups > subcategories; sub ids are GLOBAL ("<group>.<sub>") so a stored rule never needs a migration when a sub moves.
Decided by Ben: restaurants inside food (no dining_split, 19:11), mortgage under housing and counted (19:11), loans its own
group and counted (19:22: «הלוואות נספרות בהוצאה החודשית»; group_in_spend.loans stays in config for audit, no UI toggle).
expenses-insights r1 (REPORT 2026-12-06 §2/§3, Ben 2026-12-06): + shopping.online «קניות אונליין» and its keywords (ahead of the
Cal sector map); COMMITMENT_SUBS = «התחייבויות קבועות» by category (replaces the statistical fixed/variable split).
expenses-insights r3.4 (Ben 2026-12-07 08:15/08:23/08:25 + live findings 08:33): no system «שונות» any more — group "other" is a
normal, classifiable group shown as «לא מסווג» (only cards_unitemized stays system); Cal's own «שונות» sector maps to nothing (the row
is unclassified with a suggestion, never a hidden bucket); x_investments (ני"ע) beside x_savings; x_reversed = a debit returned the
same days by the bank (net 0, never savings); wider CHECKING_DIRECT (mortgage, arnona, vaad, utilities, loans, insurance, HMO,
ATM) and per-keyword "suggestion only" words (כולל, transfers); FIXED_KIND_OF (fixed_kind by category, CONTRACT-ANSWERS ג.8)."""
import re

VERSION = "r7-3"   # r3.4b-r5: people.transfer label «העברה לאדם» (the data_version etag changes)
GROUPS = [
    ("food", "מזון ואוכל בחוץ", [("groceries", "סופר ומכולת"), ("eating_out", "מסעדות ובתי קפה"), ("fast_food", "מזון מהיר ומשלוחים")]),
    ("transport", "תחבורה", [("fuel", "דלק וטעינה"), ("parking", "חניה"), ("rides", "נסיעות ותחבורה ציבורית"), ("tolls", "כבישי אגרה"),
                             ("car_insurance", "ביטוח רכב"), ("maintenance", "מוסך, טסט ורישוי"), ("other", "תחבורה — אחר")]),
    ("housing", "דיור וחשבונות", [("rent", "שכירות"), ("mortgage", "משכנתא"), ("arnona", "ארנונה"), ("electricity", "חשמל"),
                                 ("water", "מים"), ("gas", "גז"), ("vaad", "ועד בית"), ("other", "דיור — אחר")]),
    ("home", "בית ומשק בית", [("furniture", "ריהוט ומוצרי חשמל"), ("maintenance", "תיקונים ותחזוקה"), ("help", "עזרה בבית"), ("other", "בית — אחר")]),
    ("loans", "הלוואות", [("loan", "החזר הלוואה")]),
    ("insurance", "ביטוחים (לא רכב)", [("health", "בריאות וסיעוד"), ("life", "חיים"), ("home", "דירה"), ("other", "ביטוח/פיננסים — אחר")]),
    ("health", "בריאות", [("hmo", "קופת חולים"), ("pharmacy", "בית מרקחת"), ("care", "רופאים וטיפולים")]),
    ("kids", "ילדים וחינוך", [("school", "גן/בית ספר/מוסדות"), ("activities", "חוגים וצהרונים"), ("other", "ילדים — אחר")]),
    ("donations", "תרומות ומעשרות", [("regular", "קבועות ומעשרות"), ("one_off", "חד־פעמיות")]),
    ("comms", "תקשורת ומנויים", [("phone_net", "סלולר, אינטרנט וטלוויזיה"), ("digital", "מנויים דיגיטליים")]),
    ("authorities", "רשויות, מיסים ועמלות", [("gov", "מוסדות ורשויות"), ("bank_fees", "עמלות בנק")]),
    ("shopping", "קניות", [("online", "קניות אונליין"), ("fashion", "ביגוד והנעלה"), ("beauty", "טיפוח"), ("office", "ציוד ומשרד"),
                           ("other", "קניות — אחר")]),
    ("leisure", "פנאי ונופש", [("fun", "בילוי ופנאי"), ("travel", "תיירות ונופש")]),
    ("cash", "מזומן", [("atm", "משיכת מזומן")]),
    ("people", "העברות לאנשים", [("transfer", "העברה לאדם")]),   # r3.4b-r5: was «העברה/ביט — לא מסווג» (it IS classified)
    ("cards_unitemized", "כרטיסים לא מפורטים", [("cal_delta", "פער: חיוב כאל מול הפירוט"), ("cal_no_detail", "כאל — חודש בלי פירוט"),
                                                ("other_issuer", "כרטיס אחר (Max וכו')")]),
    ("other", "לא מסווג", [("misc", "שונות (סווג ידנית)"), ("uncategorized", "לא מסווג")]),
]
SYSTEM_GROUPS = ("cards_unitemized",)          # r3.4 (Ben 08:23): "other" is not a system group any more
NOT_A_GROUP = ("cards_unitemized", "other")    # r3.4: never a «group change» / vs_avg row (data gap / not classified yet)
UNCLASSIFIED = "other.uncategorized"
EXCLUDED = [("x_card_settlement", "חיוב כרטיס מרוכז (מפורט בנפרד)", False), ("x_refund_card", "זיכוי מחברת אשראי", False),
            ("x_savings", "חיסכון והשקעות", True), ("x_own_transfer", "העברה בין חשבונות שלי", True),
            ("x_investments", "השקעות (ני״ע)", True), ("x_reversed", "חיוב שהוחזר (נטו 0)", False)]
SAVINGS_IDS = ("x_savings", "x_investments")    # r3.4: «חסכת החודש», never in spend
X_LOAN = ("x_loan_repayment", "החזר הלוואה, לא נספר", False)
HARD = {"x_card_settlement", "x_refund_card", "cards_unitemized.cal_delta", "cards_unitemized.cal_no_detail", "x_reversed"}
SYSTEM_SUBS = {"cards_unitemized.cal_delta", "cards_unitemized.cal_no_detail", "cards_unitemized.other_issuer"}
GROUP_IN_SPEND_DEFAULT = {"loans": True}       # Ben 19:22, decided
# expenses-insights r1 (REPORT §2): «התחייבויות קבועות» = these subs (by category) + detected series with amount_kind "fixed".
# Mortgage/rent stay under housing (Ben), loans are their own group (Ben 19:22); utilities and one-off donations are not commitments.
COMMITMENT_SUBS = frozenset({"housing.rent", "housing.mortgage", "housing.arnona", "housing.vaad", "loans.loan",
                             "insurance.health", "insurance.life", "insurance.home", "insurance.other", "transport.car_insurance",
                             "comms.phone_net", "comms.digital", "kids.school", "kids.activities", "donations.regular"})

SUBS = {f"{g}.{s}": (g, gl, sl) for g, gl, subs in GROUPS for s, sl in subs}
GROUP_LABEL = {g: gl for g, gl, _ in GROUPS}
EXCLUDED_IDS = {x[0] for x in EXCLUDED} | {X_LOAN[0]}
ASSIGNABLE = set(SUBS) - SYSTEM_SUBS | {x[0] for x in EXCLUDED if x[2]}

# Cal sector (branchCodeDesc) -> sub (API-r5 §2). "(to classify)" sectors are COARSE: the series stays in the queue.
ISSUER_MAP = {"מזון ומשקאות": "food.groceries", "מסעדות": "food.eating_out", "מזון מהיר": "food.fast_food",
              "ריהוט ובית": "home.furniture", "ביטוח ופיננסים": "insurance.other", "מוסדות": "authorities.gov",
              "עמותות ותרומות": "donations.one_off", "אנרגיה": "housing.other", "חינוך": "kids.school", "ילדים": "kids.other",
              "אופנה": "shopping.fashion", "טיפוח ויופי": "shopping.beauty", "ציוד ומשרד": "shopping.office",
              "תעשיה ומכירות": "shopping.other", "פנאי בילוי": "leisure.fun", "תיירות": "leisure.travel",
              "רכב ותחבורה": "transport.other", "רפואה ובריאות": "health.care", "תקשורת ומחשבים": "comms.phone_net"}
# r3.4 (CONTRACT-ANSWERS ג.2): Cal's «שונות» sector is NOT mapped any more (was other.misc): such a row is unclassified
COARSE_SECTORS = {"ביטוח ופיננסים", "מוסדות", "רכב ותחבורה", "שונות", "אנרגיה", ""}
NO_SERIES_SECTORS = {"מזון ומשקאות", "מסעדות"}   # a supermarket visited monthly is not a standing charge (r4 §6)

# ---- keywords (API-r6 §8; = proto/keywords_r6.py) ----
WORD = r"\u0590-\u05FFA-Za-z0-9"
KEYWORDS = [
    ("housing.gas", ["סופרגז", "אמישראגז", "פזגז"], None),
    ("transport.fuel", ["פז", "דלק", "סונול", "דור אלון", "ten", "yellow"], None),
    ("transport.parking", ["חניון", "חניה", "חנייה", "פנגו", "pango", "סלופארק", "cellopark"], None),
    ("transport.tolls", ["כביש 6", "כביש חוצה ישראל", "נתיבי איילון", "מנהרות הכרמל"], None),
    ("transport.car_insurance", ["ביטוח רכב", "רכב חובה", "ביטוח חובה", "חובה רכב", "מקיף רכב", "רכב מקיף"], None),  # r3.4 (Sep: «הפניקס רכב חובה» landed in «ביטוחים (לא רכב)»)
    ("insurance.life", ["ביטוח חיים", "ב.חיים", "ב. חיים", "בטוח חיים"], None),            # r3.4: before the generic words
    ("health.hmo", ['קופ"ח', "קופ״ח", "קופת חולים", "מאוחדת", "מכבי שירותי", "לאומית שירותי", "שירותי בריאות כללית"], None),
    ("transport.rides", ["רב קו", "רב-קו", "gett", "yango", "uber", "מונית", "רכבת ישראל"], None),
    ("housing.electricity", ["חברת החשמל", "חברת חשמל", 'חח"י'], None),
    ("housing.water", ["תאגיד מים", "מי אביבים", "מי שבע", "מי רעננה"], None),
    ("housing.arnona", ["ארנונה"], None),
    ("housing.mortgage", ["משכנתא", "משכנת"], None),
    ("housing.rent", ["שכר דירה", 'שכ"ד'], None),
    ("loans.loan", ["הלוואה", "הלואה", "הלוואת", "הלואת", "פרעון", "פירעון"], None),
    ("comms.phone_net", ["בזק", "הוט", "סלקום", "פרטנר", "פלאפון", "גולן טלקום"], None),
    ("comms.digital", ["netflix", "spotify", "apple.com", "youtube", "disney+",
                       "amazon web services", "aws", "amazon prime", "prime video"], None),     # r7: before shopping.online
    # r7 (REPORT §3): online stores; credit rows count directly (on checking only a suggestion, like every keyword)
    ("shopping.online", ["aliexpress", "ali express", "אליאקספרס", "עלי אקספרס", "temu", "shein", "amazon", "amzn", "ebay",
                         "iherb", "asos", "next.co", "wish.com", "banggood", "terminal x", "terminalx"], None),
    ("food.eating_out", ["wolt", "וולט", "תן ביס", "10bis", "סיבוס", "cibus"], None),
    ("donations.regular", ["מעשר", "מעשרות", "כולל"], None),
    ("donations.one_off", ["תרומה", "תרומות", "צדקה", "עמותה", "עמותת", "jgive"], None),
    ("authorities.bank_fees", ["עמלה", "עמלת", "עמלות", "דמי ניהול"], None),
    ("cash.atm", ["משיכת מזומן", "כספומט", "משיכה מבנקט", "בנקט"], None),
    ("people.transfer", ["bit", "ביט", "פייבוקס", "paybox", "העב לאחר", "העב' לאחר", "העברה לאחר"], "checking"),
]
PREFIXED = {"donations.regular"}
# r4 §8: on CHECKING rows a keyword hit is only a suggestion, except these (certain enough to count directly)
CHECKING_DIRECT = {"transport.fuel", "transport.parking", "transport.rides", "transport.tolls", "cash.atm", "authorities.bank_fees",
                   # r3.4 (REPORT #1, Ben 08:23): unambiguous bank texts count directly
                   "housing.mortgage", "housing.arnona", "housing.electricity", "housing.water", "housing.vaad", "loans.loan",
                   "insurance.life", "health.hmo", "donations.regular"}
# r3.4: words that are only a SUGGESTION on checking even when their sub is in CHECKING_DIRECT («כולל» is also an ordinary word)
SUGGEST_ONLY_WORDS = {"כולל"}
FIXED_KINDS = ("mortgage", "loan", "donation_standing_order", "insurance", "subscription", "installment", "other")
LOAN_FEE_RX = re.compile(r"(?<![\u0590-\u05FFA-Za-z])(?:הלוואה|הלואה|הלוואת|הלואת|פרעון|פירעון|ריבית|עמלה|עמלת|עמלות)(?![\u0590-\u05FFA-Za-z])")
# generic checking descriptors: a rule on them needs an amount band (r4 §7, N10)
GENERIC_RX = re.compile(r"(?<![\u0590-\u05FFA-Za-z0-9])(?:הוראת קבע|הו\"ק|העברה|העב'|ביט|bit|paybox|פייבוקס|שיק|המחאה|משיכה)(?![\u0590-\u05FFA-Za-z0-9])")
# r3.4b-r4 (card rows; איפכא's reviews of r8.1 FE and of pkg-b4): on a CARD row the generic texts are the P2P transfers: BIT / PAYBOX
# (Latin or Hebrew) and «העברה». merchant_key comes from the text only; many card transfer texts carry no payee («BIT», «PAYBOX») and
# the ones that do still share it per payee, so without a band a merchant-wide rule / «קבוע» on one would hit every such transfer.
# Card «הוראת קבע» / «הו"ק» rows name a real merchant (e.g. «הו"ק <insurer>»), so they stay ordinary merchants.
# Forms: «ביט» also with a glued Hebrew prefix ב / ל / ו («בביט», «לביט», «תשלום בביט»); «bit» also followed by digits («BIT123»);
# «paybox» / «pay box»; «פייבוקס» / «פיי בוקס»; «העברה». Same word boundaries as GENERIC_RX, so «ביטוח», «ביטול», «orbit», «bitcoin»,
# «bitpay», «העברת» never match; «bit.ly» (a dot + a letter after the word) is not a transfer; a fee text («עמלת העברה», LOAN_FEE_RX)
# is never card-generic (it stays loan_or_fee as before).
CARD_GENERIC_RX = re.compile(r"(?<![\u0590-\u05FFA-Za-z0-9])(?:[בלו]?ביט|bit\d*|pay\s?box|פיי\s?בוקס|העברה)(?![\u0590-\u05FFA-Za-z0-9])(?!\.[a-z])")


def _norm(s):
    return " ".join(str(s or "").lower().split())


_RX = []
for _sub, _kws, _src in KEYWORDS:
    _alt = "|".join(re.escape(k) for k in sorted(_kws, key=len, reverse=True))
    _pre = "(?:[הלו]-?)?" if _sub in PREFIXED else ""
    _RX.append((_sub, re.compile(rf"(?<![{WORD}]){_pre}(?:{_alt})(?![{WORD}])"), _src))


def keyword(desc, source="credit"):
    return keyword_hit(desc, source)[0]


def keyword_hit(desc, source="credit"):
    """r3.4: (sub, direct) — direct = False when only a SUGGEST_ONLY_WORDS word matched (then a suggestion even on credit)."""
    d = _norm(desc)
    for sub, rx, src in _RX:
        if src and src != source:
            continue
        m = rx.search(d)
        if m:
            w = m.group(0)
            return sub, not any(w.endswith(x) for x in SUGGEST_ONLY_WORDS)
    return None, False


def fixed_kind_of(cat):
    """CONTRACT-ANSWERS ג.8: the fixed_kind a fixed row gets from its category when no kind was chosen."""
    cat = cat or ""
    if cat == "housing.mortgage":
        return "mortgage"
    if cat.startswith("loans."):
        return "loan"
    if cat.startswith("donations."):
        return "donation_standing_order"
    if cat.startswith("insurance.") or cat == "transport.car_insurance":
        return "insurance"
    if cat.endswith(".subscriptions") or cat.startswith("comms."):
        return "subscription"
    return "other"


def is_generic(desc):
    return bool(GENERIC_RX.search(_norm(desc)))


def is_generic_row(source, desc):
    """r3.4b-r4: the row's generic flag (a rule on it needs an amount band; its series and rule template are per amount band).
    checking: GENERIC_RX (unchanged); credit (card): CARD_GENERIC_RX (BIT / PAYBOX / העברה), never a fee text (LOAN_FEE_RX);
    anything else (system): never."""
    if source == "checking":
        return is_generic(desc)
    if source == "credit":
        n = _norm(desc)
        return bool(CARD_GENERIC_RX.search(n)) and not LOAN_FEE_RX.search(n)
    return False


def is_loan_or_fee(desc):
    return bool(LOAN_FEE_RX.search(_norm(desc)))


def ref(cat):
    """category_ref for a sub id or an x_* id."""
    if cat in SUBS:
        g, gl, sl = SUBS[cat]
        return {"id": cat, "group": g, "group_label": gl, "label": sl, "excluded": False}
    for x in EXCLUDED + [X_LOAN]:
        if x[0] == cat:
            return {"id": cat, "group": None, "group_label": None, "label": x[1], "excluded": True}
    return None


def categories(group_in_spend=None):
    gis = {**GROUP_IN_SPEND_DEFAULT, **(group_in_spend or {})}
    ex = [{"id": i, "label": l, "assignable": a} for i, l, a in EXCLUDED]
    if not gis["loans"]:
        ex.append({"id": X_LOAN[0], "label": X_LOAN[1], "assignable": False})
    return {"version": VERSION + ("" if gis["loans"] else "-noloans"),
            "groups": [{"id": g, "label": gl, "in_spend": bool(gis.get(g, True)), "system": g in SYSTEM_GROUPS,
                        "subcategories": [{"id": f"{g}.{s}", "label": sl} for s, sl in subs]} for g, gl, subs in GROUPS],
            "system_groups": list(SYSTEM_GROUPS), "excluded": ex, "group_in_spend": {"loans": bool(gis["loans"])}}
