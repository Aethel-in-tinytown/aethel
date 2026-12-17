"""Playtest surface for Aethel's player letters (Donald's order, 2026-12-16).

Private and local only. Nothing here touches the live service: unless
AETHEL_HOME is set explicitly in the environment, every command runs
against the staging home in the feature's hidden_files folder, never
~/workspace/aethel.

Usage (from ~/workspace):
    python3 player_letters.py send "Please visit the tavern tonight." --from Donald
    python3 player_letters.py run        # she reads, acts, and answers
    python3 player_letters.py replies    # read what she wrote back
    python3 player_letters.py visits     # visit receipts, by request ID
    python3 player_letters.py inbox      # letters still waiting for her

The `visits` command is the private player view for Avery correction
2 (jericho-ops #40): it reads the durable per-letter visit receipts
in letters/player_visits/ (one JSON file per request ID), so a visit
she made during a tick stays visible even after she has moved on to
somewhere else by the end of that tick. A receipt only claims an
arrival (arrived: True) when a visit actually occurred; a deferred
visit reads "I haven't gone" and arrived: False.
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

    result = submit_letter(args.sender, args.text)
    if result["delivered"]:
        print(f"Delivered. She will read it on the next run: {result['file']}")
        print(f"Request ID: {result['request_id']}")
        return 0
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
                f"{r['file']}: answered -> outbox/{r['reply_file']}"
                + (f" (visited {r['visited']})" if r["visited"] else "")
                + (f" (request {r['request_id']}, visit receipt "
                   f"{r['visit_receipt_file']})"
                   if r.get("visit_receipt_file") else
                   f" (request {r.get('request_id', r['file'])})")
            )
        else:
            print(f"{r['file']}: BLOCKED at her door ({r['category']})")
    return 0


def cmd_visits(args):
    """Private player view: durable visit receipts, by request ID."""
    from aethel_pkg.player_letters import load_visit_receipts

    receipts = load_visit_receipts()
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
            print(f"  reply: outbox/{r['reply_file']}")
    return 0


def cmd_replies(args):
    from aethel_pkg import config

    config.ensure_dirs()
    outbox = config.outbox_dir()
    replies = sorted(
        f for f in os.listdir(outbox) if "_reply" in f and f.endswith(".txt")
    )
    if not replies:
        print("No replies yet. Send a letter, then run.")
        return 0
    for f in replies:
        print(f"===== {f} =====")
        with open(os.path.join(outbox, f)) as fh:
            print(fh.read())
        print()
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="player_letters", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("send", help="send Aethel a letter (filter runs first)")
    s.add_argument("text")
    s.add_argument("--from", dest="sender", default="friend")
    s.set_defaults(fn=cmd_send)

    r = sub.add_parser("run", help="she reads waiting letters and answers")
    r.set_defaults(fn=cmd_run)

    rp = sub.add_parser("replies", help="read her reply letters")
    rp.set_defaults(fn=cmd_replies)

    v = sub.add_parser("visits", help="visit receipts, by request ID")
    v.set_defaults(fn=cmd_visits)

    i = sub.add_parser("inbox", help="list letters waiting for her")
    i.set_defaults(fn=cmd_inbox)

    args = p.parse_args(argv)
    print(f"[home: {os.environ['AETHEL_HOME']}]", file=sys.stderr)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
