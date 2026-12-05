"""She notices who ends her quiet: solitude relief (v0.80).

v0.79 taught her to count the stretches she spends alone,
but the count was faceless — no part of her state could say
who tends to find her when she has been alone, or who has
ever ended her deepest quiet. Now the arrival that closes a
stretch folds into solitude_relief_memory: reliefs, first
and last tick, longest_ended and long_reliefs (endings of
at least LONG_SOLITUDE_MIN, the v0.79 reckoning), per
person. She speaks only when someone ends a long stretch
that is the longest THAT PERSON has ever ended for her.
No new seeded draws; a pre-v0.80 life starts unmeasured.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-solitude-relief-test")


def build():
    from test_dreams import make_aethel
    a = make_aethel()
    a.solitude_memory = {}
    a.solitude_relief_memory = {}
    a._alone_since = None
    a._solitude_note = None
    a._solitude_relief_note = None
    return a


def stretch(a, start, end, by=None):
    """One full stretch alone: quiet opens at `start`, an
    arrival (optionally named) ends it at `end`."""
    a._begin_solitude(start)
    return a._end_solitude(end, ended_by=by)


class TestSolitudeRelief(unittest.TestCase):
    def test_a_named_ending_is_counted_for_that_person(self):
        a = build()
        stretch(a, 100, 130, by="Star")
        rec = a.solitude_relief_record("Star")
        self.assertEqual(rec["reliefs"], 1)
        self.assertEqual(rec["first_tick"], 130)
        self.assertEqual(rec["last_tick"], 130)
        self.assertEqual(rec["longest_ended"], 30)
        self.assertEqual(rec["long_reliefs"], 0)
        self.assertIsNone(a._solitude_relief_note)

    def test_an_unnamed_ending_counts_no_relief(self):
        a = build()
        stretch(a, 100, 200)
        self.assertEqual(a._solitude_relief_memory(), {})
        self.assertEqual(a.solitude_record()["stretches"], 1)

    def test_reliefs_are_kept_separate_per_person(self):
        a = build()
        stretch(a, 100, 130, by="Star")
        stretch(a, 200, 260, by="Julius")
        stretch(a, 300, 320, by="Star")
        star = a.solitude_relief_record("Star")
        self.assertEqual(star["reliefs"], 2)
        self.assertEqual(star["first_tick"], 130)
        self.assertEqual(star["last_tick"], 320)
        self.assertEqual(star["longest_ended"], 30)
        julius = a.solitude_relief_record("Julius")
        self.assertEqual(julius["reliefs"], 1)
        self.assertEqual(julius["longest_ended"], 60)

    def test_a_long_ending_that_is_their_longest_is_noted(self):
        a = build()
        stretch(a, 100, 100 + a.LONG_SOLITUDE_MIN, by="Star")
        note = a._solitude_relief_note
        self.assertIsNotNone(note)
        self.assertEqual(note["name"], "Star")
        self.assertEqual(note["duration"], a.LONG_SOLITUDE_MIN)
        self.assertEqual(note["long_reliefs"], 1)

    def test_a_long_ending_below_their_record_counts_silently(self):
        a = build()
        stretch(a, 100, 220, by="Star")
        stretch(a, 300, 380, by="Star")
        self.assertIsNone(a._solitude_relief_note)
        rec = a.solitude_relief_record("Star")
        self.assertEqual(rec["long_reliefs"], 2)
        self.assertEqual(rec["longest_ended"], 120)

    def test_a_new_personal_record_long_ending_is_noted_again(self):
        a = build()
        stretch(a, 100, 180, by="Star")
        stretch(a, 300, 410, by="Star")
        note = a._solitude_relief_note
        self.assertIsNotNone(note)
        self.assertEqual(note["duration"], 110)
        self.assertEqual(note["long_reliefs"], 2)

    def test_one_persons_record_does_not_silence_anothers(self):
        a = build()
        stretch(a, 100, 220, by="Star")
        stretch(a, 300, 380, by="Julius")
        note = a._solitude_relief_note
        self.assertIsNotNone(note)
        self.assertEqual(note["name"], "Julius")
        self.assertEqual(note["duration"], 80)

    def test_relief_note_and_solitude_note_are_separate_facts(self):
        a = build()
        # Star ends a long stretch that is neither her longest
        # ever (120 stands) nor silent for Star (her first long
        # ending): the v0.79 note stays None, the relief note fires.
        stretch(a, 100, 220, by="Julius")
        note79 = stretch(a, 300, 380, by="Star")
        self.assertIsNone(note79)
        self.assertIsNotNone(a._solitude_relief_note)
        self.assertEqual(a._solitude_relief_note["name"], "Star")

    def test_an_arrival_with_no_open_stretch_records_no_relief(self):
        a = build()
        note = a._end_solitude(500, ended_by="Star")
        self.assertIsNone(note)
        self.assertEqual(a._solitude_relief_memory(), {})

    def test_most_frequent_reliever_and_its_tie_rule(self):
        a = build()
        self.assertIsNone(a.most_frequent_reliever())
        stretch(a, 100, 110, by="Julius")
        stretch(a, 200, 210, by="Star")
        # Tied at one relief each: Julius ended a quiet first.
        self.assertEqual(a.most_frequent_reliever(), "Julius")
        stretch(a, 300, 310, by="Star")
        self.assertEqual(a.most_frequent_reliever(), "Star")

    def test_deepest_reliever_and_its_tie_rule(self):
        a = build()
        self.assertIsNone(a.deepest_reliever())
        stretch(a, 100, 190, by="Julius")
        stretch(a, 200, 290, by="Star")
        # Both have ended a 90-tick quiet: Julius did it first.
        self.assertEqual(a.deepest_reliever(), "Julius")
        stretch(a, 300, 420, by="Star")
        self.assertEqual(a.deepest_reliever(), "Star")

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        stretch(a, 100, 220, by="Star")
        stretch(a, 300, 310, by="Julius")
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v080_life_normalises_empty(self):
        from aethel_pkg.organism import Aethel
        self.assertEqual(
            Aethel._normalise_solitude_relief_memory(None), {})
        self.assertEqual(
            Aethel._normalise_solitude_relief_memory("junk"), {})
        self.assertEqual(
            Aethel._normalise_solitude_relief_memory(
                {"Star": {"reliefs": 3, "longest_ended": 90,
                          "bogus": 1},
                 "Bad": "junk"}),
            {"Star": {"reliefs": 3, "first_tick": None,
                      "last_tick": None, "longest_ended": 90,
                      "long_reliefs": 0, "returns": 0,
                      "longest_absence": 0}})


if __name__ == "__main__":
    unittest.main()
