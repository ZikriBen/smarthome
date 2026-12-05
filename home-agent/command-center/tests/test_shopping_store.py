"""shopping_store: atomic writes, sidecar flock under real concurrency, rev conflicts, corrupt-file refusal, modes,
snapshots + rotation, the derived list view. Pure files in a temp dir; no network, no Tasks."""
import json
import multiprocessing as mp
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from command_center import shopping_store as ss  # noqa: E402


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def _add(st, rev, name):
    st["items"].append(ss.new_item(name, name, None, None, rev, "test"))
    return True, None


def _proc_worker(path, n, tag):
    s = ss.Store(path)
    for i in range(n):
        s.mutate(lambda st, rev, i=i: _add(st, rev, f"{tag}-{i}"))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "shopping"
        self.store = ss.Store(self.dir / "shopping.json", view_path=self.dir / "list-view" / "current_list.json",
                              gid=os.getgid())

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, name, qty=None, unit=None):
        def fn(st, rev):
            e = ss.new_item(name, name, qty, unit, rev, "test")
            st["items"].append(e)
            return True, e
        return self.store.mutate(fn)[1]

    # ---- creation, modes, ownership
    def test_ensure_creates_an_empty_list_with_explicit_modes(self):
        old = os.umask(0o077)       # B3 lesson: a hostile umask must not leak into the modes
        try:
            self.store.ensure()
        finally:
            os.umask(old)
        st = json.loads(self.store.path.read_text())
        self.assertEqual((st["schema_version"], st["rev"], st["items"]), (1, 0, []))
        self.assertEqual(mode(self.dir), 0o750)
        self.assertEqual(mode(self.store.path), 0o640)
        self.assertEqual(mode(self.store.lock_path), 0o600)
        self.assertEqual(mode(self.store.view_path), 0o640)
        self.assertEqual(os.stat(self.store.path).st_gid, os.getgid())

    def test_ensure_keeps_existing_content(self):
        self.add("חלב")
        self.store.ensure()
        self.assertEqual([e["item"] for e in self.store.read()["items"]], ["חלב"])

    def test_chown_permission_error_is_tolerated_once(self):
        s = ss.Store(self.dir / "shopping.json", gid=4242)
        with mock.patch("os.fchown", side_effect=PermissionError), \
                mock.patch("os.chown", side_effect=PermissionError), \
                mock.patch("builtins.print") as pr:
            s.ensure()
            s.mutate(lambda st, rev: _add(st, rev, "x"))
        self.assertEqual(mode(s.path), 0o640)
        self.assertEqual(pr.call_count, 1)

    def test_snapshot_and_view_modes(self):
        self.add("a")
        p = self.store.snapshot(self.store.read(), "manual")
        self.assertEqual(mode(p), 0o640)
        self.assertEqual(mode(p.parent), 0o750)

    # ---- atomic writes
    def test_failed_write_leaves_the_old_file_and_no_tmp(self):
        self.add("a")
        before = self.store.path.read_bytes()
        with mock.patch("json.dump", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.add("b")
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.dir.iterdir() if ".tmp." in p.name], [])

    def test_write_uses_fsync_and_replace(self):
        calls = []
        real_fsync, real_replace = os.fsync, os.replace
        with mock.patch("os.fsync", side_effect=lambda fd: (calls.append("fsync"), real_fsync(fd))), \
                mock.patch("os.replace", side_effect=lambda a, b: (calls.append("replace"), real_replace(a, b))):
            self.add("a")
        i = calls.index("replace")
        self.assertIn("fsync", calls[:i])        # file fsync before the rename
        self.assertIn("fsync", calls[i + 1:])    # dir fsync after it

    # ---- concurrency
    def test_threads_never_lose_updates(self):
        self.store.ensure()
        ths = [threading.Thread(target=lambda t=t: [self.add(f"t{t}-{i}") for i in range(40)]) for t in range(6)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        st = self.store.read()
        self.assertEqual((st["rev"], len(st["items"])), (240, 240))

    def test_processes_with_flock_never_lose_updates(self):
        self.store.ensure()
        ctx = mp.get_context("fork")
        ps = [ctx.Process(target=_proc_worker, args=(str(self.store.path), 40, f"p{i}")) for i in range(6)]
        [p.start() for p in ps]
        [p.join(60) for p in ps]
        self.assertTrue(all(p.exitcode == 0 for p in ps))
        st = self.store.read()
        self.assertEqual((st["rev"], len(st["items"])), (240, 240))
        self.assertEqual(len({e["id"] for e in st["items"]}), 240)

    def test_lock_is_a_sidecar_not_the_data_file(self):
        self.store.ensure()
        held, got = threading.Event(), []
        import fcntl
        fd = os.open(self.store.lock_path, os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)              # another process/tool holds the list
        t = threading.Thread(target=lambda: (got.append(self.add("late")), held.set()))
        t.start()
        time.sleep(0.3)
        self.assertFalse(held.is_set())             # the writer waits on the sidecar lock
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        t.join(5)
        self.assertTrue(held.is_set())

    # ---- corrupt / unknown files are refused, never replaced
    def test_corrupt_json_is_refused_and_untouched(self):
        self.dir.mkdir(parents=True)
        self.store.path.write_text("{not json")
        for fn in (self.store.read, self.store.ensure, lambda: self.add("x")):
            with self.assertRaises(ss.StoreCorrupt):
                fn()
        self.assertEqual(self.store.path.read_text(), "{not json")

    def test_unknown_schema_is_refused(self):
        self.dir.mkdir(parents=True)
        self.store.path.write_text(json.dumps({"schema_version": 99, "rev": 1, "items": []}))
        with self.assertRaises(ss.StoreCorrupt):
            self.add("x")
        self.store.path.write_text(json.dumps({"items": []}))
        with self.assertRaises(ss.StoreCorrupt):
            self.store.read()

    # ---- revisions and conflicts
    def test_rev_bumps_once_per_changing_mutation_only(self):
        e = self.add("a")
        st, _ = self.store.mutate(lambda st, rev: (False, None))
        self.assertEqual(st["rev"], 1)
        st, _ = self.store.mutate(lambda st, rev: (ss.set_checked(ss.find(st, e["id"]), True, rev), None))
        self.assertEqual(st["rev"], 2)
        st, _ = self.store.mutate(lambda st, rev: (ss.set_checked(ss.find(st, e["id"]), True, rev), None))
        self.assertEqual(st["rev"], 2)              # idempotent: already checked -> no bump

    def test_conflict_is_per_item(self):
        a, b = self.add("a"), self.add("b")
        base = self.store.read()["rev"]             # 2
        self.store.mutate(lambda st, rev: (ss.set_checked(ss.find(st, b["id"]), True, rev), None))
        st = self.store.read()
        self.assertEqual(ss.guard(st, a["id"], base)["id"], a["id"])     # unrelated change: fine
        with self.assertRaises(ss.Conflict) as cm:
            ss.guard(st, b["id"], base)
        self.assertEqual(cm.exception.kind, "changed")
        self.assertEqual(ss.guard(st, b["id"], None)["id"], b["id"])     # no base_rev: chat semantics

    def test_removed_meanwhile_and_unknown(self):
        a = self.add("a")
        base = self.store.read()["rev"]
        self.store.mutate(lambda st, rev: (ss.tombstone(st, ss.find(st, a["id"]), rev) or True, None))
        st = self.store.read()
        with self.assertRaises(ss.Conflict) as cm:
            ss.guard(st, a["id"], base)
        self.assertEqual(cm.exception.kind, "removed")
        with self.assertRaises(ss.NotFound):
            ss.guard(st, a["id"], None)
        with self.assertRaises(ss.NotFound):
            ss.guard(st, "it_000000000000", base)

    def test_tombstones_are_capped(self):
        def fn(st, rev):
            for i in range(ss.TOMBSTONES_KEEP + 30):
                st["tombstones"].append({"id": f"x{i}", "rev": rev, "at": ""})
            return True, None
        st, _ = self.store.mutate(fn)
        self.assertEqual(len(st["tombstones"]), ss.TOMBSTONES_KEEP)

    # ---- ordering, payload, view
    def test_two_lists_and_uncheck_moves_back_to_the_end(self):
        a, b, c = self.add("a"), self.add("b"), self.add("c")
        for x in (a, c):
            self.store.mutate(lambda st, rev, x=x: (ss.set_checked(ss.find(st, x["id"]), True, rev), None))
        p = ss.payload(self.store.read())
        self.assertEqual([e["item"] for e in p["unchecked"]], ["b"])
        self.assertEqual([e["item"] for e in p["checked"]], ["c", "a"])     # most recently bought first
        self.store.mutate(lambda st, rev: (ss.set_checked(ss.find(st, a["id"]), False, rev), None))
        p = ss.payload(self.store.read())
        self.assertEqual([e["item"] for e in p["unchecked"]], ["b", "a"])
        self.assertEqual(p["counts"], {"unchecked": 2, "checked": 1})

    def test_view_has_unchecked_only_in_legacy_shape(self):
        a = self.add("חלב", 2, "unit")
        self.add("ביצים")
        self.store.mutate(lambda st, rev: (ss.set_checked(ss.find(st, a["id"]), True, rev), None))
        v = json.loads(self.store.view_path.read_text())
        self.assertEqual(v["items"], [{"text": "ביצים", "item": "ביצים", "qty": None, "qty_unit": None,
                                       "known": False}])
        self.assertEqual(v["source"], "shopping.json")

    # ---- snapshots
    def test_destructive_mutation_snapshots_first(self):
        self.add("a")
        n0 = len([p for p in self.store.snapshots() if "-remove" in p.name])
        self.store.mutate(lambda st, rev: (True, st["items"].clear()), snapshot_reason="remove")
        snaps = [p for p in self.store.snapshots() if "-remove" in p.name]
        self.assertEqual(len(snaps), n0 + 1)
        self.assertEqual([e["item"] for e in json.loads(snaps[0].read_text())["items"]], ["a"])

    def test_hourly_snapshot_on_change(self):
        self.add("a")
        self.assertEqual(len([p for p in self.store.snapshots() if "hourly" in p.name]), 1)
        self.add("b")                                # within the hour: no new one
        self.assertEqual(len([p for p in self.store.snapshots() if "hourly" in p.name]), 1)
        for p in self.store.snapshots():
            old = time.time() - 2 * 3600
            os.utime(p, (old, old))
        self.add("c")
        self.assertEqual(len([p for p in self.store.snapshots() if "hourly" in p.name]), 2)

    def test_rotation_keeps_last_50_plus_one_per_day(self):
        st = self.store.read()
        now = time.time()
        for i in range(80):
            p = self.store.snapshot(st, f"t{i}")
            t = now - i * 6 * 3600                    # 4 per day, going back 20 days
            os.utime(p, (t, t))
        self.store._rotate()
        snaps = self.store.snapshots()
        days = {time.strftime("%Y%m%d", time.localtime(p.stat().st_mtime)) for p in snaps}
        self.assertGreaterEqual(len(snaps), 50)
        self.assertLess(len(snaps), 80)
        self.assertGreaterEqual(len(days), 20)
        old = self.store.snapshot(st, "ancient")
        t = now - 40 * 86400
        os.utime(old, (t, t))
        for _ in range(55):
            self.store.snapshot(st, "fresh")
        self.assertFalse(old.exists())               # beyond 30 days and not in the last 50


if __name__ == "__main__":
    unittest.main()
