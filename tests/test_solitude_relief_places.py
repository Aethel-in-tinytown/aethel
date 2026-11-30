"""She notices where she is found: solitude relief places (v0.81).

v0.80 taught her who ends her quiet, but the record was
placeless — no part of her state could say where she tends
to be when someone finds her, or where her deepest quiet
was ever broken. Now the place she was standing in when a
stretch closed folds into solitude_relief_place_memory:
reliefs, first and last tick, longest_ended and long_reliefs
(endings of at least LONG_SOLITUDE_MIN, the v0.79 reckoning),
per place. She speaks only when a long stretch ends at a
place and is the longest quiet ever ended at that place.
No new seeded draws; a pre-v0.81 life starts unmeasured.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-solitude-relief-place-test")


def build():
    from test_dreams import make_aethel
    a = make_aethel()
    a.solitude_memory = {}
    a.solitude_relief_memory = {}
    a.solitude_relief_place_memory = {}
    a._alone_since = None
    a._solitude_note = None
    a._solitude_relief_note = None
    a._solitude_relief_place_note = None
    return a


def stretch(a, start, end, by=None, place=None):
    """One full stretch alone: quiet opens at `start`, an
    arrival (optionally named, optionally placed) ends it."""
    a._begin_solitude(start)
    return a._end_solitude(end, ended_by=by, place=place)


class TestSolitudeReliefPlaces(unittest.TestCase):
    def test_a_placed_ending_is_counted_for_that_place(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        rec = a.solitude_relief_place_record("wikipedia")
        self.assertEqual(rec["reliefs"], 1)
        self.assertEqual(rec["first_tick"], 130)
        self.assertEqual(rec["last_tick"], 130)
        self.assertEqual(rec["longest_ended"], 30)
        self.assertEqual(rec["long_reliefs"], 0)
        self.assertIsNone(a._solitude_relief_place_note)

    def test_a_placeless_ending_counts_no_relief_place(self):
        a = build()
        stretch(a, 100, 200, by="Star")
        self.assertEqual(a._solitude_relief_place_memory(), {})
        # The person relief still counts exactly as v0.80.
        self.assertEqual(a.solitude_relief_record("Star")["reliefs"], 1)

    def test_an_unnamed_ending_counts_no_relief_place(self):
        a = build()
        stretch(a, 100, 200, place="wikipedia")
        self.assertEqual(a._solitude_relief_place_memory(), {})
        self.assertEqual(a.solitude_record()["stretches"], 1)

    def test_relief_places_are_kept_separate_per_place(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 200, 260, by="Julius", place="home")
        stretch(a, 300, 320, by="Star", place="wikipedia")
        wiki = a.solitude_relief_place_record("wikipedia")
        self.assertEqual(wiki["reliefs"], 2)
        self.assertEqual(wiki["first_tick"], 130)
        self.assertEqual(wiki["last_tick"], 320)
        self.assertEqual(wiki["longest_ended"], 30)
        home = a.solitude_relief_place_record("home")
        self.assertEqual(home["reliefs"], 1)
        self.assertEqual(home["longest_ended"], 60)

    def test_a_long_ending_that_is_the_places_longest_is_noted(self):
        a = build()
        stretch(a, 100, 100 + a.LONG_SOLITUDE_MIN,
                by="Star", place="wikipedia")
        note = a._solitude_relief_place_note
        self.assertIsNotNone(note)
        self.assertEqual(note["place"], "wikipedia")
        self.assertEqual(note["duration"], a.LONG_SOLITUDE_MIN)
        self.assertEqual(note["long_reliefs"], 1)

    def test_a_long_ending_below_the_places_record_counts_silently(self):
        a = build()
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 300, 380, by="Julius", place="wikipedia")
        self.assertIsNone(a._solitude_relief_place_note)
        rec = a.solitude_relief_place_record("wikipedia")
        self.assertEqual(rec["long_reliefs"], 2)
        self.assertEqual(rec["longest_ended"], 120)

    def test_one_places_record_does_not_silence_anothers(self):
        a = build()
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 300, 380, by="Star", place="home")
        note = a._solitude_relief_place_note
        self.assertIsNotNone(note)
        self.assertEqual(note["place"], "home")
        self.assertEqual(note["duration"], 80)

    def test_place_note_fires_independently_of_person_note(self):
        a = build()
        # Star's personal record is 120 (at wikipedia). An
        # 80-tick ending by Star at home is below her personal
        # record (person note silent) but a first long ending
        # at home (place note fires).
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 300, 380, by="Star", place="home")
        self.assertIsNone(a._solitude_relief_note)
        self.assertIsNotNone(a._solitude_relief_place_note)
        self.assertEqual(a._solitude_relief_place_note["place"], "home")

    def test_an_arrival_with_no_open_stretch_records_no_relief_place(self):
        a = build()
        note = a._end_solitude(500, ended_by="Star", place="wikipedia")
        self.assertIsNone(note)
        self.assertEqual(a._solitude_relief_place_memory(), {})

    def test_most_relief_place_and_its_tie_rule(self):
        a = build()
        self.assertIsNone(a.most_relief_place())
        stretch(a, 100, 110, by="Star", place="home")
        stretch(a, 200, 210, by="Star", place="wikipedia")
        # Tied at one relief each: home was first.
        self.assertEqual(a.most_relief_place(), "home")
        stretch(a, 300, 310, by="Julius", place="wikipedia")
        self.assertEqual(a.most_relief_place(), "wikipedia")

    def test_deepest_relief_place_and_its_tie_rule(self):
        a = build()
        self.assertIsNone(a.deepest_relief_place())
        stretch(a, 100, 190, by="Star", place="home")
        stretch(a, 200, 290, by="Julius", place="wikipedia")
        # Both places have ended a 90-tick quiet: home first.
        self.assertEqual(a.deepest_relief_place(), "home")
        stretch(a, 300, 420, by="Star", place="wikipedia")
        self.assertEqual(a.deepest_relief_place(), "wikipedia")

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 300, 310, by="Julius", place="home")
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v081_life_normalises_empty(self):
        from aethel_pkg.organism import Aethel
        self.assertEqual(
            Aethel._normalise_solitude_relief_place_memory(None), {})
        self.assertEqual(
            Aethel._normalise_solitude_relief_place_memory("junk"), {})
        self.assertEqual(
            Aethel._normalise_solitude_relief_place_memory(
                {"wikipedia": {"reliefs": 3, "longest_ended": 90,
                               "bogus": 1},
                 "Bad": "junk"}),
            {"wikipedia": {"reliefs": 3, "first_tick": None,
                           "last_tick": None, "longest_ended": 90,
                           "long_reliefs": 0}})


if __name__ == "__main__":
    unittest.main()
