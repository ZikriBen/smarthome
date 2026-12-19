"""0028 expenses rules store: /data/expenses-rules.sqlite3 (API-r4 §10, PLAN-r4 §3).

One threading.Lock + BEGIN IMMEDIATE per write, WAL, the audit row in the SAME transaction. Created under umask 077 and
chmod 0600 on the db, -wal and -shm. An unreadable store raises StoreError -> 503 rules_store_unreadable on every expenses
route (never a silent "no rules"). Audit: 500 rows or 180 days, pruned on write. Undo: 10 minutes, 410 already_undone /
expired, 409 superseded (a later, not-undone write on the same target), applied from before_json.
r2 (FE N-8): every 409 superseded carries a non-null by_audit_id; an already-undone write is ALWAYS 410 already_undone.
Precedence — Ben 2026-12-06 13:50 «הסיווג הידני גובר על הכלל»: a single-charge override (tx_overrides) ALWAYS beats a merchant rule,
whatever the times (the 0028 precedence, see expenses_v2.categorize); no time is ever compared between an override and a rule.
set_override writes the 0028 audit shape (before_json = the replaced value as a plain string, or null); undo restores it with "now".
undo also reads the {"sub_key", "updated_ms"} shape that the never-deployed expenses-insights r1 wrote. No schema change.
Among rules, order = most specific, then the newest created_ms, then rule_id (expenses_v2._rule_sort_key);
update_rule keeps created_ms AND updated_ms (r3, איפכא r2 review n3), so an update never reorders rules, here or in the 0028 code
(which orders by updated_ms) after a rollback."""
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

DB_PATH = Path(os.environ.get("EXPENSES_RULES_DB", "/data/expenses-rules.sqlite3"))
UNDO_WINDOW_MS = 10 * 60 * 1000
AUDIT_MAX_ROWS, AUDIT_MAX_DAYS = 500, 180
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rules (rule_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL, merchant_key TEXT NOT NULL,
  key_version INTEGER NOT NULL, source TEXT NOT NULL, account_id TEXT,
  scope TEXT NOT NULL CHECK (scope IN ('merchant','merchant_amount')), amount_min_ag INTEGER, amount_max_ag INTEGER,
  sub_key TEXT NOT NULL, note TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL,
  CHECK ((scope = 'merchant' AND amount_min_ag IS NULL AND amount_max_ag IS NULL) OR
         (scope = 'merchant_amount' AND amount_min_ag IS NOT NULL AND amount_max_ag IS NOT NULL AND 0 <= amount_min_ag AND amount_min_ag <= amount_max_ag)));
CREATE UNIQUE INDEX IF NOT EXISTS rules_uniq ON rules(merchant_id, scope, IFNULL(amount_min_ag,-1), IFNULL(amount_max_ag,-1), IFNULL(account_id,'*'));
CREATE TABLE IF NOT EXISTS tx_overrides (tx_id TEXT PRIMARY KEY, sub_key TEXT NOT NULL, updated_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS recurring_dismissed (series_id TEXT PRIMARY KEY, updated_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS audit (audit_id TEXT PRIMARY KEY, at_ms INTEGER NOT NULL, action TEXT NOT NULL, target_key TEXT NOT NULL,
  before_json TEXT, after_json TEXT, affected_json TEXT, undone_by TEXT, session_hash TEXT);
CREATE INDEX IF NOT EXISTS audit_target ON audit(target_key, at_ms);
"""
RULE_COLS = ("rule_id", "merchant_id", "merchant_key", "key_version", "source", "account_id", "scope", "amount_min_ag",
             "amount_max_ag", "sub_key", "note", "created_ms", "updated_ms")
MATCH_COLS = ("merchant_id", "scope", "amount_min_ag", "amount_max_ag", "account_id")   # r2: what a rule matches (preview replace)


class StoreError(Exception):
    pass


class Conflict(Exception):
    def __init__(self, code, **extra):
        super().__init__(code)
        self.code, self.extra = code, extra


class Gone(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class NotFound(Exception):
    pass


def _now_ms():
    return int(time.time() * 1000)


def _rid(prefix):
    return prefix + secrets.token_hex(6)


class Store:
    def __init__(self, path=None):
        self.path = Path(path or DB_PATH)
        self.lock = threading.Lock()
        self._conn = None

    # -- connection
    def _chmod(self):
        for suf in ("", "-wal", "-shm"):
            p = Path(str(self.path) + suf)
            try:
                if p.exists():
                    os.chmod(p, 0o600)
            except OSError:
                pass

    def conn(self):
        if self._conn is not None:
            return self._conn
        old = os.umask(0o077)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(str(self.path), timeout=5, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.executescript(SCHEMA)
            if c.execute("SELECT v FROM meta WHERE k='id_salt'").fetchone() is None:
                c.execute("BEGIN IMMEDIATE")
                c.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version','1'),('rules_version','0'),('id_salt',?)",
                          (secrets.token_hex(32),))
                c.execute("COMMIT")
        except (sqlite3.Error, OSError) as e:
            raise StoreError(type(e).__name__) from None
        finally:
            os.umask(old)
        self._conn = c
        self._chmod()
        return c

    def read(self, sql, args=()):
        try:
            with self.lock:
                return self.conn().execute(sql, args).fetchall()
        except sqlite3.Error as e:
            raise StoreError(type(e).__name__) from None

    def meta(self, k):
        r = self.read("SELECT v FROM meta WHERE k=?", (k,))
        return r[0]["v"] if r else None

    def salt(self):
        return self.meta("id_salt")

    def rules_version(self):
        return int(self.meta("rules_version") or 0)

    # -- reads
    def rules(self):
        return [dict(r) for r in self.read("SELECT * FROM rules ORDER BY rule_id")]

    def rule(self, rule_id):
        r = self.read("SELECT * FROM rules WHERE rule_id=?", (rule_id,))
        return dict(r[0]) if r else None

    def overrides(self):
        return {r["tx_id"]: r["sub_key"] for r in self.read("SELECT tx_id, sub_key FROM tx_overrides")}

    def audit_mark(self):
        """expenses-insights r1: changes on EVERY write and undo (data_version); counts only, no content."""
        r = self.read("SELECT COUNT(*) AS n, IFNULL(MAX(rowid), 0) AS mr, IFNULL(MAX(at_ms), 0) AS mt FROM audit")[0]
        return f"{r['n']}.{r['mr']}.{r['mt']}"

    def dismissed(self):
        return {r["series_id"] for r in self.read("SELECT series_id FROM recurring_dismissed")}

    def audit_row(self, audit_id):
        r = self.read("SELECT * FROM audit WHERE audit_id=?", (audit_id,))
        return dict(r[0]) if r else None

    # -- writes (one transaction each; fn(cursor) returns (action, target, before, after, bump))
    def _write(self, fn, session_hash=None, affected=None):
        try:
            with self.lock:
                c = self.conn()
                c.execute("BEGIN IMMEDIATE")
                try:
                    out = fn(c)
                    action, target, before, after, bump = out[:5]
                    if bump:
                        c.execute("UPDATE meta SET v = CAST(CAST(v AS INTEGER) + 1 AS TEXT) WHERE k='rules_version'")
                    aid = _rid("a_")
                    now = _now_ms()
                    c.execute("INSERT INTO audit VALUES (?,?,?,?,?,?,?,NULL,?)",
                              (aid, now, action, target, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False),
                               json.dumps(affected or {}), session_hash))
                    c.execute("DELETE FROM audit WHERE at_ms < ?", (now - AUDIT_MAX_DAYS * 86400000,))
                    c.execute("DELETE FROM audit WHERE audit_id NOT IN (SELECT audit_id FROM audit ORDER BY at_ms DESC, audit_id DESC LIMIT ?)",
                              (AUDIT_MAX_ROWS,))
                    rv = int(c.execute("SELECT v FROM meta WHERE k='rules_version'").fetchone()["v"])
                    c.execute("COMMIT")
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
            self._chmod()
            return aid, rv, (out[5] if len(out) > 5 else None)
        except sqlite3.Error as e:
            raise StoreError(type(e).__name__) from None

    @staticmethod
    def _get_rule(c, rule_id):
        r = c.execute("SELECT * FROM rules WHERE rule_id=?", (rule_id,)).fetchone()
        return dict(r) if r else None

    @staticmethod
    def _put_rule(c, rule):
        c.execute(f"INSERT INTO rules ({','.join(RULE_COLS)}) VALUES ({','.join('?' * len(RULE_COLS))})", tuple(rule[k] for k in RULE_COLS))

    @staticmethod
    def _dup(c, rule, exclude=None):
        r = c.execute("SELECT * FROM rules WHERE merchant_id=? AND scope=? AND IFNULL(amount_min_ag,-1)=IFNULL(?,-1) AND "
                      "IFNULL(amount_max_ag,-1)=IFNULL(?,-1) AND IFNULL(account_id,'*')=IFNULL(?,'*') AND rule_id IS NOT ?",
                      (rule["merchant_id"], rule["scope"], rule["amount_min_ag"], rule["amount_max_ag"], rule["account_id"], exclude)).fetchone()
        return dict(r) if r else None

    def create_rule(self, fields, session_hash=None, affected=None):
        def fn(c):
            now = _now_ms()
            rule = {**{k: None for k in RULE_COLS}, **fields, "rule_id": _rid("r_"), "created_ms": now, "updated_ms": now}
            d = self._dup(c, rule)
            if d:   # r1: + the current rules_version, so the UI can update the existing rule in one more call
                raise Conflict("duplicate_rule", rule=d, rules_version=int(c.execute("SELECT v FROM meta WHERE k='rules_version'").fetchone()["v"]))
            self._put_rule(c, rule)
            return "rule_create", "rule:" + rule["rule_id"], None, rule, True, rule
        return self._write(fn, session_hash, affected)

    def update_rule(self, rule_id, rules_version, changes, session_hash=None, affected=None):
        def fn(c):
            cur = self._get_rule(c, rule_id)
            if cur is None:
                raise NotFound()
            rv = int(c.execute("SELECT v FROM meta WHERE k='rules_version'").fetchone()["v"])
            if rules_version != rv:
                raise Conflict("stale_rules_version", rules_version=rv)
            # r3 (n3): created_ms / updated_ms are kept as they are (precedence never depends on an update's time)
            new = {**cur, **changes, "rule_id": cur["rule_id"], "created_ms": cur["created_ms"], "updated_ms": cur["updated_ms"]}
            d = self._dup(c, new, exclude=rule_id)
            if d:
                raise Conflict("duplicate_rule", rule=d)
            c.execute("DELETE FROM rules WHERE rule_id=?", (rule_id,))
            self._put_rule(c, new)
            return "rule_update", "rule:" + rule_id, cur, new, True, new
        return self._write(fn, session_hash, affected)

    def delete_rule(self, rule_id, rules_version, session_hash=None, affected=None):
        def fn(c):
            cur = self._get_rule(c, rule_id)
            if cur is None:
                raise NotFound()
            rv = int(c.execute("SELECT v FROM meta WHERE k='rules_version'").fetchone()["v"])
            if rules_version != rv:
                raise Conflict("stale_rules_version", rules_version=rv)
            c.execute("DELETE FROM rules WHERE rule_id=?", (rule_id,))
            return "rule_delete", "rule:" + rule_id, cur, None, True, cur
        return self._write(fn, session_hash, affected)

    def set_override(self, tx_id, sub_key, session_hash=None, affected=None):
        def fn(c):
            r = c.execute("SELECT sub_key FROM tx_overrides WHERE tx_id=?", (tx_id,)).fetchone()
            before = r["sub_key"] if r else None          # r2: the 0028 audit shape (times do not decide anything any more)
            c.execute("DELETE FROM tx_overrides WHERE tx_id=?", (tx_id,))
            if sub_key is not None:
                c.execute("INSERT INTO tx_overrides VALUES (?,?,?)", (tx_id, sub_key, _now_ms()))
            return "tx_category", "tx:" + tx_id, before, sub_key, False
        return self._write(fn, session_hash, affected)

    def set_dismissed(self, series_id, dismissed, session_hash=None, affected=None):
        def fn(c):
            before = c.execute("SELECT 1 FROM recurring_dismissed WHERE series_id=?", (series_id,)).fetchone() is not None
            c.execute("DELETE FROM recurring_dismissed WHERE series_id=?", (series_id,))
            if dismissed:
                c.execute("INSERT INTO recurring_dismissed VALUES (?,?)", (series_id, _now_ms()))
            return "recurring_dismiss", "series:" + series_id, before, bool(dismissed), False
        return self._write(fn, session_hash, affected)

    @staticmethod
    def _by_audit(c, rule_id, audit_id):
        """r2: the newest not-undone write on the clashing rule; else the newest other write (the log is pruned only past 500 rows or
        180 days, far beyond the 10-minute undo window), so a superseded answer always carries an audit id."""
        r = c.execute("SELECT audit_id FROM audit WHERE target_key=? AND action!='undo' AND undone_by IS NULL "
                      "ORDER BY at_ms DESC, rowid DESC LIMIT 1", ("rule:" + rule_id,)).fetchone()
        if r is None:
            r = c.execute("SELECT audit_id FROM audit WHERE audit_id!=? AND action!='undo' ORDER BY at_ms DESC, rowid DESC LIMIT 1",
                          (audit_id,)).fetchone()
        return r["audit_id"] if r else audit_id

    def undo(self, audit_id, session_hash=None, now_ms=None):
        now_ms = now_ms or _now_ms()

        def fn(c):
            a = c.execute("SELECT * FROM audit WHERE audit_id=?", (audit_id,)).fetchone()
            if a is None or a["action"] == "undo":
                raise NotFound()
            if a["undone_by"]:
                raise Gone("already_undone")
            if now_ms - a["at_ms"] > UNDO_WINDOW_MS:
                raise Gone("expired")
            later = c.execute("SELECT audit_id FROM audit WHERE target_key=? AND action!='undo' AND undone_by IS NULL AND "
                              "(at_ms > ? OR (at_ms = ? AND rowid > (SELECT rowid FROM audit WHERE audit_id=?))) ORDER BY at_ms DESC LIMIT 1",
                              (a["target_key"], a["at_ms"], a["at_ms"], audit_id)).fetchone()
            if later:
                raise Conflict("superseded", by_audit_id=later["audit_id"])
            kind, _, tid = a["target_key"].partition(":")
            before = json.loads(a["before_json"]) if a["before_json"] else None
            bump = False
            if kind == "rule":
                c.execute("DELETE FROM rules WHERE rule_id=?", (tid,))
                if before:
                    d = self._dup(c, before)
                    if d:   # r2 (FE N-8): name the write that made the clashing rule, never null
                        raise Conflict("superseded", by_audit_id=self._by_audit(c, d["rule_id"], audit_id))
                    self._put_rule(c, before)
                bump = True
            elif kind == "tx":
                c.execute("DELETE FROM tx_overrides WHERE tx_id=?", (tid,))
                if isinstance(before, dict) and before.get("sub_key"):     # an r1-shaped row (never deployed; read for safety)
                    c.execute("INSERT INTO tx_overrides VALUES (?,?,?)", (tid, before["sub_key"], int(before.get("updated_ms") or 0)))
                elif isinstance(before, str):                              # the 0028 / r2 shape (no time recorded)
                    c.execute("INSERT INTO tx_overrides VALUES (?,?,?)", (tid, before, _now_ms()))
            elif kind == "series":
                c.execute("DELETE FROM recurring_dismissed WHERE series_id=?", (tid,))
                if before:
                    c.execute("INSERT INTO recurring_dismissed VALUES (?,?)", (tid, _now_ms()))
            new_id = "u_" + audit_id
            c.execute("UPDATE audit SET undone_by=? WHERE audit_id=?", (new_id, audit_id))
            return "undo", a["target_key"], {"audit_id": audit_id}, None, bump, {"audit_id": audit_id, "action": a["action"],
                                                                                    "target": a["target_key"]}
        return self._write(fn, session_hash)


_STORE = None
_STORE_LOCK = threading.Lock()


def store():
    global _STORE
    with _STORE_LOCK:
        if _STORE is None or _STORE.path != Path(os.environ.get("EXPENSES_RULES_DB", str(DB_PATH))):
            _STORE = Store(os.environ.get("EXPENSES_RULES_DB", str(DB_PATH)))
        return _STORE
