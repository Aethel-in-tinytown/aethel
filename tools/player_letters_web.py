"""Isolated browser entry point for the Aethel player-letters playtest.

Issue: Aethel-in-tinytown/jericho-ops #40. This answers Avery's
browser gate (comment 7831639712): the private delivery built in
``aethel_pkg.player_letters`` needs a browser surface where the
visible arrival (visit receipt + sealed reply) can be seen by the
player it belongs to, and by nobody else, without the CLI.

WHAT THIS IS, HONESTLY: a playtest entry point, NOT production
authentication. The identity model is the playtest-grade one the
module already documents: the server mints a session cookie, derives
a player identity from it server-side, and enrolls that identity in
the isolated home's private allowlist so the module's own
identity + allowlist gate passes for that session's reads. There is
no password and no account; anyone holding the cookie IS the player
for playtest purposes. Production needs real authenticated
server-side identity before any player beyond the local playtest
touches this. The SHA to cite for this entry point is the git commit
that carries this file, not a version string.

ISOLATED ONLY: the server hard-refuses to run against the live home.
``AETHEL_HOME`` must be set explicitly, and its resolved path must
not be the live tree (``~/workspace`` or ``~/workspace/aethel``),
must not contain the live tree, and must not sit inside it. It
serves only the isolated playtest home named by ``AETHEL_HOME``.

The playtest opt-in ``AETHEL_PLAYER_LETTERS=1`` is set by this
process for itself only (``os.environ`` of the server process), so
the operator does not have to export it and no other process is
affected; this mirrors the module's opt-in without weakening it,
because the home check above has already refused every live home.

Run it (from the repository root), then open the printed URL:

    AETHEL_HOME=/tmp/aethel-playtest-home \\
        python3 tools/player_letters_web.py --port 8765

    # http://127.0.0.1:8765/

Python standard library only (http.server). Pages are plain HTML
forms; no JavaScript is required.
"""

import argparse
import hashlib
import html
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# ---------------------------------------------------------------------
# Server-allowlisted choices. The letter form offers ONLY these; a
# submitted value outside them is rejected before anything is queued.
# The place phrases reuse the exact phrasings the module's existing
# tests prove trigger find_place_request (a movement verb + alias).
# ---------------------------------------------------------------------

PLACE_PHRASES = {
    "none": "",
    "tavern": "Please visit the tavern tonight.",
    "bookshop": "Will you visit the bookshop for me?",
}

PLACE_LABELS = {
    "none": "No visit, just a letter",
    "tavern": "The Tavern",
    "bookshop": "The Old Bookshop",
}

TOPIC_SENTENCES = {
    "the garden": "The garden is on my mind today.",
    "a song": "A song is on my mind today.",
    "the weather": "The weather is on my mind today.",
    "a story": "A story is on my mind today.",
}

TOPICS = tuple(TOPIC_SENTENCES)

COOKIE_NAME = "aethel_playtest_session"


def compose_letter_text(place, topic, note):
    """Compose a letter from allowlisted choices plus a free-text note.

    The place phrase is phrased so the module's find_place_request
    triggers the visit; the topic sentence names an allowlisted safe
    topic in words her reply composer can answer on; the note is the
    player's own short text and still goes through submit_letter's
    moderation as part of the whole letter.
    """
    parts = []
    if PLACE_PHRASES[place]:
        parts.append(PLACE_PHRASES[place])
    parts.append(TOPIC_SENTENCES[topic])
    note = (note or "").strip()
    if note:
        parts.append(note)
    return " ".join(parts)


def validate_home():
    """Refuse every non-isolated home. Returns the resolved home.

    AETHEL_HOME must be set explicitly; its resolved path must not
    equal, contain, or sit inside the live tree (~/workspace, whose
    aethel/ child is the live organism home).
    """
    raw = os.environ.get("AETHEL_HOME")
    if not raw:
        raise SystemExit(
            "refusing to run: AETHEL_HOME is not set. This playtest "
            "server serves only an explicitly named isolated home, "
            "e.g. AETHEL_HOME=/tmp/aethel-playtest-home"
        )
    resolved = Path(raw).expanduser().resolve()
    workspace = (Path.home() / "workspace").resolve()
    live = workspace / "aethel"
    if resolved in (workspace, live) or live in resolved.parents \
            or resolved in live.parents:
        raise SystemExit(
            f"refusing to run: AETHEL_HOME={resolved} is the live "
            "tree or inside it. This playtest server serves only an "
            "isolated playtest home."
        )
    return resolved


def identity_for_token(token):
    """Player identity derived server-side from the session token."""
    return "player-" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _enroll_identity(identity):
    """Enroll one session identity in the isolated home's allowlist.

    The module's private-read gate requires the presenting identity
    to be on the allowlist (env var and/or the private allowlist
    file). The server writes its own session identities into the
    isolated home's private allowlist file, one per line, so
    list_private_replies / load_visit_receipts pass for exactly the
    identities this server minted, in this home only.
    """
    from aethel_pkg import config

    config.ensure_dirs()
    path = config.player_allowlist_path()
    existing = set()
    if os.path.isfile(path):
        with open(path) as f:
            existing = {line.strip().lower() for line in f if line.strip()}
    if identity.lower() not in existing:
        with open(path, "a") as f:
            f.write(identity + "\n")


class Session:
    def __init__(self, token):
        self.token = token
        self.identity = identity_for_token(token)
        self.send_key = secrets.token_urlsafe(16)


class PlaytestServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler_class):
        super().__init__(address, handler_class)
        self.sessions = {}
        self.lock = threading.Lock()


def make_server(host, port):
    """Build the server after the isolation check (no serving yet)."""
    validate_home()
    # Playtest opt-in, this process only (see module docstring).
    os.environ["AETHEL_PLAYER_LETTERS"] = "1"
    # The documented run command invokes this file by path, which puts
    # tools/ (not the repo root) on sys.path; add the repo root so
    # aethel_pkg imports without the caller setting PYTHONPATH.
    repo_root = str(Path(__file__).resolve().parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from aethel_pkg import config

    config.ensure_dirs()
    return PlaytestServer((host, port), Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "AethelPlaytest/1"

    # -- plumbing ---------------------------------------------------

    def log_message(self, *args):  # keep the playtest console quiet
        pass

    def _session(self):
        """The session for this request, minting one when needed.

        Identity comes ONLY from the server-side session token in
        the HttpOnly cookie. Any client-supplied name (query, form,
        or header) is never consulted, here or anywhere else in this
        file.
        """
        token = None
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME and value:
                token = value
        with self.server.lock:
            if token and token in self.server.sessions:
                return self.server.sessions[token], False
            token = secrets.token_urlsafe(32)
            session = Session(token)
            self.server.sessions[token] = session
        _enroll_identity(session.identity)
        return session, True

    def _send_html(self, session, body, status=200, fresh_cookie=False):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if fresh_cookie:
            self.send_header(
                "Set-Cookie",
                f"{COOKIE_NAME}={session.token}; HttpOnly; Path=/; "
                "SameSite=Lax",
            )
        self.end_headers()
        self.wfile.write(data)

    # -- pages ------------------------------------------------------

    def _home_page(self, session, message=None):
        from aethel_pkg.player_letters import (
            DeliveryAccessDenied,
            list_private_replies,
            load_visit_receipts,
        )

        try:
            receipts = load_visit_receipts(as_identity=session.identity)
        except DeliveryAccessDenied:
            receipts = []
        try:
            replies = list_private_replies(session.identity)
        except DeliveryAccessDenied:
            replies = []

        place_options = "".join(
            f'<option value="{html.escape(key)}">'
            f"{html.escape(PLACE_LABELS[key])}</option>"
            for key in PLACE_PHRASES
        )
        topic_options = "".join(
            f'<option value="{html.escape(topic)}">'
            f"{html.escape(topic)}</option>"
            for topic in TOPICS
        )
        if receipts:
            receipt_html = "".join(
                "<li>"
                f"<strong>{html.escape(str(r.get('place')))}</strong> "
                f"({html.escape(str(r.get('status')))}, "
                f"arrived: {html.escape(str(r.get('arrived')))})<br>"
                f"{html.escape(str(r.get('message', '')))}<br>"
                f"<small>request {html.escape(str(r.get('request_id')))}"
                "</small></li>"
                for r in receipts
            )
            receipt_block = f"<ul>{receipt_html}</ul>"
        else:
            receipt_block = "<p>No visit receipts yet.</p>"
        if replies:
            reply_html = "".join(
                "<li>"
                f"<small>request {html.escape(str(r['request_id']))}"
                f"</small><pre>{html.escape(r['body'])}</pre></li>"
                for r in replies
            )
            reply_block = f"<ul>{reply_html}</ul>"
        else:
            reply_block = "<p>No replies yet.</p>"
        if receipts:
            arrival_items = []
            for r in receipts:
                place = html.escape(str(r.get("place")))
                status = html.escape(str(r.get("status")))
                arrived = bool(r.get("arrived"))
                request_id = html.escape(str(r.get("request_id")))
                receipt_message = html.escape(str(r.get("message", "")))
                if arrived:
                    steps = (
                        f"<li>Letter received (request {request_id})</li>"
                        f"<li>She set out for {place}.</li>"
                        f"<li>She arrived at {place}.</li>"
                    )
                    arrived_line = "arrived: True"
                else:
                    steps = (
                        f"<li>Letter received (request {request_id})</li>"
                        f"<li>She has not arrived at {place}: "
                        "not arrived.</li>"
                    )
                    arrived_line = "arrived: False (not arrived)"
                arrival_items.append(
                    '<div class="arrival">'
                    f"<p><strong>{place}</strong> ({status}, "
                    f"{arrived_line})</p>"
                    f"<ol>{steps}</ol>"
                    f"<p>{receipt_message}</p>"
                    f"<small>request {request_id}</small>"
                    "</div>"
                )
            arrival_block = "".join(arrival_items)
        else:
            arrival_block = "<p>No arrivals in town yet.</p>"
        message_block = (
            f'<p class="message">{html.escape(message)}</p>'
            if message else ""
        )
        return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<title>Aethel player letters (playtest)</title></head>
<body>
<h1>Aethel player letters (playtest)</h1>
<p>Playtest entry point only, not production authentication.
You are writing as <strong>{html.escape(session.identity)}</strong>.
Your identity comes from your session; a name typed anywhere else
changes nothing.</p>
{message_block}
<h2>Write her a letter</h2>
<form method="post" action="/send">
<p><label>Ask her to visit:
<select name="place">{place_options}</select></label></p>
<p><label>Topic:
<select name="topic">{topic_options}</select></label></p>
<p><label>A short note (optional):<br>
<textarea name="note" rows="3" cols="60" maxlength="600"></textarea>
</label></p>
<input type="hidden" name="send_key"
value="{html.escape(session.send_key)}">
<p><button type="submit">Send the letter</button></p>
</form>
<h2>Arrival in town</h2>
{arrival_block}
<h2>Your visit receipts</h2>
{receipt_block}
<h2>Her replies to you</h2>
{reply_block}
</body></html>"""

    # -- routes -----------------------------------------------------

    def do_GET(self):
        if urlparse(self.path).path != "/":
            session, fresh = self._session()
            self._send_html(session, "<h1>Not found</h1>", status=404,
                            fresh_cookie=fresh)
            return
        session, fresh = self._session()
        self._send_html(session, self._home_page(session),
                        fresh_cookie=fresh)

    def do_POST(self):
        path = urlparse(self.path).path
        session, fresh = self._session()
        if path == "/send":
            self._handle_send(session, fresh)
        elif path == "/read":
            self._handle_read(session, fresh)
        else:
            self._send_html(session, "<h1>Not found</h1>", status=404,
                            fresh_cookie=fresh)

    def _form(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def _handle_send(self, session, fresh):
        form = self._form()
        place = form.get("place", "")
        topic = form.get("topic", "")
        if place not in PLACE_PHRASES or topic not in TOPICS:
            # Server-allowlisted choices only: anything else is
            # rejected here and nothing is queued.
            self._send_html(
                session,
                self._home_page(
                    session,
                    "That letter was rejected: the place and topic "
                    "must be chosen from the lists offered. Nothing "
                    "was queued.",
                ),
                status=400, fresh_cookie=fresh,
            )
            return
        # The send key is the hidden field the server issued with
        # this session's current draft; a retry reposts the same
        # key and submit_letter returns the original request.
        send_key = form.get("send_key") or session.send_key
        text = compose_letter_text(place, topic, form.get("note", ""))
        from aethel_pkg.player_letters import submit_letter

        with self.server.lock:
            result = submit_letter(session.identity, text,
                                   send_key=send_key, topic=topic)
            if not result.get("duplicate"):
                # A fresh draft gets a fresh key, so a deliberate
                # new letter is a new send. This rotates after a
                # delivered send (the specified case) and after a
                # turned-away one, whose corrected note must not be
                # mistaken for a retry of the blocked send.
                session.send_key = secrets.token_urlsafe(16)
        if result["delivered"]:
            if result.get("duplicate"):
                message = (
                    "Already sent: this was a retry, so the original "
                    f"request ({result['request_id']}) was returned "
                    "and no second letter was queued."
                )
            else:
                # Avery correction 1 (jericho-ops #40, comment
                # 7848549990): sending drives her reading pass from
                # the isolated heartbeat automatically, so the
                # player sees the trip without running the
                # processor. The pass is idempotent: the inbox is
                # drained by the first pass and a replayed pass
                # cannot seal a second reply or receipt.
                self._run_reading_pass()
                message = (
                    "Delivered and read. She has read your letter; "
                    "her arrival in town and her reply are below. "
                    f"(Request {result['request_id']}.)"
                )
        else:
            message = result["message"]
        self._send_html(session, self._home_page(session, message),
                        fresh_cookie=fresh)

    def _run_reading_pass(self):
        """Run her reading pass in the isolated home.

        This is the exact Aethel-building code path formerly only
        in _handle_read: build her exactly as the CLI's `run`
        command does (player_letters.py cmd_run), in this isolated
        home only, and process waiting player letters.
        """
        from town_pkg.town import Town

        from aethel_pkg import config
        from aethel_pkg.journal import get_store
        from aethel_pkg.organism import Aethel
        from aethel_pkg.player_letters import process_player_letters

        config.ensure_dirs()
        seed = int(os.environ.get("AETHEL_SEED", "0xA37E1"), 0)
        with self.server.lock:
            store = get_store()
            town = Town(seed=seed, store=store)
            aethel = Aethel(
                world=town,
                parents=town.parent_names(),
                seed=seed,
                language_backend="heuristic",
            )
            results = process_player_letters(aethel)
            aethel.save()
        return results

    def _handle_read(self, session, fresh):
        # Internal manual re-check route only; the page no longer
        # asks the player to run the processor (correction 1).
        results = self._run_reading_pass()
        if results:
            message = (
                f"She read {len(results)} letter(s). Your receipts "
                "and replies are below."
            )
        else:
            message = "No letters were waiting for her."
        self._send_html(session, self._home_page(session, message),
                        fresh_cookie=fresh)


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="player_letters_web", description=__doc__)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    args = p.parse_args(argv)
    server = make_server(args.host, args.port)
    host, port = server.server_address[:2]
    print(f"player letters playtest: http://{host}:{port}/ "
          f"(home: {os.environ['AETHEL_HOME']})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
