"""v0.88 — Intention pursuit: her promise moves her feet.

v0.87's intention only spoke (formed, recalled, reviewed); nothing
she did all day happened because of it. Now, at the mid-day recall
moment, an open intention for today moves her once toward the place
its own words name. Tests:
1. seek_company walks her to the Tavern;
2. keep_passage walks her to the Old Bookshop;
3. return_to_title: a book goes to the Bookshop, a non-book title
   is looked up at the Library;
4. teach walks her to the Tavern; return_to_source walks her to
   that source's own place; an unknown source points nowhere;
5. pursuit fires once only, only on its own day, and only after
   the recall;
6. already standing at the destination is still a pursuit, with
   no second walk counted;
7. pursuit does not judge the promise: review still reads the
   day's facts;
8. acted survives a save/load round trip; a pre-v0.88 record
   normalises with acted False;
9. no seeded draws are consumed.
"""
import unittest

from aethel_pkg.journal import get_store
from test_intentions import _prep as _base_prep, _facts


def _prep():
    a = _base_prep()
    a.longing = 0.0  # the longing ledger reads it on a want-touch
    a.recent_actions = []  # _acted appends the walk here
    a.reading_list = []
    return a


def _formed(a, kind_facts, day=3):
    a._form_intention(day, kind_facts)
    # mid-day of the intention's own day: recall, then pursuit
    n = day * a.DAY_LENGTH + 720
    a._recall_intention(n)
    return n


class TestIntentionPursuit(unittest.TestCase):
    def test_seek_company_walks_to_tavern(self):
        a = _prep()
        a.location = "home"
        n = _formed(a, _facts(people=[], parents=[]))
        a._pursue_intention(n)
        self.assertEqual(a.location, "hackernews")
        self.assertTrue(a.intention["acted"])
        rows = get_store().recent(events=["intention_pursued"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["destination"], "hackernews")

    def test_keep_passage_walks_to_bookshop(self):
        a = _prep()
        a.location = "home"
        n = _formed(a, _facts(keeps=0, books=["Moby Dick"]))
        a._pursue_intention(n)
        self.assertEqual(a.location, "classic")

    def test_return_to_book_title_walks_to_bookshop(self):
        a = _prep()
        a.location = "home"
        a.reading_list = [{"title": "Moby Dick", "done": False}]
        n = _formed(a, _facts(books=[]))
        self.assertEqual(a.intention["kind"], "return_to_title")
        a._pursue_intention(n)
        self.assertEqual(a.location, "classic")

    def test_return_to_nonbook_title_walks_to_library(self):
        a = _prep()
        a.location = "home"
        a.reading_list = [{"title": "Some Other Book", "done": False}]
        n = _formed(a, _facts(books=[]))
        a._pursue_intention(n)
        self.assertEqual(a.location, "wikipedia")

    def test_teach_walks_to_tavern(self):
        a = _prep()
        a.location = "home"
        n = _formed(a, _facts(taught=0, books=["Moby Dick"]))
        self.assertEqual(a.intention["kind"], "teach")
        a._pursue_intention(n)
        self.assertEqual(a.location, "hackernews")

    def test_return_to_source_walks_to_its_place(self):
        a = _prep()
        a.location = "home"
        n = _formed(a, _facts(books=["Moby Dick"]))  # full day -> source
        self.assertEqual(a.intention["kind"], "return_to_source")
        a._pursue_intention(n)
        self.assertEqual(a.location, "classic")

    def test_pursuit_fires_once_only(self):
        a = _prep()
        a.location = "home"
        n = _formed(a, _facts(people=[], parents=[]))
        a._pursue_intention(n)
        a.location = "home"
        a._pursue_intention(n + 720)
        self.assertEqual(a.location, "home")
        rows = get_store().recent(events=["intention_pursued"])
        self.assertEqual(len(rows), 1)

    def test_pursuit_wrong_day_is_silent(self):
        a = _prep()
        a.location = "home"
        a._form_intention(3, _facts(people=[], parents=[]))
        a._recall_intention(720)  # day 1: recall itself stays silent
        a._pursue_intention(720)
        self.assertEqual(a.location, "home")
        self.assertFalse(a.intention["acted"])

    def test_pursuit_needs_recall_first(self):
        a = _prep()
        a.location = "home"
        a._form_intention(3, _facts(people=[], parents=[]))
        a._pursue_intention(3 * a.DAY_LENGTH + 720)  # no recall yet
        self.assertEqual(a.location, "home")
        self.assertFalse(a.intention["acted"])

    def test_already_there_is_a_pursuit_without_a_walk(self):
        a = _prep()
        a.location = "hackernews"
        n = _formed(a, _facts(people=[], parents=[]))
        a._pursue_intention(n)
        self.assertTrue(a.intention["acted"])
        rows = get_store().recent(events=["intention_pursued"])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][2]["already_there"])

    def test_pursuit_does_not_judge_the_promise(self):
        a = _prep()
        a.location = "home"
        n = _formed(a, _facts(people=[], parents=[]))
        a._pursue_intention(n)
        self.assertEqual(a.intention["status"], "open")
        a._review_intention(4, _facts(people=[]))
        self.assertEqual(a.intention_history[-1]["status"], "missed")
        self.assertTrue(a.intention_history[-1]["acted"])

    def test_round_trip_keeps_acted(self):
        import os, tempfile
        from aethel_pkg import config
        from aethel_pkg.journal import set_store
        from aethel_pkg.organism import Aethel
        from aethel_pkg.store import Store
        from helpers import StubWorld
        home = tempfile.mkdtemp()
        os.environ["AETHEL_HOME"] = home
        config.ensure_dirs()
        set_store(Store(config.db_path()))
        a = Aethel(world=StubWorld(), parents=set(), seed=42)
        a._form_intention(3, _facts(people=[]))
        n = 3 * a.DAY_LENGTH + 720
        a._recall_intention(n)
        a._pursue_intention(n)
        a.save()
        b = Aethel(world=StubWorld(), parents=set(), seed=42)
        self.assertEqual(b.intention, a.intention)
        self.assertTrue(b.intention["acted"])

    def test_pre_v088_record_normalises_unacted(self):
        from aethel_pkg.organism import Aethel
        raw = {"kind": "teach", "target": None, "formed_day": 1,
               "for_day": 2, "text": "x", "recalled": True,
               "status": "open"}
        out = Aethel._normalise_intention(raw)
        self.assertFalse(out["acted"])
        self.assertTrue(out["recalled"])

    def test_no_seeded_draws(self):
        a = _prep()
        a.location = "home"
        a._form_intention(3, _facts(people=[], parents=[]))
        before = a.streams.dump()
        n = 3 * a.DAY_LENGTH + 720
        a._recall_intention(n)
        a._pursue_intention(n)
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
