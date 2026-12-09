"""v0.90 — Intention record: she can read her own follow-through.

v0.87-v0.89: promises formed, pursued, reviewed, renewed once —
but intention_history was write-only. Now intention_record() and
most_kept_intention_kind() read it back (pure reads, no new state),
and a review notices a kept-streak record (>=2, passing every prior
streak) or a break of a kept streak (>=2). Tests:
1. empty history reads zeroes / None;
2. counts kept/missed/acted/renewed;
3. current and longest streaks across a miss;
4. most-kept kind, ties to earliest first kept;
5. second keep in a row that sets a record journals intention_streak;
6. a first keep / a keep that only ties the record stays silent;
7. a miss breaking a >=2 streak journals the break; breaking 1 is silent;
8. record survives round trip via history; no seeded draws.
"""
import unittest

from aethel_pkg.journal import get_store
from test_intentions import _prep, _facts


def _review(a, day, kept_people=True):
    """Form seek_company for day+1 then review it on its day."""
    a._form_intention(day, _facts(people=[], parents=[]))
    assert a.intention["kind"] == "seek_company"
    a._review_intention(day + 1, _facts(people=["John"] if kept_people else []))


class TestIntentionRecord(unittest.TestCase):
    def test_empty_history(self):
        a = _prep()
        rec = a.intention_record()
        self.assertEqual(rec["reviewed"], 0)
        self.assertEqual(rec["kept"], 0)
        self.assertEqual(rec["current_kept_streak"], 0)
        self.assertEqual(rec["longest_kept_streak"], 0)
        self.assertIsNone(a.most_kept_intention_kind())

    def test_counts(self):
        a = _prep()
        _review(a, 3, kept_people=True)
        a.intention_history[-1]["acted"] = True
        _review(a, 4, kept_people=False)
        rec = a.intention_record()
        self.assertEqual((rec["reviewed"], rec["kept"], rec["missed"]), (2, 1, 1))

    def test_streaks_across_miss(self):
        a = _prep()
        _review(a, 3, True); _review(a, 4, True); _review(a, 5, False)
        _review(a, 6, True)
        rec = a.intention_record()
        self.assertEqual(rec["current_kept_streak"], 1)
        self.assertEqual(rec["longest_kept_streak"], 2)

    def test_most_kept_kind_tie_to_earliest(self):
        a = _prep()
        a.intention_history = [
            {"kind": "teach", "status": "kept"},
            {"kind": "seek_company", "status": "kept"},
            {"kind": "seek_company", "status": "missed"},
            {"kind": "teach", "status": "kept"},
            {"kind": "seek_company", "status": "kept"},
        ]
        # 2 kept each; teach's first kept is earlier.
        self.assertEqual(a.most_kept_intention_kind(), "teach")

    def test_streak_record_journaled(self):
        a = _prep()
        _review(a, 3, True)
        self.assertEqual(get_store().recent(events=["intention_streak"]), [])
        _review(a, 4, True)
        rows = get_store().recent(events=["intention_streak"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "kept_streak_record")
        self.assertEqual(rows[0][2]["streak"], 2)
        self.assertEqual(a._intention_streak_note, "kept_streak_record")

    def test_tying_record_is_silent(self):
        a = _prep()
        _review(a, 3, True); _review(a, 4, True)  # record streak 2
        _review(a, 5, False)
        rows_before = len(get_store().recent(events=["intention_streak"]))
        _review(a, 6, True); _review(a, 7, True)  # ties 2, not a record
        rows = get_store().recent(events=["intention_streak"])
        # only the break from the miss at day 6 review may add one
        notes = [r[2]["note"] for r in rows]
        self.assertEqual(notes.count("kept_streak_record"), 1)

    def test_streak_broken_journaled(self):
        a = _prep()
        _review(a, 3, True); _review(a, 4, True)
        _review(a, 5, False)
        rows = get_store().recent(events=["intention_streak"])
        notes = [r[2]["note"] for r in rows]
        self.assertIn("kept_streak_broken", notes)
        broken = [r for r in rows if r[2]["note"] == "kept_streak_broken"][0]
        self.assertEqual(broken[2]["streak"], 2)

    def test_breaking_single_keep_is_silent(self):
        a = _prep()
        _review(a, 3, True)
        _review(a, 4, False)
        rows = get_store().recent(events=["intention_streak"])
        self.assertEqual(rows, [])

    def test_no_seeded_draws(self):
        a = _prep()
        before = a.streams.dump()
        _review(a, 3, True); _review(a, 4, True); _review(a, 5, False)
        a.intention_record(); a.most_kept_intention_kind()
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
