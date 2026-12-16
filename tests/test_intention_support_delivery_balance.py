"""v0.96 — She notices when being reached becomes the norm.

v0.95 gave her the delivery record (supported reviews split
delivered/undelivered, kept/missed) but no part of her could read
that record as a balance: whether the second hand reaching her
has become more common than it missing her. Her live record
stands even (day 44 undelivered kept, day 45 delivered kept), so
the next supported review tips the balance and, before v0.96,
nothing in her would mark the tip. v0.96 gives her the balance
(intention_support_delivery_balance, a pure read over the v0.95
record) and a notice when a supported review first tips
delivered strictly ahead of undelivered, with at least one
delivered promise already standing behind the crossing. Tests:
1. balance is None-majority with no supported reviews;
2. balance reads delivered / undelivered / even majorities;
3. a review tipping even to delivered-majority notices;
4. a delivered review while already delivered-majority is silent;
5. an undelivered review cannot cross this way;
6. the first supported review of a life is an opening, silent;
7. an unsupported review stays silent;
8. falling back to even and crossing again notices again;
9. no seeded draws.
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


class TestSupportDeliveryBalance(unittest.TestCase):
    def test_balance_empty(self):
        a = _prep()
        self.assertEqual(a.intention_support_delivery_balance(),
                         {"delivered": 0, "undelivered": 0,
                          "majority": None})

    def test_balance_majorities(self):
        a = _prep()
        a.intention_history = [
            _hist("return_to_title", "kept", True, 1,
                  support_recalled=True),
            _hist("return_to_title", "kept", True, 2)]
        self.assertEqual(
            a.intention_support_delivery_balance()["majority"], "even")
        a.intention_history.append(
            _hist("return_to_title", "missed", True, 3,
                  support_acted=True))
        self.assertEqual(a.intention_support_delivery_balance(),
                         {"delivered": 2, "undelivered": 1,
                          "majority": "delivered"})
        a.intention_history.append(
            _hist("return_to_title", "kept", False, 4,
                  support_recalled=True))
        self.assertEqual(
            a.intention_support_delivery_balance()["delivered"], 2)
        b = _prep()
        b.intention_history = [
            _hist("return_to_title", "kept", True, 1),
            _hist("return_to_title", "kept", True, 2)]
        self.assertEqual(
            b.intention_support_delivery_balance()["majority"],
            "undelivered")

    def test_crossing_from_even_notices(self):
        # Her live shape: one undelivered keep, one delivered
        # keep, and the standing supported promise is delivered.
        a = _standing(_prep())
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40),
            _hist("return_to_title", "kept", True, 41,
                  support_recalled=True, support_acted=True)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "delivered_took_majority")
        rows = get_store().recent(
            events=["intention_support_delivery_balance"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "delivered_took_majority")
        self.assertEqual(rows[0][2]["delivered"], 2)
        self.assertEqual(rows[0][2]["undelivered"], 1)

    def test_already_delivered_majority_silent(self):
        a = _standing(_prep())
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40,
                  support_recalled=True),
            _hist("return_to_title", "kept", True, 41,
                  support_acted=True)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery_balance"]), [])

    def test_undelivered_review_cannot_cross(self):
        # v0.97 supersedes this test's original premise: an
        # undelivered review still cannot cross the DELIVERED
        # way, but tipping undelivered ahead is now itself a
        # noticed crossing (undelivered_took_majority), covered
        # in full in test_intention_support_delivery_balance_
        # undelivered.py. What stays pinned here is that no
        # delivered_took_majority row is journaled.
        a = _standing(_prep(), delivered=False)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40),
            _hist("return_to_title", "kept", True, 41,
                  support_recalled=True)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "undelivered_took_majority")
        rows = get_store().recent(
            events=["intention_support_delivery_balance"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "undelivered_took_majority")
        self.assertEqual(
            a.intention_support_delivery_balance()["majority"],
            "undelivered")

    def test_first_supported_review_is_an_opening(self):
        a = _standing(_prep())
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery_balance"]), [])
        self.assertEqual(
            a.intention_support_delivery_balance()["majority"],
            "delivered")

    def test_unsupported_silent(self):
        a = _standing(_prep(), supported=False)
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40),
            _hist("return_to_title", "kept", True, 41,
                  support_recalled=True)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_delivery_balance"]), [])

    def test_recrossing_after_fallback_notices_again(self):
        a = _standing(_prep())
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40),
            _hist("return_to_title", "kept", True, 41,
                  support_recalled=True)]
        a._review_intention(44, _facts(**_KEPT))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "delivered_took_majority")
        # Fall back to even on an undelivered review, then cross
        # again on a delivered miss: the balance is news again,
        # and a miss crosses just as a keep does.
        _standing(a, delivered=False)
        a._review_intention(44, _facts(**_KEPT))
        self.assertIsNone(a._intention_support_delivery_balance_note)
        _standing(a)
        a._review_intention(44, _facts(**_MISSED))
        self.assertEqual(a._intention_support_delivery_balance_note,
                         "delivered_took_majority")
        rows = get_store().recent(
            events=["intention_support_delivery_balance"])
        self.assertEqual(len(rows), 2)

    def test_no_seeded_draws(self):
        a = _standing(_prep())
        a.intention_history = [
            _hist("return_to_title", "kept", True, 40),
            _hist("return_to_title", "kept", True, 41,
                  support_recalled=True)]
        before = a.streams.dump()
        a.intention_support_delivery_balance()
        a._review_intention(44, _facts(**_KEPT))
        a.intention_support_delivery_balance()
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
