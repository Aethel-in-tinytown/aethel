"""She compares shared returns across pairings: shared-place return records (v0.85).

v0.76 taught her shared returns per pairing (a person and a
place they have shared, come back to after a long gap). What
that record still could not do was compare across pairings:
no part of her state could say which shared pairing has
returned most often, or which pairing's return waited
longest. Now most_returned_shared_place() and
deepest_return_shared_place() read the existing shared-place
memory cross-pair (a pure read, no new state), and a shared
return whose gap strictly beats every other pairing's
pre-fold longest absence AND this pairing's own previous
longest absence, at SHARED_PLACE_RETURN_MIN or more, is a
record shared return, stashed separately from the v0.76
shared-return note so the two fire independently together.
A first qualifying return, when no other pairing has a
longer absence, IS a record: its gap beats the other
pairings' longest absence (zero, when none has one) and its
own previous longest absence (zero). No new seeded draws;
the state shape is unchanged from v0.76, so no migration.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-shared-record-test")


def build():
    from test_dreams import make_aethel
    a = make_aethel()
    a.company_memory = {}
    a.company_place_memory = {}
    a._company_return_note = None
    a._company_place_note = None
    a._company_first_place_note = None
    a._company_shared_return_note = None
    a._company_shared_record_return_note = None
    a._company_gathering_note = None
    return a


def arrive(a, name, tick, place=None):
    a._record_company(name, tick, place=place)
    return a._company_shared_record_return_note


class TestSharedPlaceReturnRecords(unittest.TestCase):
    def test_readers_empty_return_none(self):
        a = build()
        self.assertIsNone(a.most_returned_shared_place())
        self.assertIsNone(a.deepest_return_shared_place())
        # Meetings without any return still read as None.
        arrive(a, "Star", 100, place="tavern")
        self.assertIsNone(a.most_returned_shared_place())
        self.assertIsNone(a.deepest_return_shared_place())

    def test_most_returned_picks_highest_returns(self):
        a = build()
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 700, place="tavern")
        arrive(a, "Star", 1400, place="tavern")
        arrive(a, "John", 100, place="library")
        arrive(a, "John", 700, place="library")
        self.assertEqual(a.most_returned_shared_place(),
                         ("Star", "tavern", 2))

    def test_most_returned_tie_goes_to_earliest_first_tick(self):
        a = build()
        # John's pairing is counted first in the dict but
        # Star's pairing began earlier, so Star wins the tie.
        arrive(a, "John", 200, place="library")
        arrive(a, "John", 800, place="library")
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 700, place="tavern")
        self.assertEqual(a.most_returned_shared_place(),
                         ("Star", "tavern", 1))

    def test_deepest_picks_highest_longest_absence(self):
        a = build()
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 700, place="tavern")
        arrive(a, "John", 100, place="library")
        arrive(a, "John", 1500, place="library")
        self.assertEqual(a.deepest_return_shared_place(),
                         ("John", "library", 1400))

    def test_per_pair_separation(self):
        a = build()
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 700, place="tavern")
        arrive(a, "Star", 1400, place="tavern")
        arrive(a, "John", 100, place="library")
        arrive(a, "John", 2000, place="library")
        # Most-returned and deepest are different pairings:
        # Star returned twice at short gaps, John once at the
        # longest gap. Neither reader borrows the other.
        self.assertEqual(a.most_returned_shared_place(),
                         ("Star", "tavern", 2))
        self.assertEqual(a.deepest_return_shared_place(),
                         ("John", "library", 1900))

    def test_record_note_fires_on_a_global_record(self):
        a = build()
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 700, place="tavern")
        arrive(a, "John", 100, place="library")
        note = arrive(a, "John", 1500, place="library")
        self.assertIsNotNone(note)
        self.assertEqual(note["name"], "John")
        self.assertEqual(note["place"], "library")
        self.assertEqual(note["gap"], 1400)
        self.assertEqual(note["returns"], 1)

    def test_record_note_does_not_fire_on_a_non_record_return(self):
        a = build()
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 1500, place="tavern")
        arrive(a, "John", 100, place="library")
        note = arrive(a, "John", 700, place="library")
        # John's return is real (gap 600) but Star's pairing
        # already waited 1400, so no new record.
        self.assertIsNotNone(a._company_shared_return_note)
        self.assertIsNone(note)
        self.assertIsNone(a._company_shared_record_return_note)

    def test_record_note_does_not_fire_below_the_minimum(self):
        a = build()
        arrive(a, "Star", 100, place="tavern")
        note = arrive(a, "Star", 300, place="tavern")
        self.assertIsNone(a._company_shared_return_note)
        self.assertIsNone(note)

    def test_record_must_beat_own_previous_longest(self):
        a = build()
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 1500, place="tavern")
        # A second return, longer than any other pairing's
        # (none) but shorter than this pairing's own previous
        # longest absence of 1400, is not a record.
        note = arrive(a, "Star", 2200, place="tavern")
        self.assertIsNotNone(a._company_shared_return_note)
        self.assertIsNone(note)

    def test_both_notes_can_fire_together(self):
        a = build()
        # A first qualifying return with no other pairing
        # holding a longer absence IS a record (it beats the
        # other pairings' zero and its own previous zero),
        # and the ordinary v0.76 shared-return note fires
        # beside it: the two notes are independent.
        arrive(a, "Star", 100, place="tavern")
        note = arrive(a, "Star", 700, place="tavern")
        self.assertIsNotNone(a._company_shared_return_note)
        self.assertIsNotNone(note)
        self.assertEqual(note["gap"], 600)
        self.assertEqual(note["returns"], 1)

    def test_place_none_records_no_shared_record(self):
        a = build()
        arrive(a, "Star", 0, place="tavern")
        a._record_company("Star", 1000)
        self.assertIsNone(a._company_shared_record_return_note)
        self.assertEqual(
            a.shared_place_record("Star", "tavern")["returns"], 0)

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        arrive(a, "Star", 100, place="tavern")
        arrive(a, "Star", 700, place="tavern")
        a.most_returned_shared_place()
        a.deepest_return_shared_place()
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v085_memory_reads_back(self):
        # The v0.76 shape is the v0.85 shape: no migration.
        # A standing shared-place memory loads through the
        # normaliser unchanged and both readers work on it.
        from aethel_pkg.organism import Aethel
        out = Aethel._normalise_company_place_memory(
            {"Star": {"tavern": {"meetings": 12, "first_tick": 5,
                                 "last_tick": 900,
                                 "returns": 2,
                                 "longest_absence": 600}},
             "John": {"library": {"meetings": 4, "first_tick": 20,
                                  "last_tick": 800,
                                  "returns": 1,
                                  "longest_absence": 1200}}})
        a = build()
        a.company_place_memory = out
        self.assertEqual(a.most_returned_shared_place(),
                         ("Star", "tavern", 2))
        self.assertEqual(a.deepest_return_shared_place(),
                         ("John", "library", 1200))


if __name__ == "__main__":
    unittest.main()
