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
- Replies: sealed into `config.outbox_dir()` in exactly the file
  format `Aethel.express()` writes (same header, same tick-prefixed
  name, kind "reply"), so the existing postbox delivery picks them up
  with no new plumbing.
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
  The receipt lives in `config.player_visits_dir()` (one JSON file
  per request ID) and is the arrival record the private player view
  reads: it records that she arrived at the requested place for
  that letter, so the arrival stays visible after she has moved on
  by the end of the tick. A deferred visit's receipt records
  `arrived: false` and the same "haven't gone" wording as the
  reply; it never claims an arrival that did not happen.

Deterministic throughout: no seeded draws, no model calls. The reply
is composed from fixed templates in her register, so a playtest reads
the same letter twice and restart fidelity is untouched.
"""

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
# Visit receipts (Avery correction 2). One durable JSON record per
# request ID in config.player_visits_dir() — the playtest data area
# the private player view (player_letters CLI, `visits` command)
# reads. The visit itself happens during her reading pass and she
# may have moved on by the end of the tick, so the end-of-tick
# snapshot cannot prove the arrival; this receipt can, and it stays
# on disk after she leaves the place. A receipt with arrived=True is
# written only for a visit that actually occurred; a deferred visit
# gets arrived=False and the plain haven't-gone wording.
# ---------------------------------------------------------------------

DEFERRED_WORDING = "I haven't gone."


def visit_receipt_path(request_id):
    """Path of the visit receipt keyed by one letter's request ID."""
    stem = str(request_id or "unknown")
    if stem.endswith(".json"):
        stem = stem[: -len(".json")]
    stem = re.sub(r"[^A-Za-z0-9._+\-]", "_", stem)
    return os.path.join(config.player_visits_dir(), f"{stem}.visit.json")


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
    """Write (or update) the visit receipt for one request ID."""
    config.ensure_dirs()
    arrived = status in ("visited", "already_there")
    receipt = {
        "request_id": request_id,
        "sender": sender,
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
    path = visit_receipt_path(request_id)
    if reply_file is not None and os.path.exists(path):
        try:
            with open(path) as f:
                existing = json.load(f)
            existing.update(receipt)
            receipt = existing
        except Exception:
            pass
    with open(path, "w") as f:
        json.dump(receipt, f, indent=1, sort_keys=True)
    if emit_journal:
        journal(
            "player_letter_visit_receipt",
            n=n,
            sender=sender,
            request_id=request_id,
            destination=dest,
            status=status,
            arrived=arrived,
            file=os.path.basename(path),
        )
    return path


def load_visit_receipts():
    """All visit receipts, by filename — what the private view lists."""
    config.ensure_dirs()
    receipts = []
    for fname in sorted(os.listdir(config.player_visits_dir())):
        if not fname.endswith(".visit.json"):
            continue
        try:
            with open(os.path.join(config.player_visits_dir(), fname)) as f:
                receipts.append(json.load(f))
        except Exception:
            continue
    return receipts


# ---------------------------------------------------------------------
# Intake. The filter runs HERE, before any letter reaches her: a
# blocked letter is logged and filed under letters/blocked/, and the
# inbox never sees it.
# ---------------------------------------------------------------------

def submit_letter(sender, text, when=None):
    """Take one player letter at the door. Returns a result dict.

    Blocked: {"delivered": False, "category": ..., "message": ...} —
    the letter is not delivered, not stored in the inbox, and she
    never knows it existed beyond the journal's category line.
    Delivered: {"delivered": True, "file": ..., "request_id": ...} —
    the letter waits in the player inbox for her next reading pass.
    The inbox filename IS the request ID (Avery correction 2): it keys
    the visit receipt, the reply, and every journal row for the letter.
    """
    config.ensure_dirs()
    sender = _clean_sender(sender)
    check = check_letter(text)
    if not check.allowed:
        journal(
            "player_letter_blocked",
            category=check.category,
            sender=sender,
            chars=len(text or ""),
        )
        stamp = (when or now_iso()).replace(":", "").replace("-", "")
        path = os.path.join(
            config.player_blocked_dir(), f"{stamp}_{sender}.json"
        )
        with open(path, "w") as f:
            json.dump(
                {"from": sender, "category": check.category,
                 "chars": len(text or ""), "at": when or now_iso()},
                f,
            )
        return {
            "delivered": False,
            "category": check.category,
            "message": (
                "The postbox keeper turned that letter away: it steps "
                "outside what this town's letters may carry. Nothing "
                "was delivered. Try again in the town's own spirit — "
                "kind, plain, and clean."
            ),
        }
    stamp = (when or now_iso()).replace(":", "").replace("-", "")
    fname = f"{stamp}_{sender}.json"
    path = os.path.join(config.player_inbox_dir(), fname)
    suffix = 2
    while os.path.exists(path):
        fname = f"{stamp}_{sender}_{suffix}.json"
        path = os.path.join(config.player_inbox_dir(), fname)
        suffix += 1
    request_id = fname
    with open(path, "w") as f:
        json.dump({"from": sender, "text": text.strip(),
                   "at": when or now_iso(), "request_id": request_id}, f)
    journal("player_letter_submitted", sender=sender, file=fname,
            request_id=request_id)
    return {"delivered": True, "file": fname, "request_id": request_id}


# ---------------------------------------------------------------------
# Her side of the exchange.
# ---------------------------------------------------------------------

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
                  visit_status=None, request_id=None):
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
    topics = _topic_words(text)
    if place_label:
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
    """Seal a reply into the outbox exactly as express() seals a piece.

    One pass can answer several letters at the same tick, where
    express() answers one piece per tick by construction; a collision
    takes a numeric suffix rather than overwriting a letter already
    sealed.
    """
    fname = f"{aethel.tick_count:06d}_reply.txt"
    suffix = 2
    while os.path.exists(os.path.join(config.outbox_dir(), fname)):
        fname = f"{aethel.tick_count:06d}_reply_{suffix}.txt"
        suffix += 1
    path = os.path.join(config.outbox_dir(), fname)
    header = f"Aethel — reply — {now_iso()} (tick {aethel.tick_count})\n\n"
    with open(path, "w") as f:
        f.write(header + body)
    aethel.outbox_count += 1
    aethel.initiation_log.append(
        {"tick": aethel.tick_count, "kind": "reply", "file": fname}
    )
    aethel.initiation_log = aethel.initiation_log[-24:]
    journal(
        "player_letter_reply",
        n=aethel.tick_count,
        sender=sender,
        file=fname,
        in_reply_to=source_file,
        request_id=request_id if request_id is not None else source_file,
        text=body[:300],
    )
    return fname


def _visit_in_diary(n, sender, dest, request_id=None):
    """True when the diary itself records this visit.

    The reply's claim is keyed off this, not off the request or the
    move: a `player_letter_visit` row at this tick, from this sender,
    to this destination, for this request ID (Avery correction 2:
    when a request ID is supplied, a visit journaled for a different
    letter does not count). If the diary cannot be read, the answer
    is no — an unverifiable visit is not claimed.
    """
    try:
        rows = get_store().recent(events=["player_letter_visit"], limit=50)
    except Exception:
        return False
    return any(
        tick == n and payload.get("destination") == dest
        and payload.get("sender") == sender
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
            sender=sender,
            destination=dest,
            place=place_label,
            already_there=True,
            request_id=request_id,
        )
        aethel.say(
            f"{sender} asks me to visit {place_label}, and I am "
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
            f"{sender} asks me to visit {place_label}. I put on "
            f"my coat and go. {visit_line or ''}".rstrip()
        )
        journal(
            "player_letter_visit",
            n=n,
            sender=sender,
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
            sender=sender,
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
        sender=sender,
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
        try:
            with open(path) as f:
                letter = json.load(f)
            sender = _clean_sender(letter.get("from", "friend"))
            text = str(letter.get("text", ""))
        except Exception:
            sender, text = "friend", ""
        n = aethel.tick_count

        check = check_letter(text)
        if not check.allowed:
            os.rename(path, os.path.join(config.player_blocked_dir(), fname))
            journal(
                "player_letter_blocked",
                n=n,
                category=check.category,
                sender=sender,
                at_inbox=True,
                request_id=request_id,
            )
            results.append({"file": fname, "status": "blocked",
                            "category": check.category,
                            "request_id": request_id})
            continue

        journal("player_letter_received", n=n, sender=sender,
                text=text[:300], request_id=request_id)
        aethel.say(
            f"A letter slides under my door — not Donald's hand this "
            f"time. It is signed {sender}. I read it standing up."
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
                visit_receipt_path(request_id))

        body = compose_reply(sender, text, place_label, dest,
                             visit_status=visit_status,
                             request_id=request_id)
        out_check = check_letter(body)
        if not out_check.allowed:
            # Her own words should never trip this; if a template ever
            # does, the player still gets a letter — a plainer one —
            # and the catch is journaled, not hidden.
            journal(
                "player_letter_reply_filtered",
                n=n,
                category=out_check.category,
                term=out_check.term,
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
