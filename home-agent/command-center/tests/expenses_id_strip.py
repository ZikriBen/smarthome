"""expenses-insights r3.2 (איפכא r3.1 review n1): the identifier checks drop ONLY the random ids the expenses code generates, in
their exact shapes, before they look for protected digit sequences. Nothing else is stripped, so a leaked account number (with or
without dashes), a full card number, a last-4 or any other long digit run is still caught.

Exact shapes, matched as whole tokens:
  m_ / s_ + 12 hex   merchant / series ids        expenses_v2._h (HMAC-SHA256, 12 hex)
  r_ / a_ + 12 hex   rule / audit ids              expenses_rules._rid (secrets.token_hex(6))
  tx_ + 16 hex       transaction ids               expenses._tx_id
  tx_cal_ + 16 hex   pooled card transaction ids   expenses_ledger._pool_id
  dv_ + 16 hex       data_version                  expenses_v2.data_version
A hex id can be all digits; the \\b on both sides means the whole token is the id, so digits glued to an id (no word boundary) are
NOT removed."""
import re

ID_RE = re.compile(r"\b(?:[msra]_[0-9a-f]{12}|(?:tx|tx_cal|dv)_[0-9a-f]{16})\b")


def strip_random_ids(text):
    return ID_RE.sub("", text)
