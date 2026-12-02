"""She notices a finding that comes back: relief-pair returns (v0.83).

v0.82 taught her who finds her where, counted per person per
place. What that record still could not do was mark a return
of a pairing: the same person ending her quiet at the same
place again after a long gap since that pairing last ended
one arrived as one more relief, even if she had been found
by them elsewhere, or by others here, in between. Now each
pair record gains returns and longest_absence, folded in at
the closing, measured from the pairing's own last_tick
before this ending rewrites it, at RELIEF_PAIR_RETURN_MIN
(the 480-tick reckoning a person, a place, and a shared
place are all missed on). She speaks only on a qualifying
return, stashed separately from the v0.82 longest-ended
note. No new seeded draws; a pre-v0.83 record normalises
with returns at zero, not backfilled.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-relief-pair-return-test")


def build():
    from test_dreams import make_aethel
    a = make_aethel()
    a.solitude_memory = {}
    a.solitude_relief_memory = {}
    a.solitude_relief_place_memory = {}
    a.solitude_relief_pair_memory = {}
    a._alone_since = None
    a._solitude_note = None
    a._solitude_relief_note = None
    a._solitude_relief_place_note = None
    a._solitude_relief_pair_note = None
    a._solitude_relief_pair_return_note = None
    return a


def stretch(a, start, end, by=None, place=None):
    a._begin_solitude(start)
    return a._end_solitude(end, ended_by=by, place=place)


class TestSolitudeReliefPairReturns(unittest.TestCase):
    def test_a_first_pair_ending_is_not_a_return(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["returns"], 0)
        self.assertEqual(rec["longest_absence"], 0)
        self.assertIsNone(a._solitude_relief_pair_return_note)

    def test_a_short_gap_is_not_a_return(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 200, 230, by="Star", place="wikipedia")
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["reliefs"], 2)
        self.assertEqual(rec["returns"], 0)
        self.assertIsNone(a._solitude_relief_pair_return_note)

    def test_a_long_gap_is_a_return_and_is_noted(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        note = a._solitude_relief_pair_return_note
        self.assertIsNotNone(note)
        self.assertEqual(note["name"], "Star")
        self.assertEqual(note["place"], "wikipedia")
        self.assertEqual(note["gap"], 600)
        self.assertEqual(note["returns"], 1)
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["returns"], 1)
        self.assertEqual(rec["longest_absence"], 600)

    def test_the_exact_minimum_counts(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 580, 610, by="Star", place="wikipedia")
        self.assertEqual(
            a.solitude_relief_pair_record(
                "Star", "wikipedia")["returns"], 1)

    def test_gap_is_measured_from_the_pair_not_the_person(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        # Star finds her at home soon after: that pairing is
        # new, and it must not reset the wikipedia pairing.
        stretch(a, 200, 230, by="Star", place="home")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        self.assertEqual(
            a.solitude_relief_pair_record(
                "Star", "wikipedia")["returns"], 1)
        self.assertEqual(
            a.solitude_relief_pair_record(
                "Star", "home")["returns"], 0)

    def test_gap_is_measured_from_the_pair_not_the_place(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 200, 230, by="Julius", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        self.assertEqual(
            a.solitude_relief_pair_record(
                "Star", "wikipedia")["returns"], 1)
        self.assertEqual(
            a.solitude_relief_pair_record(
                "Julius", "wikipedia")["returns"], 0)

    def test_returns_measure_from_the_last_return(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        stretch(a, 800, 830, by="Star", place="wikipedia")
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["returns"], 1)
        stretch(a, 1400, 1430, by="Star", place="wikipedia")
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["returns"], 2)
        self.assertEqual(rec["longest_absence"], 600)

    def test_longest_absence_keeps_the_longest(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        stretch(a, 2000, 2030, by="Star", place="wikipedia")
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["longest_absence"], 1300)

    def test_return_note_fires_without_the_longest_ended_note(self):
        a = build()
        # A 120-tick ending sets the pair's longest. A later
        # short ending after a long gap is a return but not a
        # longest: the return note fires alone.
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 900, 930, by="Star", place="wikipedia")
        self.assertIsNone(a._solitude_relief_pair_note)
        note = a._solitude_relief_pair_return_note
        self.assertIsNotNone(note)
        self.assertEqual(note["gap"], 710)

    def test_a_return_can_also_be_a_longest_ended(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 700 + a.LONG_SOLITUDE_MIN + 10,
                by="Star", place="wikipedia")
        self.assertIsNotNone(a._solitude_relief_pair_return_note)
        self.assertIsNotNone(a._solitude_relief_pair_note)

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v083_record_normalises_with_zero_returns(self):
        from aethel_pkg.organism import Aethel
        out = Aethel._normalise_solitude_relief_pair_memory(
            {"Star": {"wikipedia": {"reliefs": 3, "first_tick": 10,
                                    "last_tick": 900,
                                    "longest_ended": 90,
                                    "long_reliefs": 1}}})
        rec = out["Star"]["wikipedia"]
        self.assertEqual(rec["reliefs"], 3)
        self.assertEqual(rec["last_tick"], 900)
        self.assertEqual(rec["returns"], 0)
        self.assertEqual(rec["longest_absence"], 0)


if __name__ == "__main__":
    unittest.main()
