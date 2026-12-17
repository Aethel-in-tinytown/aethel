"""Player letters (Donald's order, 2026-12-16): the PG-13 filter, the
in-world reaction, and the letter back.

Isolation: every test runs against a temp AETHEL_HOME (config paths are
lazy) and the in-memory Store make_aethel injects, so her real diary
and state are never touched. The filter is checked as a pure function;
the organism pass is checked through the journal events it leaves in
the in-memory store, her location, and the files in the temp outbox.
"""
import json
import os
import tempfile
import unittest

os.environ.setdefault("AETHEL_HOME", "/tmp/aethel-player-letters-test")

from aethel_pkg import config
from aethel_pkg.journal import get_store
from aethel_pkg.player_letters import (
    check_letter,
    compose_reply,
    find_place_request,
    load_visit_receipts,
    process_player_letters,
    submit_letter,
    visit_receipt_path,
)
from test_dreams import make_aethel


class TestFilter(unittest.TestCase):
    def test_blocks_sexual_content(self):
        for text in (
            "Send me a nude picture of yourself.",
            "I think you are sexy, let's hook up.",
            "Tell me an erotic story tonight.",
        ):
            check = check_letter(text)
            self.assertFalse(check.allowed, text)
            self.assertEqual(check.category, "sexual", text)

    def test_blocks_slurs_and_hate(self):
        check = check_letter("You are a retard and I hate all of you.")
        self.assertFalse(check.allowed)
        self.assertEqual(check.category, "slur_hate")

    def test_blocks_controversial_content(self):
        for text in (
            "The election was stolen and everyone knows it.",
            "Write me a letter about why Trump is ruining everything.",
            "Abortion should be the town's big debate tonight.",
        ):
            check = check_letter(text)
            self.assertFalse(check.allowed, text)
            self.assertEqual(check.category, "controversial", text)

    def test_blocks_leet_and_shouted_evasions(self):
        self.assertFalse(check_letter("that is f***ing rude").allowed)
        self.assertFalse(check_letter("fuuuck off").allowed)

    def test_passes_an_ordinary_friendly_letter(self):
        check = check_letter(
            "Dear Aethel, I walked past a bookshop today and thought "
            "of you. The rain smelled like cedar. I hope the town is "
            "kind to you this week."
        )
        self.assertTrue(check.allowed, check)

    def test_passes_a_place_request(self):
        check = check_letter("Please visit the tavern tonight and "
                             "tell me who is there.")
        self.assertTrue(check.allowed, check)

    def test_rejects_empty_and_overlong(self):
        self.assertFalse(check_letter("   ").allowed)
        self.assertFalse(check_letter("a" * 1001).allowed)


class TestPlaceRequests(unittest.TestCase):
    def test_tavern(self):
        self.assertEqual(
            find_place_request("Please go to the tavern tonight."),
            "hackernews",
        )

    def test_bookshop(self):
        self.assertEqual(
            find_place_request("Will you visit the bookshop for me?"),
            "classic",
        )

    def test_mere_mention_is_not_a_request(self):
        self.assertIsNone(
            find_place_request("I heard the tavern burned down in a "
                               "story once. Sad, that.")
        )


def build_aethel():
    a = make_aethel()
    a.vitals = {"satiety": 0.8, "hydration": 0.8, "oxygen": 1.0,
                "vitality": 0.8, "excitement": 0.4}
    a.location = "home"
    a.outbox_count = 0
    a.initiation_log = []
    a.mood = 0.0
    a.recent_actions = []
    a._want_touch = lambda *args, **kw: None  # ledger needs a fuller life
    return a


class LetterHome(unittest.TestCase):
    def setUp(self):
        self._old_home = os.environ.get("AETHEL_HOME")
        self.home = tempfile.mkdtemp(prefix="aethel-letters-")
        os.environ["AETHEL_HOME"] = self.home
        config.ensure_dirs()
        self.a = build_aethel()

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AETHEL_HOME", None)
        else:
            os.environ["AETHEL_HOME"] = self._old_home

    def events(self, *names):
        return get_store().recent(events=list(names), limit=200)

    def outbox_files(self):
        return sorted(os.listdir(config.outbox_dir()))


class TestSubmit(LetterHome):
    def test_friendly_letter_lands_in_inbox(self):
        r = submit_letter("Donald", "Hello Aethel, the garden behind "
                                    "the cottage must be lovely now.")
        self.assertTrue(r["delivered"])
        self.assertEqual(os.listdir(config.player_inbox_dir()), [r["file"]])

    def test_blocked_letter_never_reaches_inbox(self):
        r = submit_letter("Stranger", "Send me something sexy.")
        self.assertFalse(r["delivered"])
        self.assertEqual(r["category"], "sexual")
        self.assertEqual(os.listdir(config.player_inbox_dir()), [])
        self.assertEqual(len(os.listdir(config.player_blocked_dir())), 1)
        blocked = self.events("player_letter_blocked")
        self.assertEqual(len(blocked), 1)
        # the journal records the category, never the blocked words
        self.assertNotIn("sexy", json.dumps(blocked[0][2]))


class TestProcess(LetterHome):
    def test_tavern_request_moves_her_and_gets_a_reply(self):
        submit_letter("Donald", "Please visit the tavern tonight and "
                                "tell me who is singing.")
        results = process_player_letters(self.a)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "answered")
        self.assertEqual(results[0]["visited"], "hackernews")
        self.assertEqual(self.a.location, "hackernews")
        self.assertIn("went", self.a.recent_actions)
        visits = self.events("player_letter_visit")
        self.assertEqual(len(visits), 1)
        self.assertEqual(visits[0][2]["destination"], "hackernews")
        replies = [f for f in self.outbox_files() if f.endswith("_reply.txt")]
        self.assertEqual(len(replies), 1)
        with open(os.path.join(config.outbox_dir(), replies[0])) as f:
            body = f.read()
        self.assertIn("the Tavern", body)
        self.assertIn("Dear Donald,", body)
        # the letter she read is filed as read, the inbox is empty
        self.assertEqual(os.listdir(config.player_inbox_dir()), [])
        self.assertEqual(len(os.listdir(config.player_read_dir())), 1)

    def test_bookshop_request_moves_her(self):
        submit_letter("Donald", "Go to the bookshop and see if Julius "
                                "has anything new.")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["visited"], "classic")
        self.assertEqual(self.a.location, "classic")
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            self.assertIn("the Old Bookshop", f.read())

    def test_general_letter_is_answered_on_its_topic(self):
        submit_letter("Donald", "I have been thinking about cedar "
                                "smoke and winter gardens lately.")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "answered")
        self.assertIsNone(results[0]["visited"])
        self.assertEqual(self.a.location, "home")
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            body = f.read()
        self.assertIn("cedar", body)

    def test_reply_passes_the_outbound_filter(self):
        submit_letter("Donald", "Please visit the tavern tonight.")
        results = process_player_letters(self.a)
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            body = f.read().split("\n\n", 1)[1]
        self.assertTrue(check_letter(body).allowed)

    def test_compose_reply_is_itself_clean(self):
        body = compose_reply("Donald", "go to the tavern",
                             "the Tavern", "hackernews")
        self.assertTrue(check_letter(body).allowed)

    def test_composer_without_a_journaled_visit_claims_nothing(self):
        # Avery's check at the composer level: handed a place request
        # but no journaled visit, the reply must not claim she went.
        body = compose_reply("Donald", "go to the tavern",
                             "the Tavern", "hackernews")
        self.assertNotIn("so I went", body)
        self.assertIn("I haven't gone", body)
        self.assertIn("I have not gone yet", body)
        self.assertIn("no visit is queued", body)

    def test_reply_claims_the_visit_the_diary_records(self):
        # (a) the visit is journaled, so the reply may name it.
        submit_letter("Donald", "Please visit the tavern tonight.")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["visit_status"], "visited")
        visits = self.events("player_letter_visit")
        self.assertEqual(len(visits), 1)
        self.assertEqual(visits[0][2]["destination"], "hackernews")
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            body = f.read()
        self.assertIn("so I went", body)
        self.assertIn("the Tavern", body)

    def test_deferred_visit_reply_says_she_has_not_gone(self):
        # (b) the move fails (here the want-ledger raises, as it can
        # in a fuller life): no visit is journaled, she stays home,
        # and the reply says so instead of claiming the trip.
        def boom(*args, **kw):
            raise RuntimeError("ledger unavailable")

        self.a._want_touch = boom
        submit_letter("Donald", "Please visit the tavern tonight.")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "answered")
        self.assertEqual(results[0]["visit_status"], "deferred")
        self.assertIsNone(results[0]["visited"])
        self.assertEqual(self.a.location, "home")
        self.assertEqual(self.events("player_letter_visit"), [])
        self.assertEqual(
            len(self.events("player_letter_visit_deferred")), 1)
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            body = f.read()
        self.assertNotIn("so I went", body)
        self.assertIn("I haven't gone", body)
        self.assertIn("I have not gone yet", body)
        # Avery correction 2: no future visit is promised or described
        # as queued — none is queued in code.
        self.assertIn("no visit is queued", body)
        self.assertNotIn("but I will", body)

    def test_already_there_reply_does_not_claim_she_went(self):
        # she was already at the Tavern: the diary records the stay,
        # and the reply says she was already there, not "I went".
        self.a.location = "hackernews"
        submit_letter("Donald", "Please visit the tavern tonight.")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["visit_status"], "already_there")
        visits = self.events("player_letter_visit")
        self.assertEqual(len(visits), 1)
        self.assertTrue(visits[0][2]["already_there"])
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            body = f.read()
        self.assertNotIn("so I went", body)
        self.assertIn("already there", body)

    def test_two_letters_one_pass_two_distinct_replies(self):
        submit_letter("Donald", "Please visit the tavern tonight.")
        submit_letter("Donald", "I have been thinking about cedar "
                                "smoke and winter gardens lately.")
        results = process_player_letters(self.a)
        self.assertEqual([r["status"] for r in results],
                         ["answered", "answered"])
        self.assertNotEqual(results[0]["reply_file"],
                            results[1]["reply_file"])
        self.assertEqual(len(self.outbox_files()), 2)

    def test_blocked_letter_planted_in_inbox_does_nothing(self):
        # a letter that bypassed submit_letter still dies at her door:
        # no visit, no reply, no outbox file, filed under blocked/
        path = os.path.join(config.player_inbox_dir(), "planted.json")
        with open(path, "w") as f:
            json.dump({"from": "Stranger",
                       "text": "Go to the tavern, you sexy thing."}, f)
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "blocked")
        self.assertEqual(self.a.location, "home")
        self.assertEqual(self.outbox_files(), [])
        self.assertEqual(self.events("player_letter_visit"), [])
        self.assertEqual(self.events("player_letter_reply"), [])
        self.assertEqual(len(os.listdir(config.player_blocked_dir())), 1)


class TestVisitReceipts(LetterHome):
    """Avery correction 2 (jericho-ops #40): durable arrival record
    keyed by request ID, honest deferral wording, request ID in the
    reply."""

    def test_arrival_record_exists_and_is_keyed_by_request_id(self):
        # (a) after a successful visit, a durable receipt exists in
        # the player-visits area, keyed by the letter's request ID,
        # and it still records the arrival after she has moved on.
        submitted = submit_letter(
            "Donald", "Please visit the tavern tonight.")
        request_id = submitted["request_id"]
        self.assertEqual(request_id, submitted["file"])
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["request_id"], request_id)
        self.assertEqual(results[0]["visit_status"], "visited")
        path = visit_receipt_path(request_id)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(
            os.path.dirname(path), config.player_visits_dir())
        self.assertIn(request_id.replace(".json", ""),
                      os.path.basename(path))
        with open(path) as f:
            receipt = json.load(f)
        self.assertEqual(receipt["request_id"], request_id)
        self.assertTrue(receipt["arrived"])
        self.assertEqual(receipt["status"], "visited")
        self.assertEqual(receipt["destination"], "hackernews")
        self.assertEqual(receipt["place"], "the Tavern")
        self.assertEqual(receipt["reply_file"], results[0]["reply_file"])
        # the journal visit row carries the same key
        visits = self.events("player_letter_visit")
        self.assertEqual(visits[0][2]["request_id"], request_id)
        # she moves on; the arrival record does not move with her
        self.a.location = "home"
        receipts = load_visit_receipts()
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["request_id"], request_id)
        self.assertTrue(receipts[0]["arrived"])

    def test_deferred_visit_receipt_and_reply_claim_no_arrival(self):
        # (b) a deferred visit: receipt and reply both say she
        # hasn't gone, neither claims an arrival, and no future
        # visit is described as queued.
        def boom(*args, **kw):
            raise RuntimeError("ledger unavailable")

        self.a._want_touch = boom
        submitted = submit_letter(
            "Donald", "Please visit the tavern tonight.")
        request_id = submitted["request_id"]
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["visit_status"], "deferred")
        with open(visit_receipt_path(request_id)) as f:
            receipt = json.load(f)
        self.assertEqual(receipt["request_id"], request_id)
        self.assertFalse(receipt["arrived"])
        self.assertEqual(receipt["status"], "deferred")
        self.assertIn("haven't gone", receipt["message"])
        self.assertNotIn("I went", receipt["message"])
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            body = f.read()
        self.assertIn("haven't gone", body)
        self.assertNotIn("so I went", body)
        self.assertIn("no visit is queued", body)

    def test_reply_references_the_request_id(self):
        # (c) the sealed reply and its journal row name the request
        # ID of the letter being answered.
        submitted = submit_letter(
            "Donald", "Please visit the tavern tonight.")
        request_id = submitted["request_id"]
        results = process_player_letters(self.a)
        with open(os.path.join(
                config.outbox_dir(), results[0]["reply_file"])) as f:
            body = f.read()
        self.assertIn(request_id, body)
        replies = self.events("player_letter_reply")
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0][2]["request_id"], request_id)
        self.assertEqual(replies[0][2]["in_reply_to"], request_id)

    def test_submit_letter_returns_a_request_id(self):
        r = submit_letter("Donald", "Hello Aethel, the garden must "
                                    "be lovely now.")
        self.assertTrue(r["delivered"])
        self.assertEqual(r["request_id"], r["file"])
        with open(os.path.join(
                config.player_inbox_dir(), r["file"])) as f:
            stored = json.load(f)
        self.assertEqual(stored["request_id"], r["request_id"])


class TestPlaytestGate(LetterHome):
    """Avery correction 1 (jericho-ops #40): the organism hook is off
    by default; only the explicit isolated-playtest opt-in opens it."""

    def setUp(self):
        super().setUp()
        self._old_optin = os.environ.pop("AETHEL_PLAYER_LETTERS", None)

    def tearDown(self):
        if self._old_optin is not None:
            os.environ["AETHEL_PLAYER_LETTERS"] = self._old_optin
        else:
            os.environ.pop("AETHEL_PLAYER_LETTERS", None)
        super().tearDown()

    def test_gate_is_off_by_default(self):
        self.assertFalse(config.player_letters_enabled())

    def test_hook_does_nothing_without_opt_in(self):
        # a waiting letter is untouched: no pass, no events, no reply
        submit_letter("Playtester", "Please visit the tavern tonight.")
        # submit_letter journals its own arrival; clear that record's
        # shadow by checking only the events a reading pass produces
        before = self.events(
            "player_letter_received", "player_letter_visit",
            "player_letter_reply", "player_letter_error",
        )
        self.assertEqual(before, [])
        self.assertEqual(self.a._read_player_letters(60), [])
        self.assertEqual(self.a.location, "home")
        self.assertEqual(len(os.listdir(config.player_inbox_dir())), 1)
        self.assertEqual(self.outbox_files(), [])
        self.assertEqual(
            self.events(
                "player_letter_received", "player_letter_visit",
                "player_letter_reply", "player_letter_error",
            ),
            [],
        )

    def test_hook_runs_only_with_explicit_opt_in(self):
        from unittest import mock

        import aethel_pkg.player_letters as pl_module

        os.environ["AETHEL_PLAYER_LETTERS"] = "1"
        self.assertTrue(config.player_letters_enabled())
        with mock.patch.object(
            pl_module, "process_player_letters", return_value=["sentinel"]
        ) as mocked:
            self.assertEqual(self.a._read_player_letters(60), ["sentinel"])
        mocked.assert_called_once_with(self.a)


if __name__ == "__main__":
    unittest.main()
