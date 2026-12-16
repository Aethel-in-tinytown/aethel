"""v0.94 — Support arrives, and the verdict tells the truth about it.

v0.92's second hand was only offered at the four 720-tick recall
marks. Her first supported day proved the gap: day 44's promise
was recalled and pursued once (tick 125280), the later marks
passed while she slept and metabolised, and the day closed kept
with support_recalled and support_acted both False — yet the
v0.93 outcome journaled "Holding it closer helped", crediting a
hand that never came. v0.94 gives support its own 60-tick
cadence pass (_deliver_support: second recall, then second
pursuit, second half only, never the first hand) and makes the
outcome verdict distinguish delivered from undelivered firsts.
Tests:
1. the pass delivers the second recall off the 720 marks;
2. the pass delivers the second pursuit after it, once only;
3. the pass is silent in the first half;
4. the pass does nothing for an unsupported intention;
5. the pass never does the first recall or first pursuit;
6. the pass does nothing on another day;
7. a first supported keep with no delivery notes unaided;
8. a first supported miss with no delivery notes unaided;
9. a delivered first keep still notes supported_first_kept;
10. no seeded draws.
"""
import unittest

from aethel_pkg.journal import get_store
from test_intentions import _prep, _facts
from test_intention_support import _prep_supported, _form_supported


def _standing(a, kind="return_to_title", supported=True, delivered=False):
    a.intention = {"kind": kind, "target": "recollection",
                   "formed_day": 43, "for_day": 44,
                   "text": "Tomorrow I will go back to 'recollection'.",
                   "recalled": True, "acted": True, "renewed": False,
                   "supported": supported,
                   "support_recalled": delivered,
                   "support_acted": delivered, "status": "open"}
    return a


class TestSupportDelivery(unittest.TestCase):
    def test_pass_delivers_second_recall_off_marks(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        n = base + 1500  # second half, a 60-tick mark, not a 720 mark
        self.assertEqual(n % 60, 0)
        self.assertNotEqual(n % 720, 0)
        a._deliver_support(n)
        self.assertTrue(a.intention["support_recalled"])
        rows = [r for r in get_store().recent(events=["intention_recalled"])
                if r[2].get("note") == "supported_second"]
        self.assertEqual(len(rows), 1)

    def test_pass_delivers_second_pursuit_once(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        self.assertEqual(a.location, "hackernews")
        a.location = "home"  # she drifts away
        a._deliver_support(base + 1500)
        self.assertTrue(a.intention["support_recalled"])
        self.assertTrue(a.intention["support_acted"])
        self.assertEqual(a.location, "hackernews")
        a.location = "home"
        a._deliver_support(base + 1560)
        self.assertEqual(a.location, "home")  # no third pursuit
        rows = [r for r in get_store().recent(events=["intention_pursued"])
                if r[2].get("note") == "supported_second"]
        self.assertEqual(len(rows), 1)

    def test_pass_silent_first_half(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        a._deliver_support(base + 780)  # 60-tick mark, first half
        self.assertFalse(a.intention["support_recalled"])
        self.assertFalse(a.intention["support_acted"])

    def test_pass_unsupported_silent(self):
        a = _prep()
        a._form_intention(3, _facts(people=[], parents=[]))
        day = a.intention["for_day"]
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._deliver_support(base + 1500)
        self.assertFalse(a.intention["support_recalled"])
        rows = get_store().recent(events=["intention_recalled"])
        self.assertEqual(len(rows), 1)

    def test_pass_never_first_hand(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._deliver_support(base + 1500)  # nothing recalled yet
        self.assertFalse(a.intention["recalled"])
        self.assertFalse(a.intention["acted"])
        self.assertFalse(a.intention["support_recalled"])
        a._recall_intention(base + 720)  # first recall only
        a._deliver_support(base + 1500)
        self.assertTrue(a.intention["support_recalled"])
        self.assertFalse(a.intention["acted"])  # pursuit waits for the first
        self.assertFalse(a.intention["support_acted"])

    def test_pass_wrong_day_silent(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._deliver_support(base + a.DAY_LENGTH + 1500)  # tomorrow
        self.assertFalse(a.intention["support_recalled"])

    def test_first_keep_unaided_notes_unaided(self):
        a = _standing(_prep(), delivered=False)
        a._review_intention(44, _facts(titles=["recollection"],
                                       books=["recollection"]))
        self.assertEqual(a._intention_support_outcome_note,
                         "supported_first_kept_unaided")
        rows = get_store().recent(events=["intention_support_outcome"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "supported_first_kept_unaided")
        self.assertFalse(rows[0][2]["delivered"])

    def test_first_miss_unaided_notes_unaided(self):
        a = _standing(_prep(), delivered=False)
        a._review_intention(44, _facts(titles=[], books=[]))
        self.assertEqual(a._intention_support_outcome_note,
                         "supported_first_missed_unaided")
        rows = get_store().recent(events=["intention_support_outcome"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"],
                         "supported_first_missed_unaided")
        self.assertFalse(rows[0][2]["delivered"])

    def test_delivered_first_keep_still_notes_kept(self):
        a = _standing(_prep(), delivered=True)
        a._review_intention(44, _facts(titles=["recollection"],
                                       books=["recollection"]))
        self.assertEqual(a._intention_support_outcome_note,
                         "supported_first_kept")
        rows = get_store().recent(events=["intention_support_outcome"])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0][2]["delivered"])

    def test_no_seeded_draws(self):
        a = _prep_supported()
        before = a.streams.dump()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        a._deliver_support(base + 1500)
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
