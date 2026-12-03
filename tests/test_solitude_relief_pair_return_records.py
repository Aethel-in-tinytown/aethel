"""She compares returns across pairings: relief-pair return records (v0.84).

v0.83 taught her relief-pair returns per pairing. What that
record still could not do was compare across pairings: no
part of her state could say which pairing has returned most
often, or which pairing's return waited longest. Now
most_returned_relief_pair() and deepest_return_relief_pair()
read the existing pair memory cross-pair (a pure read, no
new state), and a return whose gap strictly beats every
other pairing's pre-fold longest absence AND this pairing's
own previous longest absence, at RELIEF_PAIR_RETURN_MIN or
more, is a record return, stashed separately from the
v0.83 return note so the two fire independently together.
A first qualifying return, when no other pairing has a
longer absence, IS a record: its gap beats the other
pairings' longest absence (zero, when none has one) and its
own previous longest absence (zero). No new seeded draws;
the state shape is unchanged from v0.83, so no migration.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-relief-pair-record-test")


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
    a._solitude_relief_pair_record_return_note = None
    return a


def stretch(a, start, end, by=None, place=None):
    a._begin_solitude(start)
    return a._end_solitude(end, ended_by=by, place=place)


class TestSolitudeReliefPairReturnRecords(unittest.TestCase):
    def test_readers_empty_return_none(self):
        a = build()
        self.assertIsNone(a.most_returned_relief_pair())
        self.assertIsNone(a.deepest_return_relief_pair())
        # Reliefs without any return still read as None.
        stretch(a, 100, 130, by="Star", place="wikipedia")
        self.assertIsNone(a.most_returned_relief_pair())
        self.assertIsNone(a.deepest_return_relief_pair())

    def test_most_returned_picks_highest_returns(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        stretch(a, 1400, 1430, by="Star", place="wikipedia")
        stretch(a, 100, 130, by="Julius", place="home")
        stretch(a, 700, 730, by="Julius", place="home")
        self.assertEqual(a.most_returned_relief_pair(),
                         ("Star", "wikipedia", 2))

    def test_most_returned_tie_goes_to_earliest_first_tick(self):
        a = build()
        # Julius's pairing is counted first in the dict but
        # Star's pairing began earlier, so Star wins the tie.
        stretch(a, 200, 230, by="Julius", place="home")
        stretch(a, 800, 830, by="Julius", place="home")
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        self.assertEqual(a.most_returned_relief_pair(),
                         ("Star", "wikipedia", 1))

    def test_deepest_picks_highest_longest_absence(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        stretch(a, 100, 130, by="Julius", place="home")
        stretch(a, 1500, 1530, by="Julius", place="home")
        self.assertEqual(a.deepest_return_relief_pair(),
                         ("Julius", "home", 1400))

    def test_per_pair_separation(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        stretch(a, 1400, 1430, by="Star", place="wikipedia")
        stretch(a, 100, 130, by="Julius", place="home")
        stretch(a, 2000, 2030, by="Julius", place="home")
        # Most-returned and deepest are different pairings:
        # Star returned twice at short gaps, Julius once at
        # the longest gap. Neither reader borrows the other.
        self.assertEqual(a.most_returned_relief_pair(),
                         ("Star", "wikipedia", 2))
        self.assertEqual(a.deepest_return_relief_pair(),
                         ("Julius", "home", 1900))

    def test_record_note_fires_on_a_global_record(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        stretch(a, 100, 130, by="Julius", place="home")
        stretch(a, 1500, 1530, by="Julius", place="home")
        note = a._solitude_relief_pair_record_return_note
        self.assertIsNotNone(note)
        self.assertEqual(note["name"], "Julius")
        self.assertEqual(note["place"], "home")
        self.assertEqual(note["gap"], 1400)
        self.assertEqual(note["returns"], 1)

    def test_record_note_does_not_fire_on_a_non_record_return(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 1500, 1530, by="Star", place="wikipedia")
        stretch(a, 100, 130, by="Julius", place="home")
        stretch(a, 700, 730, by="Julius", place="home")
        # Julius's return is real (gap 600) but Star's pairing
        # already waited 1400, so no new record.
        self.assertIsNotNone(a._solitude_relief_pair_return_note)
        self.assertIsNone(
            a._solitude_relief_pair_record_return_note)

    def test_record_note_does_not_fire_below_the_minimum(self):
        a = build()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 300, 330, by="Star", place="wikipedia")
        self.assertIsNone(a._solitude_relief_pair_return_note)
        self.assertIsNone(
            a._solitude_relief_pair_record_return_note)

    def test_both_notes_can_fire_together(self):
        a = build()
        # A first qualifying return with no other pairing
        # holding a longer absence IS a record (it beats the
        # other pairings' zero and its own previous zero),
        # and the ordinary v0.83 return note fires beside it:
        # the two notes are independent.
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        self.assertIsNotNone(a._solitude_relief_pair_return_note)
        note = a._solitude_relief_pair_record_return_note
        self.assertIsNotNone(note)
        self.assertEqual(note["gap"], 600)
        self.assertEqual(note["returns"], 1)

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        stretch(a, 100, 130, by="Star", place="wikipedia")
        stretch(a, 700, 730, by="Star", place="wikipedia")
        a.most_returned_relief_pair()
        a.deepest_return_relief_pair()
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v084_memory_reads_back(self):
        # The v0.83 shape is the v0.84 shape: no migration.
        # A standing v0.83 pair memory loads through the
        # normaliser unchanged and both readers work on it.
        from aethel_pkg.organism import Aethel
        out = Aethel._normalise_solitude_relief_pair_memory(
            {"Star": {"wikipedia": {"reliefs": 3, "first_tick": 10,
                                    "last_tick": 900,
                                    "longest_ended": 90,
                                    "long_reliefs": 1,
                                    "returns": 2,
                                    "longest_absence": 600}},
             "Julius": {"home": {"reliefs": 2, "first_tick": 20,
                                 "last_tick": 800,
                                 "longest_ended": 40,
                                 "long_reliefs": 0,
                                 "returns": 1,
                                 "longest_absence": 1200}}})
        a = build()
        a.solitude_relief_pair_memory = out
        self.assertEqual(a.most_returned_relief_pair(),
                         ("Star", "wikipedia", 2))
        self.assertEqual(a.deepest_return_relief_pair(),
                         ("Julius", "home", 1200))


if __name__ == "__main__":
    unittest.main()
