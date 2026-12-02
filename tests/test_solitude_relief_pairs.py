"""She notices who finds her where: solitude relief pairs (v0.82).

v0.80 taught her who ends her quiet and v0.81 where she is
found, but those are marginals — neither could say which
person tends to find her at which place. Now the pair
(person, place) folds into solitude_relief_pair_memory:
reliefs, first and last tick, longest_ended and long_reliefs
(endings of at least LONG_SOLITUDE_MIN, the v0.79 reckoning),
per person per place. She speaks only when a long stretch
ends and is the longest quiet ever ended by that person at
that place. No new seeded draws; a pre-v0.82 life starts
unmeasured.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-solitude-relief-pair-test")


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
    return a


def stretch(a, start, end, by=None, place=None):
    a._begin_solitude(start)
    return a._end_solitude(end, ended_by=by, place=place)


class TestSolitudeReliefPairs(unittest.TestCase):
    def test_a_pair_ending_is_counted(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["reliefs"], 1)
        self.assertEqual(rec["first_tick"], 130)
        self.assertEqual(rec["last_tick"], 130)
        self.assertEqual(rec["longest_ended"], 30)
        self.assertEqual(rec["long_reliefs"], 0)
        self.assertIsNone(a._solitude_relief_pair_note)

    def test_a_placeless_ending_counts_no_pair(self):
        a = build()
        stretch(a, 100, 200, by="Star")
        self.assertEqual(a._solitude_relief_pair_memory(), {})
        self.assertEqual(a.solitude_relief_record("Star")["reliefs"], 1)

    def test_an_unnamed_ending_counts_no_pair(self):
        a = build()
        stretch(a, 100, 200, place="wikipedia")
        self.assertEqual(a._solitude_relief_pair_memory(), {})
        self.assertEqual(a.solitude_record()["stretches"], 1)

    def test_pairs_are_kept_separate(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 200, 260, by="Star", place="home")
        stretch(a, 300, 320, by="Julius", place="wikipedia")
        stretch(a, 400, 420, by="Star", place="wikipedia")
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["reliefs"], 2)
        self.assertEqual(rec["first_tick"], 130)
        self.assertEqual(rec["last_tick"], 420)
        self.assertEqual(
            a.solitude_relief_pair_record("Star", "home")["reliefs"], 1)
        self.assertEqual(
            a.solitude_relief_pair_record("Julius", "wikipedia")["reliefs"],
            1)
        self.assertIsNone(a.solitude_relief_pair_record("Julius", "home"))

    def test_a_long_ending_that_is_the_pairs_longest_is_noted(self):
        a = build()
        stretch(a, 100, 100 + a.LONG_SOLITUDE_MIN,
                by="Star", place="wikipedia")
        note = a._solitude_relief_pair_note
        self.assertIsNotNone(note)
        self.assertEqual(note["name"], "Star")
        self.assertEqual(note["place"], "wikipedia")
        self.assertEqual(note["duration"], a.LONG_SOLITUDE_MIN)
        self.assertEqual(note["long_reliefs"], 1)

    def test_a_long_ending_below_the_pairs_record_counts_silently(self):
        a = build()
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 300, 380, by="Star", place="wikipedia")
        self.assertIsNone(a._solitude_relief_pair_note)
        rec = a.solitude_relief_pair_record("Star", "wikipedia")
        self.assertEqual(rec["long_reliefs"], 2)
        self.assertEqual(rec["longest_ended"], 120)

    def test_pair_note_fires_independently_of_person_and_place_notes(self):
        a = build()
        # Star's personal record and wikipedia's place record
        # both become 120. An 80-tick ending by Julius at home
        # is a first long ending for that pair, while Julius's
        # personal note and home's place note also fire — so
        # instead pin the reverse: Star at home, 80 ticks, is
        # below Star's personal record (silent) and below
        # nothing at home... use a second place whose record
        # is already higher.
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 300, 420, by="Julius", place="home")
        stretch(a, 500, 580, by="Star", place="home")
        # Star's personal longest is 120 (silent), home's place
        # longest is 120 (silent), but Star-at-home is a first
        # long pair ending: the pair note fires alone.
        self.assertIsNone(a._solitude_relief_note)
        self.assertIsNone(a._solitude_relief_place_note)
        note = a._solitude_relief_pair_note
        self.assertIsNotNone(note)
        self.assertEqual(note["name"], "Star")
        self.assertEqual(note["place"], "home")
        self.assertEqual(note["duration"], 80)

    def test_an_arrival_with_no_open_stretch_records_no_pair(self):
        a = build()
        note = a._end_solitude(500, ended_by="Star", place="wikipedia")
        self.assertIsNone(note)
        self.assertEqual(a._solitude_relief_pair_memory(), {})

    def test_usual_relief_place_for_and_its_tie_rule(self):
        a = build()
        self.assertIsNone(a.usual_relief_place_for("Star"))
        stretch(a, 100, 110, by="Star", place="home")
        stretch(a, 200, 210, by="Star", place="wikipedia")
        self.assertEqual(a.usual_relief_place_for("Star"), "home")
        stretch(a, 300, 310, by="Star", place="wikipedia")
        self.assertEqual(a.usual_relief_place_for("Star"), "wikipedia")
        self.assertIsNone(a.usual_relief_place_for("Julius"))

    def test_usual_finder_at_place_and_its_tie_rule(self):
        a = build()
        self.assertIsNone(a.usual_finder_at_place("wikipedia"))
        stretch(a, 100, 110, by="Star", place="wikipedia")
        stretch(a, 200, 210, by="Julius", place="wikipedia")
        self.assertEqual(a.usual_finder_at_place("wikipedia"), "Star")
        stretch(a, 300, 310, by="Julius", place="wikipedia")
        self.assertEqual(a.usual_finder_at_place("wikipedia"), "Julius")
        self.assertIsNone(a.usual_finder_at_place("home"))

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        stretch(a, 100, 220, by="Star", place="wikipedia")
        stretch(a, 300, 310, by="Julius", place="home")
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v082_life_normalises_empty(self):
        from aethel_pkg.organism import Aethel
        self.assertEqual(
            Aethel._normalise_solitude_relief_pair_memory(None), {})
        self.assertEqual(
            Aethel._normalise_solitude_relief_pair_memory("junk"), {})
        self.assertEqual(
            Aethel._normalise_solitude_relief_pair_memory(
                {"Star": {"wikipedia": {"reliefs": 3,
                                        "longest_ended": 90,
                                        "bogus": 1},
                          "Bad": "junk"},
                 "Julius": "junk"}),
            {"Star": {"wikipedia": {"reliefs": 3, "first_tick": None,
                                    "last_tick": None,
                                    "longest_ended": 90,
                                    "long_reliefs": 0,
                                    "returns": 0,
                                    "longest_absence": 0}}})


if __name__ == "__main__":
    unittest.main()
