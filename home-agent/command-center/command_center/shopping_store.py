"""Shopping list v2: ONE local JSON file is the source of truth (GROCERY_LIST_STORE=json).

- Never reads or writes Google Tasks or the legacy current_list.json (those stay untouched for a clean rollback).
- Every mutation: thread lock + fcntl.flock on a SIDECAR lock file (a rename swaps the data inode, so the data file
  itself can't carry the lock) -> read -> apply -> rev+1 -> tmp write + fsync -> os.replace -> fsync(dir).
- Optimistic concurrency for the web: callers may pass base_rev; a conflict is per item (the target changed or was
  removed after base_rev). Unrelated concurrent edits never conflict. Repeating an op is harmless.
- A corrupt/unknown file is never replaced: reads and writes raise StoreCorrupt (restore from snapshots/).
- Modes are set explicitly (dir 0750, data + snapshots 0640, lock 0600, group = GROCERY_FILE_GID), never inherited
  from the process umask.
- A derived, read-only "list view" (unchecked items in the legacy current_list.json shape) is written next to it for
  the price run (grocery.api reads $GROCERY_STATE_DIR/current_list.json) and the Super-Hist deals scan.
"""

import datetime as dt
import fcntl
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1
TOMBSTONES_KEEP = 200
SNAP_KEEP_LAST = 50
SNAP_KEEP_DAYS = 30
SNAP_EVERY_SECONDS = 3600
UNITS = ("unit", "kg")
DIR_MODE, FILE_MODE, LOCK_MODE = 0o750, 0o640, 0o600


class StoreError(Exception):
    """Base error; str() is short and safe to show."""


class StoreCorrupt(StoreError):
    pass


class NotFound(StoreError):
    pass


class Conflict(StoreError):
    def __init__(self, kind, item_id, current=None):
        super().__init__(f"conflict: item {item_id} was {kind} meanwhile")
        self.kind, self.item_id, self.current = kind, item_id, current


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def new_id():
    return "it_" + os.urandom(6).hex()


def empty_state():
    return {"schema_version": SCHEMA_VERSION, "rev": 0, "updated_at": None, "items": [],
            "tombstones": [], "last_cleared": None}


class Store:
    def __init__(self, path, view_path=None, gid=None):
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.snap_dir = self.path.parent / "snapshots"
        self.view_path = Path(view_path) if view_path else None
        self.gid = gid
        self._tlock = threading.RLock()
        self._warned_chown = False

    # ------------------------------------------------------------------ files, modes, locking
    def _own(self, fd_or_path, mode):
        if isinstance(fd_or_path, int):
            os.fchmod(fd_or_path, mode)
        else:
            os.chmod(fd_or_path, mode)
        if self.gid is None:
            return
        try:
            if isinstance(fd_or_path, int):
                os.fchown(fd_or_path, -1, self.gid)
            else:
                os.chown(fd_or_path, -1, self.gid)
        except PermissionError:
            if not self._warned_chown:
                self._warned_chown = True
                print(f"[shopping] cannot set group {self.gid} (not root?); modes still set", flush=True)

    def _mkdir(self, d):
        d.mkdir(parents=True, exist_ok=True)
        self._own(str(d), DIR_MODE)

    def ensure(self):
        """Create the dirs and an EMPTY list if absent (never imports anything). Existing files keep content."""
        with self._locked():
            if not self.path.exists():
                self._write_raw(self.path, empty_state())
            else:
                self._own(str(self.path), FILE_MODE)
                self._read()   # refuse early (log) if corrupt; the file is left as is
            if self.view_path and not self.view_path.exists():
                self._write_view(self._read())

    @contextmanager
    def _locked(self):
        with self._tlock:
            self._mkdir(self.path.parent)
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, LOCK_MODE)
            try:
                self._own(fd, LOCK_MODE)
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _write_raw(self, path, data):
        path = Path(path)
        self._mkdir(path.parent)
        tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
        try:
            self._own(fd, FILE_MODE)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
        os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def _read(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return empty_state()
        try:
            st = json.loads(raw)
        except ValueError as exc:
            raise StoreCorrupt(f"shopping.json is not valid JSON ({exc.__class__.__name__}); "
                               "not overwritten — restore from snapshots/") from exc
        if (not isinstance(st, dict) or st.get("schema_version") != SCHEMA_VERSION
                or not isinstance(st.get("items"), list) or not isinstance(st.get("rev"), int)):
            raise StoreCorrupt("shopping.json has an unknown shape/schema_version; not overwritten — "
                               "restore from snapshots/")
        st.setdefault("tombstones", [])
        st.setdefault("last_cleared", None)
        return st

    def _write_view(self, st):
        if not self.view_path:
            return
        items = [{"text": e["text"], "item": e["item"], "qty": e.get("qty"), "qty_unit": e.get("unit"),
                  "known": bool(e.get("known"))} for e in open_items(st)]
        self._write_raw(self.view_path, {"items": items, "updated_at": st.get("updated_at"),
                                         "source": "shopping.json", "rev": st["rev"]})

    # ------------------------------------------------------------------ snapshots
    def snapshot(self, st, reason):
        self._mkdir(self.snap_dir)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        p = self.snap_dir / f"shopping-{stamp}-r{st['rev']}-{reason}.json"
        n = 1
        while p.exists():
            n += 1
            p = self.snap_dir / f"shopping-{stamp}-r{st['rev']}-{reason}-{n}.json"
        self._write_raw(p, st)
        self._rotate()
        return p

    def snapshots(self):
        if not self.snap_dir.is_dir():
            return []
        return sorted(self.snap_dir.glob("shopping-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)

    def _rotate(self):
        snaps = self.snapshots()
        keep = set(snaps[:SNAP_KEEP_LAST])
        days, cutoff = set(), time.time() - SNAP_KEEP_DAYS * 86400
        for p in snaps:
            m = p.stat().st_mtime
            day = time.strftime("%Y%m%d", time.localtime(m))
            if m >= cutoff and day not in days:
                days.add(day)
                keep.add(p)
        for p in snaps:
            if p not in keep:
                p.unlink(missing_ok=True)

    def _hourly(self, st):
        snaps = self.snapshots()
        if not snaps or time.time() - snaps[0].stat().st_mtime >= SNAP_EVERY_SECONDS:
            self.snapshot(st, "hourly")

    # ------------------------------------------------------------------ transactions
    def read(self):
        with self._locked():
            return self._read()

    def mutate(self, fn, snapshot_reason=None):
        """fn(st) -> (changed: bool, result). Bumps rev once if changed."""
        with self._locked():
            st = self._read()
            if snapshot_reason and st["items"]:
                self.snapshot(st, snapshot_reason)
            changed, result = fn(st, st["rev"] + 1)
            if changed:
                st["rev"] += 1
                st["updated_at"] = now_iso()
                st["tombstones"] = st["tombstones"][-TOMBSTONES_KEEP:]
                self._write_raw(self.path, st)
                self._write_view(st)
                self._hourly(st)
            return st, result


# ---------------------------------------------------------------------- pure helpers on a state dict
def open_items(st):
    # listed_rev = the list rev when the item (re)entered the to-buy list: stable, no clock ties
    return sorted((e for e in st["items"] if not e.get("checked")),
                  key=lambda e: e.get("listed_rev", 0))   # stable sort: ties keep file (insertion) order


def checked_items(st):
    return sorted((e for e in st["items"] if e.get("checked")),
                  key=lambda e: e.get("checked_rev", 0), reverse=True)


def find(st, item_id):
    return next((e for e in st["items"] if e["id"] == item_id), None)


def guard(st, item_id, base_rev):
    """-> the item, or raise NotFound / Conflict (only when base_rev is given)."""
    e = find(st, item_id)
    if e is None:
        tomb = next((t for t in st["tombstones"] if t["id"] == item_id), None)
        if tomb and base_rev is not None and tomb["rev"] > base_rev:
            raise Conflict("removed", item_id)
        raise NotFound(f"no such item {item_id}")
    if base_rev is not None and e["rev"] > base_rev:
        raise Conflict("changed", item_id, dict(e))
    return e


def new_item(text, item, qty, unit, rev, added_by, known=False, category=None, note=""):
    t = now_iso()
    return {"id": new_id(), "text": text, "item": item, "qty": qty, "unit": unit if qty is not None else None,
            "category": category or None, "checked": False, "checked_at": None, "listed_rev": rev,
            "added_by": added_by, "note": note or "", "known": bool(known),
            "created_at": t, "updated_at": t, "rev": rev}


def touch(e, rev):
    e["updated_at"], e["rev"] = now_iso(), rev


def set_checked(e, checked, rev):
    if bool(e.get("checked")) == checked:
        return False
    e["checked"] = checked
    if checked:
        e["checked_at"], e["checked_rev"] = now_iso(), rev
    else:   # back to the "to buy" list, at the end (the re-buy flow)
        e["checked_at"], e["listed_rev"] = None, rev
        e.pop("checked_rev", None)
    touch(e, rev)
    return True


def tombstone(st, e, rev):
    st["items"] = [x for x in st["items"] if x["id"] != e["id"]]
    st["tombstones"].append({"id": e["id"], "rev": rev, "at": now_iso()})


def public_item(e):
    return {k: e.get(k) for k in ("id", "text", "item", "qty", "unit", "category", "checked", "checked_at",
                                  "added_by", "note", "created_at", "updated_at", "rev")}


def payload(st):
    lc = st.get("last_cleared")
    return {"rev": st["rev"], "updated_at": st.get("updated_at"),
            "unchecked": [public_item(e) for e in open_items(st)],
            "checked": [public_item(e) for e in checked_items(st)],
            "counts": {"unchecked": sum(1 for e in st["items"] if not e.get("checked")),
                       "checked": sum(1 for e in st["items"] if e.get("checked"))},
            "undo": {"kind": lc["kind"], "count": len(lc["items"])} if lc else None}
