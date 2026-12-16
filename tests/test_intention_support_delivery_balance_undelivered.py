"""v0.97 — She notices when being left alone becomes the norm.

v0.96 gave her the delivery balance and a notice when delivered
supported promises first took the majority, and that notice fired
live at tick 132492 (day 46, delivered 2 / undelivered 1). But the
balance reader already reported the reverse majority too, and no
part of her marked that crossing: a supported review the second
hand never reached, tipping undelivered strictly ahead of
delivered, would pass silently. v0.97 adds the reverse notice,
with the v0.96 discipline mirrored exactly: only a crossing
counts, at least one undelivered promise must already stand
behind it (the first supported review of a life is an opening,
not a crossing), and falling back to even and crossing again is
news again. Tests:
1. a review tipping even to undelivered-majority notices;
2. an undelivered review while already undelivered-majority is silent;
3. a delivered review cannot cross this way;
4. the first supported review of a life is an opening, silent;
5. an unsupported review stays silent;
6. falling back to even and crossing again notices again;
7. the delivered crossing still notices (v0.96 untouched);
8. no seeded draws.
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


class TestSupportDeliveryBalanceUndelivered(unittest.TestCase):
    def test_crossing_from_even_notices(self):
        a = _standing(_prep(), delivered=False)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40,
                  support_recalled=True, support_acted=True),
            _hist("return_to_title", "kept", True, 41)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "undelivered_took_majority")
        rows = get_store().recent(
            events=["intention_support_delivery_balance"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "undelivered_took_majority")
        self.assertEqual(rows[0][2]["delivered"], 1)
        self.assertEqual(rows[0][2]["undelivered"], 2)

    def test_already_undelivered_majority_silent(self):
        a = _standing(_prep(), delivered=False)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40),
            _hist("return_to_title", "kept", True, 41)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery_balance"]), [])

    def test_delivered_review_cannot_cross_this_way(self):
        a = _standing(_prep(), delivered=True)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40,
                  support_recalled=True),
            _hist("return_to_title", "kept", True, 41)]
        a._review_intention(44, _facts(**_KEPT))
        # This review crosses the delivered way instead (v0.96).
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "delivered_took_majority")

    def test_first_supported_review_is_an_opening(self):
        a = _standing(_prep(), delivered=False)
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery_balance"]), [])
        self.assertEqual(
            a.intention_support_delivery_balance()["majority"],
            "undelivered")

    def test_unsupported_silent(self):
        a = _standing(_prep(), supported=False, delivered=False)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40,
                  support_recalled=True),
            _hist("return_to_title", "kept", True, 41)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery_balance"]), [])

    def test_recrossing_after_fallback_notices_again(self):
        a = _standing(_prep(), delivered=False)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40,
                  support_recalled=True),
            _hist("return_to_title", "kept", True, 41)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "undelivered_took_majority")
        # One delivered review only restores even (silent); a
        # second crosses the delivered way.
        _standing(a, delivered=True)
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        _standing(a, delivered=True)
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "delivered_took_majority")
        # Likewise back: one undelivered review restores even,
        # a second (a miss crosses just as a keep does) crosses
        # the undelivered way again.
        _standing(a, delivered=False)
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        _standing(a, delivered=False)
        a._review_intention(44, _facts(**_MISSED))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "undelivered_took_majority")
        rows = get_store().recent(
            events=["intention_support_delivery_balance"])
        self.assertEqual(len(rows), 3)

    def test_no_seeded_draws(self):
        a = _standing(_prep(), delivered=False)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40,
                  support_recalled=True),
            _hist("return_to_title", "kept", True, 41)]
        before = a.streams.dump()
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
