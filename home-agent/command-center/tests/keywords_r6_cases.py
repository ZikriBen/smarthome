# 0028: copy of expenses-plan-r1/proto/test_keywords_r6.py (016a3391…) with ONLY the import line changed.
"""e1 keyword tests (r6): every r1-N4 false match + positives + מעשר + loan/fee words. Synthetic strings only."""
from command_center.expenses_taxonomy import keyword as match   # 0028: the ported matcher

POS = [  # (description, source, expected)
    ("APPLE.COM/BILL", "credit", "comms.digital"), ("10BIS*תן ביס", "credit", "food.eating_out"),
    ("כביש 6 חוצה ישראל", "credit", "transport.tolls"), ("גולן טלקום", "credit", "comms.phone_net"),
    ("חברת החשמל לישראל", "credit", "housing.electricity"), ('חח"י חשבון', "credit", "housing.electricity"),
    ("תאגיד מים עירוני", "credit", "housing.water"), ("פז אילת", "credit", "transport.fuel"),
    ("פזגז בע\"מ", "credit", "housing.gas"), ("bit העברה", "checking", "people.transfer"),
    ("מעשרות חודשי", "checking", "donations.regular"), ("ל-מעשר", "checking", "donations.regular"),
    ("למעשר", "checking", "donations.regular"), ("פרעון הלוואה", "checking", "loans.loan"),
    ("עמלת פעולה", "checking", "authorities.bank_fees"), ("משכנתא בנק", "checking", "housing.mortgage"),
    ("שכר דירה", "checking", "housing.rent"), ("NETFLIX.COM", "credit", "comms.digital"),
]
NEG = [  # r1 N4 false matches and look-alikes: must NOT map to the named sub
    ("ביטוח לאומי", "credit", "housing.water"), ("מוצרי חשמל", "credit", "housing.electricity"),
    ("HABIT STORE", "checking", "people.transfer"), ("גולן כהן", "credit", "comms.phone_net"),
    ("PINEAPPLE.COMICS", "credit", "comms.digital"), ("APPLE.COMMUNITY", "credit", "comms.digital"),
    ("110BIS", "credit", "food.eating_out"), ("כביש 60", "credit", "transport.tolls"),
    ("מי רעננה2", "credit", "housing.water"), ("bit העברה", "credit", "people.transfer"),
    ("ביטוח", "checking", "people.transfer"), ("פזגז", "credit", "transport.fuel"), ("ספזמן", "credit", "transport.fuel"),
    ("TENNIS CLUB", "credit", "transport.fuel"), ("מעשרה", "checking", "donations.regular"),
    ("עשר", "checking", "donations.regular"), ("מעשרים", "checking", "donations.regular"),
    ("עשרות", "checking", "donations.regular"), ("קמעשר", "checking", "donations.regular"),
    ("ריביתית", "checking", "loans.loan"), ("התעמלות", "checking", "authorities.bank_fees"),
    ("כאל חיוב חודשי", "checking", "loans.loan"), ("הוטל", "credit", "comms.phone_net"),
    ("תרומי", "credit", "donations.one_off"),
]


def test_positive():
    for d, src, exp in POS:
        assert match(d, src) == exp, (d, match(d, src), exp)


def test_negative():
    for d, src, bad in NEG:
        assert match(d, src) != bad, (d, bad)


if __name__ == "__main__":
    test_positive(); test_negative(); print(f"keywords ok: {len(POS)} positive, {len(NEG)} negative")
