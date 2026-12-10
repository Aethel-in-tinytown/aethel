"""v0.91 — She knows which promise she breaks: per-kind follow-through.

v0.90 gave her the flat record (totals, streaks, most-kept kind).
Now intention_kind_counts() groups the same history by kind and
most_missed_intention_kind() reads it back (pure reads, no new
state), and a review notices when a miss makes its kind the sole
most-missed kind (>=2 misses, strictly ahead, not already the sole
leader). Tests:
1. empty history reads {} / None;
2. per-kind counts kept/missed/acted/renewed;
3. most-missed kind, ties to earliest first missed;
4. second miss of a kind, sole leader, journals intention_kind;
5. a first miss stays silent;
6. a miss that only ties for most-missed stays silent;
7. a miss extending an already-clear lead stays silent;
8. a kept review never fires the notice;
9. no seeded draws.
"""
import unittest

from aethel_pkg.journal import get_store
from test_intentions import _prep, _facts


def _review_company(a, day, kept_people=True):
    a._form_intention(day, _facts(people=[], parents=[]))
    assert a.intention["kind"] == "seek_company"
    a._review_intention(day + 1, _facts(people=["John"] if kept_people else []))


class TestIntentionKind(unittest.TestCase):
    def test_empty_history(self):
        a = _prep()
        self.assertEqual(a.intention_kind_counts(), {})
        self.assertIsNone(a.most_missed_intention_kind())

    def test_kind_counts(self):
        a = _prep()
        a.intention_history = [
            {"kind": "teach", "status": "kept", "acted": True},
            {"kind": "teach", "status": "missed", "renewed": True},
            {"kind": "seek_company", "status": "missed"},
        ]
        counts = a.intention_kind_counts()
        self.assertEqual(
            counts["teach"],
            {"reviewed": 2, "kept": 1, "missed": 1, "acted": 1, "renewed": 1},
        )
        self.assertEqual(counts["seek_company"]["missed"], 1)

    def test_most_missed_tie_to_earliest(self):
        a = _prep()
        a.intention_history = [
            {"kind": "teach", "status": "missed"},
            {"kind": "seek_company", "status": "missed"},
            {"kind": "seek_company", "status": "kept"},
            {"kind": "teach", "status": "missed"},
            {"kind": "seek_company", "status": "missed"},
        ]
        # 2 missed each; teach's first miss is earlier.
        self.assertEqual(a.most_missed_intention_kind(), "teach")

    def test_second_miss_sole_leader_journaled(self):
        a = _prep()
        _review_company(a, 3, kept_people=False)
        self.assertEqual(get_store().recent(events=["intention_kind"]), [])
        _review_company(a, 4, kept_people=False)
        rows = get_store().recent(events=["intention_kind"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "most_missed_kind")
        self.assertEqual(rows[0][2]["kind"], "seek_company")
        self.assertEqual(rows[0][2]["missed"], 2)
        self.assertEqual(a._intention_kind_note, "most_missed_kind")
        self.assertEqual(a.most_missed_intention_kind(), "seek_company")

    def test_first_miss_is_silent(self):
        a = _prep()
        _review_company(a, 3, kept_people=False)
        self.assertEqual(get_store().recent(events=["intention_kind"]), [])
        self.assertIsNone(a._intention_kind_note)

    def test_tying_miss_is_silent(self):
        a = _prep()
        a.intention_history = [
            {"kind": "teach", "status": "missed", "formed_day": 1,
             "for_day": 2, "target": None, "text": "t",
             "recalled": True, "acted": False, "renewed": False},
            {"kind": "teach", "status": "missed", "formed_day": 2,
             "for_day": 3, "target": None, "text": "t",
             "recalled": True, "acted": False, "renewed": False},
        ]
        _review_company(a, 3, kept_people=False)  # seek_company miss 1
        _review_company(a, 4, kept_people=False)  # seek_company miss 2 = tie
        rows = get_store().recent(events=["intention_kind"])
        self.assertEqual(rows, [])

    def test_extending_clear_lead_is_silent(self):
        a = _prep()
        _review_company(a, 3, kept_people=False)
        _review_company(a, 4, kept_people=False)  # fires here (miss 2)
        rows_before = len(get_store().recent(events=["intention_kind"]))
        _review_company(a, 5, kept_people=False)  # miss 3, already leader
        rows = get_store().recent(events=["intention_kind"])
        self.assertEqual(len(rows), rows_before)

    def test_kept_review_never_fires(self):
        a = _prep()
        _review_company(a, 3, kept_people=False)
        _review_company(a, 4, kept_people=True)
        rows = get_store().recent(events=["intention_kind"])
        self.assertEqual(rows, [])
        self.assertIsNone(a._intention_kind_note)

    def test_no_seeded_draws(self):
        a = _prep()
        before = a.streams.dump()
        _review_company(a, 3, kept_people=False)
        _review_company(a, 4, kept_people=False)
        a.intention_kind_counts(); a.most_missed_intention_kind()
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
