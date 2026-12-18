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
        self.assertIn("Delivered", body)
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
        status, _h, _b = self.send_letter(
            cookie, key, place="none", topic="a song",
            note="It reminded me of home.")
        self.assertEqual(status, 200)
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
