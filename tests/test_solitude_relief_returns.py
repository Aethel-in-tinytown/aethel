"""She notices a finder who comes back: solitude relief returns (v0.86).

v0.80 taught her who ends her quiet, per person. What that
record still could not do was mark a return of a finder: the
same person ending her quiet again after a long gap since
they last ended one (at any place) arrived as one more
relief. Now each relief record gains returns and
longest_absence, folded in _record_solitude_relief at a gap
of at least RELIEF_RETURN_MIN = 480 ticks since that person's
own last ending. most_returned_reliever() and
deepest_return_reliever() read the record cross-person, and a
return whose gap strictly beats every other person's
pre-fold longest absence AND this person's own previous
longest is a record return, stashed separately from the
ordinary return note so the two fire together. A first
qualifying return, when no other person has a longer
absence, IS a record. No new seeded draws; a pre-v0.86
record normalises with returns/longest_absence at zero and
its counted reliefs preserved, deliberately NOT backfilled.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-relief-return-test")


def build():
    from test_dreams import make_aethel
    a = make_aethel()
    a.solitude_memory = {}
    a.solitude_relief_memory = {}
    a._alone_since = None
    a._solitude_note = None
    a._solitude_relief_note = None
    a._solitude_relief_return_note = None
    a._solitude_relief_record_return_note = None
    return a


def stretch(a, start, end, by=None):
    a._begin_solitude(start)
    return a._end_solitude(end, ended_by=by)


class TestSolitudeReliefReturns(unittest.TestCase):
    def test_first_ending_is_not_a_return(self):
        a = build()
        stretch(a, 100, 130, by="Star")
        rec = a.solitude_relief_record("Star")
        self.assertEqual(rec["returns"], 0)
        self.assertIsNone(a._solitude_relief_return_note)

    def test_brief_gap_is_not_a_return(self):
        a = build()
        stretch(a, 100, 130, by="Star")
        stretch(a, 200, 230, by="Star")
        self.assertEqual(a.solitude_relief_record("Star")["returns"], 0)
        self.assertIsNone(a._solitude_relief_return_note)

    def test_long_gap_is_a_return_with_its_gap(self):
        a = build()
        stretch(a, 100, 130, by="Star")
        stretch(a, 700, 730, by="Star")
        note = a._solitude_relief_return_note
        self.assertIsNotNone(note)
        self.assertEqual(note["gap"], 600)
        self.assertEqual(note["returns"], 1)
        rec = a.solitude_relief_record("Star")
        self.assertEqual(rec["longest_absence"], 600)

    def test_exact_minimum_counts(self):
        a = build()
        stretch(a, 100, 100, by="Star")
        stretch(a, 580, 580, by="Star")
        self.assertEqual(a.solitude_relief_record("Star")["returns"], 1)

    def test_gap_measured_from_previous_return(self):
        a = build()
        stretch(a, 100, 100, by="Star")
        stretch(a, 700, 700, by="Star")
        stretch(a, 900, 900, by="Star")
        self.assertEqual(a.solitude_relief_record("Star")["returns"], 1)
        self.assertEqual(a.solitude_relief_record("Star")["longest_absence"], 600)

    def test_per_person_separation(self):
        a = build()
        stretch(a, 100, 100, by="Star")
        stretch(a, 200, 200, by="John")
        stretch(a, 800, 800, by="Star")
        self.assertEqual(a.solitude_relief_record("Star")["returns"], 1)
        self.assertEqual(a.solitude_relief_record("John")["returns"], 0)

    def test_readers_empty_and_no_returns(self):
        a = build()
        self.assertIsNone(a.most_returned_reliever())
        self.assertIsNone(a.deepest_return_reliever())
        stretch(a, 100, 100, by="Star")
        self.assertIsNone(a.most_returned_reliever())
        self.assertIsNone(a.deepest_return_reliever())

    def test_most_and_deepest_readers(self):
        a = build()
        stretch(a, 100, 100, by="Star")
        stretch(a, 700, 700, by="Star")
        stretch(a, 1400, 1400, by="Star")
        stretch(a, 100, 100, by="John")
        stretch(a, 2000, 2000, by="John")
        self.assertEqual(a.most_returned_reliever(), ("Star", 2))
        self.assertEqual(a.deepest_return_reliever(), ("John", 1900))

    def test_first_qualifying_return_is_a_record(self):
        a = build()
        stretch(a, 100, 100, by="Star")
        stretch(a, 700, 700, by="Star")
        self.assertIsNotNone(a._solitude_relief_return_note)
        rec_note = a._solitude_relief_record_return_note
        self.assertIsNotNone(rec_note)
        self.assertEqual(rec_note["gap"], 600)

    def test_non_record_return_fires_return_note_alone(self):
        a = build()
        stretch(a, 100, 100, by="Star")
        stretch(a, 1500, 1500, by="Star")
        stretch(a, 100, 100, by="John")
        stretch(a, 700, 700, by="John")
        self.assertIsNotNone(a._solitude_relief_return_note)
        self.assertIsNone(a._solitude_relief_record_return_note)

    def test_record_must_beat_own_previous_longest(self):
        a = build()
        stretch(a, 100, 100, by="Star")
        stretch(a, 1500, 1500, by="Star")
        stretch(a, 2200, 2200, by="Star")
        self.assertIsNotNone(a._solitude_relief_return_note)
        self.assertIsNone(a._solitude_relief_record_return_note)

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        stretch(a, 100, 100, by="Star")
        stretch(a, 700, 700, by="Star")
        a.most_returned_reliever()
        a.deepest_return_reliever()
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v086_record_normalises_with_zero_returns(self):
        from aethel_pkg.organism import Aethel
        out = Aethel._normalise_solitude_relief_memory(
            {"Star": {"reliefs": 5, "first_tick": 10, "last_tick": 900,
                      "longest_ended": 90, "long_reliefs": 2}})
        self.assertEqual(out["Star"]["reliefs"], 5)
        self.assertEqual(out["Star"]["returns"], 0)
        self.assertEqual(out["Star"]["longest_absence"], 0)


if __name__ == "__main__":
    unittest.main()
