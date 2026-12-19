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
import json
import os
import re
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

# ---------------------------------------------------------------------
# Visual replay (Avery comment 7861837819). The production town
# view (web/src/ui/Town.tsx / TownScene, a Phaser frontend) cannot
# be fed from this isolated, standard-library-only path without
# building and deploying that frontend, so the replay lives here:
# a short animated replay that PLACES the existing Aethel sprite
# at the recorded positions. The sprite is the one the town view
# itself renders: web/src/game/pixel.ts drawCharacter() with the
# CHARACTERS.Aethel definition from web/src/sim/townLayout.ts
# (skin #f3cfa8, long hair #6b4226, top #ec93ad / #c96f8b, bottom
# #5b4636), reproduced below as the same front-facing frame. No
# new art: no new asset file, no invented character; this code
# only positions that sprite, per the standing rule. Place
# positions mirror townLayout's PLACES x coordinates (tiles, of
# MAP_W_TILES = 40), as a percentage across the track.
# ---------------------------------------------------------------------

TOWN_PLACE_X = {
    "library": 4.5 / 40 * 100,
    "wikipedia": 4.5 / 40 * 100,  # townLayout alias: wikipedia -> library
    "schoolhouse": 4.5 / 40 * 100,
    "hackernews": 15 / 40 * 100,
    "university": 17.5 / 40 * 100,
    "classic": 22 / 40 * 100,
    "postbox": 25 / 40 * 100,
    "home": 32 / 40 * 100,
    "newsroom": 32.5 / 40 * 100,
    "cottage": 38 / 40 * 100,
    "hotel": 38 / 40 * 100,
    "restaurant": 38 / 40 * 100,
    "mirror": 35 / 40 * 100,
}

# Her sprite, front-facing frame, in the palette above. Rects only
# restate pixel.ts's own frame (legs, belted pink top with its
# three dark stripes, arms, long side hair); nothing here designs
# a new character.
AETHEL_SPRITE_SVG = (
    '<svg width="30" height="48" viewBox="0 0 20 32" '
    'role="img" aria-label="Aethel">'
    '<rect x="7" y="27" width="2" height="4" fill="#5b4636"/>'
    '<rect x="11" y="27" width="2" height="4" fill="#5b4636"/>'
    '<rect x="6" y="31" width="3" height="1" fill="#3a2a20"/>'
    '<rect x="11" y="31" width="3" height="1" fill="#3a2a20"/>'
    '<rect x="5" y="13" width="10" height="9" fill="#ec93ad"/>'
    '<rect x="5" y="21" width="10" height="1" fill="#c96f8b"/>'
    '<rect x="7" y="16" width="1" height="4" fill="#c96f8b"/>'
    '<rect x="9" y="16" width="1" height="4" fill="#c96f8b"/>'
    '<rect x="11" y="16" width="1" height="4" fill="#c96f8b"/>'
    '<rect x="3" y="14" width="2" height="7" fill="#c96f8b"/>'
    '<rect x="15" y="14" width="2" height="7" fill="#c96f8b"/>'
    '<rect x="3" y="21" width="2" height="1" fill="#f3cfa8"/>'
    '<rect x="15" y="21" width="2" height="1" fill="#f3cfa8"/>'
    '<rect x="6" y="5" width="8" height="8" fill="#f3cfa8"/>'
    '<rect x="5" y="4" width="10" height="3" fill="#6b4226"/>'
    '<rect x="4" y="7" width="2" height="11" fill="#6b4226"/>'
    '<rect x="14" y="7" width="2" height="11" fill="#6b4226"/>'
    '<rect x="8" y="9" width="1" height="1" fill="#2a1a12"/>'
    '<rect x="11" y="9" width="1" height="1" fill="#2a1a12"/>'
    '<rect x="9" y="11" width="2" height="1" fill="#d98a7a"/>'
    "</svg>"
)

REPLAY_CSS = """
.replay-track{position:relative;height:86px;border:1px solid #8a7a63;
border-bottom:3px solid #8a7a63;margin:6px 0 2px;overflow:hidden}
.replay-stop{position:absolute;bottom:2px;transform:translateX(-50%);
font-size:11px;text-align:center;white-space:nowrap}
.replay-stop i{display:block;width:7px;height:7px;border-radius:50%;
background:#8a7a63;margin:0 auto 2px}
.replay-sprite{position:absolute;bottom:16px;transform:translateX(-50%);
text-align:center;line-height:1}
.replay-name{display:block;font-size:11px}
.replay-button{margin:2px 0 6px}
@media (prefers-reduced-motion: reduce){
.replay-sprite{animation:none!important}
}
"""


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


# ---------------------------------------------------------------------
# Request-linked visual replay (Avery ACCEPT WITH CHANGES on
# correction 1, jericho-ops #40, comment 7849175606). While the tick
# driver below runs her real heartbeat for a send, it records her
# ACTUAL trajectory (starting tick/location, end-of-tick location
# after each tick) plus the arrival event from the request's own
# visit receipt. The replay is persisted in a web-owned directory
# under the isolated home, scoped by the owning session identity
# (the module's sender_scope hash, so the directory names nobody)
# and keyed by request_id, so a page reload shows the same replay
# and a second session never sees it. The replay is a text log
# built only from recorded ticks/locations and the receipt, plus
# (Avery comment 7861837819) a visual replay that places her
# existing sprite at those same recorded positions; see
# TOWN_PLACE_X / AETHEL_SPRITE_SVG below. No new art.
# ---------------------------------------------------------------------

def _replay_dir(identity):
    from aethel_pkg import config
    from aethel_pkg.player_letters import sender_scope

    return os.path.join(
        config.base_dir(), "player_letter_web_replays",
        sender_scope(identity),
    )


def _replay_path(identity, request_id):
    stem = request_id[: -len(".json")] \
        if request_id.endswith(".json") else request_id
    return os.path.join(_replay_dir(identity), f"{stem}.replay.json")


def _save_replay(identity, replay):
    path = _replay_path(identity, replay["request_id"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(replay, f, indent=1, sort_keys=True)
    return path


def _load_replay(identity, request_id):
    path = _replay_path(identity, request_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            replay = json.load(f)
    except Exception:
        return None
    if replay.get("request_id") != request_id:
        return None
    return replay


def _load_replays(identity):
    """All persisted replays for one session identity, by request ID."""
    replays = {}
    rdir = _replay_dir(identity)
    if os.path.isdir(rdir):
        for fname in sorted(os.listdir(rdir)):
            if not fname.endswith(".replay.json"):
                continue
            try:
                with open(os.path.join(rdir, fname)) as f:
                    replay = json.load(f)
            except Exception:
                continue
            if replay.get("request_id"):
                replays[replay["request_id"]] = replay
    return replays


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
    # Deterministic offline food for this isolated path (Avery
    # comment 7861837819): the same configure_offline() the CLI's
    # --offline flag applies (aethel_pkg.main), so the tick drive
    # below never waits on unrelated network foraging. Avery's
    # 63/63 run had to configure this for the web subprocesses
    # externally; the web path now does it itself, in-process only.
    from aethel_web.worker import configure_offline

    configure_offline()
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
            # The sealed reply is openable on demand (Avery
            # comment 7871832368): a native <details> keeps it
            # closed until the player chooses to open it, instead
            # of printing it open on the page.
            reply_html = "".join(
                "<li>"
                '<details class="sealed-reply">'
                f"<summary>Open her sealed reply "
                f"(request {html.escape(str(r['request_id']))})"
                f"</summary><pre>{html.escape(r['body'])}</pre>"
                "</details></li>"
                for r in replies
            )
            reply_block = f"<ul>{reply_html}</ul>"
        else:
            reply_block = "<p>No replies yet.</p>"
        replay_css_parts = []
        if receipts:
            replays = _load_replays(session.identity)
            arrival_items = []
            for r in receipts:
                place = html.escape(str(r.get("place")))
                status = html.escape(str(r.get("status")))
                arrived = bool(r.get("arrived"))
                request_id = html.escape(str(r.get("request_id")))
                receipt_message = html.escape(str(r.get("message", "")))
                already_there = bool(r.get("already_there")) or \
                    r.get("status") == "already_there"
                if already_there:
                    arrived_line = ("already there: True "
                                    "(she was already there)")
                elif arrived:
                    arrived_line = "arrived: True"
                else:
                    arrived_line = "arrived: False (not arrived)"
                replay = replays.get(str(r.get("request_id")))
                if replay:
                    steps = self._replay_steps(replay, r)
                elif already_there:
                    # No recorded replay and no trip to invent:
                    # she was already at the place.
                    steps = (
                        f"<li>Letter received (request {request_id})</li>"
                        f"<li>She was already at {place}.</li>"
                    )
                elif arrived:
                    # No recorded replay for this receipt: only the
                    # receipt-sourced lines, no invented trip.
                    steps = (
                        f"<li>Letter received (request {request_id})</li>"
                        f"<li>She arrived at {place}.</li>"
                    )
                else:
                    steps = (
                        f"<li>Letter received (request {request_id})</li>"
                        f"<li>She has not arrived at {place}: "
                        "not arrived.</li>"
                    )
                visual, visual_css = self._visual_replay(replay, r)
                if visual_css:
                    replay_css_parts.append(visual_css)
                arrival_items.append(
                    '<div class="arrival">'
                    f"<p><strong>{place}</strong> ({status}, "
                    f"{arrived_line})</p>"
                    f"{visual}"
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
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Aethel player letters (playtest)</title>
<style>{REPLAY_CSS}{"".join(replay_css_parts)}</style></head>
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

    @staticmethod
    def _visual_replay(replay, receipt):
        """The visual replay for one receipt: (html, css).

        Aethel's existing sprite (AETHEL_SPRITE_SVG) is placed on
        a town track at the request's recorded before position
        and, for an arrived receipt, animated along the recorded
        end-of-tick locations to the receipt's destination, so
        the player SEES her at the requested spot. A deferred
        receipt gets NO animation: the sprite stays at the
        recorded start and the note says the visit was deferred.
        Positions come only from the persisted replay and the
        receipt; a receipt with no recorded replay shows the
        sprite standing at the destination (arrived) or no sprite
        at all (deferred, her position unrecorded).
        """
        esc = html.escape
        dest = str(receipt.get("destination") or "")
        place = esc(str(receipt.get("place")))
        arrived = bool(receipt.get("arrived"))
        # An already_there receipt is not a fresh trip (Avery
        # comment 7871832368): she was already at the place, so
        # there is no trip to animate and no arrival to claim.
        already_there = bool(receipt.get("already_there")) or \
            receipt.get("status") == "already_there"
        path = []  # [(location, label)] in recorded order
        if replay:
            start = replay.get("start") or {}
            if start.get("location"):
                path.append((str(start["location"]),
                             str(start.get("label") or "")))
            for step in replay.get("steps") or []:
                loc = str(step.get("location") or "")
                if loc and (not path or path[-1][0] != loc):
                    path.append((loc, str(step.get("label") or "")))
        if arrived and dest and (not path or path[-1][0] != dest):
            path.append((dest, str(receipt.get("place") or "")))
        if not path and arrived and dest:
            path.append((dest, str(receipt.get("place") or "")))
        if not path:
            return (
                '<p class="replay-note">No visual replay recorded '
                f"for this request; the visit to {place} was "
                "deferred and she has not arrived.</p>", "")

        def x_of(loc):
            return TOWN_PLACE_X.get(loc, 50.0)

        stops_html = ""
        seen = set()
        for loc, label in path:
            if loc in seen:
                continue
            seen.add(loc)
            name = esc(label or loc)
            stops_html += (
                f'<span class="replay-stop" '
                f'style="left:{x_of(loc):.2f}%"><i></i>{name}</span>'
            )
        anim_name = "replay-" + re.sub(
            r"[^A-Za-z0-9]", "",
            str(receipt.get("request_id") or "x"))[:16]
        sprite_id = "sprite-" + anim_name
        css = ""
        replay_button = ""
        if already_there:
            # Final location only, no animation and no fresh
            # trip: the sprite stands at the place she was
            # already at.
            sprite_style = f"left:{x_of(path[-1][0]):.2f}%"
            note = (
                f"Aethel at {place}: she was already there when "
                "your letter came, so no trip is shown.")
        elif arrived and len(path) > 1:
            frames = []
            last = len(path) - 1
            for i, (loc, _label) in enumerate(path):
                pct = i / last * 100 if last else 100
                frames.append(
                    f"{pct:.1f}%{{left:{x_of(loc):.2f}%}}")
            css = (f"@keyframes {anim_name}"
                   "{" + "".join(frames) + "}")
            # The sprite's resting left is the FINAL location:
            # the keyframes override it while the animation runs
            # (and forwards holds the final frame), and with
            # animation disabled under prefers-reduced-motion
            # (REPLAY_CSS) she is simply shown at the final
            # location with no animation.
            sprite_style = (
                f"left:{x_of(path[-1][0]):.2f}%;"
                f"animation:{anim_name} 6s ease-in-out 1 forwards")
            note = (
                f"Aethel at {place}: the replay above follows her "
                "recorded trip and ends with her at the requested "
                "spot.")
            # The outcome stays available on demand (Avery
            # comment 7871832368): after the one-shot animation
            # finishes, this control restarts it in place, with
            # no page reload.
            replay_button = (
                '<button type="button" class="replay-button" '
                f'onclick="var s=document.getElementById('
                f"'{sprite_id}');var a=s.style.animation;"
                "s.style.animation='none';void s.offsetWidth;"
                's.style.animation=a;">Replay</button>'
            )
        elif arrived:
            sprite_style = f"left:{x_of(path[-1][0]):.2f}%"
            note = f"Aethel at {place}: she is at the requested spot."
        else:
            sprite_style = f"left:{x_of(path[0][0]):.2f}%"
            note = (
                f"Visit to {place} deferred: Aethel stays where "
                "she was, and no arrival is shown.")
        visual = (
            '<div class="replay-track">'
            f"{stops_html}"
            f'<span class="replay-sprite" id="{sprite_id}" '
            f'style="{sprite_style}">'
            f"{AETHEL_SPRITE_SVG}"
            '<span class="replay-name">Aethel</span></span>'
            "</div>"
            f"{replay_button}"
            f'<p class="replay-note">{esc(note)}</p>'
        )
        return visual, css

    @staticmethod
    def _replay_steps(replay, receipt):
        """Render one persisted replay as a tick-by-tick trip.

        Honest by construction: every movement line is a recorded
        end-of-tick location from the tick drive that processed the
        letter, and the arrival line is sourced from the request's
        own visit receipt (its tick, place, destination and arrived
        flag), inserted at the receipt's tick. A deferred receipt
        (arrived False) gets a deferred line, never an arrival.
        """
        esc = html.escape
        request_id = esc(str(replay.get("request_id")))
        start = replay.get("start") or {}
        items = [
            f"<li>Tick {esc(str(start.get('tick')))}: started at "
            f"{esc(str(start.get('label')))} "
            f"({esc(str(start.get('location')))}) "
            f"(request {request_id})</li>"
        ]
        receipt_tick = receipt.get("tick")
        arrival_written = False

        def arrival_item():
            place = esc(str(receipt.get("place")))
            dest = esc(str(receipt.get("destination")))
            if receipt.get("already_there") or \
                    receipt.get("status") == "already_there":
                return (
                    f"<li>Tick {esc(str(receipt_tick))}: She was "
                    f"already at {place} (destination {dest}, "
                    f"already there, request {request_id})</li>"
                )
            if receipt.get("arrived"):
                return (
                    f"<li>Tick {esc(str(receipt_tick))}: She arrived "
                    f"at {place} (destination {dest}, arrived: True, "
                    f"request {request_id})</li>"
                )
            return (
                f"<li>Tick {esc(str(receipt_tick))}: visit to "
                f"{place} deferred (destination {dest}, arrived: "
                f"False, not arrived, request {request_id})</li>"
            )

        for step in replay.get("steps") or []:
            items.append(
                f"<li>Tick {esc(str(step.get('tick')))}: at "
                f"{esc(str(step.get('label')))} "
                f"({esc(str(step.get('location')))})</li>"
            )
            if receipt_tick is not None and step.get("tick") == receipt_tick:
                items.append(arrival_item())
                arrival_written = True
        if receipt_tick is not None and not arrival_written:
            items.append(arrival_item())
        end = replay.get("end") or {}
        items.append(
            f"<li>End: tick {esc(str(end.get('tick')))}: at "
            f"{esc(str(end.get('label')))} "
            f"({esc(str(end.get('location')))}) "
            f"(request {request_id})</li>"
        )
        return "".join(items)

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
                # Avery ACCEPT WITH CHANGES on correction 1
                # (jericho-ops #40, comment 7849175606): sending
                # must NOT call the letter processor directly. The
                # isolated town's real heartbeat picks the letter
                # up: _drive_ticks runs aethel.tick() until this
                # request's receipt/reply exists or one full
                # player-letter cycle has run. Duplicate sends
                # never reach this branch, so a retry drives no
                # ticks and duplicates nothing.
                self._drive_ticks(
                    identity=session.identity,
                    request_id=result["request_id"],
                )
                message = self._send_status_message(
                    session.identity, result["request_id"])
        else:
            message = result["message"]
        self._send_html(session, self._home_page(session, message),
                        fresh_cookie=fresh)

    def _send_status_message(self, identity, request_id):
        """Status for one send, from its ACTUAL stored outcome.

        Avery comment 7861837819: the old message claimed "her
        arrival in town and her reply are below" for every send,
        including a topic-only letter with no visit receipt at
        all. The status now names only what the private store
        holds for THIS request: arrived (a receipt with arrived
        true), deferred (a receipt with arrived false), read /
        replied (a sealed reply, no visit asked), or still queued
        (neither exists yet, whatever the tick loop returned).
        """
        receipt = self._receipt_for(identity, request_id)
        has_reply = False
        from aethel_pkg.player_letters import (
            DeliveryAccessDenied,
            list_private_replies,
        )

        try:
            replies = list_private_replies(identity)
        except DeliveryAccessDenied:
            replies = []
        has_reply = any(
            r.get("request_id") == request_id for r in replies)
        # A reply is mentioned only when THIS request actually
        # has one (Avery comment 7871832368): a planted visited
        # or deferred receipt with no reply must not promise one.
        if receipt is not None and (
                receipt.get("already_there")
                or receipt.get("status") == "already_there"):
            status = (
                f"She has read your letter. She was already at "
                f"{receipt.get('place')} when it came, so she "
                "stayed there."
            )
            if has_reply:
                status += " Her reply is below."
        elif receipt is not None and receipt.get("arrived"):
            if has_reply:
                status = (
                    f"She has read your letter and arrived at "
                    f"{receipt.get('place')}: her arrival in town "
                    "and her reply are below."
                )
            else:
                status = (
                    f"She has read your letter and arrived at "
                    f"{receipt.get('place')}: her arrival in town "
                    "is below."
                )
        elif receipt is not None:
            status = (
                f"She has read your letter, but her visit to "
                f"{receipt.get('place')} was deferred: she has not "
                "gone, and no visit is queued."
            )
            if has_reply:
                status += " Her reply is below."
        elif has_reply:
            status = (
                "She has read your letter and replied: her reply "
                "is below. No visit was asked for, so there is no "
                "arrival to show."
            )
        else:
            status = (
                "Your letter is queued for her next reading. No "
                "reply or visit has happened yet."
            )
        return f"{status} (Request {request_id}.)"

    def _request_processed(self, identity, request_id):
        """True when this request's receipt and/or reply exists.

        Checked through the module's scoped loaders for THIS session
        identity only, so one session's delivery can never satisfy
        another session's drive.
        """
        from aethel_pkg.player_letters import (
            DeliveryAccessDenied,
            list_private_replies,
            load_visit_receipts,
        )

        try:
            receipts = load_visit_receipts(as_identity=identity)
        except DeliveryAccessDenied:
            receipts = []
        if any(r.get("request_id") == request_id for r in receipts):
            return True
        try:
            replies = list_private_replies(identity)
        except DeliveryAccessDenied:
            replies = []
        return any(r.get("request_id") == request_id for r in replies)

    def _receipt_for(self, identity, request_id):
        from aethel_pkg.player_letters import (
            DeliveryAccessDenied,
            load_visit_receipts,
        )

        try:
            receipts = load_visit_receipts(as_identity=identity)
        except DeliveryAccessDenied:
            return None
        for r in receipts:
            if r.get("request_id") == request_id:
                return r
        return None

    def _drive_ticks(self, identity=None, request_id=None):
        """Drive her real heartbeat in the isolated home.

        Avery comment 7849175606: the web tool never calls the
        letter processor directly. Her _sense reads player
        letters only when tick_count % PLAYER_LETTER_EVERY_TICKS
        == 0, so this builds her exactly as the old reading pass
        did (Town(seed), Aethel(world=town, parents, seed,
        language_backend="heuristic"), config.ensure_dirs(), under
        the server lock) and calls aethel.tick() repeatedly, at
        most one full cycle (PLAYER_LETTER_EVERY_TICKS ticks).

        With a request_id (a send), it stops as soon as that
        request is processed (its visit receipt and/or sealed reply
        exists for the session identity). Without one (/read), it
        advances to the next read boundary: the first tick in the
        run whose tick_count is a multiple of the cycle. tick()
        itself saves state each tick; the extra save mirrors the
        old pass. Real ticks only, from whatever state the isolated
        home is in: nothing here sets tick_count artificially.

        For a send, her actual trajectory is recorded and persisted
        as a replay keyed by request_id (see _save_replay): start
        tick/location, end-of-tick location after each tick, and
        the arrival event from the request's own receipt.
        """
        from town_pkg.town import Town

        from aethel_pkg import config
        from aethel_pkg.journal import get_store
        from aethel_pkg.organism import Aethel

        config.ensure_dirs()
        seed = int(os.environ.get("AETHEL_SEED", "0xA37E1"), 0)
        every = Aethel.PLAYER_LETTER_EVERY_TICKS

        def place_label(town, location):
            try:
                return town.describe(location)
            except Exception:
                return location

        with self.server.lock:
            store = get_store()
            town = Town(seed=seed, store=store)
            aethel = Aethel(
                world=town,
                parents=town.parent_names(),
                seed=seed,
                language_backend="heuristic",
            )
            start = {
                "tick": aethel.tick_count,
                "location": aethel.location,
                "label": place_label(town, aethel.location),
            }
            steps = []
            processed = False
            for _ in range(every):
                aethel.tick()
                steps.append({
                    "tick": aethel.tick_count,
                    "location": aethel.location,
                    "label": place_label(town, aethel.location),
                })
                if request_id is not None:
                    if self._request_processed(identity, request_id):
                        processed = True
                        break
                elif aethel.tick_count % every == 0:
                    break
            aethel.save()
            end = steps[-1] if steps else dict(start)
            replay = None
            if request_id is not None:
                replay = {
                    "request_id": request_id,
                    "start": start,
                    "steps": steps,
                    "end": end,
                    "ticks_run": len(steps),
                    "processed": processed,
                    "arrival": self._receipt_for(identity, request_id),
                }
                _save_replay(identity, replay)
        return {"ticks_run": len(steps), "processed": processed,
                "replay": replay}

    def _handle_read(self, session, fresh):
        # Internal manual re-check route only; the page no longer
        # asks the player to run the processor (correction 1). It
        # uses the same tick driver as /send (comment 7849175606):
        # advance her heartbeat to the next read boundary, never a
        # direct processor call. A second cycle over an already
        # answered letter seals no second reply or receipt.
        from aethel_pkg import config

        inbox = config.player_inbox_dir()
        waiting = len(os.listdir(inbox)) if os.path.isdir(inbox) else 0
        self._drive_ticks()
        if waiting:
            message = (
                f"She read {waiting} letter(s). Your receipts "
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
