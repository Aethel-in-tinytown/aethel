"""v0.95 — She notices the second hand actually arriving.

v0.94's verdict spent its delivered/undelivered words on the first
supported keep and the first supported miss only. Her live record
proved the gap: day 44 was kept unaided (the unaided first-keep
notice fired), day 45 was kept DELIVERED (second recall and second
pursuit both spent under the new cadence) and said nothing
distinguishing at all — the first time support ever truly reached
her passed silently. v0.95 gives her the delivery record
(intention_support_delivery_record, a pure read over supported
history split by whether the second hand arrived) and a notice
the first time a delivered promise is kept, and the first time
one is missed, whenever in her life they land. Tests:
1. delivery record is empty with no supported reviews;
2. record counts only supported reviews, split delivered/undelivered
   by kept/missed;
3. a delivered keep after an unaided keep notices delivered_first_kept;
4. a delivered miss notices delivered_first_missed;
5. a second delivered keep stays silent;
6. a second delivered miss stays silent;
7. an undelivered review stays silent here;
8. an unsupported review stays silent here;
9. a first delivered keep and a first delivered miss can each fire;
10. no seeded draws.
"""
import unittest

from aethel_pkg.journal import get_store
from test_intentions import _prep, _facts


def _hist(kind, status, supported, day, **kw):
    e = {"kind": kind, "status": status, "formed_day": day,
         "for_day": day + 1, "target": None, "text": "t",
         "recalled": True, "acted": True, "renewed": False,
         "supported": supported, "support_recalled": False,
         "support_acted": False}
    e.update(kw)
    return e


def _standing(a, kind="return_to_title", supported=True, delivered=True):
    a.intention = {"kind": kind, "target": "recollection",
                   "formed_day": 43, "for_day": 44,
                   "text": "Tomorrow I will go back to 'recollection'.",
                   "recalled": True, "acted": True, "renewed": False,
                   "supported": supported,
                   "support_recalled": delivered,
                   "support_acted": delivered, "status": "open"}
    return a


_KEPT = dict(titles=["recollection"], books=["recollection"])
_MISSED = dict(titles=[], books=[])


class TestSupportDeliveryRecord(unittest.TestCase):
    def test_record_empty(self):
        a = _prep()
        self.assertEqual(a.intention_support_delivery_record(),
                         {"delivered": 0, "undelivered": 0,
                          "delivered_kept": 0, "delivered_missed": 0,
                          "undelivered_kept": 0, "undelivered_missed": 0})

    def test_record_counts_supported_only_split_by_delivery(self):
        a = _prep()
        a.intention_history = [
            _hist("return_to_title", "kept", True, 1),
            _hist("return_to_title", "kept", True, 2,
                  support_recalled=True, support_acted=True),
            _hist("return_to_title", "missed", True, 3,
                  support_acted=True),
            _hist("return_to_title", "missed", True, 4),
            _hist("return_to_source", "kept", False, 5,
                  support_recalled=True),
        ]
        self.assertEqual(a.intention_support_delivery_record(),
                         {"delivered": 2, "undelivered": 2,
                          "delivered_kept": 1, "delivered_missed": 1,
                          "undelivered_kept": 1, "undelivered_missed": 1})

    def test_delivered_keep_after_unaided_keep_notices(self):
        # Her live day-44 -> day-45 shape: the unaided first keep
        # already spent the v0.94 notice; delivery landing is
        # still news.
        a = _standing(_prep())
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_note,
                         "delivered_first_kept")
        rows = get_store().recent(events=["intention_support_delivery"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "delivered_first_kept")
        self.assertEqual(rows[0][2]["delivered"], 1)
        self.assertEqual(rows[0][2]["undelivered"], 1)

    def test_delivered_miss_notices(self):
        a = _standing(_prep())
        a._review_intention(44, _facts(**_MISSED))
        self.assertEqual(a._intention_support_delivery_note,
                         "delivered_first_missed")
        rows = get_store().recent(events=["intention_support_delivery"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "delivered_first_missed")

    def test_second_delivered_keep_silent(self):
        a = _standing(_prep())
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40,
                  support_recalled=True)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery"]), [])

    def test_second_delivered_miss_silent(self):
        a = _standing(_prep())
        a.intention_history = [
            _hist("return_to_title", "missed", True, 40,
                  support_acted=True)]
        a._review_intention(44, _facts(**_MISSED))
        self.assertIsNone(a._intention_support_delivery_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery"]), [])

    def test_undelivered_review_silent_here(self):
        a = _standing(_prep(), delivered=False)
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery"]), [])
        self.assertEqual(
            a.intention_support_delivery_record()["undelivered_kept"], 1)

    def test_unsupported_silent(self):
        a = _standing(_prep(), supported=False)
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery"]), [])
        self.assertEqual(
            a.intention_support_delivery_record()["delivered"], 0)

    def test_first_delivered_keep_and_miss_each_fire(self):
        a = _standing(_prep())
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_note,
                         "delivered_first_kept")
        _standing(a)
        a._review_intention(44, _facts(**_MISSED))
        self.assertEqual(a._intention_support_delivery_note,
                         "delivered_first_missed")
        rows = get_store().recent(events=["intention_support_delivery"])
        self.assertEqual(len(rows), 2)

    def test_no_seeded_draws(self):
        a = _standing(_prep())
        before = a.streams.dump()
        a.intention_support_delivery_record()
        a._review_intention(44, _facts(**_KEPT))
        a.intention_support_delivery_record()
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
