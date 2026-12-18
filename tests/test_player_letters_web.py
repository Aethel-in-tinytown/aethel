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
        self.proc = subprocess.Popen(
            [sys.executable, SERVER, "--host", "127.0.0.1",
             "--port", str(self.port)],
            cwd=REPO_ROOT, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                out = self.proc.stdout.read() if self.proc.stdout else ""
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
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- tiny http client with manual cookies -----------------------

    def request(self, method, path, cookie=None, data=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=15)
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
        # send auto-ran her reading pass) names the session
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
        # Correction 1: the send itself ran her reading pass, so
        # the letter is already read with no POST to /read.
        self.assertEqual(self.inbox_files(), [])
        status, _h, _b = self.read_letters(cookie)
        self.assertEqual(status, 200)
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
        self.read_letters(cookie)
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
        self.read_letters(cookie)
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


class TestSendRetry(WebHome):
    def test_same_send_key_twice_queues_and_answers_once(self):
        cookie, _identity, key = self.new_session()
        data = dict(place="tavern", topic="the garden", note="")
        status, _h, _b = self.send_letter(cookie, key, **data)
        self.assertEqual(status, 200)
        # the retry: same session, SAME send key reposted
        status, _h, body = self.send_letter(cookie, key, **data)
        self.assertEqual(status, 200)
        self.assertIn("Already sent", body)
        # the first send already ran the reading pass, so nothing
        # is left queued and the retry queued nothing either
        self.assertEqual(len(self.inbox_files()), 0)
        self.read_letters(cookie)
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
        self.read_letters(cookie)
        self.assertEqual(self.private_files(".reply.txt"), [])
        self.assertEqual(self.private_files(".visit.json"), [])


class TestTwoSessions(WebHome):
    def test_second_session_sees_none_of_the_firsts_delivery(self):
        cookie_a, identity_a, key_a = self.new_session()
        self.send_letter(cookie_a, key_a, place="tavern")
        self.read_letters(cookie_a)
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
