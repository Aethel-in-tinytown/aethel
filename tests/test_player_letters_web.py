"""Isolated browser entry point for player letters (jericho-ops #40).

Avery's browser gate (comment 7831639712): the playtest server in
tools/player_letters_web.py must derive identity from the session,
offer only server-allowlisted choices, deduplicate send retries,
show the visible arrival (receipt + reply) to its owner only, and
keep two sessions apart.

Isolation: every test starts the server as a SUBPROCESS with
AETHEL_HOME pointed at a fresh temp directory (the journal binds
paths at import, so an in-process server could not switch homes
reliably), on an ephemeral port, and drives it with http.client and
manual cookie handling. The live home is never touched: the only
test that names it asserts the server REFUSES to start against it,
before it creates anything.
"""
import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlencode

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO_ROOT, "tools", "player_letters_web.py")
IDENTITY_RE = re.compile(r"player-[0-9a-f]{12}")
REQUEST_RE = re.compile(r"req_[0-9a-f]{32}\.json")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class WebHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aethel-web-test-")
        self.home = os.path.join(self.tmp, "home")
        self.port = free_port()
        env = dict(os.environ)
        env["AETHEL_HOME"] = self.home
        env["AETHEL_PLAYER_LETTERS"] = "1"
        env["PYTHONPATH"] = REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        # Server output goes to a FILE, never a PIPE: a tick drive
        # prints her whole heartbeat (60+ ticks per send), and an
        # unread PIPE fills its buffer and blocks the server
        # mid-tick (found live: /read's second cycle deadlocked
        # exactly this way while a file-redirected run took 5s).
        self.log_path = os.path.join(self.tmp, "server.log")
        self.log_fh = open(self.log_path, "w")
        self.proc = subprocess.Popen(
            [sys.executable, SERVER, "--host", "127.0.0.1",
             "--port", str(self.port)],
            cwd=REPO_ROOT, env=env,
            stdout=self.log_fh, stderr=subprocess.STDOUT, text=True,
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self.log_fh.flush()
                with open(self.log_path) as f:
                    out = f.read()
                self.fail(f"server exited early:\n{out}")
            try:
                status, _h, _b = self.request("GET", "/")
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.1)
        self.fail("server did not start in time")

    def tearDown(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        self.log_fh.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- tiny http client with manual cookies -----------------------

    def request(self, method, path, cookie=None, data=None):
        # A send now drives up to 60 REAL heartbeat ticks (Avery
        # comment 7849175606); a full cycle from a fresh home takes
        # well over the old 15s client timeout. The timeout is
        # raised, never the tick faked.
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=240)
        headers = {}
        body = None
        if cookie:
            headers["Cookie"] = cookie
        if data is not None:
            body = urlencode(data)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), text)
        conn.close()
        return result

    def new_session(self, path="/"):
        status, headers, body = self.request("GET", path)
        self.assertEqual(status, 200)
        set_cookie = headers.get("Set-Cookie", "")
        self.assertIn("aethel_playtest_session=", set_cookie)
        self.assertIn("HttpOnly", set_cookie)
        cookie = set_cookie.split(";")[0]
        identity = IDENTITY_RE.search(body).group(0)
        send_key = re.search(r'name="send_key"\s+value="([^"]+)"',
                             body).group(1)
        return cookie, identity, send_key

    def send_letter(self, cookie, send_key, place="none",
                    topic="the garden", note="", **extra):
        data = {"place": place, "topic": topic, "note": note,
                "send_key": send_key}
        data.update(extra)
        return self.request("POST", "/send", cookie=cookie, data=data)

    def read_letters(self, cookie):
        return self.request("POST", "/read", cookie=cookie, data={})

    def inbox_files(self):
        inbox = os.path.join(self.home, "letters", "player_inbox")
        return sorted(os.listdir(inbox)) if os.path.isdir(inbox) else []

    def private_files(self, suffix):
        found = []
        root = os.path.join(self.home, "letters", "player_private")
        for dirpath, _dirs, files in os.walk(root):
            found.extend(f for f in files if f.endswith(suffix))
        return sorted(found)

    def replay_files(self):
        found = []
        root = os.path.join(self.home, "player_letter_web_replays")
        for dirpath, _dirs, files in os.walk(root):
            found.extend(f for f in files if f.endswith(".replay.json"))
        return sorted(found)

    def state_tick_count(self):
        """Her persisted tick_count, read from the home's own DB."""
        import sqlite3

        db = os.path.join(self.home, "aethel.db")
        con = sqlite3.connect(db)
        try:
            row = con.execute(
                "SELECT value FROM kv WHERE stream='aethel' "
                "AND key='state'").fetchone()
        finally:
            con.close()
        self.assertIsNotNone(row)
        return json.loads(row[0])["tick_count"]

    def visit_receipt(self):
        root = os.path.join(self.home, "letters", "player_private")
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                if f.endswith(".visit.json"):
                    with open(os.path.join(dirpath, f)) as fh:
                        return json.load(fh)
        return None


class TestIdentity(WebHome):
    def test_identity_derived_from_session_and_forged_name_ignored(self):
        cookie, identity, _key = self.new_session()
        self.assertTrue(identity.startswith("player-"))
        # a forged name on a later visit changes nothing
        status, _h, body = self.request(
            "GET", "/?as=Alice&from=Bob&sender=Eve", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(IDENTITY_RE.search(body).group(0), identity)
        # a forged name on a FIRST visit is ignored too: the new
        # session still gets a server-derived identity
        _c2, identity2, _k2 = self.new_session(path="/?as=Alice")
        self.assertTrue(identity2.startswith("player-"))
        self.assertNotEqual(identity2, "Alice")
        # and a forged sender on SEND does not reach the letter:
        # the stored letter (now in the read area, because the
        # send's tick drive processed it) names the session
        # identity, not the forged name
        _c, _i, key = self.new_session()
        cookie3, identity3, key3 = _c, _i, key
        status, _h, _b = self.send_letter(
            cookie3, key3, **{"from": "Alice", "as": "Alice",
                              "sender": "Alice"})
        self.assertEqual(status, 200)
        read_dir = os.path.join(self.home, "letters", "player_read")
        files = sorted(os.listdir(read_dir)) \
            if os.path.isdir(read_dir) else []
        self.assertEqual(len(files), 1)
        with open(os.path.join(read_dir, files[0])) as f:
            stored = json.load(f)
        self.assertEqual(stored["from"], identity3)


class TestAllowlistChoices(WebHome):
    def test_bad_place_rejected_and_nothing_queued(self):
        cookie, _identity, key = self.new_session()
        status, _h, body = self.send_letter(cookie, key, place="moon")
        self.assertEqual(status, 400)
        self.assertIn("rejected", body)
        self.assertEqual(self.inbox_files(), [])

    def test_bad_topic_rejected_and_nothing_queued(self):
        cookie, _identity, key = self.new_session()
        status, _h, body = self.send_letter(
            cookie, key, topic="the election")
        self.assertEqual(status, 400)
        self.assertIn("rejected", body)
        self.assertEqual(self.inbox_files(), [])


class TestFlows(WebHome):
    def test_tavern_flow_end_to_end(self):
        cookie, _identity, key = self.new_session()
        status, _h, body = self.send_letter(
            cookie, key, place="tavern", topic="the garden",
            note="The lamps were lit early tonight.")
        self.assertEqual(status, 200)
        # Truthful status (comment 7861837819): this send DID
        # arrive, and the stored receipt proves it, so the status
        # may claim the arrival, naming the place.
        self.assertIn("arrived at the Tavern", body)
        self.assertIn("her arrival in town and her reply are "
                      "below", body)
        # Correction 1 + comment 7849175606: the send itself drove
        # her heartbeat ticks, so the letter is already read with
        # no POST to /read. (A second /read cycle not duplicating
        # anything is proven in TestReadSecondCycle.)
        self.assertEqual(self.inbox_files(), [])
        # the visible arrival: receipt + reply on the home page
        status, _h, page = self.request("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("the Tavern", page)
        self.assertIn("arrived: True", page)
        self.assertIn("so I went", page)
        self.assertEqual(len(self.private_files(".reply.txt")), 1)
        self.assertEqual(len(self.private_files(".visit.json")), 1)
        # replay: reloading shows the same arrival, no duplicates
        status, _h, page2 = self.request("GET", "/", cookie=cookie)
        self.assertEqual(page2, page)
        self.assertEqual(len(self.private_files(".reply.txt")), 1)
        self.assertEqual(len(self.private_files(".visit.json")), 1)

    def test_bookshop_flow(self):
        cookie, _identity, key = self.new_session()
        status, _h, _b = self.send_letter(cookie, key, place="bookshop")
        self.assertEqual(status, 200)
        _s, _h, page = self.request("GET", "/", cookie=cookie)
        self.assertIn("the Old Bookshop", page)
        self.assertIn("arrived: True", page)
        self.assertEqual(len(self.private_files(".visit.json")), 1)

    def test_safe_topic_reply_visible(self):
        cookie, identity, key = self.new_session()
        status, _h, send_body = self.send_letter(
            cookie, key, place="none", topic="a song",
            note="It reminded me of home.")
        self.assertEqual(status, 200)
        # Avery comment 7861837819 (truthful status): a topic-only
        # letter has NO visit receipt, so the status must not claim
        # an arrival; it names the reply only.
        self.assertIn("No visit was asked for", send_body)
        self.assertIn("her reply is below", send_body)
        self.assertNotIn("her arrival in town and her reply are "
                         "below", send_body)
        self.assertNotIn("arrived at", send_body)
        _s, _h, page = self.request("GET", "/", cookie=cookie)
        # Avery correction 2 (comment 7848549990): assert inside
        # the reply body itself (the <pre> reply content), not
        # anywhere on the page — the topic dropdown alone would
        # satisfy a page-wide "a song" check. The reply must answer
        # on the validated topic, not on "mind and today" (the
        # words _topic_words lifts from the topic sentence after
        # dropping "song" as a stopword).
        reply_bodies = re.findall(r"<pre>(.*?)</pre>", page, re.S)
        self.assertEqual(len(reply_bodies), 1)
        reply_body = reply_bodies[0]
        self.assertIn(f"Dear {identity},", reply_body)
        self.assertIn("a song", reply_body)
        self.assertIn("You wrote to me about a song.", reply_body)
        # Avery comment 7861837819: the topic's own in-world ANSWER
        # line, asserted inside the sealed reply body, not just
        # the acknowledgment above.
        self.assertIn(
            "There is a song the tavern band plays on quiet "
            "nights", reply_body)
        self.assertNotIn("mind and today", reply_body)
        self.assertEqual(len(self.private_files(".reply.txt")), 1)
        self.assertEqual(self.private_files(".visit.json"), [])


class TestArrivalPanel(WebHome):
    """Avery correction 1 (comment 7848549990): let the player
    see the trip, driven by the send itself, not a processor
    button."""

    def test_send_shows_arrival_without_read_post(self):
        cookie, _identity, key = self.new_session()
        # the page must not ask the player to run the processor
        _s, _h, home = self.request("GET", "/", cookie=cookie)
        self.assertNotIn("She reads her letters", home)
        self.assertNotIn("Her reading pass", home)
        status, _h, body = self.send_letter(
            cookie, key, place="tavern", topic="the garden")
        self.assertEqual(status, 200)
        # NO POST to /read was made: the returned page already
        # shows the arrival panel for this session's own receipt.
        self.assertIn("Arrival in town", body)
        arrival = body.split("Arrival in town", 1)[1]
        self.assertIn("the Tavern", arrival)
        self.assertIn("arrived: True", arrival)
        self.assertIn("She arrived at the Tavern", arrival)
        self.assertIn("I went to the Tavern", arrival)
        request_id = REQUEST_RE.search(body).group(0)
        self.assertIn(request_id, arrival)
        self.assertEqual(self.inbox_files(), [])
        self.assertEqual(len(self.private_files(".reply.txt")), 1)
        self.assertEqual(len(self.private_files(".visit.json")), 1)

    def test_second_session_does_not_see_first_arrival(self):
        cookie_a, _identity_a, key_a = self.new_session()
        status, _h, body_a = self.send_letter(
            cookie_a, key_a, place="tavern")
        self.assertEqual(status, 200)
        request_id = REQUEST_RE.search(body_a).group(0)
        self.assertIn("Arrival in town", body_a)

        cookie_b, _identity_b, _key_b = self.new_session()
        _s, _h, page_b = self.request("GET", "/", cookie=cookie_b)
        self.assertIn("No arrivals in town yet.", page_b)
        self.assertNotIn(request_id, page_b)
        self.assertNotIn("She arrived at the Tavern", page_b)
        self.assertNotIn("I went to the Tavern", page_b)
        # (c) the second session sees no replay either: no trip
        # lines from the first session's recorded trajectory
        self.assertNotIn("started at", page_b)
        self.assertNotIn("End: tick", page_b)

    def test_reload_shows_exactly_one_reply_and_receipt(self):
        cookie, _identity, key = self.new_session()
        status, _h, _b = self.send_letter(cookie, key, place="tavern")
        self.assertEqual(status, 200)
        for _ in range(2):
            _s, _h, page = self.request("GET", "/", cookie=cookie)
            self.assertEqual(page.count("Dear player-"), 1)
            self.assertEqual(
                len(self.private_files(".reply.txt")), 1)
            self.assertEqual(
                len(self.private_files(".visit.json")), 1)


class TestTickDrivenPickup(WebHome):
    """Avery comment 7849175606: the send is picked up by her real
    heartbeat ticks, and the arrival panel replays the recorded
    trip for that request."""

    def test_send_processed_via_ticks_and_replay_shown(self):
        cookie, _identity, key = self.new_session()
        # (a) NO POST to /read anywhere in this test: the send
        # alone must process the letter, via ticks.
        status, _h, body = self.send_letter(
            cookie, key, place="tavern", topic="the garden")
        self.assertEqual(status, 200)
        self.assertEqual(self.inbox_files(), [])
        self.assertEqual(len(self.private_files(".reply.txt")), 1)
        self.assertEqual(len(self.private_files(".visit.json")), 1)
        # tick evidence: her persisted tick_count advanced to a
        # multiple of PLAYER_LETTER_EVERY_TICKS (60), the boundary
        # at which _sense reads player letters
        tick = self.state_tick_count()
        self.assertGreaterEqual(tick, 60)
        self.assertEqual(tick % 60, 0)
        # one persisted replay, keyed by this request
        self.assertEqual(len(self.replay_files()), 1)
        request_id = REQUEST_RE.search(body).group(0)
        # (b) the arrival panel shows the replay for THIS request:
        # start, the arrival at the receipt's own tick and place,
        # and the end state
        receipt = self.visit_receipt()
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["request_id"], request_id)
        self.assertTrue(receipt["arrived"])
        _s, _h, page = self.request("GET", "/", cookie=cookie)
        arrival = page.split("Arrival in town", 1)[1] \
            .split("Your visit receipts", 1)[0]
        self.assertIn("started at", arrival)
        self.assertIn(request_id, arrival)
        self.assertIn(
            f"Tick {receipt['tick']}: She arrived at "
            f"{receipt['place']}", arrival)
        self.assertIn(
            f"destination {receipt['destination']}", arrival)
        self.assertIn("End: tick", arrival)
        # a reload shows the same replay (it is persisted, not
        # rebuilt from the request)
        _s, _h, page2 = self.request("GET", "/", cookie=cookie)
        self.assertEqual(page2, page)


class TestReadSecondCycle(WebHome):
    """/read uses the same tick driver: a second cycle advances to
    the next read boundary and duplicates nothing."""

    def test_second_tick_cycle_does_not_duplicate(self):
        cookie, _identity, key = self.new_session()
        status, _h, _b = self.send_letter(cookie, key, place="tavern")
        self.assertEqual(status, 200)
        tick_after_send = self.state_tick_count()
        self.assertEqual(tick_after_send % 60, 0)
        status, _h, _b = self.read_letters(cookie)
        self.assertEqual(status, 200)
        tick_after_read = self.state_tick_count()
        self.assertEqual(tick_after_read % 60, 0)
        self.assertGreater(tick_after_read, tick_after_send)
        self.assertEqual(len(self.private_files(".reply.txt")), 1)
        self.assertEqual(len(self.private_files(".visit.json")), 1)
        self.assertEqual(len(self.replay_files()), 1)
        self.assertEqual(self.inbox_files(), [])


class TestDeferredReplay(WebHome):
    """A deferred (arrived=False) receipt's replay must not claim
    an arrival. The receipt + replay are planted directly in the
    isolated home (no ticks needed) in the shapes the driver and
    the module write, then read back through the page."""

    def test_deferred_replay_shows_no_arrival(self):
        cookie, identity, _key = self.new_session()
        scope = hashlib.sha256(identity.encode("utf-8")) \
            .hexdigest()[:32]
        stem = "req_" + "0" * 32
        request_id = stem + ".json"
        receipt = {
            "request_id": request_id, "destination": "hackernews",
            "place": "the Tavern", "tick": 60, "status": "deferred",
            "arrived": False, "already_there": False,
            "message": "I haven't gone. No visit is queued for "
                       "later, and I won't claim a trip I have "
                       "not made.",
        }
        vdir = os.path.join(self.home, "letters", "player_private",
                            scope, "visits")
        os.makedirs(vdir, exist_ok=True)
        with open(os.path.join(vdir, stem + ".visit.json"), "w") as f:
            json.dump(receipt, f)
        replay = {
            "request_id": request_id,
            "start": {"tick": 59, "location": "home", "label": "home"},
            "steps": [{"tick": 60, "location": "home",
                       "label": "home"}],
            "end": {"tick": 60, "location": "home", "label": "home"},
            "ticks_run": 1, "processed": True, "arrival": receipt,
        }
        rdir = os.path.join(self.home, "player_letter_web_replays",
                            scope)
        os.makedirs(rdir, exist_ok=True)
        with open(os.path.join(rdir, stem + ".replay.json"), "w") as f:
            json.dump(replay, f)
        _s, _h, page = self.request("GET", "/", cookie=cookie)
        arrival = page.split("Arrival in town", 1)[1] \
            .split("Your visit receipts", 1)[0]
        self.assertIn("started at", arrival)
        self.assertIn(request_id, arrival)
        self.assertIn("Tick 60: visit to the Tavern deferred",
                      arrival)
        self.assertIn("not arrived", arrival)
        self.assertNotIn("She arrived at the Tavern", arrival)
        # Visual replay (comment 7861837819): a deferred request
        # gets NO arrival animation; the sprite stays at the
        # recorded start and the note says so.
        self.assertIn("replay-track", arrival)
        self.assertIn("no arrival is shown", arrival)
        self.assertNotIn("@keyframes replay-", page)


class TestVisualReplay(WebHome):
    """Avery comment 7861837819 (visual replay): the player must
    SEE Aethel at the requested spot, not only read the log. The
    replay places her existing sprite (the town view's own
    pixel.ts / CHARACTERS.Aethel sprite) on a track at the
    recorded before/arrival positions."""

    def test_arrived_replay_shows_sprite_moving_to_the_spot(self):
        cookie, _identity, key = self.new_session()
        status, _h, _b = self.send_letter(
            cookie, key, place="tavern", topic="the garden")
        self.assertEqual(status, 200)
        _s, _h, page = self.request("GET", "/", cookie=cookie)
        arrival = page.split("Arrival in town", 1)[1] \
            .split("Your visit receipts", 1)[0]
        # the visual track, her sprite, and her name are shown
        self.assertIn("replay-track", arrival)
        self.assertIn("<svg", arrival)
        self.assertIn('aria-label="Aethel"', arrival)
        self.assertIn("replay-name", arrival)
        # the requested spot is a marked stop on the track, and
        # the sprite animation ends there (the keyframes are in
        # the page head, generated from the recorded trip)
        self.assertIn("the Tavern", arrival)
        self.assertIn("@keyframes replay-", page)
        self.assertIn("ends with her at the requested spot",
                      arrival)
        receipt = self.visit_receipt()
        dest_x = {"hackernews": 37.50}[receipt["destination"]]
        self.assertIn(f"100.0%{{left:{dest_x:.2f}%}}", page)
        # the arrival log stays as the receipt under the visual
        self.assertIn("She arrived at the Tavern", arrival)

    def test_topic_only_send_has_no_visual_replay(self):
        cookie, _identity, key = self.new_session()
        status, _h, _b = self.send_letter(
            cookie, key, place="none", topic="a song")
        self.assertEqual(status, 200)
        _s, _h, page = self.request("GET", "/", cookie=cookie)
        # no visit was asked and none happened: no track, no sprite
        # (the element markup, not the CSS class definition)
        self.assertIn("No arrivals in town yet.", page)
        self.assertNotIn('class="replay-track"', page)
        self.assertNotIn("<svg", page)


class TestSendRetry(WebHome):
    def test_same_send_key_twice_queues_and_answers_once(self):
        cookie, _identity, key = self.new_session()
        data = dict(place="tavern", topic="the garden", note="")
        status, _h, _b = self.send_letter(cookie, key, **data)
        self.assertEqual(status, 200)
        tick_after_first = self.state_tick_count()
        self.assertEqual(len(self.replay_files()), 1)
        # the retry: same session, SAME send key reposted
        status, _h, body = self.send_letter(cookie, key, **data)
        self.assertEqual(status, 200)
        self.assertIn("Already sent", body)
        # (d) the retry drove NO further ticks and duplicated
        # nothing: same persisted tick, still one replay on disk
        self.assertEqual(self.state_tick_count(), tick_after_first)
        self.assertEqual(len(self.replay_files()), 1)
        # the first send already drove her ticks, so nothing
        # is left queued and the retry queued nothing either
        self.assertEqual(len(self.inbox_files()), 0)
        self.assertEqual(len(self.private_files(".reply.txt")), 1)
        self.assertEqual(len(self.private_files(".visit.json")), 1)
        _s, _h, page = self.request("GET", "/", cookie=cookie)
        self.assertEqual(page.count("Dear player-"), 1)


class TestBlockedNote(WebHome):
    def test_disallowed_note_turned_away_with_nothing_queued(self):
        cookie, _identity, key = self.new_session()
        status, _h, body = self.send_letter(
            cookie, key, place="tavern",
            note="Send me something sexy tonight.")
        self.assertEqual(status, 200)
        self.assertIn("turned that letter away", body)
        self.assertEqual(self.inbox_files(), [])
        self.assertEqual(self.private_files(".reply.txt"), [])
        self.assertEqual(self.private_files(".visit.json"), [])


class TestTwoSessions(WebHome):
    def test_second_session_sees_none_of_the_firsts_delivery(self):
        cookie_a, identity_a, key_a = self.new_session()
        self.send_letter(cookie_a, key_a, place="tavern")
        _s, _h, page_a = self.request("GET", "/", cookie=cookie_a)
        request_id = REQUEST_RE.search(page_a).group(0)
        self.assertIn("so I went", page_a)

        cookie_b, identity_b, _key_b = self.new_session()
        self.assertNotEqual(identity_a, identity_b)
        self.assertNotEqual(cookie_a, cookie_b)
        _s, _h, page_b = self.request("GET", "/", cookie=cookie_b)
        self.assertIn(identity_b, page_b)
        self.assertIn("No replies yet.", page_b)
        self.assertIn("No visit receipts yet.", page_b)
        self.assertNotIn(request_id, page_b)
        self.assertNotIn("so I went", page_b)


def load_web_tool():
    spec = importlib.util.spec_from_file_location(
        "player_letters_web_tool", SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestWebPathUnits(unittest.TestCase):
    """In-process unit tests for the web path's own configuration
    and status wording (Avery comment 7861837819). AETHEL_HOME is
    a fresh temp dir for the duration and restored afterwards;
    the live home is never named here."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="aethel-web-unit-")
        self.home = os.path.join(self.tmp, "home")
        self._old_home = os.environ.get("AETHEL_HOME")
        self._old_optin = os.environ.get("AETHEL_PLAYER_LETTERS")
        os.environ["AETHEL_HOME"] = self.home
        self.mod = load_web_tool()
        from aethel_pkg import config

        self.config = config
        config.ensure_dirs()

    def tearDown(self):
        for key, old in (("AETHEL_HOME", self._old_home),
                         ("AETHEL_PLAYER_LETTERS", self._old_optin)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_offline_food_configured_by_make_server(self):
        import aethel_pkg.forage as forage
        import aethel_pkg.organism as organism

        patched = ("forage", "forage_news", "forage_ocw_university",
                   "http_get_json", "gutenberg_text",
                   "wikisource_chapter")
        saved = {m: {n: getattr(m, n) for n in patched
                     if hasattr(m, n)}
                 for m in (forage, organism)}
        try:
            server = self.mod.make_server("127.0.0.1", 0)
            server.server_close()
            # the same deterministic offline meal the CLI's
            # --offline path serves, from BOTH patched modules,
            # with no network call made
            for fn in (forage.forage, forage.forage_news,
                       organism.forage, organism.forage_news):
                self.assertEqual(fn()["title"], "The little town")
        finally:
            for module, attrs in saved.items():
                for name, fn in attrs.items():
                    setattr(module, name, fn)

    # -- truthful status, from planted stored outcomes -----------

    def _plant(self, identity, request_id, receipt=None,
               reply=False):
        from aethel_pkg.player_letters import sender_scope

        scope = sender_scope(identity)
        with open(self.config.player_allowlist_path(), "a") as f:
            f.write(identity + "\n")
        stem = request_id[: -len(".json")]
        if receipt is not None:
            vdir = os.path.join(
                self.config.player_private_dir(), scope, "visits")
            os.makedirs(vdir, exist_ok=True)
            with open(os.path.join(vdir, stem + ".visit.json"),
                      "w") as f:
                json.dump(receipt, f)
        if reply:
            rdir = os.path.join(
                self.config.player_private_dir(), scope, "replies")
            os.makedirs(rdir, exist_ok=True)
            with open(os.path.join(rdir, stem + ".reply.txt"),
                      "w") as f:
                f.write("Aethel — reply\n\nDear player,\n")

    def _status(self, identity, request_id):
        handler = self.mod.Handler.__new__(self.mod.Handler)
        return handler._send_status_message(identity, request_id)

    def test_status_arrived_only_when_receipt_says_so(self):
        identity = "player-statusarrived"
        rid = "req_" + "1" * 32 + ".json"
        self._plant(identity, rid, receipt={
            "request_id": rid, "destination": "hackernews",
            "place": "the Tavern", "status": "visited",
            "arrived": True}, reply=True)
        msg = self._status(identity, rid)
        self.assertIn("arrived at the Tavern", msg)
        self.assertIn("her arrival in town and her reply are "
                      "below", msg)

    def test_status_deferred_names_no_arrival(self):
        identity = "player-statusdeferred"
        rid = "req_" + "2" * 32 + ".json"
        self._plant(identity, rid, receipt={
            "request_id": rid, "destination": "hackernews",
            "place": "the Tavern", "status": "deferred",
            "arrived": False}, reply=True)
        msg = self._status(identity, rid)
        self.assertIn("was deferred", msg)
        self.assertIn("Her reply is below", msg)
        self.assertNotIn("arrived at", msg)
        self.assertNotIn("her arrival in town", msg)

    def test_status_visited_no_reply_promises_no_reply(self):
        # Avery comment 7871832368: a planted visited receipt
        # with NO reply for this request must not promise one.
        identity = "player-statusvisitednoreply"
        rid = "req_" + "5" * 32 + ".json"
        self._plant(identity, rid, receipt={
            "request_id": rid, "destination": "hackernews",
            "place": "the Tavern", "status": "visited",
            "arrived": True}, reply=False)
        msg = self._status(identity, rid)
        self.assertIn("arrived at the Tavern", msg)
        self.assertIn("her arrival in town is below", msg)
        self.assertNotIn("reply is below", msg)
        self.assertNotIn("reply are below", msg)

    def test_status_deferred_no_reply_promises_no_reply(self):
        # Avery comment 7871832368: same for a deferred receipt
        # with no reply.
        identity = "player-statusdeferrednoreply"
        rid = "req_" + "6" * 32 + ".json"
        self._plant(identity, rid, receipt={
            "request_id": rid, "destination": "hackernews",
            "place": "the Tavern", "status": "deferred",
            "arrived": False}, reply=False)
        msg = self._status(identity, rid)
        self.assertIn("was deferred", msg)
        self.assertNotIn("reply is below", msg)
        self.assertNotIn("reply are below", msg)
        self.assertNotIn("arrived at", msg)

    def test_status_already_there_no_arrival_claim(self):
        # Avery comment 7871832368: an already_there receipt
        # says she was already there; it must not claim she
        # arrived (a fresh trip) or promise a reply she has
        # not written for this request.
        identity = "player-statusalreadythere"
        rid = "req_" + "7" * 32 + ".json"
        self._plant(identity, rid, receipt={
            "request_id": rid, "destination": "hackernews",
            "place": "the Tavern", "status": "already_there",
            "arrived": True, "already_there": True}, reply=False)
        msg = self._status(identity, rid)
        self.assertIn("She was already at the Tavern", msg)
        self.assertNotIn("arrived at", msg)
        self.assertNotIn("reply is below", msg)
        self.assertNotIn("reply are below", msg)

    def test_already_there_replay_shows_no_fresh_trip(self):
        # The arrival panel's replay for an already_there
        # receipt: no animation, no arrival line, the sprite
        # standing at the place she was already at.
        rid = "req_" + "8" * 32 + ".json"
        receipt = {
            "request_id": rid, "destination": "hackernews",
            "place": "the Tavern", "tick": 60,
            "status": "already_there", "arrived": True,
            "already_there": True,
        }
        replay = {
            "request_id": rid,
            "start": {"tick": 59, "location": "hackernews",
                      "label": "the Tavern"},
            "steps": [{"tick": 60, "location": "hackernews",
                       "label": "the Tavern"}],
            "end": {"tick": 60, "location": "hackernews",
                    "label": "the Tavern"},
        }
        visual, css = self.mod.Handler._visual_replay(
            replay, receipt)
        self.assertEqual(css, "")
        self.assertNotIn("@keyframes", visual)
        self.assertNotIn("Replay</button>", visual)
        self.assertIn("she was already there", visual)
        self.assertNotIn("She arrived", visual)
        steps = self.mod.Handler._replay_steps(replay, receipt)
        self.assertIn("She was already at the Tavern", steps)
        self.assertNotIn("She arrived", steps)

    def test_replay_control_reduced_motion_and_final_location(self):
        # Avery comment 7871832368 (fix 1): an arrived replay
        # carries an on-demand Replay control, its sprite rests
        # at the FINAL location, and the page CSS disables the
        # animation under prefers-reduced-motion (so reduced
        # motion shows that final location, unanimated).
        rid = "req_" + "9" * 32 + ".json"
        receipt = {
            "request_id": rid, "destination": "hackernews",
            "place": "the Tavern", "tick": 60,
            "status": "visited", "arrived": True,
            "already_there": False,
        }
        replay = {
            "request_id": rid,
            "start": {"tick": 59, "location": "home",
                      "label": "home"},
            "steps": [{"tick": 60, "location": "hackernews",
                       "label": "the Tavern"}],
            "end": {"tick": 60, "location": "hackernews",
                    "label": "the Tavern"},
        }
        visual, css = self.mod.Handler._visual_replay(
            replay, receipt)
        self.assertIn("@keyframes", css)
        self.assertIn('class="replay-button"', visual)
        self.assertIn("Replay</button>", visual)
        # resting position is the destination (hackernews x),
        # not the recorded start (home x)
        self.assertIn("left:37.50%", visual)
        self.assertIn("prefers-reduced-motion",
                      self.mod.REPLAY_CSS)
        self.assertIn("animation:none", self.mod.REPLAY_CSS)

    def test_home_page_viewport_and_openable_sealed_reply(self):
        # Avery comment 7871832368 (fix 1): the page declares
        # the mobile viewport, and a sealed reply renders inside
        # a native <details> the player opens, not printed open.
        session = self.mod.Session("viewport-token")
        rid = "req_" + "a" * 32 + ".json"
        self._plant(session.identity, rid, reply=True)
        handler = self.mod.Handler.__new__(self.mod.Handler)
        page = handler._home_page(session)
        self.assertIn(
            '<meta name="viewport" content="width=device-width, '
            'initial-scale=1">', page)
        self.assertIn('<details class="sealed-reply">', page)
        self.assertIn("<summary>Open her sealed reply", page)
        details = page.split('<details class="sealed-reply">', 1)[1]
        self.assertIn("Dear player,", details)
        self.assertNotIn("<details open", page)

    def test_status_reply_only_claims_no_visit(self):
        identity = "player-statusreply"
        rid = "req_" + "3" * 32 + ".json"
        self._plant(identity, rid, reply=True)
        msg = self._status(identity, rid)
        self.assertIn("No visit was asked for", msg)
        self.assertNotIn("her arrival in town", msg)
        self.assertNotIn("arrived at", msg)

    def test_status_queued_when_nothing_stored(self):
        identity = "player-statusqueued"
        rid = "req_" + "4" * 32 + ".json"
        self._plant(identity, rid)
        msg = self._status(identity, rid)
        self.assertIn("queued", msg)
        self.assertNotIn("reply is below", msg)
        self.assertNotIn("arrived", msg)


class TestIsolationGate(unittest.TestCase):
    """The server hard-refuses the live home and an unset home."""

    def run_server(self, env_extra, drop_home=False):
        env = dict(os.environ)
        env.update(env_extra)
        if drop_home:
            env.pop("AETHEL_HOME", None)
        return subprocess.run(
            [sys.executable, SERVER, "--port", str(free_port())],
            cwd=REPO_ROOT, env=env, capture_output=True, text=True,
            timeout=30,
        )

    def test_refuses_unset_home(self):
        proc = self.run_server({}, drop_home=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("AETHEL_HOME is not set", proc.stderr)

    def test_refuses_live_home(self):
        live = os.path.expanduser("~/workspace/aethel")
        proc = self.run_server({"AETHEL_HOME": live})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("refusing to run", proc.stderr)

    def test_refuses_live_workspace(self):
        workspace = os.path.expanduser("~/workspace")
        proc = self.run_server({"AETHEL_HOME": workspace})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("refusing to run", proc.stderr)


if __name__ == "__main__":
    unittest.main()
