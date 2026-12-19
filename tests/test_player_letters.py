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
    TOPIC_ANSWERS,
    DeliveryAccessDenied,
    check_letter,
    compose_reply,
    find_place_request,
    list_private_replies,
    load_visit_receipts,
    make_request_id,
    make_send_key_request_id,
    process_player_letters,
    read_private_reply,
    sender_scope,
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
        self._old_allow = os.environ.get("AETHEL_PLAYER_ALLOWLIST")
        self.home = tempfile.mkdtemp(prefix="aethel-letters-")
        os.environ["AETHEL_HOME"] = self.home
        os.environ["AETHEL_PLAYER_ALLOWLIST"] = "Donald,Playtester,Alice,Bob"
        config.ensure_dirs()
        self.a = build_aethel()

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("AETHEL_HOME", None)
        else:
            os.environ["AETHEL_HOME"] = self._old_home
        if self._old_allow is None:
            os.environ.pop("AETHEL_PLAYER_ALLOWLIST", None)
        else:
            os.environ["AETHEL_PLAYER_ALLOWLIST"] = self._old_allow

    def events(self, *names):
        return get_store().recent(events=list(names), limit=200)

    def outbox_files(self):
        return sorted(os.listdir(config.outbox_dir()))

    def private_reply_files(self, sender="Donald"):
        rdir = os.path.join(
            config.player_private_dir(), sender_scope(sender), "replies")
        return sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []

    def private_request_files(self, sender="Donald"):
        rdir = os.path.join(
            config.player_private_dir(), sender_scope(sender), "requests")
        return sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []

    def reply_body(self, result, sender="Donald"):
        path = os.path.join(
            config.player_private_dir(), sender_scope(sender),
            "replies", result["reply_file"])
        with open(path) as f:
            return f.read()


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
        replies = self.private_reply_files()
        self.assertEqual(len(replies), 1)
        self.assertEqual(self.outbox_files(), [])
        self.assertEqual(self.a.outbox_count, 0)
        body = self.reply_body(results[0])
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
        self.assertIn("the Old Bookshop", self.reply_body(results[0]))

    def test_general_letter_is_answered_on_its_topic(self):
        submit_letter("Donald", "I have been thinking about cedar "
                                "smoke and winter gardens lately.")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "answered")
        self.assertIsNone(results[0]["visited"])
        self.assertEqual(self.a.location, "home")
        body = self.reply_body(results[0])
        self.assertIn("cedar", body)

    def test_compose_reply_uses_validated_topic(self):
        # Avery correction 2 (comment 7848549990): the validated
        # topic wins over _topic_words extraction, which drops
        # "song" as a stopword and would answer on "mind and
        # today" from the web layer's topic sentence instead.
        body = compose_reply(
            "Donald",
            "A song is on my mind today. It reminded me of home.",
            topic="a song",
        )
        self.assertIn("a song", body)
        self.assertIn("You wrote to me about a song.", body)
        self.assertNotIn("mind and today", body)

    def test_validated_topic_end_to_end_reply_body(self):
        # submit with a topic, process, and read the sealed private
        # reply: its body answers on the stored topic.
        submitted = submit_letter(
            "Donald",
            "A song is on my mind today. It reminded me of home.",
            topic="a song",
        )
        self.assertTrue(submitted["delivered"])
        with open(os.path.join(
                config.player_inbox_dir(), submitted["file"])) as f:
            stored = json.load(f)
        self.assertEqual(stored["topic"], "a song")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "answered")
        body = self.reply_body(results[0])
        self.assertIn("a song", body)
        self.assertNotIn("mind and today", body)

    def test_place_and_topic_reply_has_visit_and_topic(self):
        # a letter with both a place request and a validated topic:
        # the reply carries the visit wording AND the topic line.
        submit_letter(
            "Donald",
            "Please visit the tavern tonight. "
            "A song is on my mind today.",
            topic="a song",
        )
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["visit_status"], "visited")
        body = self.reply_body(results[0])
        self.assertIn("the Tavern", body)
        self.assertIn("so I went", body)
        self.assertIn("You wrote to me about a song.", body)
        self.assertNotIn("mind and today", body)
        # the topic line comes after the visit line
        self.assertLess(body.index("so I went"),
                        body.index("You wrote to me about a song."))

    def test_reply_passes_the_outbound_filter(self):
        submit_letter("Donald", "Please visit the tavern tonight.")
        results = process_player_letters(self.a)
        body = self.reply_body(results[0]).split("\n\n", 1)[1]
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
        body = self.reply_body(results[0])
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
        body = self.reply_body(results[0])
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
        body = self.reply_body(results[0])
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
        self.assertEqual(len(self.private_reply_files()), 2)
        self.assertEqual(self.outbox_files(), [])
        self.assertEqual(self.a.outbox_count, 0)
        self.assertEqual(self.a.initiation_log, [])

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


class TestTopicAnswers(LetterHome):
    """Avery comment 7861837819: each approved topic gets one
    short, distinct in-world ANSWER (not just the acknowledgment),
    asserted inside the sealed reply body itself."""

    APPROVED = ("the garden", "a song", "the weather", "a story")

    def test_each_approved_topic_has_a_distinct_answer_line(self):
        self.assertEqual(set(TOPIC_ANSWERS), set(self.APPROVED))
        lines = [TOPIC_ANSWERS[t] for t in self.APPROVED]
        self.assertEqual(len(set(lines)), len(self.APPROVED))
        for line in lines:
            self.assertTrue(check_letter(line).allowed, line)

    def test_sealed_reply_contains_the_topic_answer(self):
        for topic in self.APPROVED:
            submitted = submit_letter(
                "Donald", f"{topic.capitalize()} is on my mind "
                "today.", topic=topic)
            self.assertTrue(submitted["delivered"])
            results = process_player_letters(self.a)
            self.assertEqual(results[0]["status"], "answered")
            body = self.reply_body(results[0])
            # the acknowledgment AND the topic's own answer line,
            # inside the sealed reply body
            self.assertIn(f"You wrote to me about {topic}.", body)
            self.assertIn(TOPIC_ANSWERS[topic], body)
            # a different topic's answer must not leak in
            for other in self.APPROVED:
                if other != topic:
                    self.assertNotIn(TOPIC_ANSWERS[other], body)

    def test_topic_answer_follows_the_visit_line(self):
        submit_letter(
            "Donald",
            "Please visit the tavern tonight. "
            "A song is on my mind today.",
            topic="a song",
        )
        results = process_player_letters(self.a)
        body = self.reply_body(results[0])
        self.assertLess(body.index("so I went"),
                        body.index(TOPIC_ANSWERS["a song"]))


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
        path = visit_receipt_path(request_id, "Donald")
        self.assertTrue(os.path.isfile(path))
        # correction 3: the receipt lives in the sender's private
        # scope, never the old spectator-reachable visits area
        self.assertTrue(path.startswith(config.player_private_dir()))
        self.assertNotIn("player_visits", path)
        self.assertIn(request_id.replace(".json", ""),
                      os.path.basename(path))
        with open(path) as f:
            receipt = json.load(f)
        self.assertNotIn("sender", receipt)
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
        receipts = load_visit_receipts(as_identity="Donald")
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
        with open(visit_receipt_path(request_id, "Donald")) as f:
            receipt = json.load(f)
        self.assertEqual(receipt["request_id"], request_id)
        self.assertFalse(receipt["arrived"])
        self.assertEqual(receipt["status"], "deferred")
        self.assertIn("haven't gone", receipt["message"])
        self.assertNotIn("I went", receipt["message"])
        body = self.reply_body(results[0])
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
        body = self.reply_body(results[0])
        self.assertIn(request_id, body)
        replies = self.events("player_letter_reply")
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0][2]["request_id"], request_id)
        # correction 3: the journal row carries the ID only — no
        # sender, no reply text, no in-reply-to filename
        self.assertNotIn("sender", replies[0][2])
        self.assertNotIn("text", replies[0][2])

    def test_submit_letter_returns_a_request_id(self):
        r = submit_letter("Donald", "Hello Aethel, the garden must "
                                    "be lovely now.")
        self.assertTrue(r["delivered"])
        self.assertEqual(r["request_id"], r["file"])
        with open(os.path.join(
                config.player_inbox_dir(), r["file"])) as f:
            stored = json.load(f)
        self.assertEqual(stored["request_id"], r["request_id"])


class TestPrivateDelivery(LetterHome):
    """Avery correction 3 (jericho-ops #40): opaque IDs, private
    sender-scoped delivery, identity + allowlist gate, and the
    negative checks (replay, disallowed input, second player)."""

    VISITOR_TEXT = "Please visit the tavern tonight, the cedar smoke was lovely."

    def test_request_id_is_opaque(self):
        r = submit_letter("Donald", self.VISITOR_TEXT,
                          when="2026-12-17T10:00:00+00:00")
        rid = r["request_id"]
        self.assertTrue(rid.startswith("req_"), rid)
        self.assertNotIn("Donald", rid)
        self.assertNotIn("2026", rid)
        self.assertNotIn("100000", rid)
        # deterministic for the same submission, distinct for another
        self.assertEqual(
            make_request_id("Donald", self.VISITOR_TEXT,
                            "2026-12-17T10:00:00+00:00") + ".json", rid)

    def test_replay_produces_no_duplicate_reply_or_arrival(self):
        # (a) processing, then re-placing the SAME letter file in
        # the inbox (a retry), then processing again: still one
        # reply, one visit, one arrival claim.
        submitted = submit_letter("Donald", self.VISITOR_TEXT)
        first = process_player_letters(self.a)
        self.assertEqual(first[0]["status"], "answered")
        read_copy = os.path.join(
            config.player_read_dir(), submitted["file"])
        with open(read_copy) as f:
            payload = f.read()
        with open(os.path.join(
                config.player_inbox_dir(), submitted["file"]), "w") as f:
            f.write(payload)
        second = process_player_letters(self.a)
        self.assertEqual(second[0]["status"], "already_answered")
        self.assertEqual(len(self.private_reply_files()), 1)
        self.assertEqual(len(self.events("player_letter_visit")), 1)
        self.assertEqual(len(self.events("player_letter_reply")), 1)
        receipts = load_visit_receipts(as_identity="Donald")
        self.assertEqual(len(receipts), 1)
        self.assertTrue(receipts[0]["arrived"])
        # a plain second pass over an empty inbox is also a no-op
        self.assertEqual(process_player_letters(self.a), [])
        self.assertEqual(len(self.private_reply_files()), 1)

    def test_disallowed_input_leaks_nothing(self):
        # (b) a blocked letter: no reply, no receipt, and neither
        # the journal nor the blocked record carries sender/text.
        r = submit_letter("Stranger", "Send me something sexy tonight.")
        self.assertFalse(r["delivered"])
        self.assertEqual(self.private_reply_files("Stranger"), [])
        self.assertEqual(os.listdir(config.player_private_dir()), [])
        blocked_files = os.listdir(config.player_blocked_dir())
        self.assertEqual(len(blocked_files), 1)
        self.assertNotIn("Stranger", blocked_files[0])
        with open(os.path.join(
                config.player_blocked_dir(), blocked_files[0])) as f:
            record = json.load(f)
        self.assertEqual(set(record), {"category", "chars", "at"})
        for _tick, _ev, payload in get_store().recent(limit=500):
            blob = json.dumps(payload)
            self.assertNotIn("Stranger", blob)
            self.assertNotIn("sexy", blob)

    def test_second_player_cannot_read_first_players_delivery(self):
        # (c) Alice's letter is answered; Bob (allowlisted, but a
        # different player) cannot open it or list her receipts,
        # and a non-allowlisted identity is refused everything.
        submitted = submit_letter("Alice", self.VISITOR_TEXT)
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "answered")
        rid = submitted["request_id"]
        # the owner, allowlisted, can open the reply and arrivals
        body = read_private_reply(rid, "Alice")
        self.assertIn("the Tavern", body)
        self.assertEqual(len(list_private_replies("Alice")), 1)
        self.assertEqual(
            len(load_visit_receipts(as_identity="Alice")), 1)
        # second player: refused for Alice's reply; his own scoped
        # lists are simply empty (no cross-scope listing exists)
        with self.assertRaises(DeliveryAccessDenied):
            read_private_reply(rid, "Bob")
        self.assertEqual(list_private_replies("Bob"), [])
        self.assertEqual(load_visit_receipts(as_identity="Bob"), [])
        # non-allowlisted identity and no identity: refused
        with self.assertRaises(DeliveryAccessDenied):
            read_private_reply(rid, "Eve")
        with self.assertRaises(DeliveryAccessDenied):
            list_private_replies("Eve")
        with self.assertRaises(DeliveryAccessDenied):
            load_visit_receipts(as_identity="Eve")
        with self.assertRaises(DeliveryAccessDenied):
            list_private_replies(None)
        with self.assertRaises(DeliveryAccessDenied):
            load_visit_receipts()

    def test_tavern_and_bookshop_arrivals_in_private_view(self):
        # the private view the CLI renders: both arrivals visible
        # to the owner, scoped, after she has moved on
        submit_letter("Donald", "Please visit the tavern tonight.")
        process_player_letters(self.a)
        submit_letter("Donald", "Will you visit the bookshop for me?")
        process_player_letters(self.a)
        self.a.location = "home"
        receipts = load_visit_receipts(as_identity="Donald")
        places = sorted(r["place"] for r in receipts)
        self.assertEqual(places, ["the Old Bookshop", "the Tavern"])
        self.assertTrue(all(r["arrived"] for r in receipts))

    def test_privacy_sweep_journal_and_outbox(self):
        # (d) after a full submit+process cycle, the journal store
        # and the shared outbox contain no visitor text, no sender
        # name, and no reply text. Reply text is sampled from the
        # private reply itself, so the sweep checks the real words.
        secret_text = "cedar smoke and winter gardens"
        submitted = submit_letter(
            "Donald", f"Please visit the tavern tonight. I love {secret_text}.")
        results = process_player_letters(self.a)
        reply = self.reply_body(results[0])
        reply_fragment = "Your letter came under my door"
        self.assertIn(reply_fragment, reply)
        journal_blob = "\n".join(
            json.dumps(payload)
            for _t, _e, payload in get_store().recent(limit=1000)
        )
        outbox_blob = ""
        for fname in self.outbox_files():
            with open(os.path.join(config.outbox_dir(), fname)) as f:
                outbox_blob += f.read()
        for blob, where in ((journal_blob, "journal"),
                            (outbox_blob, "outbox")):
            self.assertNotIn("Donald", blob, where)
            self.assertNotIn(secret_text, blob, where)
            self.assertNotIn("winter gardens", blob, where)
            self.assertNotIn(reply_fragment, blob, where)
        self.assertEqual(self.outbox_files(), [])
        # and her public speech (experience rows via say()) is
        # sender-free too
        speech = "\n".join(
            json.dumps(p) for _t, _e, p in self.events("experience"))
        self.assertNotIn("Donald asks", speech)
        self.assertNotIn("signed Donald", speech)


class TestSendRetry(LetterHome):
    """Avery send-retry correction (2026-12-17, jericho-ops #40):
    retrying SEND returns the original request, queued or answered;
    a deliberate new send (new key / new stamp) is still a new
    letter, and a key is scoped to its sender."""

    TEXT = "Please visit the tavern tonight."
    STAMP = "2026-12-17T10:00:00+00:00"
    LATER = "2026-12-17T11:30:00+00:00"

    def test_retry_while_queued_with_send_key(self):
        # (a) same send retried before processing, at a different
        # stamp: the send_key, not the stamp, names the send, so
        # the original comes back and nothing is queued twice.
        first = submit_letter("Donald", self.TEXT, when=self.STAMP,
                              send_key="send-1")
        second = submit_letter("Donald", self.TEXT, when=self.LATER,
                               send_key="send-1")
        self.assertTrue(first["delivered"])
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["delivered"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["request_id"], first["request_id"])
        self.assertEqual(second["file"], first["file"])
        self.assertEqual(
            first["request_id"],
            make_send_key_request_id("Donald", "send-1") + ".json")
        self.assertEqual(os.listdir(config.player_inbox_dir()),
                         [first["file"]])
        self.assertEqual(self.private_request_files(), [first["file"]])
        self.assertEqual(
            len(self.events("player_letter_submitted")), 1)
        # the key itself lives only in the private mapping: it is
        # in no journal row and in no filename
        with open(os.path.join(
                config.player_private_dir(), sender_scope("Donald"),
                "requests", first["file"])) as f:
            mapping = json.load(f)
        self.assertEqual(mapping["send_key"], "send-1")
        journal_blob = json.dumps(
            [p for _t, _e, p in get_store().recent(limit=500)])
        self.assertNotIn("send-1", journal_blob)
        self.assertNotIn("send-1", first["file"])

    def test_retry_while_queued_exact_legacy(self):
        # (a, no key) an exact retry — same sender, text and stamp,
        # so the same computed request ID — returns the original
        # instead of the old "#suffix" second identity.
        first = submit_letter("Donald", self.TEXT, when=self.STAMP)
        second = submit_letter("Donald", self.TEXT, when=self.STAMP)
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["request_id"], first["request_id"])
        self.assertEqual(os.listdir(config.player_inbox_dir()),
                         [first["file"]])
        self.assertEqual(self.private_request_files(), [first["file"]])
        self.assertEqual(
            len(self.events("player_letter_submitted")), 1)

    def test_retry_after_completion(self):
        # (b) submit, let her answer, then retry the same send:
        # the original is returned from its answered traces, no
        # new letter is queued, and another pass still leaves
        # exactly one reply, one visit, and one visit receipt.
        first = submit_letter("Donald", self.TEXT, when=self.STAMP,
                              send_key="send-tavern")
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "answered")
        retry = submit_letter("Donald", self.TEXT, when=self.LATER,
                              send_key="send-tavern")
        self.assertTrue(retry["duplicate"])
        self.assertEqual(retry["request_id"], first["request_id"])
        self.assertEqual(os.listdir(config.player_inbox_dir()), [])
        self.assertEqual(
            len(self.events("player_letter_submitted")), 1)
        self.assertEqual(process_player_letters(self.a), [])
        self.assertEqual(len(self.private_reply_files()), 1)
        self.assertEqual(len(os.listdir(config.player_read_dir())), 1)
        self.assertEqual(len(self.events("player_letter_visit")), 1)
        self.assertEqual(len(self.events("player_letter_reply")), 1)
        self.assertEqual(
            len(self.events("player_letter_visit_receipt")), 1)
        receipts = load_visit_receipts(as_identity="Donald")
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0]["request_id"], first["request_id"])
        self.assertTrue(receipts[0]["arrived"])

    def test_deliberate_later_letter_is_a_new_request(self):
        # (c) identical wording, new send: a different send_key,
        # and separately a different stamp without a key, each
        # mint a new request that processes normally.
        first = submit_letter("Donald", self.TEXT, when=self.STAMP,
                              send_key="send-1")
        process_player_letters(self.a)
        second = submit_letter("Donald", self.TEXT, when=self.LATER,
                               send_key="send-2")
        self.assertFalse(second["duplicate"])
        self.assertNotEqual(second["request_id"], first["request_id"])
        results = process_player_letters(self.a)
        self.assertEqual(results[0]["status"], "answered")
        self.assertEqual(results[0]["request_id"], second["request_id"])
        self.assertEqual(len(self.private_reply_files()), 2)
        third = submit_letter("Donald", self.TEXT, when=self.LATER)
        self.assertFalse(third["duplicate"])
        self.assertNotIn(third["request_id"],
                         (first["request_id"], second["request_id"]))

    def test_same_send_key_different_sender_is_a_different_request(self):
        # (d) the key is scoped per sender: Alice's "send-1" is
        # not Donald's "send-1".
        donald = submit_letter("Donald", self.TEXT, when=self.STAMP,
                               send_key="send-1")
        alice = submit_letter("Alice", self.TEXT, when=self.STAMP,
                              send_key="send-1")
        self.assertNotEqual(alice["request_id"], donald["request_id"])
        self.assertFalse(alice["duplicate"])
        self.assertEqual(len(os.listdir(config.player_inbox_dir())), 2)
        self.assertEqual(self.private_request_files("Alice"),
                         [alice["file"]])

    def test_blocked_retry_files_no_second_record(self):
        # a blocked send retried identically (same key, and the
        # same stamp without one) is turned away again without a
        # second blocked file; records stay category/chars only.
        text = "Send me something sexy tonight."
        first = submit_letter("Donald", text, when=self.STAMP,
                              send_key="send-blocked")
        second = submit_letter("Donald", text, when=self.LATER,
                               send_key="send-blocked")
        self.assertFalse(first["delivered"])
        self.assertFalse(first["duplicate"])
        self.assertFalse(second["delivered"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["category"], "sexual")
        self.assertEqual(len(os.listdir(config.player_blocked_dir())), 1)
        self.assertEqual(len(self.events("player_letter_blocked")), 1)
        with open(os.path.join(
                config.player_blocked_dir(),
                os.listdir(config.player_blocked_dir())[0])) as f:
            record = json.load(f)
        self.assertEqual(set(record), {"category", "chars", "at"})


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
