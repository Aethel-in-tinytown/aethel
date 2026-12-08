"""v0.89 — Intention renewal: a tried-but-missed promise gets one second day.

v0.87/v0.88: she forms a promise, recalls it, pursues it, and is
judged at day close — but a missed promise then vanished as a
commitment, however hard she tried at it. Now a promise she
pursued (acted) but still missed is renewed once at the same day
close, ahead of the formation ladder: same kind, target and words,
re-dated to tomorrow, recall and pursuit unspent. Tests:
1. missed + acted renews, ahead of ladder facts that differ;
2. missed without acting does not renew;
3. kept does not renew;
4. a renewed promise missed again is not renewed a second time;
5. the renewed promise can be recalled and pursued on its day;
6. renewed survives a save/load round trip; a pre-v0.89 record
   normalises with renewed False;
7. renewal journals intention_renewed and no seeded draws.
"""
import unittest

from aethel_pkg.journal import get_store
from test_intentions import _prep, _facts


def _tried_and_missed(a, form_day=3, review_facts=None):
    """Form seek_company, mark it pursued, then miss it at close."""
    a._form_intention(form_day, _facts(people=[], parents=[]))
    assert a.intention["kind"] == "seek_company"
    a.intention["acted"] = True
    a.intention["recalled"] = True
    a._review_intention(form_day + 1, review_facts or _facts(people=[]))
    assert a.intention_history[-1]["status"] == "missed"


class TestIntentionRenewal(unittest.TestCase):
    def test_missed_and_acted_renews_ahead_of_ladder(self):
        a = _prep()
        _tried_and_missed(a)
        # Ladder facts for the closing day would form keep_passage;
        # the renewal speaks first.
        a._form_intention(4, _facts(keeps=0, books=["Moby Dick"]))
        self.assertEqual(a.intention["kind"], "seek_company")
        self.assertEqual(a.intention["for_day"], 5)
        self.assertEqual(a.intention["formed_day"], 4)
        self.assertTrue(a.intention["renewed"])
        self.assertFalse(a.intention["acted"])
        self.assertFalse(a.intention["recalled"])
        self.assertEqual(a.intention["status"], "open")
        rows = get_store().recent(events=["intention_renewed"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["kind"], "seek_company")

    def test_missed_without_acting_does_not_renew(self):
        a = _prep()
        a._form_intention(3, _facts(people=[], parents=[]))
        a._review_intention(4, _facts(people=[]))  # never acted
        a._form_intention(4, _facts(keeps=0, books=["Moby Dick"]))
        self.assertEqual(a.intention["kind"], "keep_passage")
        self.assertFalse(a.intention["renewed"])
        rows = get_store().recent(events=["intention_renewed"])
        self.assertEqual(len(rows), 0)

    def test_kept_does_not_renew(self):
        a = _prep()
        a._form_intention(3, _facts(people=[], parents=[]))
        a.intention["acted"] = True
        a._review_intention(4, _facts(people=["John"]))
        self.assertEqual(a.intention_history[-1]["status"], "kept")
        a._form_intention(4, _facts(keeps=0, books=["Moby Dick"]))
        self.assertEqual(a.intention["kind"], "keep_passage")
        self.assertFalse(a.intention["renewed"])

    def test_renewed_miss_is_not_renewed_twice(self):
        a = _prep()
        _tried_and_missed(a)
        a._form_intention(4, _facts())
        self.assertTrue(a.intention["renewed"])
        a.intention["acted"] = True
        a._review_intention(5, _facts(people=[]))
        self.assertEqual(a.intention_history[-1]["status"], "missed")
        a._form_intention(5, _facts(keeps=0, books=["Moby Dick"]))
        self.assertEqual(a.intention["kind"], "keep_passage")
        self.assertFalse(a.intention["renewed"])
        rows = get_store().recent(events=["intention_renewed"])
        self.assertEqual(len(rows), 1)

    def test_renewal_preserves_target_and_text(self):
        a = _prep()
        a._form_intention(3, _facts(books=[]))  # return_to_title
        self.assertEqual(a.intention["kind"], "return_to_title")
        text = a.intention["text"]
        a.intention["acted"] = True
        a._review_intention(4, _facts(titles=["Other"], books=[]))
        a._form_intention(4, _facts())
        self.assertEqual(a.intention["kind"], "return_to_title")
        self.assertEqual(a.intention["target"], "Moby Dick")
        self.assertEqual(a.intention["text"], text)

    def test_renewed_promise_can_be_pursued(self):
        from test_intention_pursuit import _prep as _pursuit_prep
        a = _pursuit_prep()
        a.location = "home"
        a._form_intention(3, _facts(people=[], parents=[]))
        a.intention["acted"] = True
        a.intention["recalled"] = True
        a._review_intention(4, _facts(people=[]))
        a._form_intention(4, _facts())
        n = 4 * a.DAY_LENGTH + 720
        a._recall_intention(n)
        a._pursue_intention(n)
        self.assertEqual(a.location, "hackernews")
        self.assertTrue(a.intention["acted"])

    def test_round_trip_keeps_renewed(self):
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
        _tried_and_missed(a)
        a._form_intention(4, _facts())
        a.save()
        b = Aethel(world=StubWorld(), parents=set(), seed=42)
        self.assertEqual(b.intention, a.intention)
        self.assertTrue(b.intention["renewed"])

    def test_pre_v089_record_normalises_unrenewed(self):
        from aethel_pkg.organism import Aethel
        raw = {"kind": "teach", "target": None, "formed_day": 1,
               "for_day": 2, "text": "x", "recalled": True,
               "acted": True, "status": "open"}
        out = Aethel._normalise_intention(raw)
        self.assertFalse(out["renewed"])
        self.assertTrue(out["acted"])

    def test_no_seeded_draws(self):
        a = _prep()
        before = a.streams.dump()
        _tried_and_missed(a)
        a._form_intention(4, _facts())
        self.assertTrue(a.intention["renewed"])
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
