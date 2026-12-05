"""shabbat-r1: ONE JSON file for the Friday task list (template + this Friday's instance + scheduler marks), like shopping_store.py:
thread lock + fcntl.flock on a sidecar lock file -> read -> apply -> rev+1 -> tmp write + fsync -> os.replace -> fsync(dir).
A corrupt / unknown file is never overwritten (StoreCorrupt). Modes: dir 0750, file 0640, lock 0600 (+ group GROCERY_FILE_GID if set)."""

import datetime as dt
import fcntl
import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1
ARCHIVE_KEEP = 8
DIR_MODE, FILE_MODE, LOCK_MODE = 0o750, 0o640, 0o600


class StoreError(Exception):
    pass


class StoreCorrupt(StoreError):
    pass


def empty_state():
    return {"schema_version": SCHEMA_VERSION, "rev": 0, "updated_at": None, "template_rev": 0, "template": [],
            "instance": None, "archive": [], "sched": {}}


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Store:
    def __init__(self, path, gid=None):
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.gid = gid
        self._tlock = threading.RLock()

    def _own(self, target, mode):
        (os.fchmod if isinstance(target, int) else os.chmod)(target, mode)
        if self.gid is not None:
            try:
                (os.fchown if isinstance(target, int) else os.chown)(target, -1, self.gid)
            except PermissionError:
                pass

    @contextmanager
    def _locked(self):
        with self._tlock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._own(str(self.path.parent), DIR_MODE)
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

    def _read(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return empty_state()
        try:
            st = json.loads(raw)
        except ValueError:
            raise StoreCorrupt("shabbat.json is not valid JSON; not overwritten") from None
        if (not isinstance(st, dict) or st.get("schema_version") != SCHEMA_VERSION or not isinstance(st.get("rev"), int)
                or not isinstance(st.get("template"), list)):
            raise StoreCorrupt("shabbat.json has an unknown shape/schema_version; not overwritten")
        for k, v in empty_state().items():
            st.setdefault(k, v)
        return st

    def _write(self, st):
        tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
        try:
            self._own(fd, FILE_MODE)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
        os.replace(tmp, self.path)
        dfd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def read(self):
        with self._locked():
            return self._read()

    def mutate(self, fn):
        """fn(st, next_rev) -> (changed, result). One rev bump + one atomic write when changed."""
        with self._locked():
            st = self._read()
            changed, result = fn(st, st["rev"] + 1)
            if changed:
                st["rev"] += 1
                st["updated_at"] = now_iso()
                st["archive"] = st["archive"][-ARCHIVE_KEEP:]
                self._write(st)
            return st, result
