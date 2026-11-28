"""She notices how long she is alone: solitude (v0.79).

Everything since v0.70 counted company — arrivals, stays,
returns, places. Nothing counted the other side: the stretches
when no one is in her air at all. Now a stretch opens when her
company empties (_alone_since, round-tripped) and closes at the
next arrival into solitude_memory: stretches, total_ticks,
longest and long_stretches (at least LONG_SOLITUDE_MIN ticks —
60, past the 95th percentile of her real alone gaps). She speaks
only when a long stretch is also her longest yet. No new seeded
draws; a pre-v0.79 life starts unmeasured.
"""
import os
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-solitude-test")


def build():
    from test_dreams import make_aethel
    a = make_aethel()
    a.solitude_memory = {}
    a._alone_since = None
    a._solitude_note = None
    return a


def stretch(a, start, end):
    """One full stretch alone: quiet opens at `start`, an
    arrival ends it at `end`."""
    a._begin_solitude(start)
    return a._end_solitude(end)


class TestSolitude(unittest.TestCase):
    def test_short_stretch_counts_but_is_not_long(self):
        a = build()
        note = stretch(a, 100, 130)
        self.assertIsNone(note)
        rec = a.solitude_record()
        self.assertEqual(rec["stretches"], 1)
        self.assertEqual(rec["total_ticks"], 30)
        self.assertEqual(rec["longest"], 30)
        self.assertEqual(rec["long_stretches"], 0)

    def test_long_stretch_is_noted_when_it_is_the_longest_yet(self):
        a = build()
        note = stretch(a, 100, 100 + a.LONG_SOLITUDE_MIN)
        self.assertIsNotNone(note)
        self.assertEqual(note["duration"], a.LONG_SOLITUDE_MIN)
        self.assertEqual(note["long_stretches"], 1)
        rec = a.solitude_record()
        self.assertEqual(rec["longest"], a.LONG_SOLITUDE_MIN)
        self.assertEqual(rec["long_stretches"], 1)

    def test_below_the_minimum_is_not_long(self):
        a = build()
        note = stretch(a, 100, 100 + a.LONG_SOLITUDE_MIN - 1)
        self.assertIsNone(note)
        self.assertEqual(a.solitude_record()["long_stretches"], 0)

    def test_long_stretch_below_the_record_counts_silently(self):
        a = build()
        stretch(a, 100, 220)
        note = stretch(a, 300, 380)
        self.assertIsNone(note)
        rec = a.solitude_record()
        self.assertEqual(rec["long_stretches"], 2)
        self.assertEqual(rec["longest"], 120)
        self.assertEqual(rec["stretches"], 2)
        self.assertEqual(rec["total_ticks"], 200)

    def test_a_new_record_long_stretch_is_noted_again(self):
        a = build()
        stretch(a, 100, 180)
        note = stretch(a, 300, 410)
        self.assertIsNotNone(note)
        self.assertEqual(note["duration"], 110)
        self.assertEqual(note["long_stretches"], 2)

    def test_arrival_with_no_open_stretch_counts_nothing(self):
        a = build()
        note = a._end_solitude(500)
        self.assertIsNone(note)
        rec = a.solitude_record()
        self.assertEqual(rec["stretches"], 0)
        self.assertEqual(rec["total_ticks"], 0)

    def test_a_second_begin_does_not_restart_the_quiet(self):
        a = build()
        a._begin_solitude(100)
        a._begin_solitude(150)
        note = a._end_solitude(190)
        self.assertIsNotNone(note)
        self.assertEqual(note["duration"], 90)

    def test_current_solitude_reads_the_open_stretch(self):
        a = build()
        self.assertEqual(a.current_solitude(500), 0)
        a._begin_solitude(400)
        self.assertEqual(a.current_solitude(500), 100)
        a._end_solitude(500)
        self.assertEqual(a.current_solitude(600), 0)

    def test_open_stretch_round_trips(self):
        a = build()
        a._begin_solitude(100)
        restored = a._normalise_alone_since(a._alone_since)
        self.assertEqual(restored, 100)
        a._alone_since = restored
        note = a._end_solitude(170)
        self.assertEqual(note["duration"], 70)

    def test_no_seeded_draws(self):
        a = build()
        before = a.streams.dump()
        stretch(a, 100, 220)
        stretch(a, 300, 310)
        self.assertEqual(a.streams.dump(), before)

    def test_pre_v079_life_normalises_empty(self):
        from aethel_pkg.organism import Aethel
        self.assertEqual(
            Aethel._normalise_solitude_memory(None),
            {"stretches": 0, "total_ticks": 0,
             "longest": 0, "long_stretches": 0})
        self.assertEqual(
            Aethel._normalise_solitude_memory("junk"),
            Aethel._empty_solitude_memory())
        self.assertEqual(
            Aethel._normalise_solitude_memory(
                {"stretches": 3, "longest": 90, "bogus": 1}),
            {"stretches": 3, "total_ticks": 0,
             "longest": 90, "long_stretches": 0})
        self.assertIsNone(Aethel._normalise_alone_since(None))
        self.assertIsNone(Aethel._normalise_alone_since("junk"))
        self.assertEqual(Aethel._normalise_alone_since(42.0), 42)


if __name__ == "__main__":
    unittest.main()
