"""Deterministic heartbeat comparison fixture for player letters.

Issue: Aethel-in-tinytown/jericho-ops #40. Avery correction 1
(2026-12-17): the organism hook and this fixture live on the
``player-letters-playtest`` branch, the hook OFF BY DEFAULT behind the
explicit isolated-playtest opt-in ``AETHEL_PLAYER_LETTERS=1``.

What it proves
--------------
Three arms start from copies of the SAME disposable home state (fresh
home, seed 0xA37E1, tick 59, location home, no existing plan to visit
the requested place) and run the real heartbeat (``Aethel.tick()``,
heuristic language backend) for ticks 60-64, across the player-letter
read boundary (``n % 60 == 0``):

- letter arm (opt-in set, one Tavern letter submitted at the door):
  ``player_letter_received`` and ``player_letter_visit``
  (destination ``hackernews``, place ``the Tavern``) at tick 60, and a
  sealed reply in the sender's PRIVATE delivery store at tick 60
  (Avery correction 3: never the shared outbox; the report also
  verifies the outbox holds no reply).
- control arm (opt-in set, no letter): zero ``player_letter_*``
  events, no reply.
- no-opt-in arm (letter file waiting in the player inbox,
  ``AETHEL_PLAYER_LETTERS`` NOT set): zero ``player_letter_*`` events,
  no reply, the letter still waiting unread. This is the default-off
  gate proof: a default heartbeat is identical to no hook.

Exact rerun command (from the repository root)
----------------------------------------------
    python3 tools/player_letters_heartbeat_compare.py all

Exit code 0 means every arm matched the expectations above; the JSON
summary printed last names the disposable root, per-arm event counts,
reply files and ``"passed": true``. ``--keep`` is the default (the
arms stay on disk for inspection); pass ``--cleanup`` to delete the
disposable root afterwards.

Isolation (hard-enforced, not a convention)
-------------------------------------------
Every phase runs as its own subprocess with ``AETHEL_HOME`` set to a
disposable directory BEFORE any ``aethel_pkg`` import happens in that
process, so no diary, state file or outbox outside the disposable
root can be touched. Subcommands refuse to run unless
``AETHEL_HOME`` is a directory whose path contains
``aethel-letters-compare-`` under the system temp directory; the
production/live home can never satisfy that check. The ``prep`` /
``run`` / ``place`` / ``report`` subcommands are internal plumbing
for ``all``; run ``all``.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SEED = int(os.environ.get("AETHEL_SEED", "0xA37E1"), 0)
START_TICK = 59  # next tick (60) is a player-letter read tick
TICKS_TO_RUN = 5  # ticks 60..64
LETTER_TEXT = "Please visit the tavern tonight."
LETTER_FROM = "Playtester"
PLACED_FILE = "playtest_letter.json"
REPO_ROOT = Path(__file__).resolve().parents[1]
EVENT_NAMES = (
    "player_letter_submitted",
    "player_letter_received",
    "player_letter_visit",
    "player_letter_visit_deferred",
    "player_letter_reply",
    "player_letter_blocked",
    "player_letter_error",
)


def _enforce_disposable_home():
    home = os.environ.get("AETHEL_HOME", "")
    if not home:
        raise SystemExit("refusing to run: AETHEL_HOME is not set")
    resolved = Path(home).expanduser().resolve()
    tmp_root = Path(tempfile.gettempdir()).resolve()
    if tmp_root not in resolved.parents and resolved != tmp_root:
        raise SystemExit(
            f"refusing to run: AETHEL_HOME={resolved} is not under "
            f"the temp directory {tmp_root}"
        )
    if "aethel-letters-compare-" not in str(resolved):
        raise SystemExit(
            f"refusing to run: AETHEL_HOME={resolved} does not look "
            "like a disposable comparison home "
            "(missing 'aethel-letters-compare-' marker)"
        )
    live = (Path.home() / "workspace" / "aethel").resolve()
    if resolved == live or live in resolved.parents:
        raise SystemExit("refusing to run: AETHEL_HOME is the live home")
    return resolved


def build():
    _enforce_disposable_home()
    from town_pkg.town import Town

    from aethel_pkg import config
    from aethel_pkg.journal import get_store
    from aethel_pkg.organism import Aethel

    config.ensure_dirs()
    store = get_store()
    town = Town(seed=SEED, store=store)
    aethel = Aethel(
        world=town,
        parents=town.parent_names(),
        seed=SEED,
        language_backend="heuristic",
    )
    return aethel


def cmd_prep(_args):
    aethel = build()
    aethel.tick_count = START_TICK
    aethel.location = "home"
    aethel.save()
    print(json.dumps({
        "phase": "prep",
        "tick_count": aethel.tick_count,
        "location": aethel.location,
        "seed": SEED,
    }))
    return 0


def cmd_place(_args):
    """Drop a letter file straight into the player inbox.

    No submit_letter call and no journal event: the no-opt-in arm
    must be able to prove a waiting letter produces ZERO
    player_letter_* events when the gate is off.
    """
    _enforce_disposable_home()
    from aethel_pkg import config

    config.ensure_dirs()
    path = os.path.join(config.player_inbox_dir(), PLACED_FILE)
    with open(path, "w") as f:
        json.dump(
            {"from": LETTER_FROM, "text": LETTER_TEXT,
             "at": "2026-12-17T00:00:00+00:00"},
            f,
        )
    print(json.dumps({"phase": "place", "file": PLACED_FILE}))
    return 0


def cmd_run(args):
    _enforce_disposable_home()
    letter_file = None
    if args.letter:
        from aethel_pkg.player_letters import submit_letter

        result = submit_letter(LETTER_FROM, LETTER_TEXT)
        if not result.get("delivered"):
            print(json.dumps({"phase": "run",
                              "error": "letter not delivered",
                              "result": result}))
            return 1
        letter_file = result["file"]
    aethel = build()
    start = {"tick_count": aethel.tick_count, "location": aethel.location}
    trajectory = []
    for _ in range(TICKS_TO_RUN):
        aethel.tick()
        trajectory.append({"tick": aethel.tick_count,
                           "location": aethel.location})
    aethel.save()
    print(json.dumps({
        "phase": "run",
        "letter_file": letter_file,
        "start": start,
        "trajectory": trajectory,
        "end_location": aethel.location,
        "end_tick": aethel.tick_count,
    }))
    return 0


def cmd_report(_args):
    _enforce_disposable_home()
    from aethel_pkg import config
    from aethel_pkg.journal import get_store

    store = get_store()
    events = {}
    for ev in EVENT_NAMES:
        rows = store.recent(events=[ev], limit=50)
        events[ev] = [
            {"tick": tick, "payload": payload} for tick, _e, payload in rows
        ]
    outbox = config.outbox_dir()
    outbox_replies = []
    if os.path.isdir(outbox):
        for f in sorted(os.listdir(outbox)):
            if "_reply" in f and f.endswith(".txt"):
                outbox_replies.append(f)
    # Correction 3: replies are sealed in the private delivery store.
    replies = []
    private = config.player_private_dir()
    if os.path.isdir(private):
        for dirpath, _dirs, files in os.walk(private):
            for f in sorted(files):
                if f.endswith(".reply.txt"):
                    with open(os.path.join(dirpath, f)) as fh:
                        replies.append({"file": f, "body": fh.read()})
    replies.sort(key=lambda r: r["file"])
    read_dir = config.player_read_dir()
    read_files = sorted(os.listdir(read_dir)) if os.path.isdir(read_dir) else []
    inbox = config.player_inbox_dir()
    waiting = sorted(os.listdir(inbox)) if os.path.isdir(inbox) else []
    print(json.dumps({
        "phase": "report",
        "events": events,
        "replies": replies,
        "outbox_replies": outbox_replies,
        "player_read_files": read_files,
        "player_inbox_waiting": waiting,
    }, indent=1))
    return 0


def _phase(root, arm, argv, opt_in):
    env = dict(os.environ)
    env["AETHEL_HOME"] = str(root / arm)
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    if opt_in:
        env["AETHEL_PLAYER_LETTERS"] = "1"
    else:
        env.pop("AETHEL_PLAYER_LETTERS", None)
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), *argv],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise SystemExit(
            f"phase {argv} for arm {arm} failed "
            f"(rc={proc.returncode})\nstdout:\n{proc.stdout}\n"
            f"stderr:\n{proc.stderr}"
        )
    # each phase prints exactly one JSON document on stdout
    return json.loads(proc.stdout.strip().splitlines()[-1]) if argv[0] != "report" else json.loads(proc.stdout)


def _counts(report):
    return {name: len(rows) for name, rows in report["events"].items()}


def cmd_all(args):
    root = Path(tempfile.mkdtemp(prefix="aethel-letters-compare-"))
    try:
        _phase(root, "base", ["prep"], opt_in=True)
        for arm in ("letter", "control", "noopt"):
            shutil.copytree(root / "base", root / arm)

        _phase(root, "letter", ["run", "--letter"], opt_in=True)
        _phase(root, "control", ["run"], opt_in=True)
        _phase(root, "noopt", ["place"], opt_in=False)
        _phase(root, "noopt", ["run"], opt_in=False)

        reports = {
            arm: _phase(root, arm, ["report"], opt_in=True)
            for arm in ("letter", "control", "noopt")
        }
        letter, control, noopt = (
            reports["letter"], reports["control"], reports["noopt"]
        )
        lc, cc, nc = _counts(letter), _counts(control), _counts(noopt)

        checks = {
            "letter_received_at_60": (
                lc["player_letter_received"] == 1
                and letter["events"]["player_letter_received"][0]["tick"] == 60
            ),
            "letter_visit_tavern_at_60": (
                lc["player_letter_visit"] == 1
                and letter["events"]["player_letter_visit"][0]["tick"] == 60
                and letter["events"]["player_letter_visit"][0]["payload"].get(
                    "destination") == "hackernews"
                and letter["events"]["player_letter_visit"][0]["payload"].get(
                    "place") == "the Tavern"
            ),
            "letter_reply_sealed_000060": (
                len(letter["replies"]) == 1
                and letter["replies"][0]["file"].endswith(".reply.txt")
                and letter.get("outbox_replies", []) == []
            ),
            "letter_read_and_inbox_empty": (
                len(letter["player_read_files"]) == 1
                and letter["player_inbox_waiting"] == []
            ),
            "control_zero_player_letter_events": all(
                v == 0 for v in cc.values()
            ) and control["replies"] == [],
            "noopt_zero_player_letter_events": all(
                v == 0 for v in nc.values()
            ) and noopt["replies"] == [],
            "noopt_letter_still_waiting": (
                noopt["player_inbox_waiting"] == [PLACED_FILE]
                and noopt["player_read_files"] == []
            ),
        }
        summary = {
            "fixture": "player_letters_heartbeat_compare",
            "seed": SEED,
            "start_tick": START_TICK,
            "ticks_run": TICKS_TO_RUN,
            "disposable_root": str(root),
            "letter_counts": lc,
            "control_counts": cc,
            "noopt_counts": nc,
            "letter_replies": [r["file"] for r in letter["replies"]],
            "checks": checks,
            "passed": all(checks.values()),
        }
        print(json.dumps(summary, indent=1))
        return 0 if summary["passed"] else 1
    finally:
        if args.cleanup:
            shutil.rmtree(root, ignore_errors=True)


def main(argv=None):
    p = argparse.ArgumentParser(prog="player_letters_heartbeat_compare",
                                description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("prep")
    s.set_defaults(fn=cmd_prep)
    s = sub.add_parser("place")
    s.set_defaults(fn=cmd_place)
    r = sub.add_parser("run")
    r.add_argument("--letter", action="store_true")
    r.set_defaults(fn=cmd_run)
    rp = sub.add_parser("report")
    rp.set_defaults(fn=cmd_report)
    a = sub.add_parser("all")
    a.add_argument("--keep", action="store_true",
                   help="keep the disposable root (default)")
    a.add_argument("--cleanup", action="store_true",
                   help="delete the disposable root when done")
    a.set_defaults(fn=cmd_all)
    args = p.parse_args(argv)
    if getattr(args, "fn", None) is not cmd_all:
        print(f"[home: {os.environ.get('AETHEL_HOME')}]", file=sys.stderr)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
