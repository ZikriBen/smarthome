"""0026-r3: CC's own cache of pinned products' sizes (never written to defaults.user.yaml).

When a pinned product IS found in the store, its pack size is stored here. When the pin is later missing from
the store and the defaults give no `pinned_size`, this cached size lets the picker take a same-size
equivalent (shown as a substitute). The file is $GROCERY_STATE_DIR/pin_sizes.json; in the live json list mode
CC sets that to /data/grocery/shopping/list-view. Without $GROCERY_STATE_DIR the cache is off: no reads, no
writes.
r4 (גבאי r26-2, r26-6): any unexpected shape counts as empty and never raises. Writes are atomic (a unique tmp
file in the same dir, fsync, os.replace) and the file has mode 0640.
"""
import json
import math
import os
import tempfile
import threading
from typing import Optional, Tuple

FILENAME = "pin_sizes.json"
MODE = 0o640
_lock = threading.Lock()


def _path() -> Optional[str]:
    d = os.environ.get("GROCERY_STATE_DIR")
    return os.path.join(d, FILENAME) if d else None


def _read(p: str) -> dict:
    """{site: {product_id: {unit, amount}}}, keeping only well-formed entries; anything else -> empty."""
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    if not isinstance(data, dict):
        return out
    for site, per in data.items():
        if not isinstance(per, dict):
            continue
        for pid, v in per.items():
            ok = _entry(v)
            if ok:
                out.setdefault(str(site), {})[str(pid)] = {"unit": ok[0], "amount": ok[1]}
    return out


def _entry(v) -> Optional[Tuple[str, float]]:
    if not isinstance(v, dict) or not isinstance(v.get("unit"), str) or not v.get("unit"):
        return None
    try:
        amount = float(v.get("amount"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount <= 0:
        return None
    return (v["unit"], amount)


def get(site: str, product_id: str) -> Optional[Tuple[str, float]]:
    p = _path()
    if not p:
        return None
    v = (_read(p).get(str(site)) or {}).get(str(product_id))
    return (v["unit"], v["amount"]) if v else None


def put(site: str, product_id: str, unit: Optional[str], amount: Optional[float]) -> None:
    p = _path()
    if not p or not unit or not amount:
        return
    tmp = None
    try:
        with _lock:
            data = _read(p)
            new = {"unit": str(unit), "amount": float(amount)}
            if (data.get(str(site)) or {}).get(str(product_id)) == new and os.path.exists(p):
                return
            data.setdefault(str(site), {})[str(product_id)] = new
            d = os.path.dirname(p)
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".pin_sizes.", suffix=".tmp", dir=d)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(f.fileno(), MODE)
                json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
            tmp = None
    except OSError:
        pass
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
