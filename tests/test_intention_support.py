"""v0.92 — She holds the promise she breaks most closer: intention support.

v0.91 taught her which kind of promise she breaks most; v0.92
applies it. A new intention whose kind is the sole most-missed
kind (>=2 misses, strictly ahead) is formed `supported`: it is
recalled a second time in the second half of its day, and after
that second recall it pursues a second time. Tests:
1. support kind reads sole leader only (none / <2 / tie);
2. formation of the most-missed kind is supported + journaled;
3. formation of another kind is not supported;
4. a renewal of the most-missed kind is supported;
5. second recall fires in the second half, once only;
6. second recall stays silent in the first half / unsupported;
7. second pursuit after second recall walks her back, once;
8. second pursuit needs the second recall first;
9. second pursuit does not judge the promise;
10. round trip carries the support flags;
11. pre-v0.92 records normalise with support flags False;
12. no seeded draws.
"""
import unittest

from aethel_pkg.journal import get_store
from test_intentions import _prep, _facts


def _missed(kind, day):
    return {"kind": kind, "status": "missed", "formed_day": day,
            "for_day": day + 1, "target": None, "text": "t",
            "recalled": True, "acted": True, "renewed": False}


def _prep_supported():
    a = _prep()
    a.longing = 0.0  # the longing ledger reads it on a want-touch
    a.recent_actions = []  # _acted appends the walk here
    a.reading_list = []
    a.location = "home"
    a.intention_history = [_missed("seek_company", 1), _missed("seek_company", 2)]
    return a


def _form_supported(a):
    a._form_intention(3, _facts(people=[], parents=[]))
    assert a.intention["kind"] == "seek_company"
    assert a.intention["supported"]
    return a.intention["for_day"]


class TestIntentionSupport(unittest.TestCase):
    def test_support_kind_sole_leader_only(self):
        a = _prep()
        self.assertIsNone(a.intention_support_kind())
        a.intention_history = [_missed("teach", 1)]
        self.assertIsNone(a.intention_support_kind())
        a.intention_history = [_missed("teach", 1), _missed("seek_company", 2),
                               _missed("seek_company", 3), _missed("teach", 4)]
        self.assertIsNone(a.intention_support_kind())  # 2-2 tie
        a.intention_history.append(_missed("teach", 5))
        self.assertEqual(a.intention_support_kind(), "teach")

    def test_formation_supported_and_journaled(self):
        a = _prep_supported()
        _form_supported(a)
        self.assertEqual(a._intention_support_note, "supported_kind")
        rows = get_store().recent(events=["intention_supported"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2]["kind"], "seek_company")
        self.assertEqual(rows[0][2]["missed"], 2)
        formed = get_store().recent(events=["intention_formed"])
        self.assertTrue(formed[0][2]["supported"])

    def test_other_kind_not_supported(self):
        a = _prep_supported()
        a._form_intention(3, _facts(keeps=0, books=["Moby Dick"]))
        self.assertEqual(a.intention["kind"], "keep_passage")
        self.assertFalse(a.intention["supported"])
        self.assertEqual(get_store().recent(events=["intention_supported"]), [])

    def test_renewal_supported(self):
        a = _prep_supported()
        a._intention_renewal = _missed("seek_company", 3)
        a._intention_renewal["status"] = "missed"
        a._form_intention(4, _facts())
        self.assertTrue(a.intention["renewed"])
        self.assertTrue(a.intention["supported"])

    def test_second_recall_second_half_once(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._recall_intention(base + 720 + 360)  # still first half
        self.assertFalse(a.intention["support_recalled"])
        a._recall_intention(base + 1440)  # second half
        self.assertTrue(a.intention["support_recalled"])
        a._recall_intention(base + 2160)
        rows = [r for r in get_store().recent(events=["intention_recalled"])
                if r[2].get("note") == "supported_second"]
        self.assertEqual(len(rows), 1)

    def test_second_recall_unsupported_silent(self):
        a = _prep()
        a._form_intention(3, _facts(people=[], parents=[]))
        day = a.intention["for_day"]
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._recall_intention(base + 1440)
        rows = get_store().recent(events=["intention_recalled"])
        self.assertEqual(len(rows), 1)

    def test_second_pursuit_walks_back_once(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a.location = "home"
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        self.assertEqual(a.location, "hackernews")
        a.location = "home"  # she drifts away
        a._recall_intention(base + 1440)
        a._pursue_intention(base + 1440)
        self.assertEqual(a.location, "hackernews")
        self.assertTrue(a.intention["support_acted"])
        a.location = "home"
        a._pursue_intention(base + 2160)
        self.assertEqual(a.location, "home")  # no third pursuit
        rows = [r for r in get_store().recent(events=["intention_pursued"])
                if r[2].get("note") == "supported_second"]
        self.assertEqual(len(rows), 1)

    def test_second_pursuit_needs_second_recall(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a.location = "home"
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        a.location = "home"
        a._pursue_intention(base + 1440)  # no second recall yet
        self.assertEqual(a.location, "home")
        self.assertFalse(a.intention["support_acted"])

    def test_second_pursuit_does_not_judge(self):
        a = _prep_supported()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        a._recall_intention(base + 1440)
        a._pursue_intention(base + 1440)
        self.assertEqual(a.intention["status"], "open")
        self.assertEqual(len(a.intention_history), 2)

    def test_round_trip(self):
        import os, tempfile
        from aethel_pkg import config
        from aethel_pkg.journal import set_store
        from aethel_pkg.organism import Aethel
        from aethel_pkg.store import Store
        from helpers import StubWorld
        home = tempfile.mkdtemp()
        os.environ["AETHEL_HOME"] = home
        config.ensure_dirs()
        set_store(Store(config.db_path()))
        a = Aethel(world=StubWorld(), parents=set(), seed=42)
        a.intention_history = [_missed("seek_company", 1), _missed("seek_company", 2)]
        a._form_intention(3, _facts(people=[], parents=[]))
        a.save()
        b = Aethel(world=StubWorld(), parents=set(), seed=42)
        self.assertEqual(b.intention, a.intention)
        self.assertTrue(b.intention["supported"])

    def test_pre_v092_normalises_false(self):
        from aethel_pkg.organism import Aethel
        rec = Aethel._normalise_intention(
            {"kind": "teach", "formed_day": 1, "for_day": 2, "text": "t"})
        self.assertFalse(rec["supported"])
        self.assertFalse(rec["support_recalled"])
        self.assertFalse(rec["support_acted"])

    def test_no_seeded_draws(self):
        a = _prep_supported()
        before = a.streams.dump()
        day = _form_supported(a)
        base = (day - 1) * a.DAY_LENGTH
        a._recall_intention(base + 720)
        a._pursue_intention(base + 720)
        a._recall_intention(base + 1440)
        a._pursue_intention(base + 1440)
        a.intention_support_kind()
        self.assertEqual(a.streams.dump(), before)


if __name__ == "__main__":
    unittest.main()
