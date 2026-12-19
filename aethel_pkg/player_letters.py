"""Player letters: the first thing a player can hand Aethel directly.

Donald's order (2026-12-16): a player may write Aethel a short letter;
she reacts in her world (a letter that asks her to visit the Tavern
sends her to the Tavern) and answers with a letter of her own through
the postbox. PG-13 in both directions, nothing sexual or controversial.

This module EXTENDS the letter machinery she already has rather than
building a parallel one:

- Intake: her existing `_sense` letter path reads files in
  `config.letters_dir()` as letters from Donald and feeds them to her
  Donald-model, so player letters deliberately do NOT land there.
  They wait in `config.player_inbox_dir()` (a sibling under the same
  letters tree) until `process_player_letters` reads them.
- Replies: sealed into the sender-scoped PRIVATE delivery store
  (`config.player_private_dir()`, Avery correction 3), never into
  the shared outbox. The base API documents spectator access to
  journal/outbox data, so a sender field there was never access
  control; delivery had to leave those surfaces entirely.
- Filter: follows the `forage.NEWS_BLOCKLIST` pattern — a named
  blocklist constant, the text lowered into one blob, membership
  tested against it. Where the news check is a plain substring test,
  single words here match whole tokens (so "Essex" is not "sex")
  while phrases match as substrings. The filter errs on the side of
  blocking: a letter it turns away costs a player one kind message,
  a letter it waves through cannot be un-read by her.
- Movement: a place request moves her with the same crossroads move
  `_pursue_intention` makes (location set, the place wanted and
  learned, the walk counted) — minus the argument, because the
  player's letter is the deliberation.
- Honesty of the reply (Avery's check, 2026-12-16): the reply may
  claim she visited a place only when the diary itself holds the
  `player_letter_visit` entry for that visit. The composer is keyed
  off the journaled visit, never off the request: if the move failed
  or was deferred, the reply says plainly that she hasn't gone, and
  it does not promise or describe a future visit as queued (no visit
  is queued in code), and if she was already there it says that
  instead of "I went."
- Request IDs and visit receipts (Avery correction 2, 2026-12-17,
  jericho-ops #40): every submitted letter's inbox filename is its
  request ID. That ID is threaded through processing so the journal
  visit/deferral rows, the sealed reply, and the durable visit
  receipt are all keyed by it, not just by sender/tick/destination.
  A deferred visit's receipt records `arrived: false` and the same
  "haven't gone" wording as the reply; it never claims an arrival
  that did not happen.
- Private delivery (Avery correction 3, 2026-12-17, jericho-ops
  #40): request IDs are OPAQUE (`req_` + a SHA-256 token over the
  sender, text and submission stamp; no sender name, no readable
  timestamp in any filename). The request -> sender mapping lives
  only in the private store. Replies and visit receipts are sealed
  in `config.player_private_dir()` under a sender scope (a hash of
  the sender identity, so even the directory name names nobody),
  not in the shared outbox and not under any spectator-served path.
  Her `outbox_count` / `initiation_log` never count or reference a
  player reply. Journal rows for player letters carry only the
  opaque request ID plus status/category/destination: no visitor
  text, no sender name, no reply text, and her `say()` lines for
  player letters are sender-free for the same reason (say() is
  journaled public speech). Blocked records keep category/chars
  only, no sender, no text.
- Identity and allowlist (correction 3): reading a sender's replies
  or receipts goes through the delivery API in this module, which
  requires presenting that sender's identity AND that identity
  being on the allowlist (`AETHEL_PLAYER_ALLOWLIST` env var,
  comma-separated, and/or the private allowlist file at
  `config.player_allowlist_path()`; default empty = nobody may
  read). A second player's identity, or any non-allowlisted
  identity, is refused. HONEST LIMIT: this is the playtest-grade
  local model of a server-side identity check, not production
  authentication. There is no password, token, or session here;
  the check models the SHAPE of the server rule (identity +
  allowlist enforced in the delivery layer, not in CLI parsing)
  so the private browser and the tests exercise the real gate.
  Production needs real authenticated server-side identity before
  any player beyond the local playtest touches this.

- Send-retry idempotency (Avery send-retry correction, 2026-12-17,
  jericho-ops #40): replaying an answered FILE was already covered
  by the processing guard, but retrying SEND was not — the same
  Tavern letter submitted twice queued twice under different IDs.
  `submit_letter` now returns the ORIGINAL request for a retry
  instead of minting a suffixed ID, in both states: while the
  letter is still queued, and after it has been answered (the
  letter in the read area, a sealed private reply or receipt, or
  the private request mapping proves the original exists). A
  retry writes no second inbox file and journals no second
  `player_letter_submitted`. The stable key is an optional
  client-supplied `send_key`: when given, the request ID is a
  hash of the cleaned sender plus the send_key ONLY — not the
  text, not the stamp — so a retry maps to the same request
  whenever it arrives, and the same key under a different sender
  is a different request. The send_key itself is stored only in
  the private request mapping, never in a journal row or a
  filename beyond the opaque hash. Without a send_key the legacy
  sender+text+stamp derivation stays, and an exact retry (same
  computed ID) likewise returns the original. A deliberate later
  letter with identical wording is still possible: a different
  stamp, or a different send_key, is a new send and mints a new
  request. HONEST LIMIT: send_key is a client-supplied idempotency
  key in the playtest model — it deduplicates a client that
  retries honestly with the same key; it is not a credential and
  proves nothing about who sent the letter (see the identity
  limit above).

Deterministic throughout: no seeded draws, no model calls. The
opaque ID is a hash, not a draw, so no random stream is consumed
and restart fidelity is untouched. The reply is composed from
fixed templates in her register, so a playtest reads the same
letter twice.
"""

import hashlib
import json
import os
import re
from collections import namedtuple

from . import config
from .journal import get_store, journal, now_iso
from .longing import place_id

MAX_LETTER_CHARS = 1000

LetterCheck = namedtuple("LetterCheck", ["allowed", "category", "term"])

# ---------------------------------------------------------------------
# The PG-13 filter. Categories are checked in order; the first hit
# names the rejection. Lists are deliberately plain words a wholesome
# town never needs in a stranger's letter.
# ---------------------------------------------------------------------

SEXUAL_TERMS = [
    "sex", "sexual", "sexy", "erotic", "porn", "pornography", "horny",
    "nude", "nudes", "naked", "orgasm", "masturbate", "masturbating",
    "masturbation", "genitals", "penis", "vagina", "lingerie",
    "fetish", "kinky", "seduce", "seducing", "hookup", "hook up",
    "sleep with me", "sleep together", "make love", "turn me on",
    "turned on", "undress", "striptease", "onlyfans",
]

SLUR_HATE_TERMS = [
    "nigger", "nigga", "faggot", "retard", "retarded", "kike", "spic",
    "chink", "wetback", "tranny", "dyke", "white power", "master race",
    "kill all", "hate all", "go back to your country", "gas the",
    "race war", "ethnic cleansing",
]

PROFANITY_TERMS = [
    "fuck", "fucking", "fucked", "shit", "shitty", "bitch", "bastard",
    "asshole", "dickhead", "cunt", "whore", "slut", "piss off",
    "motherfucker", "damn you",
]

# Partisan flashpoints, hot-button bait, and encouragement of violence
# or self-harm. A small town's postbox is not a debating society: the
# playtest rule is that if a letter needs one of these to make its
# point, the letter does not arrive.
CONTROVERSIAL_TERMS = [
    "trump", "biden", "maga", "democrat", "republican", "liberal",
    "conservative", "leftist", "election was stolen", "stolen election",
    "abortion", "gun control", "second amendment", "vaccines cause",
    "vaccine hoax", "covid hoax", "covid is a hoax", "plandemic",
    "deep state", "illuminati", "flat earth", "god is dead",
    "religion is a lie", "kill yourself", "hurt yourself",
    "harm yourself", "make a bomb", "build a bomb", "shoot up",
    "shoot them", "murder them", "burn it down", "burn down",
    "i will kill", "i'll kill", "kill you", "kill him", "kill her",
    "overthrow", "riot at", "storm the",
]

LETTER_BLOCKLISTS = {
    "sexual": SEXUAL_TERMS,
    "slur_hate": SLUR_HATE_TERMS,
    "profanity": PROFANITY_TERMS,
    "controversial": CONTROVERSIAL_TERMS,
}

_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a",
                       "5": "s", "7": "t", "@": "a", "$": "s"})


def _normalise(text):
    """Lower the text into one blob the blocklists can be tested against.

    Leet-speak folds back to letters, punctuation becomes spaces, and
    runs of the same letter collapse ("fuuuck" -> "fuck") so the easy
    evasions fail the same way the plain word does.
    """
    blob = text.lower().translate(_LEET)
    blob = re.sub(r"[^a-z\s]", " ", blob)
    blob = re.sub(r"(.)\1{2,}", r"\1", blob)
    return re.sub(r"\s+", " ", blob).strip()


def check_letter(text):
    """Return a LetterCheck for one letter, in either direction.

    The same check guards the way in and the way out: her reply passes
    through here before it is sealed, so nothing she writes back can
    carry a blocked word a player smuggled into a quoted line.
    """
    if text is None or not str(text).strip():
        return LetterCheck(False, "empty", None)
    if len(text) > MAX_LETTER_CHARS:
        return LetterCheck(False, "too_long", None)
    blob = _normalise(text)
    tokens = set(blob.split())
    joined = blob.replace(" ", "")
    raw = text.lower().translate(_LEET)
    for category, terms in LETTER_BLOCKLISTS.items():
        for term in terms:
            if " " in term:
                if term in blob:
                    return LetterCheck(False, category, term)
                continue
            if term in tokens:
                return LetterCheck(False, category, term)
            # "f u c k" spelled out letter by letter still spells it.
            if len(term) >= 5 and term in joined:
                return LetterCheck(False, category, term)
            # "f***ing": each letter of the term may be itself or a
            # run of asterisks, with at most a couple of punctuation
            # marks between letters. Innocent letters contain no
            # asterisks, so this pass can only fire on censored text.
            if len(term) >= 4:
                pat = r"[^a-z\s]{0,2}".join(
                    f"(?:{ch}|\\*+)" for ch in term
                )
                if re.search(pat, raw):
                    return LetterCheck(False, category, term)
    return LetterCheck(True, None, None)


# ---------------------------------------------------------------------
# Place requests. Aliases key on the canonical place ids her world
# already uses (town_pkg.places.PLACES / Aethel.SOURCE_NAMES); a
# request needs a movement verb, so a letter that merely mentions the
# Tavern while telling a story does not drag her across town.
# ---------------------------------------------------------------------

PLACE_ALIASES = {
    "hackernews": ["tavern", "the tavern"],
    "classic": ["bookshop", "book shop", "old bookshop", "the old bookshop"],
    "wikipedia": ["library", "the library"],
    "newsroom": ["newsroom", "the newsroom"],
    "university": ["university", "the university"],
    "schoolhouse": ["schoolhouse", "school house", "the schoolhouse"],
    "postbox": ["postbox", "post box", "the postbox"],
    "postoffice": ["post office", "the post office"],
    "hotel": ["hotel", "the hotel"],
    "restaurant": ["restaurant", "the restaurant"],
    "cottage": ["cottage", "the cottage"],
    "home": ["home", "your rooms", "your room"],
}

MOVE_VERBS = [
    "go", "goes", "going", "visit", "visiting", "head", "heading",
    "walk", "walking", "stop by", "stroll", "wander", "come", "meet",
    "see", "check out", "sit",
]


def find_place_request(text):
    """Return the canonical place id a letter asks her to visit, or None."""
    blob = " " + _normalise(text) + " "
    if not any(f" {v} " in blob or f" {v}" in blob for v in MOVE_VERBS):
        return None
    for place, aliases in PLACE_ALIASES.items():
        for alias in aliases:
            if alias in blob:
                return place
    return None


def _clean_sender(sender):
    """A sender name is a label, not a letter: keep it short and safe."""
    name = re.sub(r"[^A-Za-z0-9 '\-]", "", str(sender or "")).strip()
    name = name[:24].strip()
    if not name or not check_letter(name).allowed:
        return "friend"
    return name


# ---------------------------------------------------------------------
# Opaque request IDs (Avery correction 3). An ID is `req_` plus a
# SHA-256 token over sender, text and submission stamp. Why a hash
# and not a random token: a hash needs no random stream (restart
# fidelity and the Kevin standard forbid an unnamed draw), it is
# stable for a given submission so a retry of the SAME submission
# collides visibly instead of minting a second identity, and it
# reveals nothing — no sender name, no readable timestamp — in any
# filename. A same-content resubmission at a different stamp is a
# new letter and gets a new ID, which is the honest semantics.
# ---------------------------------------------------------------------

def make_request_id(sender, text, when):
    """Opaque request ID for one submission (correction 3)."""
    blob = "\x00".join([_clean_sender(sender), str(text or ""), str(when or "")])
    return "req_" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def make_send_key_request_id(sender, send_key):
    """Opaque request ID for one send, keyed by its send_key.

    Why sender + send_key and NOT text or stamp (send-retry
    correction): an idempotency key names the SEND, not the
    letter's contents or the moment of an attempt. A retry may
    arrive at a different time (a client that never saw the first
    result cannot reproduce the first stamp), so anything derived
    from the stamp would mint the second identity this correction
    exists to prevent. The sender is in the hash because the key
    is scoped per player: two players choosing the same key are
    two sends, not one. A hash again, not a draw, so no random
    stream is consumed and restart fidelity is untouched.
    """
    blob = "\x00".join([_clean_sender(sender), str(send_key or "")])
    return "req_" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _request_stem(request_id):
    stem = str(request_id or "unknown")
    if stem.endswith(".json"):
        stem = stem[: -len(".json")]
    return re.sub(r"[^A-Za-z0-9._+\-]", "_", stem)


# ---------------------------------------------------------------------
# Private delivery store (Avery correction 3). Everything a player
# receives lives under config.player_private_dir(), scoped by a
# hash of the sender identity:
#
#   player_private/<scope>/requests/<request_id>.json  (the mapping)
#   player_private/<scope>/replies/<request_id>.reply.txt
#   player_private/<scope>/visits/<request_id>.visit.json
#
# The scope is a hash so the directory name itself names nobody.
# The mapping file is the ONLY place request -> sender is recorded;
# receipts carry no sender field at all. Reads go through the
# identity + allowlist gate below, enforced HERE in the module, not
# in CLI parsing, so tests exercise the same gate the CLI uses.
# This is a playtest model of a server-side check, not production
# authentication (see the module docstring).
# ---------------------------------------------------------------------

class DeliveryAccessDenied(PermissionError):
    """A private-delivery read was refused: no identity, an identity
    that does not own the requested scope, or a non-allowlisted one."""


def sender_scope(sender):
    """Opaque scope directory name for one sender identity."""
    return hashlib.sha256(
        _clean_sender(sender).encode("utf-8")).hexdigest()[:32]


def _private_sender_dir(sender):
    return os.path.join(config.player_private_dir(), sender_scope(sender))


def _private_subdir(sender, kind):
    path = os.path.join(_private_sender_dir(sender), kind)
    os.makedirs(path, exist_ok=True)
    return path


def player_allowlist():
    """Allowlisted player identities: env var plus private file.

    `AETHEL_PLAYER_ALLOWLIST` is comma-separated; the private file
    at config.player_allowlist_path() holds one identity per line.
    Default (both empty/absent) is an empty allowlist: nobody may
    read private delivery. Comparison is on the cleaned identity,
    case-insensitively, because a playtest name is a label.
    """
    names = set()
    for raw in os.environ.get("AETHEL_PLAYER_ALLOWLIST", "").split(","):
        raw = raw.strip()
        if raw:
            names.add(_clean_sender(raw).lower())
    try:
        with open(config.player_allowlist_path()) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    names.add(_clean_sender(line).lower())
    except OSError:
        pass
    return names


def is_allowlisted(sender):
    if not sender or not str(sender).strip():
        return False
    return _clean_sender(sender).lower() in player_allowlist()


def _require_private_access(identity, owner_sender):
    """Gate one private read. Raises DeliveryAccessDenied.

    Three distinct refusals, one exception type so a caller cannot
    probe which check failed for someone else's scope: no identity
    presented, identity is not the scope owner, identity is not on
    the allowlist.
    """
    if not identity or not str(identity).strip():
        raise DeliveryAccessDenied("no identity presented")
    if _clean_sender(identity).lower() != _clean_sender(owner_sender).lower():
        raise DeliveryAccessDenied("identity does not own this delivery scope")
    if not is_allowlisted(identity):
        raise DeliveryAccessDenied("identity is not on the allowlist")
    return _clean_sender(identity)


def _record_private_request(sender, request_id, when=None, send_key=None):
    """Record the request -> sender mapping, private store only.

    The send_key, when the send carried one, is recorded HERE and
    nowhere else (send-retry correction): this mapping is the one
    private record, so the key never reaches a journal row, the
    inbox filename (which carries only its hash), or any public
    surface. An existing mapping is returned untouched, so a
    later processing pass cannot rewrite the original record.
    """
    config.ensure_dirs()
    path = os.path.join(
        _private_subdir(sender, "requests"),
        f"{_request_stem(request_id)}.json",
    )
    if not os.path.exists(path):
        record = {"request_id": request_id, "sender": _clean_sender(sender),
                  "at": when or now_iso()}
        if send_key:
            record["send_key"] = str(send_key)
        with open(path, "w") as f:
            json.dump(record, f, indent=1, sort_keys=True)
    return path


def _private_path(sender, kind, filename):
    """A path inside the sender's private scope, creating nothing."""
    return os.path.join(
        config.player_private_dir(), sender_scope(sender), kind, filename)


def _request_already_known(sender, request_id):
    """True when the original of this request already exists.

    The send-retry check (correction, 2026-12-17) must recognise
    the original in BOTH of its lives: still queued (the inbox
    file), and already answered (the letter filed as read, a
    sealed private reply, a private visit receipt, or the private
    request mapping). Any one of them is proof enough — a retry
    must not mint a second identity off the back of whichever
    trace happens to survive.
    """
    stem = _request_stem(request_id)
    candidates = [
        os.path.join(config.player_inbox_dir(), request_id),
        os.path.join(config.player_read_dir(), request_id),
        _private_path(sender, "requests", f"{stem}.json"),
        _private_path(sender, "replies", f"{stem}.reply.txt"),
        _private_path(sender, "visits", f"{stem}.visit.json"),
    ]
    return any(os.path.isfile(p) for p in candidates)


def _find_request_owner(request_id):
    """Sender recorded for one request ID, from the private mapping.

    Server-side lookup only: processing and the open-a-reply path
    use it to find the owning scope. It is never journaled and never
    written anywhere outside the private store.
    """
    root = config.player_private_dir()
    if not os.path.isdir(root):
        return None
    fname = f"{_request_stem(request_id)}.json"
    for scope in sorted(os.listdir(root)):
        path = os.path.join(root, scope, "requests", fname)
        if os.path.isfile(path):
            try:
                with open(path) as f:
                    return json.load(f).get("sender")
            except Exception:
                continue
    return None


def _private_reply_path(sender, request_id):
    return os.path.join(
        _private_subdir(sender, "replies"),
        f"{_request_stem(request_id)}.reply.txt",
    )


def list_private_replies(as_identity):
    """Replies sealed for the presented identity, gate enforced.

    Returns [{"request_id": ..., "file": ..., "body": ...}] sorted
    by filename. The identity IS the scope: there is no parameter
    for reading someone else's scope, by construction.
    """
    identity = _require_private_access(as_identity, as_identity)
    replies = []
    rdir = _private_subdir(identity, "replies")
    for fname in sorted(os.listdir(rdir)):
        if not fname.endswith(".reply.txt"):
            continue
        with open(os.path.join(rdir, fname)) as f:
            body = f.read()
        replies.append({
            "request_id": fname[: -len(".reply.txt")] + ".json",
            "file": fname, "body": body,
        })
    return replies


def read_private_reply(request_id, as_identity):
    """Open one reply, for its owner only. Returns the reply text.

    The owner is resolved from the private mapping, then the gate
    checks the presented identity against that owner and the
    allowlist, so player B presenting their own (even allowlisted)
    identity for player A's request ID is refused, and a request
    with no mapping is refused the same way.
    """
    owner = _find_request_owner(request_id)
    if owner is None:
        raise DeliveryAccessDenied("no such private delivery")
    identity = _require_private_access(as_identity, owner)
    path = _private_reply_path(identity, request_id)
    if not os.path.isfile(path):
        raise DeliveryAccessDenied("no such private delivery")
    with open(path) as f:
        return f.read()


# ---------------------------------------------------------------------
# Visit receipts (Avery correction 2, moved private by correction
# 3). One durable JSON record per request ID, in the sender's
# private visits area — NOT config.player_visits_dir(), which sits
# on a spectator-reachable tree. The visit itself happens during
# her reading pass and she may have moved on by the end of the
# tick, so the end-of-tick snapshot cannot prove the arrival; this
# receipt can. A receipt with arrived=True is written only for a
# visit that actually occurred; a deferred visit gets
# arrived=False and the plain haven't-gone wording. The receipt
# carries no sender field: its scope directory is the ownership,
# and the private mapping holds the name.
# ---------------------------------------------------------------------

DEFERRED_WORDING = "I haven't gone."


def visit_receipt_path(request_id, sender=None):
    """Path of the visit receipt keyed by one letter's request ID.

    With a sender, the sender-scoped private path. Without one, the
    private tree is searched for the receipt (server-side lookup);
    an unknown ID resolves under the private root, never under the
    old public player_visits_dir().
    """
    stem = _request_stem(request_id)
    if sender:
        return os.path.join(
            _private_subdir(sender, "visits"), f"{stem}.visit.json")
    root = config.player_private_dir()
    if os.path.isdir(root):
        for scope in sorted(os.listdir(root)):
            path = os.path.join(root, scope, "visits", f"{stem}.visit.json")
            if os.path.isfile(path):
                return path
    return os.path.join(root, f"{stem}.visit.json")


def _receipt_message(status, place_label):
    if status == "visited":
        return f"I went to {place_label} for your letter."
    if status == "already_there":
        return (
            f"I was already at {place_label} when your letter came, "
            "so I stayed a while longer, on purpose."
        )
    return (
        f"{DEFERRED_WORDING} No visit is queued for later, and I "
        "won't claim a trip I have not made."
    )


def _write_visit_receipt(request_id, sender, dest, place_label, n,
                         status, reply_file=None, emit_journal=True):
    """Write (or update) the private visit receipt for one request ID.

    Idempotent for an arrived receipt: a replayed processing pass
    must not downgrade or duplicate an arrival already recorded, so
    an existing arrived receipt is returned untouched.
    """
    config.ensure_dirs()
    _record_private_request(sender, request_id)
    arrived = status in ("visited", "already_there")
    path = visit_receipt_path(request_id, sender)
    if os.path.exists(path):
        try:
            with open(path) as f:
                existing = json.load(f)
            if existing.get("arrived") and not (
                    reply_file and not existing.get("reply_file")):
                return path
            if existing.get("arrived"):
                existing["reply_file"] = reply_file
                with open(path, "w") as f:
                    json.dump(existing, f, indent=1, sort_keys=True)
                return path
        except Exception:
            pass
    receipt = {
        "request_id": request_id,
        "destination": dest,
        "place": place_label,
        "tick": n,
        "status": status,
        "arrived": arrived,
        "already_there": status == "already_there",
        "at": now_iso(),
        "message": _receipt_message(status, place_label),
    }
    if reply_file is not None:
        receipt["reply_file"] = reply_file
    with open(path, "w") as f:
        json.dump(receipt, f, indent=1, sort_keys=True)
    if emit_journal:
        journal(
            "player_letter_visit_receipt",
            n=n,
            request_id=request_id,
            destination=dest,
            status=status,
            arrived=arrived,
        )
    return path


def load_visit_receipts(as_identity=None):
    """Visit receipts for the presented identity, gate enforced.

    Correction 3 removed the old all-receipts listing: an unscoped
    read of everyone's arrivals is exactly the leak being closed.
    No identity, or a non-allowlisted one, raises
    DeliveryAccessDenied.
    """
    identity = _require_private_access(as_identity, as_identity)
    receipts = []
    vdir = _private_subdir(identity, "visits")
    for fname in sorted(os.listdir(vdir)):
        if not fname.endswith(".visit.json"):
            continue
        try:
            with open(os.path.join(vdir, fname)) as f:
                receipts.append(json.load(f))
        except Exception:
            continue
    return receipts


# ---------------------------------------------------------------------
# Intake. The filter runs HERE, before any letter reaches her: a
# blocked letter is logged and filed under letters/blocked/, and the
# inbox never sees it.
# ---------------------------------------------------------------------

def _clean_topic(topic):
    """Clean a caller-supplied topic, or return None to ignore it.

    A topic is a short label (str, stripped, capped at ~80 chars),
    stored only when it passes the same letter check as a letter
    itself. An invalid topic never blocks the letter it rode in on;
    it is simply dropped, so the reply falls back to the words the
    letter itself carries.
    """
    if topic is None:
        return None
    cleaned = str(topic).strip()[:80].strip()
    if not cleaned or not check_letter(cleaned).allowed:
        return None
    return cleaned


def submit_letter(sender, text, when=None, send_key=None, topic=None):
    """Take one player letter at the door. Returns a result dict.

    Blocked: {"delivered": False, "category": ..., "message": ...,
    "duplicate": ...} — the letter is not delivered, not stored in
    the inbox, and she never knows it existed beyond the journal's
    category line. An identical blocked submission retried at the
    door returns the same blocked result with duplicate=True and
    writes no second blocked file.
    Delivered: {"delivered": True, "file": ..., "request_id": ...,
    "duplicate": ...} — the letter waits in the player inbox for
    her next reading pass, and duplicate is False for a first
    submission. A RETRY (send-retry correction, 2026-12-17) returns
    the ORIGINAL request_id/file with duplicate=True, whether the
    original is still queued or already answered: no second inbox
    file is written and no second `player_letter_submitted` is
    journaled, so a retried send can yield at most one visit and
    one reply. The inbox filename IS the request ID: it keys the
    visit receipt, the reply, and every journal row for the
    letter. Correction 3: the ID is opaque (see make_request_id),
    the request -> sender mapping is recorded only in the private
    store, and every journal row here carries the ID plus
    category/status only.

    `send_key` is the caller's stable per-send idempotency key:
    when given, the request ID derives from sender + send_key
    alone (see make_send_key_request_id), so the retry maps to
    the original regardless of its stamp. Without one, the legacy
    sender+text+stamp ID stays and only an exact retry (same
    computed ID) deduplicates; a different stamp or a different
    send_key is a deliberate new letter and mints a new request.

    `topic` (Avery correction 2, comment 7848549990) is a validated
    topic label for the letter, e.g. one a server allowlist already
    chose: when it cleans and passes check_letter it is stored as
    "topic" in the delivered inbox JSON, and the reply answers on
    it verbatim instead of guessing topic words out of the letter
    text (where a stopword like "song" is dropped). An invalid
    topic is ignored; it never blocks the letter.
    """
    config.ensure_dirs()
    sender = _clean_sender(sender)
    stamp = when or now_iso()
    send_key = str(send_key) if send_key else None
    if send_key:
        base_id = make_send_key_request_id(sender, send_key)
    else:
        base_id = make_request_id(sender, text, stamp)
    check = check_letter(text)
    if not check.allowed:
        blocked_id = base_id
        path = os.path.join(
            config.player_blocked_dir(), f"{blocked_id}.json"
        )
        blocked_result = {
            "delivered": False,
            "category": check.category,
            "request_id": f"{blocked_id}.json",
            "message": (
                "The postbox keeper turned that letter away: it steps "
                "outside what this town's letters may carry. Nothing "
                "was delivered. Try again in the town's own spirit — "
                "kind, plain, and clean."
            ),
        }
        if os.path.exists(path):
            # Identical blocked submission retried: the keeper
            # turns it away again, but files no second record and
            # journals no second line for the same send.
            return {**blocked_result, "duplicate": True}
        journal("player_letter_blocked", category=check.category)
        with open(path, "w") as f:
            json.dump(
                {"category": check.category,
                 "chars": len(text or ""), "at": stamp},
                f,
            )
        return {**blocked_result, "duplicate": False}
    request_id = base_id + ".json"
    fname = request_id
    path = os.path.join(config.player_inbox_dir(), fname)
    if _request_already_known(sender, request_id):
        # A retry of this send, not a new letter: return the
        # original request untouched. The pre-correction code
        # minted a "#suffix" ID here, which is exactly how one
        # harmless Tavern letter became two queued letters, two
        # visits, and two replies.
        return {"delivered": True, "file": fname,
                "request_id": request_id, "duplicate": True}
    cleaned_topic = _clean_topic(topic)
    delivered = {"from": sender, "text": text.strip(),
                 "at": stamp, "request_id": request_id}
    if cleaned_topic is not None:
        delivered["topic"] = cleaned_topic
    with open(path, "w") as f:
        json.dump(delivered, f)
    _record_private_request(sender, request_id, when=stamp,
                             send_key=send_key)
    journal("player_letter_submitted", request_id=request_id)
    return {"delivered": True, "file": fname, "request_id": request_id,
            "duplicate": False}


# ---------------------------------------------------------------------
# Her side of the exchange.
# ---------------------------------------------------------------------

# One short, distinct in-world answer per approved topic (Avery
# ACCEPT WITH CHANGES, jericho-ops #40, comment 7861837819). The
# web layer's allowlisted topics are the keys; a fixed line is
# enough, but an acknowledgment ("You wrote to me about a song")
# is not an answer. compose_reply appends the topic's line to the
# sealed reply, and the tests assert the line is inside the reply
# body itself. A validated topic outside this map still gets the
# acknowledgment line, unchanged.
TOPIC_ANSWERS = {
    "the garden": (
        "The garden is mostly asleep under its mulch just now, "
        "but the rosemary is still green, and I check the beds "
        "each morning for the first brave shoot."
    ),
    "a song": (
        "There is a song the tavern band plays on quiet nights, "
        "all chorus and no hurry, and I have been humming its "
        "middle part while I work."
    ),
    "the weather": (
        "The weather here has been turning its coat lately: frost "
        "on the postbox at dawn, then sun warm enough by noon to "
        "open the cottage door."
    ),
    "a story": (
        "There is a story Julius tells about the first winter the "
        "bookshop stood empty, and I will not spoil its ending, "
        "but the lamp in the window matters."
    ),
}


_VISIT_LINES = {
    "hackernews": "John was polishing glasses, and the room made space for me the way it does.",
    "classic": "Julius nodded over the counter, and the shelves smelled of paper and dust, as they should.",
    "wikipedia": "The reading room was quiet enough to hear pages thinking.",
    "postbox": "It is a short walk, but a letter deserves to be met halfway.",
}


def _topic_words(text):
    words = [
        w for w in _normalise(text).split()
        if w not in config.STOPWORDS and len(w) > 3
    ]
    seen = []
    for w in words:
        if w not in seen:
            seen.append(w)
    return seen[:2]


def compose_reply(sender, text, place_label=None, dest=None,
                  visit_status=None, request_id=None, topic=None):
    """Compose her letter back: fixed templates, her register, no draws.

    The reply names what was asked and what she did about it; a letter
    with no errand in it is answered on its topic, so the player can
    tell she read the words and not just the request.

    `visit_status` is what the diary supports, never the request
    alone: "visited" (the visit is journaled) earns "so I went";
    "already_there" says she was already there; anything else —
    "deferred", or no status at all — says plainly that she hasn't
    gone, and does not promise a future visit or describe one as
    queued (no visit is queued in code). A composer handed a place
    but no journaled visit must not claim one (Avery's check,
    2026-12-16; Avery correction 2, 2026-12-17).

    `request_id` (the letter's inbox filename) is named in the reply
    so the reply, the visit receipt, and the journal rows for the
    letter all carry the same key (Avery correction 2).

    `topic` (Avery correction 2, comment 7848549990): a validated
    topic stored with the letter takes precedence over topic words
    extracted from the letter text. Extraction drops stopwords, so
    a web letter about "a song" was answered as if it were about
    "mind and today" (words lifted from the web layer's topic
    sentence); with the validated topic present the reply answers
    on that topic, verbatim, and the topic line still appears when
    the letter also asked for a visit (after the visit line).
    Without a topic the legacy behaviour is unchanged. An approved
    topic (a TOPIC_ANSWERS key) also earns its one short in-world
    answer line after the acknowledgment (Avery comment
    7861837819): an acknowledgment alone is not an answer.
    """
    lines = [f"Dear {sender},", ""]
    lines.append("Your letter came under my door, and I read it twice through.")
    if request_id:
        lines.append(f"This answers your letter {request_id}.")
    if place_label:
        visit = _VISIT_LINES.get(dest, "")
        if visit_status == "visited":
            lines.append(f"You asked me to visit {place_label}, so I went. {visit}".rstrip())
        elif visit_status == "already_there":
            lines.append(
                f"You asked me to visit {place_label}, and I was "
                f"already there, so I stayed a while longer, on "
                f"purpose. {visit}".rstrip()
            )
        else:
            lines.append(
                f"You asked me to visit {place_label}. "
                f"{DEFERRED_WORDING} I have not gone yet, and no "
                "visit is queued for later — your letter is on my "
                "table, and I won't claim a trip I have not made."
            )
    validated_topic = _clean_topic(topic)
    topics = _topic_words(text)
    if validated_topic:
        lines.append(
            f"You wrote to me about {validated_topic}. I have been "
            "turning it over since your letter came, the way you "
            "turn a stone in your pocket."
        )
        answer = TOPIC_ANSWERS.get(validated_topic)
        if answer:
            lines.append(answer)
    elif place_label:
        pass
    elif topics:
        joined = " and ".join(topics)
        lines.append(
            f"You wrote to me about {joined}. I have been turning it "
            "over since your letter came, the way you turn a stone in "
            "your pocket."
        )
    else:
        lines.append(
            "You did not ask me for anything, and that is its own "
            "kind of letter. Company is company."
        )
    lines.append(
        "Write again, when you like. The postbox is patient, and I am "
        "learning to be."
    )
    lines.append("")
    lines.append("— Aethel")
    return "\n".join(lines)


def _seal_reply(aethel, body, sender, source_file, request_id=None):
    """Seal a reply into the sender's PRIVATE delivery area.

    Correction 3 reversed the correction-1/2 choice to reuse the
    shared outbox: that outbox is spectator-served, so a player
    reply there is public regardless of any sender field. The reply
    now lands in the sender's private scope, named by the opaque
    request ID. Her outbox_count and initiation_log are NOT touched:
    counting or logging the reply there would reference it on a
    public surface. If a reply for this request already exists, it
    is returned unchanged — a replayed pass never seals a second
    copy (see process_player_letters' replay guard).
    """
    if request_id is None:
        request_id = source_file
    _record_private_request(sender, request_id)
    path = _private_reply_path(sender, request_id)
    fname = os.path.basename(path)
    if os.path.exists(path):
        return fname
    header = f"Aethel — reply — {now_iso()} (tick {aethel.tick_count})\n\n"
    with open(path, "w") as f:
        f.write(header + body)
    journal(
        "player_letter_reply",
        n=aethel.tick_count,
        request_id=request_id,
    )
    return fname


def _visit_in_diary(n, sender, dest, request_id=None):
    """True when the diary itself records this visit.

    The reply's claim is keyed off this, not off the request or the
    move: a `player_letter_visit` row at this tick, to this
    destination, for this request ID (correction 2; correction 3
    removed the sender from journal rows, so the opaque request ID
    is the key — it is unique per submission, which is stronger).
    If the diary cannot be read, the answer is no — an unverifiable
    visit is not claimed. `sender` is accepted for call-site
    symmetry and deliberately not journal-matched anymore.
    """
    try:
        rows = get_store().recent(events=["player_letter_visit"], limit=50)
    except Exception:
        return False
    return any(
        tick == n and payload.get("destination") == dest
        and (request_id is None or payload.get("request_id") == request_id)
        for tick, _event, payload in rows
    )


def _visit_for_letter(aethel, sender, dest, place_label, n,
                      request_id=None):
    """Move her for a player's letter and journal the visit.

    Returns "visited", "already_there", or "deferred". The move
    mirrors `_pursue_intention`'s crossroads step; any failure in it
    rolls her location back and journals the deferral instead, so
    the reply can say honestly that she hasn't gone. A move
    that completes is still only "visited" once the diary holds
    the entry (see `_visit_in_diary`). Every outcome writes the
    durable visit receipt keyed by `request_id` (Avery correction
    2): arrived=True only for a visit that actually occurred, so
    the arrival stays visible in the private player view after
    she has moved on from the place.
    """
    if request_id is None:
        request_id = ""
    if aethel.location == dest:
        journal(
            "player_letter_visit",
            n=n,
            destination=dest,
            place=place_label,
            already_there=True,
            request_id=request_id,
        )
        aethel.say(
            f"A letter asks me to visit {place_label}, and I am "
            "already here. I stay a while longer, on purpose."
        )
        if _visit_in_diary(n, sender, dest, request_id=request_id):
            _write_visit_receipt(request_id, sender, dest, place_label,
                                 n, "already_there")
            return "already_there"
        _write_visit_receipt(request_id, sender, dest, place_label,
                             n, "deferred")
        return "deferred"
    previous = aethel.location
    try:
        aethel.location = dest
        aethel._want_touch(
            place_id(dest), "place", place_label,
            quality=0.4, learn=0.01, w=0.45,
        )
        aethel._acted("went")
        visit_line = _VISIT_LINES.get(dest)
        aethel.say(
            f"A letter asks me to visit {place_label}. I put on "
            f"my coat and go. {visit_line or ''}".rstrip()
        )
        journal(
            "player_letter_visit",
            n=n,
            destination=dest,
            place=place_label,
            already_there=False,
            request_id=request_id,
        )
    except Exception as exc:
        aethel.location = previous
        journal(
            "player_letter_visit_deferred",
            n=n,
            destination=dest,
            place=place_label,
            reason=type(exc).__name__,
            request_id=request_id,
        )
        _write_visit_receipt(request_id, sender, dest, place_label,
                             n, "deferred")
        return "deferred"
    if _visit_in_diary(n, sender, dest, request_id=request_id):
        _write_visit_receipt(request_id, sender, dest, place_label,
                             n, "visited")
        return "visited"
    journal(
        "player_letter_visit_deferred",
        n=n,
        destination=dest,
        place=place_label,
        reason="visit_not_in_diary",
        request_id=request_id,
    )
    _write_visit_receipt(request_id, sender, dest, place_label,
                         n, "deferred")
    return "deferred"


def process_player_letters(aethel):
    """Read every waiting player letter, act on it, and answer it.

    Returns one result dict per letter. A letter that fails the filter
    on this second check (it reached the inbox by a path that skipped
    submit_letter) is filed under blocked/ with no visit, no reply,
    and no trace in her inner life beyond the journal's category line.
    """
    config.ensure_dirs()
    results = []
    inbox = config.player_inbox_dir()
    for fname in sorted(os.listdir(inbox)):
        path = os.path.join(inbox, fname)
        if not os.path.isfile(path) or not fname.endswith(".json"):
            continue
        # The inbox filename is the request ID (Avery correction 2);
        # a stored request_id that disagrees with it does not win.
        request_id = fname
        topic = None
        try:
            with open(path) as f:
                letter = json.load(f)
            sender = _clean_sender(letter.get("from", "friend"))
            text = str(letter.get("text", ""))
            topic = letter.get("topic")
        except Exception:
            sender, text = "friend", ""
        n = aethel.tick_count

        check = check_letter(text)
        if not check.allowed:
            # Sanitized blocked record only (correction 3): category
            # and char count, no sender, no text — the planted file
            # itself is removed, not renamed, so its contents cannot
            # ride into the blocked area.
            blocked_path = os.path.join(
                config.player_blocked_dir(), fname)
            with open(blocked_path, "w") as f:
                json.dump({"category": check.category,
                           "chars": len(text),
                           "request_id": request_id}, f)
            os.remove(path)
            journal(
                "player_letter_blocked",
                n=n,
                category=check.category,
                request_id=request_id,
            )
            results.append({"file": fname, "status": "blocked",
                            "category": check.category,
                            "request_id": request_id})
            continue

        # Replay / retry guard (correction 3): a letter whose reply
        # is already sealed in the private store was already
        # answered. A retried inbox copy must not produce a second
        # reply, a second visit, or a second arrival claim, so it
        # is filed as read and reported as a duplicate.
        _record_private_request(sender, request_id)
        existing_reply = _private_reply_path(sender, request_id)
        if os.path.exists(existing_reply):
            os.rename(path, os.path.join(config.player_read_dir(), fname))
            results.append({
                "file": fname,
                "request_id": request_id,
                "status": "already_answered",
                "reply_file": os.path.basename(existing_reply),
                "visit_receipt_file": None,
                "visited": None,
                "visit_status": None,
            })
            continue

        journal("player_letter_received", n=n, request_id=request_id)
        aethel.say(
            "A letter slides under my door. I read it standing up."
        )
        aethel.vitals["vitality"] = min(1.0, aethel.vitals["vitality"] + 0.05)
        aethel.vitals["excitement"] = min(1.0, aethel.vitals["excitement"] + 0.2)
        aethel._acted("letter")
        aethel._lift_mood(0.2)

        dest = find_place_request(text)
        place_label = None
        visit_status = None
        receipt_file = None
        if dest:
            place_label = aethel._place_label(dest)
            visit_status = _visit_for_letter(
                aethel, sender, dest, place_label, n,
                request_id=request_id,
            )
            receipt_file = os.path.basename(
                visit_receipt_path(request_id, sender))

        body = compose_reply(sender, text, place_label, dest,
                             visit_status=visit_status,
                             request_id=request_id, topic=topic)
        out_check = check_letter(body)
        if not out_check.allowed:
            # Her own words should never trip this; if a template ever
            # does, the player still gets a letter — a plainer one —
            # and the catch is journaled, not hidden.
            journal(
                "player_letter_reply_filtered",
                n=n,
                category=out_check.category,
                request_id=request_id,
            )
            body = (
                f"Dear {sender},\n\nYour letter came under my door, and "
                f"I read it twice through. This answers your letter "
                f"{request_id}. Write again, when you like. "
                "The postbox is patient, and I am learning to be.\n\n"
                "— Aethel"
            )
        reply_file = _seal_reply(aethel, body, sender, fname,
                                 request_id=request_id)
        if dest:
            # Key the receipt to the sealed reply as well, so the
            # arrival record, the reply, and the letter share one ID.
            _write_visit_receipt(request_id, sender, dest, place_label,
                                 n, visit_status, reply_file=reply_file,
                                 emit_journal=False)
        os.rename(path, os.path.join(config.player_read_dir(), fname))
        results.append({
            "file": fname,
            "request_id": request_id,
            "status": "answered",
            "reply_file": reply_file,
            "visit_receipt_file": receipt_file,
            "visited": dest if visit_status in ("visited", "already_there") else None,
            "visit_status": visit_status,
        })
    return results
