"""shabbat-sync r1 (contract v0.4, Ben 5.12.2026): a Shabbat TEMPLATE edit (web editor or Hermes) also updates TODAY's Friday list.
«שהעורך והבית יהיו תמיד זהים»: order = template order; surviving ids keep done/done_at/done_by/rev; a rename changes only the text;
new items are unchecked; removed items leave today's list EVEN IF CHECKED; Sat-Thu nothing; a template edit never announces.
Fake clock, temp dirs, no HA, no network."""
import datetime as dt
import os
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_shabbat import Base, TZ, FRI, THU, NEXT_FRI, U_BEN, U_PARTNER  # noqa: E402
from command_center import shabbat as S, shabbat_notify as N  # noqa: E402
from command_center.router import HTTPResult  # noqa: E402

FRI_00_05 = dt.datetime(2026, 11, 13, 0, 0, 5, tzinfo=TZ)
SAT_EVE = dt.datetime(2026, 11, 14, 18, 0, tzinfo=TZ)


def texts(j):
    return [e["text"] for e in j["instance"]["items"]]


class SyncBase(Base):
    def prepare(self, *items):
        """Thursday: template; Friday 00:00:05: the scheduler makes today's instance (the live sequence, logs/repro-cc-r1f.txt)."""
        self.clock.t = THU
        self.set_template(*items)
        self.clock.t = FRI_00_05
        S.tick()
        self.assertIsNotNone(S.store().read()["instance"])
        self.clock.t = FRI
        return S.w_list({}, {})

    def save(self, items, base=None):
        base = S.w_list({}, {})["template_rev"] if base is None else base
        return S.w_template_save({"base_rev": base, "items": items}, {})

    def tpl(self):
        return S.w_list({}, {})["template"]

    def item(self, j, text):
        return next(e for e in j["instance"]["items"] if e["text"] == text)


class WebEditor(SyncBase):
    def test_ben_repro_added_item_shows_on_home_list_unchecked(self):
        """Ben 5.12 18:00: an item added in the editor shows in the editor but not on the home list."""
        self.prepare("חלות", "נרות")
        out = self.save(self.tpl() + [{"text": "פלטה"}])
        self.assertEqual(texts(out["list"]), ["חלות", "נרות", "פלטה"])          # the save's own response already has it
        j = S.w_list({}, {})
        self.assertEqual(texts(j), [t["text"] for t in j["template"]])           # editor == home
        p = self.item(j, "פלטה")
        self.assertEqual((p["done"], p["done_at"], p["done_by"]), (False, None, None))
        self.assertEqual(j["counts"], {"done": 0, "total": 3})
        self.assertIs(j["template_applies_today"], True)

    def test_new_item_lands_at_its_template_position(self):
        self.prepare("א", "ג")
        t = self.tpl()
        j = self.save([t[0], {"text": "ב"}, t[1]])["list"]
        self.assertEqual(texts(j), ["א", "ב", "ג"])

    def test_checked_items_survive_add_rename_reorder(self):
        j = self.prepare("חלות", "נרות", "יין")
        a = self.item(j, "חלות")["id"]
        self.check(a, user=U_PARTNER)
        before = dict(next(e for e in S.store().read()["instance"]["items"] if e["id"] == a))
        t = self.tpl()
        t[0] = {"id": t[0]["id"], "text": "חלות שבת"}                            # rename the checked one
        j = self.save([t[2], {"text": "פלטה"}, t[0], t[1]])["list"]              # + reorder + add
        self.assertEqual(texts(j), ["יין", "פלטה", "חלות שבת", "נרות"])
        e = self.item(j, "חלות שבת")
        self.assertEqual((e["id"], e["done"]), (a, True))
        self.assertEqual(S.w_list({"_user": U_PARTNER}, {})["instance"]["items"][2]["done_by"], {"kind": "web", "me": True})
        after = next(x for x in S.store().read()["instance"]["items"] if x["id"] == a)
        self.assertEqual({k: after[k] for k in ("done", "done_at", "done_by", "rev")},
                         {k: before[k] for k in ("done", "done_at", "done_by", "rev")})
        self.assertEqual(j["counts"], {"done": 1, "total": 4})

    def test_rename_keeps_id_done_and_rev_so_a_base_rev_check_still_passes(self):
        j = self.prepare("חלות", "נרות")
        a, rev0 = self.item(j, "נרות")["id"], j["rev"]
        t = self.tpl()
        self.save([t[0], {"id": t[1]["id"], "text": "נרות שבת"}])
        r = self.check(a, base=rev0)                                             # base_rev from BEFORE the rename: no 409
        self.assertTrue(self.item(r["list"], "נרות שבת")["done"])

    def test_removed_unchecked_item_leaves_today(self):
        self.prepare("חלות", "נרות")
        j = self.save([self.tpl()[0]])["list"]
        self.assertEqual(texts(j), ["חלות"])

    def test_removed_checked_item_leaves_today_ben_decision(self):
        """Ben 5.12 (his words): «להוריד אותו גם מרשימת היום, שהעורך והבית יהיו תמיד זהים»."""
        j = self.prepare("חלות", "נרות", "יין")
        self.check(self.item(j, "נרות")["id"])
        t = self.tpl()
        j = self.save([t[0], t[2]])["list"]
        self.assertEqual(texts(j), ["חלות", "יין"])
        self.assertEqual(j["counts"], {"done": 0, "total": 2})
        self.assertNotIn("נרות", [e["text"] for e in S.store().read()["instance"]["items"]])

    def test_check_of_a_removed_id_is_404_with_list(self):
        j = self.prepare("חלות", "נרות")
        gone = self.item(j, "נרות")["id"]
        self.save([self.tpl()[0]])
        for done in (True, False):
            with self.subTest(done=done), self.assertRaises(HTTPResult) as cm:
                S._wrap(S._w_set(done))({"id": gone, "_via": "web"}, {})
            self.assertEqual((cm.exception.status, cm.exception.data["error"]), (404, "not_found"))
            self.assertEqual(texts(cm.exception.data["list"]), ["חלות"])
            self.assertIs(cm.exception.data["list"]["template_applies_today"], True)

    def test_readded_text_is_a_new_unchecked_item(self):
        j = self.prepare("חלות")
        old = self.item(j, "חלות")["id"]
        self.check(old)
        self.save([])
        j = self.save([{"text": "חלות"}])["list"]
        e = self.item(j, "חלות")
        self.assertNotEqual(e["id"], old)
        self.assertFalse(e["done"])

    def test_emptying_the_template_empties_today(self):
        self.prepare("חלות", "נרות")
        j = self.save([])["list"]
        self.assertEqual((j["instance"]["items"], j["counts"]), ([], {"done": 0, "total": 0}))

    def test_instance_template_rev_follows(self):
        self.prepare("חלות")
        self.save(self.tpl() + [{"text": "יין"}])
        st = S.store().read()
        self.assertEqual(st["instance"]["template_rev"], st["template_rev"])

    def test_new_item_rev_is_the_save_rev(self):
        self.prepare("חלות")
        out = self.save(self.tpl() + [{"text": "יין"}])
        e = next(x for x in S.store().read()["instance"]["items"] if x["text"] == "יין")
        self.assertEqual(e["rev"], out["rev"])

    def test_stale_template_rev_409_leaves_today_untouched(self):
        self.prepare("חלות")
        before = S.store().read()["instance"]
        with self.assertRaises(HTTPResult) as cm:
            S._wrap(S.w_template_save)({"base_rev": 0, "items": [{"text": "יין"}]}, {})
        self.assertEqual(cm.exception.status, 409)
        self.assertEqual(S.store().read()["instance"], before)

    def test_noop_save_heals_a_stale_list_and_otherwise_writes_nothing(self):
        j = self.prepare("חלות", "נרות")
        rev = j["rev"]
        self.save(self.tpl())                                                    # in sync: no write, no rev bump
        self.assertEqual(S.w_list({}, {})["rev"], rev)

        def drift(st, r):                                                        # a list made stale before this fix was live
            st["instance"]["items"] = st["instance"]["items"][:1]
            return True, None
        S.store().mutate(drift)
        self.assertEqual(texts(self.save(self.tpl())["list"]), ["חלות", "נרות"])
        self.assertEqual([e["text"] for e in S.store().read()["instance"]["items"]], ["חלות", "נרות"])   # persisted
        self.assertEqual(texts(S.w_list({}, {})), ["חלות", "נרות"])

    def test_first_touch_of_friday_is_a_save(self):
        """No tick yet: the save itself creates today's instance and it already carries the edit."""
        self.clock.t = THU
        self.set_template("חלות")
        self.clock.t = FRI
        rev = S.store().read()["template_rev"]
        j = S.w_template_save({"base_rev": rev, "items": [{"text": "חלות"}, {"text": "יין"}]}, {})["list"]
        self.assertEqual(texts(j), ["חלות", "יין"])


class OtherDays(SyncBase):
    def test_thursday_save_creates_and_changes_no_instance(self):
        self.prepare("חלות")
        self.clock.t = NEXT_FRI - dt.timedelta(days=1)
        last = S.store().read()["instance"]
        j = self.save(self.tpl() + [{"text": "יין"}])["list"]
        self.assertIsNone(j["instance"])
        self.assertEqual(S.store().read()["instance"], last)                     # last Friday's instance untouched
        self.clock.t = NEXT_FRI
        self.assertEqual(texts(S.w_list({}, {})), ["חלות", "יין"])

    def test_saturday_evening_save_keeps_last_fridays_instance(self):
        self.prepare("חלות")
        self.clock.t = SAT_EVE
        last = S.store().read()["instance"]
        S.t_template({"action": "add", "item": "יין"}, {})
        self.assertEqual(S.store().read()["instance"], last)
        self.assertIsNone(S.w_list({}, {})["instance"])
        self.assertEqual(S.store().read()["archive"], [])


class Hermes(SyncBase):
    def test_hermes_add_remove_rename_move_reach_today(self):
        j = self.prepare("חלות", "נרות")
        self.check(self.item(j, "נרות")["id"])
        self.assertEqual(S.t_template({"action": "add", "item": "יין"}, {})["text"], "נוסף לתבנית: יין")
        self.assertEqual(texts(S.w_list({}, {})), ["חלות", "נרות", "יין"])
        self.assertEqual(S.t_template({"action": "rename", "item": "נרות", "new_text": "נרות שבת"}, {})["text"],
                         "שונה בתבנית: נרות שבת")
        self.assertTrue(self.item(S.w_list({}, {}), "נרות שבת")["done"])
        self.assertEqual(S.t_template({"action": "move", "item": "יין", "position": 1}, {})["text"], "יין: מקום 1 מתוך 3")
        self.assertEqual(texts(S.w_list({}, {})), ["יין", "חלות", "נרות שבת"])
        self.assertEqual(S.t_template({"action": "remove", "item": "נרות שבת"}, {})["text"], "הוסר מהתבנית: נרות שבת")
        j = S.w_list({}, {})
        self.assertEqual(texts(j), ["יין", "חלות"])
        self.assertEqual(texts(j), [t["text"] for t in j["template"]])
        self.assertIn("1. יין · 2. חלות", S.t_view()["text"])

    def test_hermes_never_says_next_friday(self):
        self.prepare("חלות")
        for p in ({"action": "add", "item": "יין"}, {"action": "rename", "item": "יין", "new_text": "יין לקידוש"},
                  {"action": "move", "item": "חלות", "position": 2}, {"action": "remove", "item": "חלות"}):
            with self.subTest(p=p):
                self.assertNotIn("שישי הבא", S.t_template(p, {})["text"])
                self.assertNotIn("לא משתנה", S.t_template({"action": "add", "item": "x"}, {})["text"])
                S.t_template({"action": "remove", "item": "x"}, {})

    def test_hermes_refused_edit_changes_nothing(self):
        self.prepare("חלות")
        before = S.store().read()["instance"]
        self.assertIn("כבר בתבנית", S.t_template({"action": "add", "item": "חלות"}, {})["text"])
        self.assertIn("לא נמצא", S.t_template({"action": "remove", "item": "יין"}, {})["text"])
        self.assertEqual(S.store().read()["instance"], before)


class Announce(SyncBase):
    def setUp(self):
        super().setUp()
        os.environ["SHABBAT_PUSH_ENABLED"] = "1"
        self.sent = []
        N.set_sink(lambda ev: self.sent.append(ev) or "queued")

    def shaloms(self):
        return [e for e in self.sent if e["event"] == "shabbat_shalom"]

    def complete(self):
        j = self.prepare("חלות")
        r = self.check(self.item(j, "חלות")["id"])
        self.assertTrue(r["announced_now"])

    def test_add_within_grace_unannounces_and_no_shalom(self):
        self.complete()
        self.clock.adv(3)
        j = self.save(self.tpl() + [{"text": "יין"}])["list"]
        self.assertFalse(j["instance"]["announced"])
        self.clock.adv(30); S.tick()
        self.assertEqual(self.shaloms(), [])
        r = self.check(self.item(S.w_list({}, {}), "יין")["id"])                   # completing again announces again
        self.assertTrue(r["announced_now"])
        self.clock.adv(30); S.tick()
        self.assertEqual(len(self.shaloms()), 1)

    def test_add_after_grace_keeps_the_sticky_announce(self):
        self.complete()
        self.clock.adv(S.ANNOUNCE_GRACE_S + 1)
        j = self.save(self.tpl() + [{"text": "יין"}])["list"]
        self.assertTrue(j["instance"]["announced"])

    def test_add_after_shalom_claimed_keeps_announce(self):
        self.complete()
        self.clock.adv(30); S.tick()
        self.assertEqual(len(self.shaloms()), 1)
        self.clock.t = FRI  # same day
        j = self.save(self.tpl() + [{"text": "יין"}])["list"]
        self.assertTrue(j["instance"]["announced"])
        self.clock.adv(60); S.tick()
        self.assertEqual(len(self.shaloms()), 1)                                 # never a second «שבת שלום»

    def test_rename_or_reorder_of_a_complete_list_keeps_announce_within_grace(self):
        self.complete()
        self.clock.adv(2)
        t = self.tpl()
        j = self.save([{"id": t[0]["id"], "text": "חלות שבת"}])["list"]
        self.assertTrue(j["instance"]["announced"])                              # still all done -> not reopened

    def test_removing_the_last_open_item_never_announces(self):
        j = self.prepare("חלות", "נרות")
        self.check(self.item(j, "חלות")["id"])
        out = self.save([self.tpl()[0]])
        self.assertNotIn("announced_now", out)
        self.assertFalse(out["list"]["instance"]["announced"])
        self.assertEqual(out["list"]["counts"], {"done": 1, "total": 1})
        self.clock.adv(60); S.tick()
        self.assertEqual(self.shaloms(), [])
        S.t_template({"action": "add", "item": "יין"}, {})
        S.t_template({"action": "remove", "item": "יין"}, {})
        self.clock.adv(60); S.tick()
        self.assertEqual(self.shaloms(), [])
        self.assertNotIn("שבת שלום", S.t_template({"action": "remove", "item": "חלות"}, {})["text"])


class Concurrency(SyncBase):
    def test_concurrent_save_and_check_keep_both(self):
        for n in range(15):
            with self.subTest(n=n):
                S.configure(None); S.setup(os.path.join(self.stmp.name, f"r{n}"))
                j = self.prepare("חלות", "נרות")
                a = self.item(j, "חלות")["id"]
                base = j["template_rev"]
                errs, go = [], threading.Barrier(2)

                def saver():
                    try:
                        go.wait(); t = S.w_list({}, {})["template"]
                        S.w_template_save({"base_rev": base, "items": t + [{"text": f"יין{n}"}]}, {})
                    except Exception as exc:   # noqa: BLE001
                        errs.append(exc)

                def checker():
                    try:
                        go.wait(); self.check(a, user=U_BEN)
                    except Exception as exc:   # noqa: BLE001
                        errs.append(exc)
                ts = [threading.Thread(target=saver), threading.Thread(target=checker)]
                [t.start() for t in ts]; [t.join(10) for t in ts]
                self.assertEqual(errs, [])
                j = S.w_list({}, {})
                self.assertEqual(texts(j), ["חלות", "נרות", f"יין{n}"])
                self.assertTrue(self.item(j, "חלות")["done"])


class Pure(unittest.TestCase):
    def st(self, items, template, announced=False, shalom=None, ts=0.0):
        return {"template": template, "template_rev": 7,
                "instance": {"date": "2026-11-13", "template_rev": 6, "items": items, "announced": announced,
                             "announced_at": "x" if announced else None, "announced_ts": ts if announced else None,
                             "shalom": shalom}}

    def e(self, iid, text, done=False, rev=1):
        return {"id": iid, "text": text, "done": done, "done_at": "t" if done else None,
                "done_by": {"kind": "web", "user": None} if done else None, "rev": rev}

    def test_pure_rules(self):
        d = dt.date(2026, 11, 13)
        st = self.st([self.e("a", "A", True, 3), self.e("b", "B"), self.e("c", "C", True)],
                     [{"id": "c", "text": "C2"}, {"id": "n", "text": "N"}, {"id": "a", "text": "A"}])
        self.assertTrue(S.sync_today(st, d, 9, 0.0))
        it = st["instance"]["items"]
        self.assertEqual([(x["id"], x["text"], x["done"]) for x in it], [("c", "C2", True), ("n", "N", False), ("a", "A", True)])
        self.assertEqual(it[2], self.e("a", "A", True, 3))
        self.assertEqual(it[1], {"id": "n", "text": "N", "done": False, "done_at": None, "done_by": None, "rev": 9})
        self.assertEqual(st["instance"]["template_rev"], 7)
        self.assertFalse(S.sync_today(st, d, 10, 0.0))                          # idempotent
        self.assertFalse(S.sync_today(st, dt.date(2026, 11, 14), 10, 0.0))      # not today's instance -> nothing
        self.assertEqual(S.sync_today({"template": [], "template_rev": 0, "instance": None}, d, 1, 0.0), False)

    def test_pure_grace_boundary(self):
        d = dt.date(2026, 11, 13)
        for dt_s, expect in ((0, False), (S.ANNOUNCE_GRACE_S - 0.001, False), (S.ANNOUNCE_GRACE_S, True)):
            with self.subTest(dt_s=dt_s):
                st = self.st([self.e("a", "A", True)], [{"id": "a", "text": "A"}, {"id": "n", "text": "N"}],
                             announced=True, ts=100.0)
                S.sync_today(st, d, 2, 100.0 + dt_s)
                self.assertIs(st["instance"]["announced"], expect)
        st = self.st([self.e("a", "A", True)], [{"id": "a", "text": "A"}, {"id": "n", "text": "N"}],
                     announced=True, shalom="claimed", ts=100.0)
        S.sync_today(st, d, 2, 101.0)
        self.assertIs(st["instance"]["announced"], True)


if __name__ == "__main__":
    unittest.main()
