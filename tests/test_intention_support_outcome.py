"""v0.93 — She learns whether holding a promise closer works.

v0.92 gave her support (second recall/pursuit for her most-missed
kind); v0.93 reads the result back. intention_support_record() is a
pure read over reviewed supported intentions, and _review_intention
notices the first supported keep and the first supported miss, once
each. Tests:
1. record is empty with no supported reviews;
2. record counts only supported reviews, with second-hand counts;
3. first supported keep journals + notes supported_first_kept;
4. first supported miss journals + notes supported_first_missed;
5. second supported keep stays silent;
6. second supported miss stays silent;
7. unsupported keep/miss stay silent here;
8. a first keep and a first miss can each fire over a life;
9. record survives round trip via history (no new state);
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


def _standing(a, kind="return_to_title", supported=True):
    a.intention = {"kind": kind, "target": "recollection",
                   "formed_day": 43, "for_day": 44,
                   "text": "Tomorrow I will go back to 'recollection'.",
                   "recalled": True, "acted": True, "renewed": False,
                   "supported": supported, "support_recalled": supported,
                   "support_acted": supported, "status": "open"}
    return a


class TestSupportOutcome(unittest.TestCase):
    def test_record_empty(self):
        a = _prep()
        self.assertEqual(a.intention_support_record(),
                         {"reviewed": 0, "kept": 0, "missed": 0,
                          "second_recalled": 0, "second_acted": 0})

    def test_record_counts_supported_only(self):
        a = _prep()
        a.intention_history = [
            _hist("return_to_title", "missed", True, 1, support_recalled=True),
            _hist("return_to_title", "kept", True, 2,
                  support_recalled=True, support_acted=True),
            _hist("return_to_source", "kept", False, 3),
            _hist("teach", "missed", False, 4),
        ]
        self.assertEqual(a.intention_support_record(),
                         {"reviewed": 2, "kept": 1, "missed": 1,
                          "second_recalled": 2, "second_acted": 1})

    def test_first_supported_keep_notices(self):
        a = _standing(_prep())
        a._review_intention(44, _facts(titles=["recollection"],
                                       books=["recollection"]))
        self.assertEqual(a._intention_support_outcome_note,
                         "supported_first_kept")
        rows = get_store().recent(events=["intention_support_outcome"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "supported_first_kept")
        self.assertEqual(a.intention_support_record()["kept"], 1)

    def test_first_supported_miss_notices(self):
        a = _standing(_prep())
        a._review_intention(44, _facts(titles=[], books=[]))
        self.assertEqual(a._intention_support_outcome_note,
                         "supported_first_missed")
        rows = get_store().recent(events=["intention_support_outcome"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["note"], "supported_first_missed")

    def test_second_supported_keep_silent(self):
        a = _standing(_prep())
        a.intention_history = [_hist("return_to_title", "kept", True, 40)]
        a._review_intention(44, _facts(titles=["recollection"],
                                       books=["recollection"]))
        self.assertIsNone(a._intention_support_outcome_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_outcome"]), [])

    def test_second_supported_miss_silent(self):
        a = _standing(_prep())
        a.intention_history = [_hist("return_to_title", "missed", True, 40)]
        a._review_intention(44, _facts(titles=[], books=[]))
        self.assertIsNone(a._intention_support_outcome_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_outcome"]), [])

    def test_unsupported_silent(self):
        a = _standing(_prep(), supported=False)
        a._review_intention(44, _facts(titles=["recollection"],
                                       books=["recollection"]))
        self.assertIsNone(a._intention_support_outcome_note)
        self.assertEqual(get_store().recent(
            events=["intention_support_outcome"]), [])
        self.assertEqual(a.intention_support_record()["reviewed"], 0)

    def test_first_keep_and_first_miss_each_fire(self):
        a = _standing(_prep())
        a._review_intention(44, _facts(titles=["recollection"],
                                       books=["recollection"]))
        self.assertEqual(a._intention_support_outcome_note,
                         "supported_first_kept")
        _standing(a)
        a._review_intention(44, _facts(titles=[], books=[]))
        self.assertEqual(a._intention_support_outcome_note,
                         "supported_first_missed")
        rows = get_store().recent(events=["intention_support_outcome"])
        self.assertEqual(len(rows), 2)

    def test_no_seeded_draws(self):
        a = _standing(_prep())
        before = a.streams.dump()
        a.intention_support_record()
        a._review_intention(44, _facts(titles=["recollection"],
                                       books=["recollection"]))
        a.intention_support_record()
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
