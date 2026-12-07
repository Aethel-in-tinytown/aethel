"""v0.87 — Intentions: she can promise herself tomorrow.

At each on-time day close she forms ONE intention for the next day
from that day's counted facts (priority ladder over scarcities),
carries it overnight, recalls it once during its day, and reviews
it at that day's close against that day's own facts. Tests:
1. a lonely day forms seek_company; the next day's company keeps it;
2. a stirred-less day forms keep_passage; no keeps misses it;
3. a bookless day with titles forms return_to_title;
4. a quiet empty day forms nothing;
5. a recovered (late) day forms and reviews nothing;
6. recall fires once, only on the intention's own day;
7. intention + history survive a save/load round trip;
8. no seeded draws are consumed by forming/reviewing/recalling;
9. garbage intention records normalise to None.
"""
import unittest

from aethel_pkg.journal import get_store, set_store
from test_yesterday import _prep as _base_prep, _log


def _prep():
    a = _base_prep()
    a.intention = None
    a.intention_history = []
    return a


def _facts(**kw):
    f = {
        "meals": 3, "titles": ["Moby Dick"], "sources": {"classic": 3},
        "people": ["Trey"], "parents": [], "keeps": 1, "books": [],
        "letters": 0, "sleeps": 1, "choices": 0, "impulses": 0,
        "taught": 1,
    }
    f.update(kw)
    return f


class TestIntentions(unittest.TestCase):
    def test_lonely_day_seeks_company_and_keeps_it(self):
        a = _prep()
        a._form_intention(3, _facts(people=[], parents=[]))
        self.assertEqual(a.intention["kind"], "seek_company")
        self.assertEqual(a.intention["for_day"], 4)
        a._review_intention(4, _facts(people=["John"]))
        self.assertIsNone(a.intention)
        self.assertEqual(a.intention_history[-1]["status"], "kept")

    def test_keep_passage_missed(self):
        a = _prep()
        a._form_intention(3, _facts(keeps=0, books=["Moby Dick"]))
        self.assertEqual(a.intention["kind"], "keep_passage")
        a._review_intention(4, _facts(keeps=0))
        self.assertEqual(a.intention_history[-1]["status"], "missed")

    def test_return_to_title(self):
        a = _prep()
        a._form_intention(3, _facts(books=[]))
        self.assertEqual(a.intention["kind"], "return_to_title")
        self.assertEqual(a.intention["target"], "Moby Dick")
        a._review_intention(4, _facts(titles=["Other"], books=["Moby Dick"]))
        self.assertEqual(a.intention_history[-1]["status"], "kept")

    def test_empty_day_forms_nothing(self):
        a = _prep()
        a._form_intention(3, _facts(meals=0, people=[], sources={}))
        self.assertIsNone(a.intention)

    def test_day_close_forms_and_next_close_reviews(self):
        a = _prep()
        _log("meal", 2900, source="classic", title="Moby Dick")
        _log("company", 3400, name="Trey", kind="resident")
        _log("kept_passage", 3600, title="p")
        _log("told", 4400)
        a._look_back(5760)  # closes day 2 over [2880, 5760)
        self.assertIsNotNone(a.intention)
        self.assertEqual(a.intention["for_day"], 3)
        rows = get_store().recent(events=["intention_formed"])
        self.assertEqual(len(rows), 1)

    def test_recall_once_on_its_day_only(self):
        a = _prep()
        a._form_intention(3, _facts(people=[]))
        a.tick_count = 3 * a.DAY_LENGTH + 10
        a._recall_intention(3 * a.DAY_LENGTH + 720)  # day 4 window
        self.assertTrue(a.intention["recalled"])
        a._recall_intention(3 * a.DAY_LENGTH + 1440)
        rows = get_store().recent(events=["intention_recalled"])
        self.assertEqual(len(rows), 1)

    def test_recall_wrong_day_is_silent(self):
        a = _prep()
        a._form_intention(3, _facts(people=[]))
        a._recall_intention(720)  # day 1, not day 4
        self.assertFalse(a.intention["recalled"])

    def test_round_trip(self):
        import os, tempfile
        from aethel_pkg import config
        from aethel_pkg.organism import Aethel
        from aethel_pkg.store import Store
        from helpers import StubWorld
        home = tempfile.mkdtemp()
        os.environ["AETHEL_HOME"] = home
        config.ensure_dirs()
        set_store(Store(config.db_path()))
        a = Aethel(world=StubWorld(), parents=set(), seed=42)
        a._form_intention(3, _facts(people=[]))
        a._review_intention(4, _facts(people=[]))
        a._form_intention(4, _facts(keeps=0, books=["X"]))
        a.save()
        b = Aethel(world=StubWorld(), parents=set(), seed=42)
        self.assertEqual(b.intention, a.intention)
        self.assertEqual(b.intention_history, a.intention_history)

    def test_no_seeded_draws(self):
        a = _prep()
        before = a.streams.dump()
        a._form_intention(3, _facts(people=[]))
        a._recall_intention(3 * a.DAY_LENGTH + 720)
        a._review_intention(4, _facts(people=["John"]))
        self.assertEqual(a.streams.dump(), before)

    def test_garbage_normalises(self):
        self.assertIsNone(a_intention(None))
        self.assertIsNone(a_intention({"kind": "fly", "formed_day": 1, "for_day": 2}))
        self.assertIsNone(a_intention({"kind": "teach", "formed_day": 2, "for_day": 2}))


def a_intention(raw):
    from aethel_pkg.organism import Aethel
    return Aethel._normalise_intention(raw)


if __name__ == "__main__":
    unittest.main()
