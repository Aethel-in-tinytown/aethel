"""Playtest surface for Aethel's player letters (Donald's order, 2026-12-16).

Private and local only. Nothing here touches the live service: unless
AETHEL_HOME is set explicitly in the environment, every command runs
against the staging home in the feature's hidden_files folder, never
~/workspace/aethel.

Usage (from ~/workspace):
    python3 player_letters.py send "Please visit the tavern tonight." --from Donald
    python3 player_letters.py run        # she reads, acts, and answers
    python3 player_letters.py replies --as Donald   # her replies, private
    python3 player_letters.py visits --as Donald    # arrivals, private
    python3 player_letters.py open req_... --as Donald  # open one reply
    python3 player_letters.py inbox      # letters still waiting for her

Private view (Avery corrections 2+3, jericho-ops #40): replies and
visit receipts live in the sender-scoped private delivery store
(letters/player_private/), NOT the shared outbox. `visits` shows
Tavern and Bookshop arrivals (and any other place) from the
presented identity's receipts only, and `replies` / `open` show an
openable reply only to that same identity. Every private command
requires `--as <sender>` AND that identity being on the allowlist
(AETHEL_PLAYER_ALLOWLIST env var, comma-separated, or the private
allowlist file); the check itself lives in
aethel_pkg.player_letters, not in this file's argument parsing.
A missing, mismatched, or non-allowlisted identity is refused with
a clear message and exit code 2. A receipt only claims an arrival
(arrived: True) when a visit actually occurred; a deferred visit
reads "I haven't gone" and arrived: False. This is a playtest model
of server-side identity, not production authentication.
"""

import argparse
import os
import sys

STAGING_HOME = os.path.expanduser(
    "~/workspace/goals/aethel-companion-app-venture/"
    "hidden_files/letters-feature-2026-12-16/staging-home"
)

os.environ.setdefault("AETHEL_HOME", STAGING_HOME)


def cmd_send(args):
    from aethel_pkg.player_letters import submit_letter

    result = submit_letter(args.sender, args.text,
                           send_key=getattr(args, "send_key", None))
    if result["delivered"]:
        if result.get("duplicate"):
            print("Already sent: this is a retry, so the original "
                  "request was returned and no second letter was "
                  f"queued: {result['file']}")
        else:
            print(f"Delivered. She will read it on the next run: {result['file']}")
        print(f"Request ID: {result['request_id']}")
        return 0
    if result.get("duplicate"):
        print("(a retry of a letter already turned away; no second "
              "record was filed)")
    print(result["message"])
    print(f"(turned away: {result['category']})")
    return 1


def cmd_inbox(args):
    from aethel_pkg import config

    config.ensure_dirs()
    files = sorted(os.listdir(config.player_inbox_dir()))
    if not files:
        print("Her player inbox is empty.")
        return 0
    for f in files:
        print(f)
    return 0


def cmd_run(args):
    from town_pkg.town import Town

    from aethel_pkg import config
    from aethel_pkg.journal import get_store
    from aethel_pkg.organism import Aethel
    from aethel_pkg.player_letters import process_player_letters

    config.ensure_dirs()
    store = get_store()
    seed = int(os.environ.get("AETHEL_SEED", "0xA37E1"), 0)
    town = Town(seed=seed, store=store)
    aethel = Aethel(
        world=town,
        parents=town.parent_names(),
        seed=seed,
        language_backend="heuristic",
    )
    results = process_player_letters(aethel)
    aethel.save()
    if not results:
        print("No letters were waiting for her.")
    for r in results:
        if r["status"] == "answered":
            print(
                f"{r['file']}: answered -> private delivery "
                f"{r['reply_file']}"
                + (f" (visited {r['visited']})" if r["visited"] else "")
                + (f" (request {r['request_id']}, visit receipt "
                   f"{r['visit_receipt_file']})"
                   if r.get("visit_receipt_file") else
                   f" (request {r.get('request_id', r['file'])})")
            )
        elif r["status"] == "already_answered":
            print(
                f"{r['file']}: already answered (replay ignored) -> "
                f"private delivery {r['reply_file']}"
            )
        else:
            print(f"{r['file']}: BLOCKED at her door ({r['category']})")
    return 0


def _refused(exc):
    print(f"Refused: {exc}. Private delivery requires --as <sender> "
          "with that identity on the allowlist "
          "(AETHEL_PLAYER_ALLOWLIST).")
    return 2


def cmd_visits(args):
    """Private player view: this identity's visit receipts only."""
    from aethel_pkg.player_letters import (
        DeliveryAccessDenied,
        load_visit_receipts,
    )

    try:
        receipts = load_visit_receipts(as_identity=args.as_identity)
    except DeliveryAccessDenied as exc:
        return _refused(exc)
    if not receipts:
        print("No visit receipts yet. Send a letter asking her to "
              "visit a place, then run.")
        return 0
    for r in receipts:
        arrived = "arrived" if r.get("arrived") else "not arrived"
        print(
            f"{r.get('request_id')}: {arrived} — {r.get('place')} "
            f"(status {r.get('status')}, tick {r.get('tick')})"
        )
        print(f"  {r.get('message', '')}")
        if r.get("reply_file"):
            print(f"  reply: private/{r['reply_file']} "
                  f"(open it with: open {r.get('request_id')} --as ...)")
    return 0


def cmd_replies(args):
    """Private player view: this identity's replies only."""
    from aethel_pkg.player_letters import (
        DeliveryAccessDenied,
        list_private_replies,
    )

    try:
        replies = list_private_replies(args.as_identity)
    except DeliveryAccessDenied as exc:
        return _refused(exc)
    if not replies:
        print("No replies yet. Send a letter, then run.")
        return 0
    for r in replies:
        print(f"===== {r['file']} (request {r['request_id']}) =====")
        print(r["body"])
        print()
    return 0


def cmd_open(args):
    """Open one reply, for its owner only."""
    from aethel_pkg.player_letters import (
        DeliveryAccessDenied,
        read_private_reply,
    )

    request_id = args.request_id
    if not request_id.endswith(".json"):
        request_id += ".json"
    try:
        body = read_private_reply(request_id, args.as_identity)
    except DeliveryAccessDenied as exc:
        return _refused(exc)
    print(body)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="player_letters", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("send", help="send Aethel a letter (filter runs first)")
    s.add_argument("text")
    s.add_argument("--from", dest="sender", default="friend")
    s.add_argument("--send-key", dest="send_key", default=None,
                   help="stable per-send idempotency key: retrying a "
                        "send with the same key returns the original "
                        "request instead of queueing a second letter")
    s.set_defaults(fn=cmd_send)

    r = sub.add_parser("run", help="she reads waiting letters and answers")
    r.set_defaults(fn=cmd_run)

    rp = sub.add_parser("replies", help="read her replies (private, --as required)")
    rp.add_argument("--as", dest="as_identity", default=None)
    rp.set_defaults(fn=cmd_replies)

    v = sub.add_parser("visits", help="visit receipts, by request ID (private, --as required)")
    v.add_argument("--as", dest="as_identity", default=None)
    v.set_defaults(fn=cmd_visits)

    o = sub.add_parser("open", help="open one reply by request ID (private, --as required)")
    o.add_argument("request_id")
    o.add_argument("--as", dest="as_identity", default=None)
    o.set_defaults(fn=cmd_open)

    i = sub.add_parser("inbox", help="list letters waiting for her")
    i.set_defaults(fn=cmd_inbox)

    args = p.parse_args(argv)
    print(f"[home: {os.environ['AETHEL_HOME']}]", file=sys.stderr)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
