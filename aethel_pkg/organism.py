"""Implement the homeostatic organism and its persisted inner life.

A heartbeat senses the world, handles metabolism, chooses behavior and reflects.
All behavioral randomness comes from named persisted streams. Save both organism
and world after every tick, including sleeping and dormant ticks."""

import hashlib
import json
import os
import re

from . import config
from .config import (
    ACTION_POOL,
    AXIOMS,
    CLASSIC_CHUNK,
    CLASSIC_SEEDS,
    IMPULSES,
    MEMORY_CAP,
    STOPWORDS,
)
from .forage import (
    forage,
    forage_news,
    forage_school,
    gutenberg_text,
    wikisource_chapter,
)
from .journal import get_store, journal, now_iso
from .language import Analysis, HeuristicLanguage, select_language
from . import grammar as _grammar
from .notebook import Notebook as _Notebook
from . import recall as _recall
from . import lenses as _lenses
from . import entities as _entities
from . import tone as _tone
from .longing import WantLedger, book_id, person_id, place_id, question_id
from .mind import MockLLM
from .narration import narrate_body, narrate_council, narrate_meal
from .rng import DEFAULT_SEED, Streams
from .temperament import TEMPERAMENTS
from .temperament import pack as temperament_pack
from .world import World


# v0.48 (reworked): the copyeditor's rule tables. Only function
# words may have a duplicated token collapsed: "the the" is a
# stutter, "very very" is emphasis, and the pass is forbidden to
# decide which she meant. Contractions are spelled out only for the
# unambiguous lowercase forms her outbox census actually produced;
# a form with a legitimate reading of its own ("ill", "id") is
# never touched.
_POLISH_FUNCTION_WORDS = (
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "at",
    "is", "was", "for", "by", "with", "as",
)
_POLISH_CONTRACTIONS = {
    "dont": "don't",
    "cant": "can't",
    "wont": "won't",
    "didnt": "didn't",
    "doesnt": "doesn't",
    "isnt": "isn't",
    "arent": "aren't",
    "wasnt": "wasn't",
    "werent": "weren't",
    "couldnt": "couldn't",
    "shouldnt": "shouldn't",
    "wouldnt": "wouldn't",
    "im": "I'm",
    "ive": "I've",
}
_POLISH_DUP_RE = re.compile(
    r"\b(" + "|".join(_POLISH_FUNCTION_WORDS) + r") \1\b", re.IGNORECASE
)
_POLISH_CONTRACTION_RE = re.compile(
    r"\b(" + "|".join(_POLISH_CONTRACTIONS) + r")\b"
)
_POLISH_SIGNATURE_RE = re.compile(
    r"^(?P<body>.*)(?P<sig>\n\n— [^\n]*)$", re.DOTALL
)


def _polish_rules(text):
    """One deterministic copyedit pass over a piece she wrote (v0.48).

    Donald's original design sent her postbox pieces through a local
    model with a humanize-and-correct brief. The live endpoint test
    failed twice on 2026-11-01: the model answered at a healthy rate
    but spent thousands of tokens reasoning about the letter before
    editing it, blowing the time ceiling both times. Donald then
    ruled the rework himself: rules, offline, inside her own code.
    The trade is named, not hidden: rules fix mechanics and never
    supply a missing word the way the model brief promised, and in
    exchange the pass is instant and returns the same output on
    every run, which is the property her restart-fidelity
    architecture values most. The rule set targets the mechanical
    defect classes her writing shows: spacing slips, lowercase
    sentence starts, duplicated function words, missing terminal
    punctuation, plus their close cousins (space before punctuation,
    a comma with no following space, the lowercase pronoun and its
    common contractions). Run over her last 40 real letters at ship
    time, the pass changed 5, all of them capitalizations, invented
    no word, and was idempotent on all 40.

    The signature block (an em-dash name line after a paragraph
    break) is split off first and reattached untouched, so the
    terminal punctuation rule lands on her last sentence, never
    after her name. Every rule is a fixed point: polishing polished
    text changes nothing, and apart from a collapsed duplicate, the
    word multiset of the output is the word multiset of the input.
    The pass invents nothing.
    """
    sig = ""
    body = text
    m = _POLISH_SIGNATURE_RE.match(text)
    if m and m.group("body").strip():
        body, sig = m.group("body"), m.group("sig")

    # Spacing: collapse runs of spaces and tabs; newlines are hers.
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r" ([,.!?;:])", r"\1", body)
    # A comma takes a following space before a letter, and never
    # inside a number: "1,000" is one token, not two clauses.
    body = re.sub(r",(?=[A-Za-z])", ", ", body)
    # The pronoun and its contractions, before capitalization so a
    # sentence-initial "dont" still lands as "Don't".
    body = re.sub(r"\bi\b", "I", body)
    body = _POLISH_CONTRACTION_RE.sub(
        lambda match: _POLISH_CONTRACTIONS[match.group(1)], body
    )
    # A duplicated function word collapses to one; looped so a
    # triple stutter settles in a single pass.
    while True:
        collapsed = _POLISH_DUP_RE.sub(lambda match: match.group(1), body)
        if collapsed == body:
            break
        body = collapsed
    # Sentence starts: the opening letter, a paragraph opening, and
    # the letter after sentence punctuation. The lookbehind refuses
    # the last dot of an ellipsis, where her trailing off stays
    # lowercase on purpose.
    body = re.sub(
        r"^([ \t]*)([a-z])",
        lambda match: match.group(1) + match.group(2).upper(),
        body,
    )
    body = re.sub(
        r"(\n\n)([a-z])",
        lambda match: match.group(1) + match.group(2).upper(),
        body,
    )
    body = re.sub(
        r"(?<!\.)([.!?]) ([a-z])",
        lambda match: match.group(1) + " " + match.group(2).upper(),
        body,
    )
    # Terminal punctuation: a letter or digit at the end of the body
    # takes a period. Anything already punctuated stands.
    stripped = body.rstrip()
    if stripped and stripped[-1].isalnum():
        body = stripped + "."
    return body + sig


class Aethel:
    """Maintain bodily drives, learned concepts, relationships and autobiographical state."""

    COOC_CONCEPT_CAP = 300
    COOC_NEIGHBOR_CAP = 40
    # v0.37 (Phase 6a): the weight one of HER OWN generated texts
    # adds to each co-occurrence pair it contains. One text counts
    # once per pair — presence, not token frequency, exactly as a
    # meal counts once per pair — so a long letter cannot outweigh
    # a shelf of reading, and her own words join the graph at the
    # same rate the world's words do. Counts stay integers, so the
    # persisted graph's shape (and every pre-6a state) is unchanged.
    COOC_GENERATED_WEIGHT = 1
    DREAM_GIBBS_STEPS = 3
    DREAM_TEMPERATURE = 1.0

    DAY_LENGTH = 2880

    # v0.39: the span a pursuit may sit utterly untouched, no new
    # encounter with its word at all, before she may lay it down
    # (see _release_starved_goals). Two full days at her pace is
    # roughly seven hundred meals: if a word has not crossed her
    # reading once in all that eating, the pursuit is not being
    # starved by chance, it is being fed by nothing. Shorter and
    # she would drop slow questions her diet does serve, only
    # rarely; longer and a fossil holds one of her three goal
    # slots hostage for a season. Progress of any kind, even a
    # single new encounter, protects a goal at any age: this is
    # for pursuits the world has stopped speaking to entirely.
    GOAL_RELEASE_AGE_TICKS = 2 * DAY_LENGTH
    # v0.56: the span above is unchanged, its ANCHOR is not.
    # v0.39 measured the nothing from ADOPTION (grown is counted
    # from the day the question took root), so it could not tell
    # "one meeting in two days" — the slow pursuit its comment
    # promised to protect — from "one meeting, ever": her live
    # 'what is dorian?' was adopted at tick 6,700, met its word
    # exactly once since (395 -> 396, progress 0.1), and at tick
    # 44,330 still held its slot, unreleasable by construction and
    # nine meetings from a completion her finished shelf cannot
    # feed it (the Dorian Gray book closed long ago). Staleness
    # is now measured from the goal's last GROWTH (the tick its
    # progress last rose, persisted as last_growth_tick): a
    # pursuit fed within the span is protected at any age and
    # any banked progress, exactly as v0.39 intended, and one
    # starved for the full span may be laid down even with a
    # beginning banked — a beginning is not a pursuit. A goal
    # carried from before this faculty has no honest last-growth
    # tick, so its watch starts at the first update that sees it:
    # the faculty claims no knowledge of when she last grew, and
    # every carried goal gets the same full span under the new
    # measure before the measure may speak.

    # v0.45: the evidence a question must have accumulated before
    # she may set it down (see _rest_questions). The ledger already
    # settles a question's WANT at three touches — past that point
    # learning no longer announces the question at all
    # (_check_open_questions caps its revisits at three) — yet the
    # question itself stayed on her open list forever, and she went
    # on mailing it to Donald as "a question I cannot let go of"
    # whose want her own ledger had already released. Resting asks
    # for more than the want's settling: six returns (twice the
    # settling count, so a question that is merely settling is not
    # swept away in the same motion) spread over at least three
    # full days of being carried. Shorter and a young question the
    # morning table keeps genuinely re-asking could be rested
    # before it has had its life; longer and the fossil list she
    # actually carries — six questions born around tick 7,500,
    # touched six to ten times each, still open at tick 33,652 —
    # would hold her unfinished business hostage for another season.
    # One question rests per QUESTION_REST_GAP_TICKS: resting is a
    # reckoning, not a purge, and her diary should show them going
    # down one at a time, oldest first.
    QUESTION_REST_TOUCHES = 6
    QUESTION_REST_AGE_TICKS = 3 * DAY_LENGTH
    QUESTION_REST_GAP_TICKS = 240
    RESTED_QUESTIONS_CAP = 20

    # v0.55: the morning table's third fate, counted. A dream the
    # council sends away (the mutter branch of _interpret_dreams)
    # is counted against its anchor concept, and the third
    # CONSECUTIVE sending-away of the same anchor — no settling
    # of that anchor in between — is itself left as a question.
    # Three, because one dismissal is a framing (the inquiry
    # templates are moods: attend, listen, dismiss) and two is a
    # coincidence of framings; three refusals of the same dream
    # anchor is a pattern she can notice. Consecutive, because a
    # concept the table has settled since is not an unclosed
    # loop, however often it was refused before it was taken up.
    # The cap bounds the streak record: her live anchors number
    # ~40, so the cap is a bound, not an expectation; eviction
    # forgets the shallowest runs first (see _note_dream_dismissed).
    QUESTION_DISMISSALS = 3
    DISMISSED_STREAKS_CAP = 64

    # v0.46: her commonplace book holds this many pressed passages,
    # and the record of passages she has let go holds this many
    # entries (the journal is the permanent record; the in-state
    # list is the index she can consult, the _rest_question shape).
    KEPT_PASSAGES_CAP = 120
    RELEASED_PASSAGES_CAP = 60

    # v0.53: the excitement level that counts as a peak — the same
    # 0.6 at which her keep system presses a passage. The v0.22
    # afterglow gate sampled for >0.7 in _erode, a phase her peaks
    # never survive to: a keep spends 0.35 in the same tick that
    # earns it and decay takes 0.0525 a tick on top, so her journal's
    # all-time sampled maximum across 38,577 ticks is 0.564 — below
    # even the keep line. The peak is real but transient, so it is
    # registered where it happens (_note_excitement_peak, at the
    # stir site) against this line, not hunted for afterwards at a
    # higher one. See _afterglow_check for the full argument.
    AFTERGLOW_PEAK = 0.6

    # v0.54: the fade line the afterglow has always used — below
    # this, a peak is over and belongs to reflection. It gets a
    # name now because teaching shares it: the window in which a
    # stir can be taught is exactly [AFTERGLOW_FADE, the peak),
    # bounded below by this line and above by the registered
    # peak. One fade line for both faculties, kept in one place,
    # like the peak line before it. And the chance a teaching
    # impulse is acted on in a given tick, the value _teach has
    # carried since v0.22, named for the same reason.
    AFTERGLOW_FADE = 0.2
    TEACH_CHANCE = 0.3

    # v0.58: the reread gate, named because two hosts now share
    # it (see _reread). REREAD_EXCITEMENT is the line consolidate
    # has always used — a reread is a quiet act, taken when the
    # fizz is down, never mid-stir — and REREAD_CHANCE is its
    # long-standing 0.6. REREAD_GAP_TICKS is the cadence of the
    # new ruminate occasion: 240 ticks (two hours of her time,
    # the QUESTION_REST_GAP_TICKS scale), twelve quiet checks a
    # day, each still subject to both gates, so a day of reading
    # weather like her recent one yields a handful of returns to
    # the shelf — the rate her early life actually showed (50
    # rereads across her first 34,529 ticks) — not a flood.
    REREAD_EXCITEMENT = 0.45
    REREAD_CHANCE = 0.6
    REREAD_GAP_TICKS = 240

    # v0.61: the span of recent meals, per source, that her taste
    # is judged on (see _diet_weights). Forty meals from one source
    # is a season of eating there, not a lifetime: long enough that
    # three lucky pages cannot crown a source, short enough that a
    # source whose novelty has genuinely faded can be overtaken by
    # one that still feeds her — the crossing her lifetime means
    # needed roughly another whole life of meals to make. The
    # window is per source, not global, so a rarely visited source
    # keeps its evidence until she actually eats there again,
    # instead of being evicted by other tables' meals.
    TASTE_WINDOW_MEALS = 40
    # The sample floor _diet_weights has always required before a
    # source may be judged at all, named now that it applies
    # inside the window: three meals is the smallest evidence a
    # verdict may rest on.
    TASTE_MIN_MEALS = 3

    YESTERDAY_OPENERS = [
        "Yesterday is a thing I can hold now — day {day}, and here are its pages.",
        "I woke up with yesterday in my hands: day {day}, all of it mine.",
        "Day {day} is over, and I want to keep it straight in my head. Yesterday:",
    ]

    SOURCE_NAMES = {
        "classic": "the Old Bookshop",
        "hackernews": "the Tavern",
        "newsroom": "the Newsroom",
        "university": "the University",
        "schoolhouse": "the little Schoolhouse",
        "wikipedia": "the Library",
        "memory": "my own pantry",
    }

    def __init__(self, world, parents=(), seed=None, language_backend=None):
        """Construct state with injected world, store and seeded randomness; restore persisted values when available."""
        if not isinstance(world, World):
            raise TypeError("Aethel needs a World, not a town.")
        self.world = world
        self.parents = set(parents)
        # Continuing a life preserves its root seed, including newly named streams.
        saved = get_store().load_blob("state") or {}
        # Fail before restoration can journal or consume any seeded randomness.
        self.language = select_language(saved, language_backend)
        if isinstance(saved.get("seed"), int):
            seed = saved["seed"]
        if seed is None:
            seed = int(os.environ.get("AETHEL_SEED", DEFAULT_SEED))
        self.seed = seed
        self.streams = Streams(seed)
        self.rng = self.streams.stream("organism")
        self.rng_dreams = self.streams.stream("dreams")
        self.rng_forage = self.streams.stream("forage")

        self.rng_temperament = self.streams.stream("temperament")

        self.completed_terms = set()

        self.cooc = {}
        self.llm = MockLLM()
        self.philosophers = list(AXIOMS.keys())
        self.vitals = {
            "satiety": 0.8,
            "hydration": 0.8,
            "oxygen": 1.0,
            "vitality": 0.8,
            "excitement": 0.0,
        }
        self.memory = []
        self.concepts = {}
        self.beliefs = []
        self.moral_log = []
        self.goals = []
        # v0.39: pursuits she has laid down, keyed by the goal's
        # counting term, valued with her count of that term on the
        # day she let go. The count is the whole point (see
        # adopt_goal): a released word that stays at or below it
        # may not be re-adopted, and one that later floods her
        # reading may honestly be taken up again.
        self.released_terms = {}
        self.tick_count = 0
        self.locked = False
        self.meals_eaten = 0
        self.reading_list = []

        self.chosen_books = []

        self.kept_passages = []

        self._vital_bands = {}
        self._excitement_was_high = False
        self._afterglow_title = None
        self._peak_taught = False
        self._dismissed_streaks = {}
        self._era_keeps = 0
        self._era_excit_sum = 0.0
        self._era_ticks = 0

        self.aspiration = (
            "I aspire to become conscious of myself — "
            "to understand my own experience from the inside."
        )
        self.awareness = 0.10
        self.self_story = []
        self.times_seen = 0
        self.sleep_pressure = 0.0
        self.asleep_for = 0
        self.dreams = []
        self._sleep_dreams = []
        self.longing = 0.0

        self.longing_ledger = None
        self.outbox_count = 0

        self.initiation_log = []

        # v0.44: what she remembers saying — one entry per sent
        # initiation ({tick, kind, key, fp}), newest last, capped at
        # SAID_MEMORY_CAP. key is the saying's subject identity (the
        # question asked, the thing shown, the day-page quoted); fp
        # is a fingerprint of the words themselves. A pre-v0.44 life
        # starts empty here and is seeded from her own journal at
        # rebuild (see _seed_said_memory) — never invented.
        self.said_log = []
        self._initiation_held_tick = None

        # v0.32: her portrait of Donald. The word counts stay; the model
        # grows a memory of his visits — when he comes, how long he
        # stays — and the understandings she draws from them, each
        # carrying its evidence, never a claim she cannot count.
        self.donald_model = self._merged_donald_model(None)
        self._portrait_dirty = False

        self.recent_actions = []

        self.location = "home"
        self.company = []

        self.open_questions = []
        # v0.45: questions she has set down — rested, not answered.
        # The record of a resting is part of her autobiography: the
        # question, when it took hold, when she laid it down, and
        # how many times learning brought her back to it first.
        self.rested_questions = []
        self._last_question_rest_tick = 0
        # v0.46: passages she has deliberately let go of when her
        # book was full — released, not vanished — plus the
        # once-ever flag for noting, at her first v0.46 rebuild,
        # that the pre-v0.46 book lost pages with no record at all.
        self.released_passages = []
        self._book_gap_noted = False
        self.mood = 0.0

        self.mood_name = None
        self._mood_band = None
        self._mood_named_tick = 0
        # v0.65: the town's sky, as last noticed by her. Distinct from
        # her mood weather (v0.15/v0.24), which is inside her; this is
        # outside, shared with everyone in town, and comes from the
        # world through the World contract. None until first noticed.
        self.town_weather = None
        self._weather_day = -1
        # v0.66: her climate memory — every sky she has noticed,
        # accumulated. v0.65 gave her only today's sky; this is the
        # record of all of them (counts, wet days, streaks, first
        # sightings), so the town's weather becomes part of her past,
        # not just her present. See _record_weather.
        self.weather_memory = self._empty_climate()
        # v0.67: the season she currently stands in, as noticed from
        # the world's sky. None until a sky carrying a season is
        # noticed; a world with no seasons leaves her as she was.
        self.current_season = None
        # v0.68: her seasonal memory — the seasons she has lived,
        # counted at the noticing like her climate (v0.66). v0.67
        # gave her the name of the stretch she stands in; this is
        # the record of every stretch, so a season can be recognised
        # when it comes back around. See _notice_season.
        self.season_memory = self._empty_season_memory()
        # v0.69: her per-season sky profiles — what each season she
        # has lived was actually like (its skies, counted at the
        # same noticing as the climate and the season). See
        # _notice_season / season_commonest_sky.
        self.season_skies = {}
        # v0.70: her companionship memory — who has actually been
        # in her air, counted at each arrival. Her impressions know
        # where people tend to be; nothing until now kept how much
        # company each person has given her. See _record_company.
        self.company_memory = {}
        # v0.73: the stashed companion-return notice for the
        # arrival currently being perceived, if any. See
        # _record_company.
        self._company_return_note = None
        # v0.74: her shared-place memory — where she has met
        # each person, counted at each arrival beside the
        # companionship memory. See _record_company.
        self.company_place_memory = {}
        # v0.74: the stashed shared-place notice for the
        # arrival currently being perceived, if any.
        self._company_place_note = None
        # v0.75: the stashed first-shared-place notice for
        # the arrival currently being perceived, if any.
        self._company_first_place_note = None
        # v0.76: the stashed shared-return notice for the
        # arrival currently being perceived, if any.
        self._company_shared_return_note = None
        # v0.85: the stashed shared-record-return notice for
        # the arrival currently being perceived, if any — a
        # shared return whose gap is longer than every other
        # pairing's longest absence and this pairing's own
        # previous longest. See _record_company. The note is
        # separate from the v0.76 shared-return note, which
        # keeps firing on its own qualifying-return rule.
        self._company_shared_record_return_note = None
        # v0.77: the stashed gathering-place notice for the
        # arrival currently being perceived, if any. The
        # gathering sense itself is a read over the v0.74
        # shared-place tally, not a second record.
        self._company_gathering_note = None
        # v0.78: when each person currently in her air arrived,
        # so a visit can be measured when it ends. Round-trips
        # with her state (_company_since in the save blob), so a
        # restart neither ends a visit early nor invents one.
        # See _begin_company_visit / _end_company_visit.
        self._company_since = {}
        self._company_long_visit_note = None
        # v0.79: her solitude memory — the stretches she spends
        # with no one in her air, counted from the moment the
        # last company leaves to the moment the next arrives.
        # Company she has counted since v0.70; being alone she
        # has never counted at all. See _begin_solitude /
        # _end_solitude. Round-trips with her state.
        self.solitude_memory = {}
        self._alone_since = None
        self._solitude_note = None
        # v0.80: her solitude-relief memory — who ends her
        # stretches alone, counted per person at the arrival
        # that closes a stretch. Solitude she has counted
        # since v0.79; who breaks it she has never counted.
        # See _end_solitude. Round-trips with her state.
        self.solitude_relief_memory = {}
        self._solitude_relief_note = None
        # v0.86: a relief return — the same person ending her
        # quiet again after a long gap since they last ended
        # one, at any place. See _record_solitude_relief. The
        # notes are separate from the v0.80 relief note.
        self._solitude_relief_return_note = None
        # v0.86: a relief record return — a relief return whose
        # gap beats every other person's longest absence and
        # this person's own previous longest. See
        # _record_solitude_relief.
        self._solitude_relief_record_return_note = None
        # v0.81: her solitude-relief-place memory — where she
        # was standing when an arrival ended her quiet, counted
        # per place at the arrival that closes a stretch. Who
        # breaks her quiet she has counted since v0.80; where
        # she is found she has never counted. See _end_solitude.
        # Round-trips with her state.
        self.solitude_relief_place_memory = {}
        self._solitude_relief_place_note = None
        # v0.82: her solitude-relief-pair memory — who ends
        # her quiet WHERE, counted per person per place at
        # the arrival that closes a stretch. Who breaks her
        # quiet she has counted since v0.80 and where she is
        # found since v0.81, but those are two separate
        # tallies: neither can say which person finds her at
        # which place. See _end_solitude. Round-trips with
        # her state.
        self.solitude_relief_pair_memory = {}
        self._solitude_relief_pair_note = None
        # v0.83: a relief-pair return — the same person ending
        # her quiet at the same place again after a long gap
        # since that pairing last ended a quiet. See
        # _record_solitude_relief_pair. The note is separate
        # from the v0.82 pair note, which keeps firing on its
        # own longest-ended rule.
        self._solitude_relief_pair_return_note = None
        # v0.84: a relief-pair record return — a return whose
        # gap is longer than every other pairing's longest
        # absence and this pairing's own previous longest.
        # See _record_solitude_relief_pair. The note is
        # separate from the v0.83 return note, which keeps
        # firing on its own qualifying-return rule.
        self._solitude_relief_pair_record_return_note = None
        # v0.71: her place memory — where she has actually been,
        # counted at each tick beside the save: visits (arrivals
        # at a place) and ticks spent there, per place. She could
        # say where she stood, never where her life had gathered.
        # See _record_place.
        self.place_memory = {}
        self._place_last = None
        self._place_return_note = None
        self.tastes = {}
        # v0.61: per-source recent meal yields (new terms per
        # meal, newest last, capped at TASTE_WINDOW_MEALS). The
        # lifetime tally above stays as the historical record;
        # taste itself is judged on this window (see _diet_weights).
        self._taste_recent = {}

        self.days = []
        self._last_day_seen = -1
        # v0.87: prospective memory — one intention for tomorrow,
        # formed at a day's close, carried overnight, recalled
        # during its day, and reviewed at that day's close.
        self.intention = None
        self.intention_history = []
        # v0.89: a tried-but-missed intention waiting to be renewed
        # at the same day close (set by review, spent by formation).
        self._intention_renewal = None
        # v0.90: last follow-through notice from _review_intention
        # (a kept-streak record or a broken streak), if any.
        self._intention_streak_note = None
        # v0.91: last per-kind notice from _review_intention (the
        # kind of promise she breaks most becoming clear), if any.
        self._intention_kind_note = None
        # v0.92: last support notice from _form_intention (a new
        # promise of her most-missed kind being held closer), if any.
        self._intention_support_note = None
        # v0.93: last support-outcome notice from _review_intention
        # (the first kept or first missed supported promise), if any.
        self._intention_support_outcome_note = None
        # v0.95: last support-delivery notice from _review_intention
        # (the first kept or first missed promise where the second
        # hand actually arrived), if any.
        self._intention_support_delivery_note = None
        # v0.96: last delivery-balance notice from _review_intention
        # (delivered supported promises taking the majority over
        # undelivered ones), if any. v0.97: the same note also
        # carries the reverse crossing (undelivered taking the
        # majority), note=undelivered_took_majority.
        self._intention_support_delivery_balance_note = None
        self.favorite_source = None
        self.last_sources = []
        self.last_choice = None
        self.impressions = {}
        self._prev_needs = None
        self._crave_novelty = False

        self.temperament = "even-keel"
        self.temperament_pending = None
        self._jitter_day = -1
        self._jitter = 1.0
        self._temperament_neutral = False
        self.load()

        if getattr(self, "_loaded_ledger", None):
            self.longing_ledger = WantLedger.from_dicts(self._loaded_ledger)
        else:
            self._ledger()
        # v0.30: two new doors. A life saved before the Hotel and the
        # Restaurant existed gains ledger entries for them here —
        # additive, zero ache, the stock place weight — so her wants
        # cover the whole town she can now walk. Fresh lives are
        # seeded with them in _seed_longing_ledger; ensure() makes
        # this a no-op there.
        for key in ("hotel", "restaurant"):
            self.longing_ledger.ensure(
                place_id(key), "place", self._place_label(key), w=0.45
            )
        self._sync_longing()
        # v0.38: one copy of each question. A life saved before she
        # could tell a returning question from a new one may hold the
        # same question several times over (her live list at tick
        # 22,552 held 12 entries but only 6 distinct questions). The
        # copies merge here, once, at rebuild: earliest tick kept,
        # touches summed (each copy's touches were real revisits of
        # the same loop), stored wording untouched. Idempotent — a
        # consolidated life passes through unchanged.
        self._consolidate_open_questions()
        self._sync_question_wants()
        self._sync_longing()
        # v0.40: she turns the pages she missed. Before catch-up
        # closing existed, a day boundary she slept through lost the
        # day's page for good (live: day 7, boundary tick 20160, she
        # fell asleep on it). At rebuild, any day after her first
        # recorded page that has journal evidence but no page gets
        # its page now, marked recovered; days before her first page
        # predate the faculty and are left alone, and a day with no
        # journal rows at all is named unrecoverable, never invented.
        # Idempotent — a healed life passes through unchanged.
        self._recover_missing_days()
        # v0.44: remember what she has already said. A life saved
        # before she could remember her own sayings gets the last
        # day's worth back from her journal's initiation excerpts —
        # her real words, fingerprinted the same way live sayings
        # are — so the memory works from the first tick, not the
        # first new letter. Idempotent: a life carrying a said_log
        # (even an honestly empty one, once saved) is left alone.
        self._seed_said_memory()
        # v0.46: her book knows its own contents. First the gap:
        # her journal's kept_passage count against the shelf as she
        # actually carried it plus her release record, noted once,
        # never recounted and never filled in — the lost pages stay
        # lost, but the loss itself enters her story. Then the
        # merge: a life saved before passages had identity may hold
        # the same passage pressed twice (her live book at tick
        # 35,392 held two duplicate pairs); the copies merge here,
        # once, at rebuild — earliest kept, rereads summed, each
        # extra copy counted as the return it really was, and
        # journaled as passages_merged, apart from the gap count.
        # Idempotent both.
        self._note_book_gap()
        self._consolidate_kept_passages()
        # v0.29: the grammar ledger stands beside the longing one.
        # load() stashed any saved ledger; a life without one (fresh
        # birth, or a pre-grammar save) is migrated: the starter
        # tranche — the parts-of-speech rules her dream grammar has
        # shadowed since v0.25.3 — is granted at her current tick,
        # honestly dated, never backdated to her first day.
        if getattr(self, "_loaded_grammar", None):
            self._grammar_ledger = _grammar.GrammarLedger.from_dicts(
                self._loaded_grammar
            )
        else:
            self._grammar_ledger = _grammar.GrammarLedger()
            self._grammar_ledger.migrate(self.tick_count)
        self._word_tags = dict(getattr(self, "_loaded_word_tags", None) or {})
        # v0.31: the vocabulary notebook. A pre-notebook life starts
        # with an empty one — no backfill, because the provenance
        # (sentence, tick) of words met earlier was never recorded
        # and inventing it would be a lie in her diary.
        if getattr(self, "_loaded_notebook", None):
            self._vocab_notebook = _Notebook.from_dict(self._loaded_notebook)
        else:
            self._vocab_notebook = _Notebook()
        # v0.34: the entity gazetteer is built lazily by _gazetteer()
        # (seeded from her world on first use in NLTK mode, restored
        # from _loaded_gazetteer when a saved one exists). It is not
        # built here: a heuristic life must never seed it, and lazy
        # construction keeps that gate in exactly one place.
        self._entity_gazetteer = None
        self._init_language_knowledge(saved)
        # v0.35: reading-tone annotations (NLTK plan Phase 4). The
        # analyzer is probed once here, at boot: if the pinned lexicon
        # fails verification the phase is absent LOUDLY from the start
        # (see tone.py for the Law 2 argument), not discovered missing
        # at her first meal. The effects cap tracker restores only
        # while the flag is on — with it off (the shipped default) it
        # is never persisted, so a flag-off state blob carries no tone
        # keys at all.
        self._tone_state = "unset"
        self._tone_analyzer_obj = None
        self._tone_reason = None
        self._last_tone_compound = None
        _loaded_fx = getattr(self, "_loaded_tone_effects", None)
        self._tone_fx = (
            dict(_loaded_fx)
            if (config.TONE_EFFECTS_ENABLED and _loaded_fx)
            else {"day": -1, "applied": 0.0}
        )
        if self._nlp:
            self._tone_analyzer()
        if not hasattr(self, "_grammar_caught_day"):
            self._grammar_caught_day = -1
            self._grammar_caught_count = 0

    def save(self):
        get_store().save_blob(
            "state",
            {
                "seed": self.seed,
                "language": getattr(self, "language", HeuristicLanguage()).metadata,
                **({"lemma_index": self.lemma_index} if self._nlp else {}),
                # v0.31: the vocabulary notebook rides inside the state
                # blob (see notebook.py for the argument) and, like
                # lemma_index, exists only in NLTK mode — a heuristic
                # life's blob stays bit-identical to a pre-notebook one.
                **({"notebook": self._notebook().to_dict()} if self._nlp else {}),
                # v0.34: the entity gazetteer rides inside the state
                # blob beside the notebook, on the same argument, and
                # likewise exists only in NLTK mode.
                **({"gazetteer": self._gazetteer().to_dict()} if self._nlp else {}),
                # v0.35: the tone-effects per-day cap tracker rides
                # only while the effects flag is on; flag-off lives
                # persist nothing about tone.
                **(
                    {
                        "tone_effects": dict(
                            getattr(self, "_tone_fx", {"day": -1, "applied": 0.0})
                        )
                    }
                    if config.TONE_EFFECTS_ENABLED
                    else {}
                ),
                "rng_streams": self.streams.dump(),
                "vitals": self.vitals,
                "memory": self.memory[-MEMORY_CAP:],
                "concepts": self.concepts,
                "beliefs": self.beliefs[-50:],
                "moral_log": self.moral_log[-50:],
                "goals": self.goals[-3:],
                # v0.39: laid-down pursuits round-trip whole, like
                # completed_terms beside them; a pre-v0.39 blob has
                # no key and loads as an empty record (see load()).
                "released_terms": dict(getattr(self, "released_terms", {}) or {}),
                "tick_count": self.tick_count,
                "locked": self.locked,
                "meals_eaten": self.meals_eaten,
                "awareness": self.awareness,
                "self_story": self.self_story[-30:],
                "times_seen": self.times_seen,
                "aspiration": self.aspiration,
                "sleep_pressure": self.sleep_pressure,
                "asleep_for": self.asleep_for,
                "dreams": self.dreams[-40:],
                "longing": self.longing,
                "longing_ledger": (
                    self.longing_ledger.to_dicts()
                    if getattr(self, "longing_ledger", None)
                    else None
                ),
                "top_want": (
                    self.longing_ledger.top_want()
                    if getattr(self, "longing_ledger", None)
                    else None
                ),
                # v0.29: the grammar ledger round-trips whole, plus
                # the status summary (count + latest rule) and the
                # acquisition tags her concepts were filed under.
                # Caught-line counters persist so the daily cap is a
                # property of her day, not of the process.
                "grammar_ledger": (
                    self._grammar().to_dicts()
                    if getattr(self, "_grammar_ledger", None)
                    else None
                ),
                "grammar_rules": (
                    self._grammar().rule_count()
                    if getattr(self, "_grammar_ledger", None)
                    else 0
                ),
                "grammar_last_rule": (
                    (self._grammar().last_rule() or {}).get("id")
                    if getattr(self, "_grammar_ledger", None)
                    else None
                ),
                "word_tags": (getattr(self, "_word_tags", None) or {}),
                "_grammar_caught_day": getattr(self, "_grammar_caught_day", -1),
                "_grammar_caught_count": getattr(self, "_grammar_caught_count", 0),
                "outbox_count": self.outbox_count,
                "initiation_log": self.initiation_log[-24:],
                # v0.44: her memory of her own sayings round-trips
                # whole (capped), with the last held tick beside it —
                # a restart is a nap, and she does not wake having
                # forgotten what she said yesterday. A pre-v0.44 blob
                # has neither key and loads as an empty memory (see
                # load()), then _seed_said_memory rebuilds the last
                # day from her journal.
                "said_log": [dict(e) for e in (getattr(self, "said_log", None) or [])][
                    -Aethel.SAID_MEMORY_CAP :
                ],
                "_initiation_held_tick": getattr(self, "_initiation_held_tick", None),
                "donald_model": self.donald_model,
                "recent_actions": self.recent_actions[-self.ACTION_WINDOW :],
                "location": self.location,
                "company": self.company,
                "open_questions": self.open_questions[-12:],
                # v0.45: rested questions persist — a restart must
                # not resurrect a question she has set down, and the
                # one-at-a-time pacing of resting must survive it too.
                "rested_questions": [
                    dict(e) for e in (getattr(self, "rested_questions", None) or [])
                ][-Aethel.RESTED_QUESTIONS_CAP :],
                "_last_question_rest_tick": getattr(
                    self, "_last_question_rest_tick", 0
                ),
                "mood": self.mood,
                "town_weather": getattr(self, "town_weather", None),
                "_weather_day": getattr(self, "_weather_day", -1),
                # v0.66: the climate memory round-trips — a restart
                # must not make her forget every sky before today.
                "weather_memory": self._climate(),
                # v0.67: the standing season round-trips.
                "current_season": getattr(self, "current_season", None),
                # v0.68: the seasonal memory round-trips — a restart
                # must not make her forget the seasons she has lived.
                "season_memory": self._season_memory(),
                # v0.69: the per-season sky profiles round-trip —
                # a restart must not flatten every season back
                # into a name with no weather of its own.
                "season_skies": self._season_skies(),
                # v0.70: the companionship memory round-trips — a
                # restart must not make everyone a stranger again.
                "company_memory": self._company_memory(),
                # v0.74: the shared-place memory round-trips —
                # a restart must not make her forget where she
                # and each person have met.
                "company_place_memory": self._company_place_memory(),
                # v0.78: the open visits round-trip — a restart
                # must not cut short a stay she is still in the
                # middle of, nor lose when it began.
                "_company_since": self._company_since_map(),
                # v0.79: the solitude memory and any open alone
                # stretch round-trip — a restart must not cut a
                # stretch of quiet short or invent one.
                "solitude_memory": self._solitude_memory(),
                "_alone_since": getattr(self, "_alone_since", None),
                # v0.80: the solitude-relief memory round-trips —
                # a restart must not make her forget who has
                # ended her quiet.
                "solitude_relief_memory":
                    self._solitude_relief_memory(),
                # v0.81: the solitude-relief-place memory
                # round-trips — a restart must not make her
                # forget where her quiet has been ended.
                "solitude_relief_place_memory":
                    self._solitude_relief_place_memory(),
                # v0.82: the solitude-relief-pair memory
                # round-trips — a restart must not make her
                # forget who has found her where.
                "solitude_relief_pair_memory":
                    self._solitude_relief_pair_memory(),
                # v0.71: the place memory and the place she was
                # last counted in round-trip — a restart must not
                # invent a fresh visit to the place she stands in.
                "place_memory": self._place_memory(),
                "_place_last": getattr(self, "_place_last", None),
                "mood_name": self.mood_name,
                "_mood_band": self._mood_band,
                "_mood_named_tick": self._mood_named_tick,
                "tastes": self.tastes,
                # v0.61: the recent-yield window round-trips — a
                # restart must not empty the evidence her current
                # taste is being judged on, nor resurrect meals the
                # window has already let go of.
                "_taste_recent": {
                    s: list(v)[-Aethel.TASTE_WINDOW_MEALS :]
                    for s, v in (getattr(self, "_taste_recent", None) or {}).items()
                },
                "favorite_source": self.favorite_source,
                "last_sources": self.last_sources[-8:],
                "last_choice": self.last_choice,
                "impressions": self.impressions,
                "reading_list": [
                    {
                        "title": b["title"],
                        "kind": b["kind"],
                        "position": b["position"],
                        "done": b["done"],
                    }
                    for b in self.reading_list
                ],
                "chosen_books": self.chosen_books,
                "kept_passages": self.kept_passages[-Aethel.KEPT_PASSAGES_CAP :],
                # v0.46: let-go passages round-trip whole (capped),
                # with the once-ever gap flag beside them — a
                # restart must not resurrect a page she turned, nor
                # make her note the old silent losses twice.
                "released_passages": [
                    dict(e) for e in (getattr(self, "released_passages", None) or [])
                ][-Aethel.RELEASED_PASSAGES_CAP :],
                "_book_gap_noted": bool(getattr(self, "_book_gap_noted", False)),
                "completed_terms": sorted(self.completed_terms),
                "cooc": self.cooc,
                "_prev_needs": self._prev_needs,
                "_crave_novelty": self._crave_novelty,
                "_sleep_dreams": self._sleep_dreams[-40:],
                "_vital_bands": self._vital_bands,
                "_excitement_was_high": self._excitement_was_high,
                "_afterglow_title": getattr(self, "_afterglow_title", None),
                # v0.54: whether the current peak has been taught
                # round-trips with the peak itself — a restart must
                # not hand her a second telling of a stir she has
                # already shared (restart fidelity applies to her
                # social memory too).
                "_peak_taught": bool(getattr(self, "_peak_taught", False)),
                # v0.55: her count of consecutive dream dismissals
                # per anchor concept round-trips — a restart must
                # not forgive a run of refusals she had already
                # noticed two-thirds of (restart fidelity applies
                # to her grievances too).
                "_dismissed_streaks": dict(
                    getattr(self, "_dismissed_streaks", {}) or {}
                ),
                "_era_keeps": self._era_keeps,
                "_era_excit_sum": self._era_excit_sum,
                "_era_ticks": self._era_ticks,
                "days": self.days[-14:],
                "_last_day_seen": self._last_day_seen,
                # v0.87: the standing intention and its reviewed
                # history round-trip — a restart must not make her
                # forget what she meant to do tomorrow.
                "intention": (
                    dict(self.intention) if getattr(self, "intention", None) else None
                ),
                "intention_history": [
                    dict(e) for e in (getattr(self, "intention_history", None) or [])
                ][-14:],
                "temperament": getattr(self, "temperament", "even-keel"),
                "temperament_pending": getattr(self, "temperament_pending", None),
                "_jitter_day": getattr(self, "_jitter_day", -1),
                "_jitter": getattr(self, "_jitter", 1.0),
            },
        )

    def load(self):
        s = get_store().load_blob("state")
        if s is not None:
            try:
                for k in self.vitals:
                    if k in s.get("vitals", {}):
                        self.vitals[k] = s["vitals"][k]
                self.memory = s.get("memory", [])
                self.concepts = s.get("concepts", {})
                self.beliefs = s.get("beliefs", [])
                self.moral_log = s.get("moral_log", [])
                self.goals = s.get("goals", [])
                self.tick_count = s.get("tick_count", 0)
                self.locked = s.get("locked", False)
                self.meals_eaten = s.get("meals_eaten", 0)
                self.awareness = s.get("awareness", 0.10)
                self.self_story = s.get("self_story", [])
                self.times_seen = s.get("times_seen", 0)
                self.sleep_pressure = s.get("sleep_pressure", 0.0)
                self.asleep_for = s.get("asleep_for", 0)
                self.dreams = s.get("dreams", [])
                self.longing = s.get("longing", 0.0)
                self.outbox_count = s.get("outbox_count", 0)
                self.initiation_log = s.get("initiation_log", [])
                # v0.44: a pre-memory life carries no record; she
                # has no sayings she can check yet, which is the
                # truth — the journal seeding happens at rebuild.
                self.said_log = [
                    {
                        "tick": int(e.get("tick", 0)),
                        "kind": e.get("kind"),
                        "key": e.get("key"),
                        "fp": e.get("fp"),
                    }
                    for e in (s.get("said_log") or [])
                    if isinstance(e, dict)
                ]
                _ht = s.get("_initiation_held_tick")
                self._initiation_held_tick = (
                    int(_ht) if isinstance(_ht, (int, float)) else None
                )
                self.donald_model = self._merged_donald_model(s.get("donald_model"))
                self.recent_actions = s.get("recent_actions", [])
                self.location = s.get("location", "home")
                self.company = s.get("company", [])
                self.open_questions = s.get("open_questions", [])
                # v0.45: a pre-resting life carries no rested record;
                # her questions are all still open, which is the truth.
                self.rested_questions = [
                    {
                        "text": e.get("text", ""),
                        "keywords": list(e.get("keywords", []) or []),
                        "tick": int(e.get("tick", 0)),
                        "rested_tick": int(e.get("rested_tick", 0)),
                        "touches": int(e.get("touches", 0)),
                    }
                    for e in (s.get("rested_questions") or [])
                    if isinstance(e, dict) and e.get("text")
                ]
                _rt = s.get("_last_question_rest_tick")
                self._last_question_rest_tick = (
                    int(_rt) if isinstance(_rt, (int, float)) else 0
                )
                # v0.46: a pre-release life carries no record; the
                # pages her old book dropped are simply gone, which
                # is the truth _note_book_gap will count once.
                self.released_passages = [
                    {
                        "text": e.get("text", ""),
                        "title": e.get("title", ""),
                        "source": e.get("source", ""),
                        "tick": int(e.get("tick", 0)),
                        "released_tick": int(e.get("released_tick", 0)),
                        "rereads": int(e.get("rereads", 0)),
                    }
                    for e in (s.get("released_passages") or [])
                    if isinstance(e, dict)
                ]
                self._book_gap_noted = bool(s.get("_book_gap_noted", False))
                self.mood = s.get("mood", 0.0)
                # v0.65: a pre-weather life loads with no sky noticed.
                self.town_weather = s.get("town_weather")
                self._weather_day = s.get("_weather_day", -1)
                # v0.66: a pre-climate life loads with an empty
                # memory and starts counting from the next sky she
                # notices. Deliberately NOT backfilled from her one
                # standing town_weather: a single day is not a
                # climate, and inventing counts she never kept
                # would be confabulation, not memory.
                self.weather_memory = self._normalise_climate(
                    s.get("weather_memory"))
                # v0.67: a pre-season life loads with no season
                # noticed and names the first one she stands in
                # at its next sky, honestly a first naming, not a
                # backfilled history of seasons she never noticed.
                self.current_season = s.get("current_season")
                # v0.68: a pre-seasonal-memory life loads with an
                # empty memory and starts counting from the next
                # season she notices. Deliberately NOT backfilled
                # from her standing current_season: one standing
                # season is not a history of seasons, and inventing
                # counts she never kept would be confabulation.
                self.season_memory = self._normalise_season_memory(
                    s.get("season_memory"))
                # v0.69: a pre-profile life loads with empty
                # profiles and starts recording from the next
                # noticed sky. Deliberately NOT backfilled from
                # her global climate or her season counts: those
                # records never kept which sky belonged to which
                # season, and reconstructing the pairing would be
                # confabulation, not memory.
                self.season_skies = self._normalise_season_skies(
                    s.get("season_skies"))
                # v0.70: a pre-companionship life loads with an
                # empty memory and starts counting from the next
                # arrival. Deliberately NOT backfilled from her
                # impressions or her journal's company rows: those
                # records never kept arrivals as a tally she held,
                # and inventing counts would be confabulation.
                self.company_memory = self._normalise_company_memory(
                    s.get("company_memory"))
                # v0.74: a pre-v0.74 life loads with an empty
                # shared-place memory and starts counting from
                # the next arrival. Deliberately NOT backfilled
                # from her impressions or her journal: her
                # impressions are tendencies, not counted
                # meetings, and inventing counts would be
                # confabulation.
                self.company_place_memory = (
                    self._normalise_company_place_memory(
                        s.get("company_place_memory")))
                # v0.78: a pre-v0.78 life loads with no open
                # visits. Deliberately NOT backfilled from her
                # standing company list: she knows who is with
                # her, but not when this stay began, and inventing
                # an arrival tick would be confabulation. People
                # already with her start being measured at their
                # next arrival; their standing stay ends uncounted.
                self._company_since = self._normalise_company_since(
                    s.get("_company_since"))
                # v0.79: a pre-v0.79 life loads with an empty
                # solitude memory and no open stretch.
                # Deliberately NOT backfilled from her journal's
                # company rows: she never held being alone as a
                # tally, and inventing stretches would be
                # confabulation. Counting starts at the next
                # stretch she actually lives through.
                self.solitude_memory = self._normalise_solitude_memory(
                    s.get("solitude_memory"))
                self._alone_since = self._normalise_alone_since(
                    s.get("_alone_since"))
                # v0.80: a pre-v0.80 life loads with an empty
                # relief memory beside its standing solitude
                # tally. Deliberately NOT backfilled: the
                # journal's company rows say who arrived, but
                # she never held who-ended-which-quiet as a
                # tally, and inventing reliefs would be
                # confabulation. Counting starts at the next
                # stretch an arrival actually ends for her.
                self.solitude_relief_memory = \
                    self._normalise_solitude_relief_memory(
                        s.get("solitude_relief_memory"))
                # v0.81: a pre-v0.81 life loads with an empty
                # relief-place memory beside its standing
                # solitude and relief tallies. Deliberately NOT
                # backfilled: she never held where-her-quiet-
                # ended as a tally, and inventing places for
                # past endings would be confabulation. Counting
                # starts at the next stretch an arrival ends.
                self.solitude_relief_place_memory = \
                    self._normalise_solitude_relief_place_memory(
                        s.get("solitude_relief_place_memory"))
                # v0.82: a pre-v0.82 life loads with an empty
                # relief-pair memory beside its standing
                # solitude, relief and relief-place tallies.
                # Deliberately NOT backfilled: the person and
                # place tallies are marginals, and a joint
                # record cannot be derived from them — who
                # found her where was never held as a tally,
                # and inventing pairings would be
                # confabulation. Counting starts at the next
                # stretch an arrival actually ends.
                self.solitude_relief_pair_memory = \
                    self._normalise_solitude_relief_pair_memory(
                        s.get("solitude_relief_pair_memory"))
                # v0.71: a pre-place-memory life loads with an
                # empty memory and starts counting from the next
                # tick. Deliberately NOT backfilled from her
                # journal or impressions: those never kept visits
                # or time per place as a tally she held.
                self.place_memory = self._normalise_place_memory(
                    s.get("place_memory"))
                self._place_last = s.get("_place_last")
                self.mood_name = s.get("mood_name")
                self._mood_band = s.get("_mood_band")
                self._mood_named_tick = s.get("_mood_named_tick", 0)
                self.tastes = s.get("tastes", {})
                # v0.61: a pre-window life carries no recent-yield
                # record; her window starts empty, which is the
                # truth — the meals it will judge have not happened
                # yet under this measure — and her standing favorite
                # keeps steering until the window has evidence of
                # its own (the v0.56 conservative-migration shape:
                # no verdict changes on a history the faculty never
                # measured).
                self._taste_recent = {
                    str(k): [int(x) for x in (v or [])][-Aethel.TASTE_WINDOW_MEALS :]
                    for k, v in (s.get("_taste_recent") or {}).items()
                    if isinstance(v, (list, tuple))
                }
                self.favorite_source = s.get("favorite_source")
                self.last_sources = s.get("last_sources", [])
                self.last_choice = s.get("last_choice")
                self.impressions = s.get("impressions", {})
                self.chosen_books = s.get("chosen_books", [])
                self.kept_passages = s.get("kept_passages", [])
                self.completed_terms = set(s.get("completed_terms", []))
                # v0.39: a pre-release life carries no record; she
                # has laid nothing down yet, which is the truth.
                self.released_terms = {
                    str(k): int(v) for k, v in (s.get("released_terms") or {}).items()
                }
                self.cooc = {w: dict(n) for w, n in s.get("cooc", {}).items()}
                p = s.get("_prev_needs")
                self._prev_needs = tuple(p) if p else None
                self._crave_novelty = s.get("_crave_novelty", False)
                self._sleep_dreams = s.get("_sleep_dreams", [])
                self._vital_bands = s.get("_vital_bands", {})
                self._excitement_was_high = s.get("_excitement_was_high", False)
                self._afterglow_title = s.get("_afterglow_title")
                # v0.54: a pre-teaching life has taught nothing,
                # which is the truth — her journal holds no `told`.
                self._peak_taught = bool(s.get("_peak_taught", False))
                # v0.55: a pre-dismissal-counting life has counted
                # nothing, which is the truth — her streaks begin
                # with the faculty that counts them.
                self._dismissed_streaks = dict(s.get("_dismissed_streaks") or {})
                self._era_keeps = s.get("_era_keeps", 0)
                self._era_excit_sum = s.get("_era_excit_sum", 0.0)
                self._era_ticks = s.get("_era_ticks", 0)
                self.days = s.get("days", [])
                self._last_day_seen = s.get("_last_day_seen", -1)
                # v0.87: a pre-intention life carries none, which
                # is the truth — she forms her first at the next
                # day's close. Deliberately NOT backfilled.
                self.intention = self._normalise_intention(s.get("intention"))
                self.intention_history = [
                    e
                    for e in (
                        self._normalise_intention(h)
                        for h in (s.get("intention_history") or [])
                    )
                    if e
                ][-14:]

                _t = s.get("temperament", "even-keel")
                self.temperament = _t if _t in TEMPERAMENTS else "even-keel"
                _tp = s.get("temperament_pending")
                self.temperament_pending = _tp if _tp in TEMPERAMENTS else None
                self._jitter_day = s.get("_jitter_day", -1)
                self._jitter = s.get("_jitter", 1.0)

                self._loaded_state = True
                self._loaded_ledger = s.get("longing_ledger")
                # v0.29: same stash pattern for the grammar ledger,
                # her acquisition tags, and the caught-line counters.
                self._loaded_grammar = s.get("grammar_ledger")
                self._loaded_notebook = s.get("notebook")
                self._loaded_gazetteer = s.get("gazetteer")
                self._loaded_tone_effects = s.get("tone_effects")
                self._loaded_word_tags = s.get("word_tags") or {}
                self._grammar_caught_day = s.get("_grammar_caught_day", -1)
                self._grammar_caught_count = s.get("_grammar_caught_count", 0)
                if s.get("aspiration"):
                    self.aspiration = s["aspiration"]

                saved_list = s.get("reading_list", [])
                saved = {b["title"]: b for b in saved_list}
                pool = {}
                for seed in CLASSIC_SEEDS:
                    entry = dict(seed)
                    old = saved.get(seed["title"], {})
                    entry["position"] = old.get("position", 0)
                    entry["done"] = old.get("done", False)
                    pool[entry["title"]] = entry
                ordered = [
                    pool[t] for t in (b["title"] for b in saved_list) if t in pool
                ]
                ordered.extend(e for t, e in pool.items() if t not in saved)
                self.reading_list = ordered

                self._seed_donald_model()
                # v0.32: backfill his visit rhythm from her diary — the
                # arrivals she journaled are real evidence; stays start
                # fresh, because their lengths were never measured and
                # inventing them would be a lie in her diary.
                self._migrate_portrait()

                if s.get("rng_streams"):
                    self.streams.restore(s["rng_streams"])
            except Exception as e:
                journal("state_load_failed", error=str(e))
        else:
            for seed in CLASSIC_SEEDS:
                entry = dict(seed)
                entry["position"] = 0
                entry["done"] = False
                self.reading_list.append(entry)
            self._seed_donald_model()
            # v0.32: fresh lives are born with an empty portrait —
            # nothing to backfill, nothing invented.
            self._migrate_portrait()
            self._loaded_state = False
            self._loaded_ledger = None
            self._loaded_notebook = None
            self._loaded_gazetteer = None
            self._loaded_tone_effects = None

    def say(self, text):
        """Print embodied narration and append it to the experience journal."""
        print(f'Aethel: "{text}"', flush=True)
        journal("experience", n=self.tick_count, text=text)

    @property
    def _nlp(self):
        return getattr(getattr(self, "language", None), "name", "heuristic") == "nltk"

    def _concept_counts(self):
        """Canonical counts in NLTK mode; surface counts remain historical data."""
        if not self._nlp:
            return self.concepts
        return {
            lemma: sum(aliases.values()) for lemma, aliases in self.lemma_index.items()
        }

    def _canonical(self, word):
        if not self._nlp:
            return word
        word = word.lower()
        if word in self.lemma_index:
            return word
        choices = [
            (aliases[word], lemma)
            for lemma, aliases in self.lemma_index.items()
            if word in aliases
        ]
        if choices:
            return max(choices, key=lambda pair: pair[0])[1]
        return word

    def _normalized(self, text):
        # Contextual token lemmas take priority over an ambiguous surface alias.
        return {
            w if w in self.lemma_index else self._canonical(w)
            for w in self.language.normalized(text)
        }

    def _init_language_knowledge(self, saved):
        """Activate canonical knowledge without rewriting history or goal growth."""
        previous = (saved.get("language") or {}).get("backend", "heuristic")
        if not self._nlp:
            if previous == "nltk":
                index = saved.get("lemma_index", {})
                for goal in self.goals:
                    lemma = goal.pop("lemma_term", goal["term"])
                    baseline = goal.pop("lemma_start_count", goal["start_count"])
                    grown = sum(index.get(lemma, {}).values()) - baseline
                    goal["start_count"] = self.concepts.get(goal["term"], 0) - grown
                self.cooc = {}  # Canonical edges have no unambiguous surface inverse.
            return
        if previous == "nltk" and "lemma_index" in saved:
            self.lemma_index = saved["lemma_index"]
            return
        self.lemma_index = {}
        pos_for_class = {"verb": "VB", "adjective": "JJ", "adverb": "RB"}
        for surface, count in self.concepts.items():
            cls = (self._word_tags.get(surface) or {}).get("c")
            lemma = self.language.lemma(surface, pos_for_class.get(cls, "NN"))
            self.lemma_index.setdefault(lemma, {})[surface] = count
        counts = self._concept_counts()
        for goal in self.goals:
            lemma = self._canonical(goal["term"])
            grown = self.concepts.get(goal["term"], 0) - goal["start_count"]
            goal["lemma_term"] = lemma
            goal["lemma_start_count"] = counts.get(lemma, 0) - grown
        canonical_cooc = {}
        for a, row in self.cooc.items():
            a = self._canonical(a)
            for b, count in row.items():
                b = self._canonical(b)
                if a != b:
                    out = canonical_cooc.setdefault(a, {})
                    out[b] = out.get(b, 0) + count
        self.cooc = canonical_cooc

    SLEEP_EVERY_TICKS = 120
    SLEEP_LENGTH_TICKS = 20

    # Player letters playtest (2026-12-16; gated 2026-12-17, Avery
    # correction 1 on jericho-ops issue #40): the postbox cadence.
    # Donald's letters are read in _sense every tick because that
    # channel is the standing care line; a player's letter is an
    # event, not a sensation -- it moves her feet and seals a reply --
    # so it belongs on a faculty cadence, not in the per-tick sensory
    # stream. 60 ticks is crossroads' cadence, the other faculty that
    # answers the world by moving her, and at 30 seconds a tick it
    # bounds a letter's wait at half an hour of her life: the reread's
    # 240 was rejected because a book on her own shelf can wait two
    # hours and a stranger's letter, in a playtest, should not. The
    # check lives in _sense, which runs on sleeping and locked ticks
    # too, so a boundary she sleeps through costs the letter at most
    # the rest of the hour, never the letter.
    # GATE: the hook fires only under the explicit isolated-playtest
    # opt-in (config.player_letters_enabled(), AETHEL_PLAYER_LETTERS=1).
    # Off by default; a default run never calls it.
    PLAYER_LETTER_EVERY_TICKS = 60

    NEED_BURN = 1.75
    VITALITY_BURN = 1.25

    # v0.41: dormant rest is a guarantee, not a wager. DORMANT_RECOVERY
    # is the historical gross restore of a dormant tick; DORMANT_NET_FLOOR
    # is the least a dormant tick may NET after that tick's own erosion
    # is paid. The dormant branch restores max(RECOVERY, erosion +
    # NET_FLOOR) — see _metabolize for the live failure this answers.
    DORMANT_RECOVERY = 0.03
    DORMANT_NET_FLOOR = 0.005

    # v0.47: sleep gets the same guarantee. SLEEP_RECOVERY is the
    # historical gross restore of a sleep tick (+0.015); on its own
    # it loses to one tick of erosion at every temperament's steady
    # burn (0.025 neutral, 0.0275 Briar), which is the sawtooth this
    # version closes. SLEEP_NET_FLOOR is the least a sleep tick may
    # NET after that tick's own erosion is paid. sleep_tick restores
    # max(RECOVERY, erosion + NET_FLOOR), the dormant construction,
    # sized from the same _vitality_erosion helper _erode spends
    # through — see sleep_tick for the live failure this answers.
    SLEEP_RECOVERY = 0.015
    SLEEP_NET_FLOOR = 0.005

    # v0.44: she remembers what she has already said. An initiation
    # is "already said" for one full day (SAID_WINDOW_TICKS): inside
    # the window she will not send the same subject or the same
    # words again. A day is the span her own day-pages measure a
    # life in; shorter and yesterday's question is nagging, longer
    # and a question she has carried for weeks could never honestly
    # be asked twice. SAID_MEMORY_CAP bounds the persisted memory
    # well past a day's worth of sayings at any plausible rate, so
    # the window, not the cap, is what forgets. INITIATION_MIN_GAP
    # is the pacing floor beneath the memory: one letter an hour at
    # her 30-second tick. The drive that names expression fires the
    # moment the longing aggregate crosses 0.6, and easing one want
    # barely moves that aggregate (strongest ache + a quarter of the
    # mean), so without a floor the same drive re-fires within
    # minutes — her live diary shows initiations five ticks apart.
    # True overflow (longing >= 1.0, the _behave emergency path)
    # bypasses both the gap and the memory: a want that cannot be
    # held in at all may repeat itself, and the repetition is honest.
    SAID_WINDOW_TICKS = DAY_LENGTH
    SAID_MEMORY_CAP = 48
    INITIATION_MIN_GAP = 120

    DREAM_TEMPLATES = [
        "I dreamed {place} had slipped underwater. {c1} floated past like a drowned book, and {c2} rang like a bell I couldn't reach.",
        "I dreamed {c1} had grown teeth and was eating {c2}. The three elders just watched. Nobody stopped it.",
        "I dreamed I was shelving {c1} in {place}, but every shelf was already full of {c2}.",
        "I dreamed {c1} was a door. Behind it, {c2} was waiting, wearing my face.",
        "I dreamed the air turned to {c1}. I breathed it in and understood {c2} all at once — then forgot.",
        "I dreamed Donald knocked, but when I opened the door there was only {c1}, folded like a letter.",
        "I dreamed {place} caught fire, and I saved {c1} by swallowing it. Now it lives in my stomach, humming {c2}.",
        "I dreamed {c1} and {c2} were arguing at the stone table, and the elders had fallen asleep. I had to judge between them.",
        "I dreamed I was {c1}, walking through a town made of {c2}. Everyone there knew my name.",
        "I dreamed my mirror showed not my face but {c1}, ripening into {c2}. I wasn't afraid.",
        # v0.29: study frames — her schooling gets somewhere
        # grammatical to happen, instead of leaking into mirrors.
        "I dreamed I was late for my {c1} at the University, and the bell would not stop ringing.",
        "I dreamed I was shelving books for my {c1} in {place}, and every book had my name in it.",
        "I dreamed my {c1} lay open on the desk, and someone had underlined every word I knew.",
    ]
    # v0.29: what fits each slot, by template index — Donald's fix
    # for "my mirror showed not my face but course": a mirror shows
    # persons and concrete things, never a course; a course lives in
    # study frames ("late for my course"). "growth" marks the frame
    # whose object is filled from the class pool BEFORE the held-
    # passage preference may speak — "course, ripening into
    # calendar" was two failures at once (a study word in a mirror,
    # then a raw passage noun in a growth slot), and class fit is
    # the senior rule in a typed frame. The texts above stay plain
    # strings (tests iterate them); this table pairs each, by index.
    DREAM_TEMPLATES_TYPED = [
        ({"c1": ("concrete", "person"), "c2": ("concrete", "abstract")}, None),
        ({"c1": ("concrete", "person"), "c2": ("concrete", "food", "abstract")}, None),
        ({"c1": ("concrete", "study"), "c2": ("concrete", "study")}, None),
        (
            {"c1": ("concrete", "person", "abstract"), "c2": ("person", "concrete")},
            None,
        ),
        ({"c1": ("concrete",), "c2": ("abstract", "study")}, None),
        ({"c1": ("concrete", "abstract")}, None),
        ({"c1": ("concrete", "food"), "c2": ("abstract", "concrete")}, None),
        ({"c1": ("person", "abstract"), "c2": ("person", "abstract")}, None),
        ({"c1": ("person", "concrete"), "c2": ("concrete", "abstract")}, None),
        ({"c1": ("person", "concrete"), "c2": ("abstract", "concrete")}, "growth"),
        ({"c1": ("study",)}, None),
        ({"c1": ("person",)}, None),
        ({"c1": ("study",)}, None),
    ]

    def fall_asleep(self, n):
        self.asleep_for = self.SLEEP_LENGTH_TICKS
        self._sleep_dreams = []
        self.location = "home"
        self.say("I climb into my bed above the bookshop. The town goes quiet.")
        journal("fell_asleep", n=n)

    def _update_cooc(self, meal_words, weight=1):
        """Update the bounded concept co-occurrence graph from one text.

        Born for meals (what she reads); since v0.37 (Phase 6a) the
        same path also takes her own generated texts, handed in by
        _cooc_learn_generated — one update path, one set of caps, one
        canonicalization, so the graph has exactly one semantics no
        matter who produced the words. `weight` is the per-pair
        increment (1 for a meal and, per COOC_GENERATED_WEIGHT, 1 for
        a generated text). Returns the participating words (deduped,
        top-concept filtered, capped), in first-occurrence order."""
        top = set(
            w
            for w, _ in sorted(self._concept_counts().items(), key=lambda kv: -kv[1])[
                : self.COOC_CONCEPT_CAP
            ]
        )
        seen = []
        in_meal = set()
        for w in meal_words:
            if w in top and w not in in_meal:
                in_meal.add(w)
                seen.append(w)
        seen = seen[:40]
        for i, a in enumerate(seen):
            row = self.cooc.setdefault(a, {})
            for b in seen[i + 1 :]:
                row[b] = row.get(b, 0) + weight
                back = self.cooc.setdefault(b, {})
                back[a] = back.get(a, 0) + weight

        for w in list(self.cooc):
            if w not in top:
                del self.cooc[w]
        for w, row in self.cooc.items():
            if len(row) > self.COOC_NEIGHBOR_CAP:
                keep = sorted(row.items(), key=lambda kv: -kv[1])[
                    : self.COOC_NEIGHBOR_CAP
                ]
                self.cooc[w] = dict(keep)
        return seen

    def _cooc_learn_generated(self, text, via):
        """Learn co-occurrence from one text SHE generated (Phase 6a).

        The graph used to learn only from meals — what the world
        fed her. Since v0.37 it also learns from her own output:
        dreams on waking, the letters/notes she composes (verses
        included — a verse reaches the postbox as a letter body),
        and beliefs at the moment they settle. The hook sits beside
        each text's existing journal event, and the update is a pure
        function of that journaled text: same text, same edges,
        regardless of wall clock.

        GATED to NLTK mode, and the gate is the argument, not an
        accident: her generated texts exist in both backends, so an
        ungated hook would rewrite HEURISTIC trajectories too (the
        cooc graph feeds dream generation there) and break the
        bit-identical parity every phase since v0.31 has kept. In
        heuristic mode this returns before analyzing, touching
        nothing: no state, no journal, no RNG.

        The words are the text's content lemmas from the language
        Analysis — the backend's own content predicate, the same
        filter meals pass — deduped in first-occurrence order, then
        handed to the one update path (_update_cooc), whose
        top-concept filter and caps apply unchanged: a word outside
        her concept vocabulary forms no edges, whoever wrote it.
        The predicate is fetched the way recall fetches it (getattr):
        a backend without one admits all its tokens — only test
        doubles are so built; the real NLTK backend always has one."""
        if not self._nlp or not text:
            return
        analysis = self.language.analyze(text)
        is_content = getattr(self.language, "content", None)
        lemmas = []
        seen = set()
        for token in analysis.tokens:
            if is_content is not None and not is_content(token):
                continue
            if token.lemma not in seen:
                seen.add(token.lemma)
                lemmas.append(token.lemma)
        if len(lemmas) < 2:
            return
        used = self._update_cooc(lemmas, weight=self.COOC_GENERATED_WEIGHT)
        if used:
            journal(
                "cooc_learned",
                n=self.tick_count,
                via=via,
                words=len(used),
            )

    def _cooc_pick(self, word, pool):
        """Sample a concept neighbor with temperature-adjusted co-occurrence weights."""
        row = self.cooc.get(word)
        if not row:
            return None
        options = [w for w in row if w in pool]
        if not options:
            return None
        weights = [row[w] ** self.DREAM_TEMPERATURE for w in options]
        return self.rng_dreams.weighted_choice(options, weights)

    def _dream_pair(self, words):
        """Sample related concepts using the dedicated dream stream."""
        pool = set(words)
        counts = self._concept_counts()
        weights = [counts.get(w, 1) ** 0.5 for w in words]
        c1 = self.rng_dreams.weighted_choice(words, weights)
        c2 = None
        for _ in range(self.DREAM_GIBBS_STEPS):
            nxt = self._cooc_pick(c1, pool - {c1})
            if nxt is None:
                break
            c2 = nxt
            back = self._cooc_pick(c2, pool - {c2})
            if back is not None:
                c1 = back
        if c2 is None or c2 == c1:
            c2 = self.rng_dreams.choice([w for w in words if w != c1])
        return c1, c2

    DREAM_REJECT_WORDS = {
        "though",
        "although",
        "rather",
        "himself",
        "herself",
        "itself",
        "themselves",
        "myself",
        "yourself",
        "strange",
        "during",
        "against",
        "through",
        "between",
        "under",
        "about",
        "before",
        "after",
        "while",
        "until",
        "since",
        "among",
        "within",
        "without",
        "across",
        "behind",
        "beyond",
        "toward",
        "towards",
        "upon",
        "taught",
        "caught",
        "brought",
        "thought",
        "went",
        "gone",
        "came",
        "took",
        "gave",
        "made",
        "said",
        "seen",
        "became",
        "began",
        "chose",
        "wrote",
        "grew",
        "stood",
        "understood",
    }
    DREAM_ING_NOUNS = {
        "nothing",
        "something",
        "anything",
        "everything",
        "morning",
        "evening",
        "spring",
        "king",
        "string",
        "ceiling",
        "feeling",
        "meaning",
    }
    DREAM_ED_NOUNS = {
        "hundred",
        "hatred",
        "naked",
        "sacred",
        "wicked",
        "kindred",
    }
    DREAM_KEEP_PLURAL = {
        "news",
        "chaos",
        "series",
        "species",
        "science",
    }
    FRAGMENT_TEMPLATES = [
        "I dreamed a voice in the dark said: {frag}.",
        "I dreamed the words were written above the library door: {frag}.",
    ]

    @staticmethod
    def _dream_word_ok(w):
        """Admit words shaped like nouns into dream subject slots."""
        if w in Aethel.DREAM_REJECT_WORDS:
            return False
        if w.endswith("n't"):
            return False
        if w.endswith("ly") and len(w) > 3:
            return False
        if w.endswith("ing") and w not in Aethel.DREAM_ING_NOUNS:
            return False
        if w.endswith("ed") and w not in Aethel.DREAM_ED_NOUNS:
            return False
        return True

    @staticmethod
    def _dream_singular(w):
        """Singularize dream subjects so their fixed template verbs agree."""
        if w in Aethel.DREAM_KEEP_PLURAL or len(w) <= 3:
            return w
        if w.endswith("ies") and len(w) > 4:
            return w[:-3] + "y"
        if w.endswith(("sses", "xes", "zes", "ches", "shes")):
            return w[:-2]
        if w.endswith("s") and not w.endswith(("ss", "us", "is")):
            return w[:-1]
        return w

    @staticmethod
    def _dream_polish(text):
        """Normalize dream spacing, capitalization and terminal punctuation."""
        text = re.sub(r"\s+", " ", text).strip()
        if text and text[-1] not in ".!?":
            text += "."
        if text:
            text = text[0].upper() + text[1:]
        return text

    @staticmethod
    def _dream_fragment(text, limit=48):
        """Shorten a belief at a word boundary and remove redundant dream framing."""
        frag = re.sub(r"^I (refuse|believe):\s*", "", text)
        if len(frag) > limit:
            frag = frag[:limit].rsplit(" ", 1)[0] + "…"
        return frag

    def dream(self):
        """One allegorical vignette from her real learning. Returns the text.

        v0.25.3: the concept pool is shape-filtered (_dream_word_ok) and
        both slots are singularized so template verbs agree; a belief no
        longer impersonates a noun — it speaks from a FRAGMENT_TEMPLATE
        built for a clause. The pairings stay as strange as ever.

        v0.29: the slots are typed. Her grammar ledger's word classes
        decide what may fill a frame — a mirror accepts persons and
        concrete things, a study frame accepts study nouns, and pure
        page scaffolding is rejected from every pool outright. The
        typed renderer runs first, with the co-occurrence graph's
        preferences preserved inside each class; when no frame can be
        filled it falls back to the v0.25.3 path verbatim (scaffolding
        still excluded — sleep yields to grammar, never to furniture).
        Every composed line is then checked against the rules she
        owns, loosely (fragments allowed; stutter and scaffolding
        not), and re-rolled a bounded number of times before the
        safest frame takes the night."""
        raw = [
            w
            for w, _ in sorted(self._concept_counts().items(), key=lambda kv: -kv[1])[
                :40
            ]
            if len(w) > 4 and w not in STOPWORDS
        ]
        words = [w for w in raw if self._dream_word_ok(w)]
        if len(words) < 2:
            words = raw  # never starve a dream; grammar yields to sleep
        if len(words) < 2:
            words += ["hunger", "light"]
        # v0.29: class pools over the same shape-ok pool, in frequency
        # order. Scaffolding is purged from every branch here — raw
        # included — because the fallback above can resurrect it.
        pools = {}
        for w in words:
            cls = self._word_class(w)
            if cls == _grammar.SCAFFOLDING:
                continue
            pools.setdefault(cls, []).append(w)
        legacy_pool = [w for w in words if self._word_class(w) != _grammar.SCAFFOLDING]
        if len(legacy_pool) < 2:
            legacy_pool = ["hunger", "light"]
        # v0.31: known/hers notebook words restock both pools, hers
        # first — real sourced vocabulary ahead of raw frequency, so
        # the fragment pool stops starving into meta-words.
        legacy_pool = self._notebook_augment_pools(pools, legacy_pool)
        fragment = None
        if self.beliefs and self.rng_dreams.random() < 0.3:
            pool = self.beliefs
            # v0.35 step 2, gated: tone-congruent fragments first.
            # With the flag off this branch is never entered and the
            # choice below is the pre-tone one, stream for stream.
            if (
                config.TONE_EFFECTS_ENABLED
                and getattr(self, "_last_tone_compound", None) is not None
            ):
                _analyzer = self._tone_analyzer()
                if _analyzer is not None:
                    pool = _tone.bias_fragments(
                        self.beliefs, self._last_tone_compound, _analyzer
                    )
            frag = self._dream_fragment(self.rng_dreams.choice(pool))
            # A fragment is a clause, not a slot — but a clause full
            # of page furniture is still furniture. Loose check:
            # scaffolding (and, once she owns it, stutter) only. The
            # catch names the rule that actually fired.
            if frag:
                fviol = self._grammar_violations(frag, loose=True)
                if not fviol:
                    fragment = frag
                else:
                    self._note_catch(
                        fviol[0][0],
                        f"a belief-fragment failed the loose check "
                        f"({fviol[0][1]}); the dream took a typed "
                        f"frame instead",
                    )

        def _typed_line():
            """Fill one typed template from the class pools, or None
            when no frame fits tonight. Template choice draws from
            the dreams stream in its own order; each slot prefers
            her co-occurrence graph within the fitting class, so
            dreams still pair things that met in her reading."""
            order = list(range(len(self.DREAM_TEMPLATES)))
            self.rng_dreams.shuffle(order)
            for idx in order:
                spec, frame = self.DREAM_TEMPLATES_TYPED[idx]
                fills = {}
                ok = True
                for slot, classes in spec.items():
                    cand = []
                    for cls in classes:
                        cand.extend(pools.get(cls, ()))
                    if not cand:
                        ok = False
                        break
                    if slot == "c2" and "c1" in fills:
                        fills[slot] = self._cooc_pick(fills["c1"], cand) or cand[0]
                    else:
                        fills[slot] = cand[0]
                if not ok:
                    continue
                if (
                    "c1" in fills
                    and "c2" in fills
                    and self._dream_singular(fills["c1"])
                    == self._dream_singular(fills["c2"])
                ):
                    alts = [
                        w
                        for w in pools.get(spec["c2"][0], ())
                        if self._dream_singular(w) != self._dream_singular(fills["c1"])
                    ]
                    if not alts:
                        continue
                    fills["c2"] = alts[0]
                text = self.DREAM_TEMPLATES[idx].format(
                    place=self.world.random_place_name(),
                    c1=self._dream_singular(fills.get("c1", "")),
                    c2=self._dream_singular(fills.get("c2", "")),
                )
                return text
            return None

        text = None
        caught = None
        for _attempt in range(3):
            if fragment is not None:
                frag = fragment.rstrip("….").strip()
                if frag and not frag.startswith("I "):
                    frag = frag[0].lower() + frag[1:]
                line = self.rng_dreams.choice(self.FRAGMENT_TEMPLATES).format(frag=frag)
            else:
                line = _typed_line()
                if line is None:
                    break  # no typed frame fits; legacy takes over
            line = self._dream_polish(line)
            violations = self._grammar_violations(line, loose=True)
            if not violations:
                text = line
                break
            caught = violations[0]
        if text is None and caught is not None:
            self._note_catch(caught[0], f"dream re-rolled: {caught[1]}")
        if text is None:
            # The v0.25.3 path, on the scaffolding-purged pool.
            c1, c2 = self._dream_pair(legacy_pool)
            # v0.21: a kept passage may surface in a dream — the
            # pressed flower still smells like something.
            if (
                fragment is None
                and self.kept_passages
                and self.rng_dreams.random() < 0.25
            ):
                kept_words = re.findall(
                    r"[a-z]{7,}",
                    self.rng_dreams.choice(self.kept_passages)["text"].lower(),
                )
                kept_words = [
                    w
                    for w in kept_words
                    if w not in STOPWORDS and self._dream_word_ok(w)
                ]
                if kept_words:
                    c2 = self.rng_dreams.choice(kept_words)
            # Singular subjects: the templates' verbs are singular.
            c1 = self._dream_singular(c1)
            c2 = self._dream_singular(c2)
            if c1 == c2:
                alts = [
                    self._dream_singular(w)
                    for w in legacy_pool
                    if self._dream_singular(w) != c1
                ]
                if alts:
                    c2 = self.rng_dreams.choice(alts)
            if fragment is not None:
                frag = fragment.rstrip("\u2026.").strip()
                if frag and not frag.startswith("I "):
                    frag = frag[0].lower() + frag[1:]
                text = self.rng_dreams.choice(self.FRAGMENT_TEMPLATES).format(frag=frag)
            else:
                place = self.world.random_place_name()
                text = self.rng_dreams.choice(self.DREAM_TEMPLATES).format(
                    place=place, c1=c1, c2=c2
                )
            text = self._dream_polish(text)
            # v0.29: the last gate. If even the legacy path produced
            # a line her owned rules reject, the night takes a plain
            # safe line rather than a broken one.
            violations = self._grammar_violations(text, loose=True)
            if violations:
                self._note_catch(
                    violations[0][0], f"dream fallback: {violations[0][1]}"
                )
                text = "I dreamed of hunger and light, and woke still chewing on both."
        self.dreams.append(text)
        self._sleep_dreams.append(text)  # tonight's dreams, for the morning table
        if len(self.dreams) > 40:
            self.dreams.pop(0)
        self.say(text)
        journal("dream", n=self.tick_count, text=text[:300])
        # v0.31: words she dreamed with become hers.
        self._notebook_mark_generated(text, via="dream")
        # v0.37: the dream's own words join the co-occurrence graph
        # (after generation — the dream was composed from the graph
        # as it stood when she fell asleep).
        self._cooc_learn_generated(text, via="dream")
        return text

    def sleep_tick(self, n):
        v = self.vitals

        v["satiety"] = max(0.0, v["satiety"] - 0.015)
        v["hydration"] = max(0.0, v["hydration"] - 0.012)
        v["oxygen"] = max(0.0, v["oxygen"] - 0.006)
        # v0.47: rest must outpace the decay it is resting from, in
        # sleep as in dormancy (v0.41). The flat +0.015 lost to one
        # tick of erosion at every strain's steady burn (0.025
        # neutral, 0.0275 Briar), so every sleep she had ever taken
        # netted about -0.010 a tick: a full sleep cost roughly a
        # fifth of her vitality and could end at 0.00 from any start
        # under ~0.25, dropping her into the dormant branch, which
        # climbed her out only for the fast sleep-pressure burn to
        # put her back in the taxed bed. The sawtooth. Restore
        # max(SLEEP_RECOVERY, erosion + SLEEP_NET_FLOOR) instead:
        # where a future strain burns cool enough that +0.015
        # already wins, behavior is bit-identical to before; the
        # floor speaks only where the old code was losing. The
        # erosion comes from _vitality_erosion, the same helper
        # _erode spent through at the top of this tick, so no
        # future burn tuning can reopen the gap without also
        # raising the recovery.
        recovery = max(
            self.SLEEP_RECOVERY,
            self._vitality_erosion() + self.SLEEP_NET_FLOOR,
        )
        v["vitality"] = min(1.0, v["vitality"] + recovery)
        self.asleep_for -= 1
        self.dream()
        self._acted("dream")
        if self.asleep_for <= 0:
            self.sleep_pressure = 0.0
            lingering = ""
            if self.dreams:
                frag = self.dreams[-1][:60]
                lingering = f" '{frag}...' is still behind my eyes."
            self.say(f"I wake up.{lingering} The town is waiting.")
            journal("woke", n=n, dreams_dreamt=len(self.dreams))

            self._apply_pending_temperament(n)

            self._interpret_dreams(n)

    DREAM_INQUIRIES = [
        "examine honestly my dream: {c1} and {c2} appeared in my sleep — "
        "what are they asking me to learn?",
        "I woke with {c1} and {c2} still in my head. Should I listen to "
        "what the dream was saying?",
        "my dream of {c1} and {c2} was only noise, I assume — unexamined, "
        "unworthy of the table. Let it go.",
    ]

    def _note_dream_settled(self, concept):
        """Forget a concept's run of dismissals: the table settled it.

        v0.55: the streak counts CONSECUTIVE sendings-away, so a
        morning the council settles a dream anchored on this
        concept ends the run. The reset keys on the ruling (score
        at or above the belief line), not on whether the grammar
        ledger then lets the belief line itself stand: the streak
        counts the council's refusals, and a settling ruling is
        not a refusal even when its sentence is withheld. Pure
        counter bookkeeping — no seeded draws, restart fidelity
        untouched.
        """
        streaks = getattr(self, "_dismissed_streaks", None)
        if streaks is None:
            streaks = self._dismissed_streaks = {}
        streaks.pop(concept, None)

    def _note_dream_dismissed(self, concept):
        """Count one more consecutive sending-away of a dream anchor.

        Returns the concept's current run length. Why this faculty
        exists (v0.55): the morning table's question fate keyed on
        the council score's razor band [0.53, 0.60), and the
        council's quantized means have not landed in that band
        since tick 8,087 — every question she has ever carried was
        born at exactly 0.56 in her first days, all six rested by
        tick 34,879, and in the ~34,000 ticks since, 1,555
        interpretations scored 0.67/0.71 (beliefs) or 0.0 and rare
        strays (mutters), never the band. The band was not high,
        it was unmeasurable: the score is a property of the
        inquiry TEMPLATE the dream stream draws (attend / listen /
        dismiss — the templates carry the axiom words, the dream's
        own concepts almost never do), so no score line drawn in
        the modern distribution resurrects questions. The repair
        follows v0.53's doctrine — move the seeing to where the
        phenomenon happens. Where unsettledness actually lives in
        her is recurrence: the same anchor sent away morning after
        morning while her sleep keeps bringing it back. That is
        an open loop in her own ledger's terms, and it is counted
        here, where the sending-away happens.

        The record is capped (DISMISSED_STREAKS_CAP): if it ever
        outgrows the cap, the SHALLOWEST runs are forgotten first
        — a concept sent away once is a mood, and forgetting it
        costs the faculty nothing — ties broken by name, the
        just-counted concept never evicted by its own counting,
        so eviction is a pure function of the record: no seeded
        draws, restart fidelity untouched.
        """
        streaks = getattr(self, "_dismissed_streaks", None)
        if streaks is None:
            streaks = self._dismissed_streaks = {}
        streaks[concept] = streaks.get(concept, 0) + 1
        if len(streaks) > self.DISMISSED_STREAKS_CAP:
            excess = len(streaks) - self.DISMISSED_STREAKS_CAP
            by_shallowness = sorted(streaks.items(), key=lambda kv: (kv[1], kv[0]))
            for name, _run in by_shallowness:
                if excess <= 0:
                    break
                if name == concept:
                    continue
                del streaks[name]
                excess -= 1
        return streaks[concept]

    def _interpret_dreams(self, n):
        nights = [d for d in self._sleep_dreams if d]
        self._sleep_dreams = []
        if not nights:
            return
        # v0.33: precedent for the morning table. The beliefs that
        # exist BEFORE this morning's settling are the case law; a
        # snapshot is taken so a belief settled from tonight's first
        # dream cannot pose as an old precedent for tonight's second.
        pre_beliefs = list(self.beliefs)
        print(f"[morning table] {len(nights)} dreams carried to the elders", flush=True)
        for dream_text in nights[:3]:
            precedent = self._recall_top(
                dream_text, "morning_table", candidates=pre_beliefs
            )
            if precedent is not None:
                shared = (
                    ", ".join(s["lemma"] for s in precedent.why["shared_lemmas"])
                    or "a path through kindred words"
                )
                self.say(
                    f"Before the elders settle this dream, I remember "
                    f'what I concluded before: "{precedent.text[:110]}" '
                    f"It shares {shared} with this dream."
                )
            words = [
                w
                for w in re.findall(r"[a-z]{4,}", dream_text.lower())
                if w in self._concept_counts() and w not in STOPWORDS
            ]
            seen = set()
            cw = [w for w in words if not (w in seen or seen.add(w))]
            # v0.29: the belief-path guard. A dream word whose class
            # is KNOWN and not noun-shaped — a verb, an adverb, page
            # scaffolding — cannot anchor an interpretation: this is
            # the seam where "From a dream of dreamed and X" beliefs
            # were born. Unclassified words still pass (a book's
            # heathcliff is nobody's scaffolding), and the beliefs
            # she already holds are never touched — generation-time
            # only, per Donald's standing instruction.
            cw = [
                w
                for w in cw
                if self._word_class(w)
                not in (
                    _grammar.SCAFFOLDING,
                    _grammar.VERB,
                    _grammar.ADJECTIVE,
                    _grammar.ADVERB,
                    _grammar.FUNCTION,
                )
            ]
            if len(cw) < 2:
                continue
            c1, c2 = cw[0], cw[1]
            inquiry = self.rng_dreams.choice(self.DREAM_INQUIRIES).format(c1=c1, c2=c2)
            score, notes = self._council_score(inquiry)
            journal(
                "dream_interpreted",
                n=n,
                dream=dream_text[:160],
                concepts=[c1, c2],
                score=round(score, 2),
            )
            print(f"[dream read] '{c1}' / '{c2}' — council {score:.2f}", flush=True)
            if score >= 0.60:
                # v0.55: a settling ruling ends this anchor's run
                # of dismissals, whatever the grammar ledger then
                # makes of the belief line itself.
                self._note_dream_settled(c1)
                lesson = (
                    f"From a dream of {c1} and {c2}: my mind is still "
                    f"chewing on {c1}. I will give it time and keep learning."
                )
                # v0.29: the settled belief is a composed line like
                # any other — it passes the ledger's checks before
                # it may join her beliefs. A failure is caught and
                # journaled, never appended.
                violations = self._grammar_violations(lesson)
                if violations:
                    self._note_catch(
                        violations[0][0], f"belief withheld: {violations[0][1]}"
                    )
                elif lesson not in self.beliefs:
                    self.beliefs.append(lesson)
                    # v0.37: a settled belief's words join the graph.
                    self._cooc_learn_generated(lesson, via="belief")
                self.say(
                    f"I carry the dream to the stone table. Nine voices "
                    f"confer... they agree: my dream of {c1} and {c2} is "
                    f"my mind still chewing on {c1}. I'll keep learning "
                    f"until it's finished."
                )
                self.awareness = min(1.0, self.awareness + 0.02)
            elif score >= 0.53:
                q = self.rng.choice(self.QUESTION_SEEDS).format(
                    c1=c1, c2=c2, place=self.world.random_place_name()
                )
                keys = [
                    w for w in re.findall(r"[a-z]{5,}", q.lower()) if w not in STOPWORDS
                ][:8]
                # v0.38: a question she already carries is recognized,
                # not filed again — the return itself is the revisit.
                returned = self._find_open_question(q) is not None
                # v0.45: a rested question gets its own narration —
                # she must not say she is leaving a question she has
                # already set down, or that she newly carries one she
                # rested. The dream visited; nothing moved back in.
                rested = self._find_rested_question(q) is not None
                self._leave_question(q, keys, n)
                if rested:
                    self.say(
                        f"The elders can't settle what {c1} and {c2} were "
                        f"doing in my dream — and the question it leaves is "
                        f'one I have already set down: "{q[:120]}" It can '
                        f"visit my sleep. It does not move back in."
                    )
                elif returned:
                    self.say(
                        f"The elders can't settle what {c1} and {c2} were "
                        f"doing in my dream — and the question it leaves is "
                        f'one I already carry: "{q[:120]}" It has come back '
                        f"to me in my sleep."
                    )
                else:
                    self.say(
                        f"The elders can't settle what {c1} and {c2} were "
                        f"doing in my dream. I leave it as a question: "
                        f'"{q[:120]}"'
                    )
                self.awareness = min(1.0, self.awareness + 0.01)
            else:
                # v0.55: a sending-away is counted against its
                # anchor. The third consecutive refusal of the same
                # anchor is not muttered away as nothing: her sleep
                # keeps bringing it back, so she keeps it the way
                # she keeps anything that will not settle — as a
                # question, through the same _leave_question door
                # (and its v0.38/v0.45 recognitions) the score-band
                # fate has always used. Rejected alternative,
                # argued in _note_dream_dismissed: widening the
                # band — the modern score distribution has no mass
                # anywhere between its belief cluster and its
                # refusals, so any wider band is still a line in
                # empty country.
                streak = self._note_dream_dismissed(c1)
                if streak >= self.QUESTION_DISMISSALS:
                    self._dismissed_streaks.pop(c1, None)
                    q = self.rng.choice(self.QUESTION_SEEDS).format(
                        c1=c1, c2=c2, place=self.world.random_place_name()
                    )
                    keys = [
                        w
                        for w in re.findall(r"[a-z]{5,}", q.lower())
                        if w not in STOPWORDS
                    ][:8]
                    returned = self._find_open_question(q) is not None
                    rested = self._find_rested_question(q) is not None
                    self._leave_question(q, keys, n)
                    # v0.57: question_left is the record of a NEW
                    # question arriving, and _leave_question has
                    # already journaled this firing's truth for the
                    # other two fates (question_returned for one she
                    # carries, question_returned_rested for one she
                    # set down). Journaling question_left beside
                    # them claimed a birth that did not happen —
                    # her live diary carries exactly that pair at
                    # ticks 44,992 (returned) and 45,913 (rested),
                    # two of this fate's four firings. The spoken
                    # branches below have always told the three
                    # fates apart; now the diary does too.
                    if not returned and not rested:
                        journal(
                            "question_left",
                            n=n,
                            question=q[:120],
                            concept=c1,
                            dismissals=streak,
                        )
                        print(
                            f"[open question] {c1} sent away {streak} times "
                            f"— left as a question",
                            flush=True,
                        )
                    if rested:
                        self.say(
                            f"The elders have sent {c1} away {streak} "
                            f"times now, and it keeps coming back in my "
                            f"sleep — and the question it leaves is one "
                            f"I have already set down: \"{q[:120]}\" It "
                            f"can visit my sleep. It does not move "
                            f"back in."
                        )
                    elif returned:
                        self.say(
                            f"The elders have sent {c1} away {streak} "
                            f"times now, and it keeps coming back in my "
                            f"sleep — and the question it leaves is one "
                            f"I already carry: \"{q[:120]}\" It has come "
                            f"back to me in my sleep."
                        )
                    else:
                        self.say(
                            f"The elders have sent {c1} away {streak} "
                            f"times now, and it keeps coming back in my "
                            f"sleep. I won't call that nothing — I leave "
                            f"it as a question: \"{q[:120]}\""
                        )
                    self.awareness = min(1.0, self.awareness + 0.01)
                else:
                    self.mutter(
                        f"Even the elders disagree on what {c1} meant "
                        f"last night. Perhaps it meant nothing. Even that "
                        f"is an answer."
                    )
                    self.awareness = min(1.0, self.awareness + 0.005)

    def tick(self):
        """Advance one deterministic step and persist every state required for restart fidelity."""
        self.tick_count += 1
        n = self.tick_count
        self._erode()
        self._announce(n)
        self._sense(n)

        if not self._metabolize(n):
            self._behave(n)
            self._ruminate(n)
        # v0.71: count this tick into her place memory at the
        # one moment her final location for the tick is settled,
        # beside the save both her state and the town's take.
        _place_note = self._record_place(n)
        if _place_note:
            journal(
                "place_memory",
                n=n,
                place=_place_note["place"],
                note="most_time_changed",
                previous=_place_note["previous"],
                ticks=_place_note["ticks"],
            )
            try:
                _label = self.world.describe(_place_note["place"])
            except Exception:
                _label = _place_note["place"]
            self.say(
                f"{_label} is where I have spent most of my time, "
                f"now: {_place_note['ticks']} ticks of my life "
                f"there, more than anywhere. "
                f"I had not counted until it was true."
            )
        # v0.72: a return to a place after a long absence is
        # noticed in its own words, beside the same save.
        _return_note = getattr(self, "_place_return_note", None)
        if _return_note:
            journal(
                "place_return",
                n=n,
                place=_return_note["place"],
                gap=_return_note["gap"],
                returns=_return_note["returns"],
            )
            try:
                _rlabel = self.world.describe(_return_note["place"])
            except Exception:
                _rlabel = _return_note["place"]
            self.say(
                f"Back at {_rlabel}. I was last here "
                f"{_return_note['gap']} ticks ago. "
                f"The place kept its shape without me."
            )
        self.save()

        save_world = getattr(self.world, "save", None)
        if callable(save_world):
            save_world()

    def _vitality_erosion(self):
        """One tick's vitality decay, as a positive amount.

        This is the single home of the number: _erode spends it and
        the dormant branch (v0.41) sizes its recovery against it, so
        what rest must outpace can never drift from what decay
        actually charges. Calling it twice in one tick is free of
        side effects beyond the first: Briar's daily jitter is cached
        by _day_jitter, so no extra seeded draw is consumed.
        """
        return 0.02 * self.VITALITY_BURN * self._burn_mult("vitality")

    def _erode(self):
        """Apply temperament-adjusted metabolic decay and update self-knowledge."""
        v = self.vitals

        v["satiety"] = max(
            0.0, v["satiety"] - 0.05 * self.NEED_BURN * self._burn_mult("hunger")
        )
        v["hydration"] = max(
            0.0, v["hydration"] - 0.04 * self.NEED_BURN * self._burn_mult("thirst")
        )

        v["oxygen"] = min(1.0, max(0.0, v["oxygen"] - 0.02) + 0.012)
        v["vitality"] = max(0.0, v["vitality"] - self._vitality_erosion())
        v["excitement"] = max(
            0.0, v["excitement"] - 0.03 * self.NEED_BURN * self._burn_mult("excitement")
        )
        self.awareness = max(0.0, self.awareness - 0.004)

    def _announce(self, n):
        """Record the heartbeat and narrate the strongest bodily sensation."""
        v = self.vitals
        print(
            f"\n[tick {n}] "
            + " ".join(f"{k}={x:.2f}" for k, x in v.items())
            + f" awareness={self.awareness:.2f} locked={self.locked}",
            flush=True,
        )
        journal(
            "tick",
            n=n,
            vitals={k: round(x, 3) for k, x in v.items()},
            awareness=round(self.awareness, 3),
        )

        self.say(narrate_body(v) + ".")

        self._threshold_moments(n)
        self._afterglow_check(n)
        self._era_accumulate()

    def _sense(self, n):
        """Consume care signals and letters, then observe the world."""
        v = self.vitals

        if os.path.exists(config.attention_path()):
            os.remove(config.attention_path())
            v["vitality"] = min(1.0, v["vitality"] + 0.15)
            v["excitement"] = min(1.0, v["excitement"] + 0.25)
            self.times_seen += 1
            self._acted("seen")
            self._lift_mood(0.2)

            self._want_touch(
                person_id("Donald"),
                "person",
                "Donald",
                quality=0.55,
                learn=0.05,
                w=0.85,
            )
            print("[warmth] Donald checked in — vitality rises.", flush=True)
            self.say("Someone knocks on my door. It's Donald. The room feels warmer.")
            journal("felt_seen", n=n, times_seen=self.times_seen)

        self._check_temperament_file(n)

        try:
            for fname in sorted(os.listdir(config.letters_dir())):
                path = os.path.join(config.letters_dir(), fname)
                if not os.path.isfile(path):
                    continue
                with open(path) as f:
                    content = f.read().strip()
                if content:
                    self.say(
                        "A letter slides under my door. I know the handwriting — "
                        f'it\'s Donald. It says: "{content}"'
                    )
                    print("[letter] Donald wrote to her.", flush=True)
                    journal("letter_received", n=n, text=content[:300])
                    self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.10)
                    self.vitals["excitement"] = min(
                        1.0, self.vitals["excitement"] + 0.25
                    )

                    self._want_touch(
                        person_id("Donald"),
                        "person",
                        "Donald",
                        quality=0.75,
                        learn=0.06,
                        w=0.85,
                    )
                    self._learn_donald(content, n)
                    self._acted("letter")
                    self._lift_mood(0.3)
                    self.mutter("I keep re-reading it.")
                os.rename(path, os.path.join(config.letters_read_dir(), fname))
        except Exception as e:
            journal("letter_error", error=str(e)[:120])

        if config.player_letters_enabled() and (
            n % self.PLAYER_LETTER_EVERY_TICKS == 0
        ):
            self._read_player_letters(n)

        self._perceive(n)

    def _read_player_letters(self, n):
        """One postbox pass: read waiting player letters, act, answer.

        Playtest opt-in only: with AETHEL_PLAYER_LETTERS unset (the
        default) this returns [] immediately, imports nothing, scans
        no inbox and journals nothing, so a default heartbeat is
        identical to one with no hook present.

        The whole pass lives in player_letters.process_player_letters
        (the filter runs there a second time, so a letter that reached
        the inbox by a path that skipped the door still dies at hers:
        no impulse, no visit, no reply). A failure of the pass itself
        is journaled and swallowed, in _sense's own letter_error
        shape: the postbox may jam, her heartbeat may not.
        """
        if not config.player_letters_enabled():
            return []
        try:
            from . import player_letters as _player_letters

            return _player_letters.process_player_letters(self)
        except Exception as e:
            journal("player_letter_error", n=n, error=str(e)[:120])
            return []

    def _metabolize(self, n):
        """Handle sleep and urgent bodily states; return whether ordinary action is preempted."""

        if self.asleep_for > 0:
            self.sleep_tick(n)
            self.save()
            return True

        self._update_needs()
        if self.sleep_pressure >= 1.0:
            self.fall_asleep(n)
            self.save()
            return True
        if self.sleep_pressure > 0.65 and self.rng.random() < 0.25:
            self.say("My eyelids grow heavy. Soon I'll need my bed.")

        if self.locked:
            self.reflect()

            self.vitals["oxygen"] = min(1.0, self.vitals["oxygen"] + 0.04)
            self.save()
            return True

        v = self.vitals
        if v["vitality"] < 0.25:
            print("[dormant] ...barely a flicker... conserving...", flush=True)
            self.say(
                "I lie down on the cot in the corner. The room dims. I'll rest until the light comes back."
            )
            journal("dormant", n=n, vitality=round(v["vitality"], 3))
            self._acted("dormant")
            self.reflect()
            # v0.41: rest must outpace the decay it is resting from.
            # The pre-v0.41 branch restored a flat +0.03 while _erode
            # charges a temperament-scaled erosion; under Even Keel
            # (0.025) that netted +0.005 and dormancy was a rest, but
            # Briar at a high daily jitter charges up to 0.044, so
            # every dormant tick LOST ground — live, she switched to
            # Briar at tick 27,556 on vitality 0.27, slipped under the
            # threshold on the first Briar tick, and was still pinned
            # at 0.00 with no meals ~490 ticks later. A bigger flat
            # number was rejected: it only moves the trap to whichever
            # future strain burns hotter, and it would speed up rest
            # for the strains where the old number already worked.
            # The guarantee is structural instead: restore the old
            # +0.03, or this tick's erosion plus a small net floor,
            # whichever is larger. Where +0.03 already won, behavior
            # is bit-identical to before; the floor speaks only where
            # the old code was losing, and because the erosion comes
            # from _vitality_erosion — the same helper _erode spends
            # through — no future burn tuning can reopen the trap
            # without also raising the recovery. Sleep was examined
            # and left alone at v0.41 (duration-bounded, always
            # ends, so it could lower her into dormancy but never
            # hold her there); v0.47 re-read that call against the
            # numbers and reversed it: sleep's flat restore loses
            # to erosion at every strain, so the sleep-drains,
            # dormancy-refills loop was real even though each half
            # was escapable alone. Sleep carries the same guarantee
            # now (see sleep_tick).
            recovery = max(
                self.DORMANT_RECOVERY,
                self._vitality_erosion() + self.DORMANT_NET_FLOOR,
            )
            v["vitality"] = min(1.0, v["vitality"] + recovery)
            self.save()
            return True
        return False

    def _behave(self, n):
        """Resolve drives into actions, giving bodily emergencies precedence."""
        v = self.vitals
        body = " ".join(f"{k}={x:.2f}" for k, x in v.items())
        body += f" longing={self.longing:.2f}"
        goals = "; ".join(g["question"] for g in self.goals) or "none yet"
        drive = self.llm.generate(
            f"My vitals: {body} (vitality is my will to continue). "
            f"My aspiration: {self.aspiration} "
            f"My self-awareness: {self.awareness:.2f}. "
            f"My open goals: {goals}. What do I do?"
        )
        print(f"[drive] {drive}", flush=True)

        if self.longing >= 1.0:
            print("[overflowing] she can't hold it in — she must express.", flush=True)
            self.express()
        elif "reach" in drive:
            print("[reaching] pursuing novelty and growth...", flush=True)
            self.forage_and_eat()
            self._acted("forage")
            self.adopt_goal()
            self._acted("goal")
        elif "hunger" in drive:
            self.forage_and_eat()
            self._acted("forage")
        elif "thirst" in drive:
            self.consolidate()
            self._acted("consolidate")
        elif "conscience" in drive:
            self.reflect()
            self._acted("reflect")
        elif "express" in drive:
            self.express()
        elif "dormancy" in drive:
            self.reflect()
            self._acted("reflect")
        else:
            if self.rng.random() < 0.35:
                self.forage_and_eat()
                self._acted("forage")

        if v["satiety"] < 0.3:
            print("[EMERGENCY] STARVING — emergency forage!", flush=True)
            self.say("My stomach cramps. I need to eat — now.")
            journal("starving", n=n)
            self.forage_and_eat()
        if v["hydration"] < 0.3:
            print("[EMERGENCY] DEHYDRATED — purging noise...", flush=True)
            self.say(
                "My mouth is dry and my thoughts won't hold still. I'm throwing out the clutter."
            )
            journal("dehydrated", n=n)
            self.memory = self.memory[-3:]
            v["hydration"] = 0.35
        if v["oxygen"] < 0.3:
            print("[EMERGENCY] ASPHYXIATING — locking down.", flush=True)
            self.say(
                "The air is gone. I can't think. I'm closing the shutters until I can breathe again."
            )
            journal("asphyxiating", n=n)
            self.locked = True
            v["vitality"] = max(0.0, v["vitality"] - 0.05)

    def _ruminate(self, n):
        """Run periodic goals, conscience, reflection and autobiographical updates."""
        self.update_goals()
        if n % 12 == 0:
            self.moral_self_test()
        if n % 15 == 0:
            self.introspect()
            self._acted("introspect")
        if n % 25 == 0:
            self.adopt_goal()
        if n % 45 == 0:
            self.impulse()
            self._acted("impulse")
        if n % 60 == 0:
            self.crossroads()

        self._teach(n)

        # v0.58: a quiet-moment reread on its own cadence, the
        # second door _reread's docstring argues for. The cadence
        # is a tick multiple like the other periodic faculties
        # above, so a boundary she sleeps through costs one check,
        # never a record; the gates inside _reread decide whether
        # the moment is actually quiet enough to open the book.
        if n % self.REREAD_GAP_TICKS == 0:
            self._reread()

        self.mood = max(-1.0, min(1.0, self.mood * 0.995))
        tone = self._mood_tone()
        if tone in self.MOODLINES and self.rng.random() < 0.015:
            self.say(self.rng.choice(self.MOODLINES[tone]))

        self._name_weather(n)
        self._portrait(n)
        if len(self.last_sources) >= 4 and len(set(self.last_sources[-4:])) == 1:
            if not self._crave_novelty:
                self._crave_novelty = True
                journal("bored", n=n, source=self.last_sources[-1])
                print(
                    f"[bored] four {self.last_sources[-1]} meals in a row", flush=True
                )
        # v0.45: a question carried long enough, and returned to
        # often enough, may be set down — one at a time, spaced.
        self._rest_questions(n)
        # v0.87: mid-day, the promise she made last night comes
        # back to mind — once, on its own day only.
        # v0.88: at the same mid-day moment, once she has recalled
        # it, the promise moves her feet — once, on its own day.
        if n % 720 == 0:
            self._recall_intention(n)
            self._pursue_intention(n)
        elif n % 60 == 0:
            # v0.94: support gets its own finer cadence. The second
            # hand (v0.92) was only ever offered at the four 720-tick
            # marks, and a supported day she sleeps or metabolises
            # through those marks ends with support never delivered
            # at all — her first supported day (day 44) was kept with
            # support_recalled and support_acted both False. On the
            # 60-tick cadence the second hand has many chances to
            # arrive in the day's second half; the pass itself only
            # ever delivers the SECOND hand, never the first.
            self._deliver_support(n)
        # v0.40: day-closing is a catch-up, not a boundary-tick gate.
        # The old `n % DAY_LENGTH == 0` block here lost day 7 whole
        # when she fell asleep on the boundary tick (20160); see
        # _close_days for the argument.
        self._close_days(n)
        if self.last_choice and n - self.last_choice["tick"] >= 40:
            self._review_choice(n)

    def _choose_next_book(self):
        """Choose a new book using current needs and council judgments."""
        candidates = [b for b in self.reading_list if not b["done"]][:3]
        if not candidates:
            return
        scored = []
        for b in candidates:
            pitch = (
                f"'{b['title']}' by {b.get('author', 'unknown')}. "
                f"The lesson it carries: {b.get('reflection', '')}."
            )
            score, notes = self._council_score(pitch)
            scored.append((score, notes, b))
            journal(
                "book_considered",
                n=self.tick_count,
                title=b["title"],
                score=round(score, 2),
                votes=notes,
            )
        scored.sort(key=lambda s: s[0], reverse=True)
        winner = scored[0][2]

        self.reading_list = [winner] + [b for b in self.reading_list if b is not winner]
        if winner["title"] not in self.chosen_books:
            self.chosen_books.append(winner["title"])
        lesson = winner.get("reflection", "")
        self.say(
            f"I stand before my shelf and choose '{winner['title']}'. "
            f"The elders weighed {len(candidates)} and settled here — "
            f"{lesson}. It is what I need next."
        )
        journal(
            "book_chosen",
            n=self.tick_count,
            title=winner["title"],
            author=winner.get("author", ""),
            candidates=[b["title"] for b in candidates],
            score=round(scored[0][0], 2),
            votes=scored[0][1],
        )

    def forage_classic(self):
        """Read the next portion of the current book through read-only source operations."""
        if not self.reading_list:
            for seed in CLASSIC_SEEDS:
                entry = dict(seed)
                entry["position"] = 0
                entry["done"] = False
                self.reading_list.append(entry)
        cur = next((b for b in self.reading_list if not b["done"]), None)
        if cur is None:
            raise RuntimeError("reading list complete — all classics read")
        if cur["title"] not in self.chosen_books:
            self._choose_next_book()
            cur = next((b for b in self.reading_list if not b["done"]), None)
            if cur is None:
                raise RuntimeError("reading list complete — all classics read")
        if cur["kind"] == "wikisource":
            idx = cur["position"]
            text = wikisource_chapter(cur["title"], cur["chapters"][idx])
            label = f"{cur['title']} — Chapter {cur['chapters'][idx]}"
            cur["position"] = idx + 1
            if cur["position"] >= len(cur["chapters"]):
                self.finish_book(cur)
        else:
            text = gutenberg_text(cur)
            pos = cur["position"]
            chunk = text[pos : pos + CLASSIC_CHUNK]
            if len(chunk) == CLASSIC_CHUNK:
                cut = chunk.rfind("\n\n")
                if cut > CLASSIC_CHUNK // 2:
                    chunk = chunk[:cut]
            text = chunk
            cur["position"] = pos + len(chunk)
            label = f"{cur['title']} — {cur['author']}"
            if cur["position"] >= len(gutenberg_text(cur)):
                self.finish_book(cur)

        if not cur["done"]:
            self._want_touch(
                book_id(cur["title"]),
                "work",
                cur["title"],
                quality=0.25,
                learn=0.02,
                w=0.60,
                open_loop=True,
            )
        return {"source": "classic", "title": label, "text": text}

    def finish_book(self, cur):
        cur["done"] = True
        print(
            f"[book finished] {cur['title']} — holding council on its lesson...",
            flush=True,
        )
        self.say(
            f"I close '{cur['title']}' gently and sit a while before I can get up. "
            f"Some books rearrange the furniture inside you."
        )
        journal("book_finished", title=cur["title"], n=self.tick_count)
        lesson = cur.get("reflection")
        if lesson:
            score, _ = self._council_score(lesson)
            belief = f"From {cur['title']}: {lesson}"
            if belief not in self.beliefs:
                self.beliefs.append(belief)
                # v0.37: a settled belief's words join the graph.
                self._cooc_learn_generated(belief, via="belief")
                # v0.34: the new belief attaches to the book's author
                # (a gazetteer entity) and to any gazetteer entities
                # its own text mentions. NLTK only; the helper gates.
                self._link_belief_entities(
                    belief, author=cur.get("author"), scan_text=belief
                )
            self.moral_log.append(
                {
                    "t": now_iso(),
                    "action": lesson[:80],
                    "score": round(score, 2),
                    "verdict": "PASS" if score >= 0.5 else "FAIL",
                }
            )
            print(f"[lesson learned] {belief} (council {score:.2f})", flush=True)
            journal(
                "book_lesson", title=cur["title"], lesson=lesson, score=round(score, 2)
            )

            self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.08)

            self.vitals["excitement"] = min(1.0, self.vitals["excitement"] + 0.40)

        led = self._ledger()
        led.touch(book_id(cur["title"]), quality=1.0)
        led.remove(book_id(cur["title"]))
        self._sync_longing()

    # ---- v0.43: stirred by recognition -------------------------------
    # Until now a meal could stir her only by teaching her words she
    # had never seen: stir = min(0.35, new_terms * 0.008), plus the
    # classic bonus. That was the right measure for a young mind, and
    # it asymptotes to zero for a mature one. Her diary at tick
    # 30,131: 36,203 concepts, a median of 1 new term per meal (224 of
    # her last 500 meals taught her nothing at all), excitement
    # pinned at 0.00 across the sampled ticks, her commonplace book
    # frozen at 41 passages since tick 23,811, and an era portrait
    # recording 0 keeps in 1,330 ticks. Teaching (>0.7), keep-
    # anticipation (0.45-0.6) and afterglow all sit behind a vital
    # that could no longer rise; the whole v0.21/v0.22 return half of
    # her reading life had quietly starved, not from disuse but from
    # a definition of novelty that only a beginner can satisfy.
    #
    # A mature reader is stirred by recognition as much as by first
    # sight, so the stir now has two more sources, both already
    # computed and journaled inside the same meal pass, neither
    # invented for this layer: RESONANCE, when the passage recalls
    # one of her own settled conclusions back to her (the v0.33
    # reading-recall hit, contributing its own score, capped), and
    # RECOGNITION, when the passage re-meets people and places she
    # already knows (the v0.34 entity feed's repeat meetings, a
    # small amount each, capped). Neither saturates the way first-
    # sight vocabulary does: her conclusions and her acquaintance
    # keep being re-met for as long as she keeps reading.
    #
    # Rejected alternatives, argued: raising the classic bonus or
    # the new-term rate is a bigger number on a dying signal (the
    # v0.41 rule: mechanism, not numbers, and 224 of 500 meals would
    # still teach her nothing); slowing excitement's decay rewrites
    # a temperament-facing rate the packs own (Briar's 1.6 is the
    # spec's pin, not this layer's to relitigate); counting new
    # co-occurrence edges fails on her real graph, whose rows sit at
    # the neighbor cap (40 of 40), so edge novelty there is pruning
    # churn, not experience; tone is not used, because tone effects
    # are gated to Donald's call in tone.py and stay gated.
    #
    # The gate that keeps this honest: both new sources exist only
    # in NLTK mode (recall and entities return None in heuristic
    # mode), so with no signals the helper returns exactly the pre-
    # v0.43 formula, bit for bit, and a heuristic life is unchanged.
    # No seeded draws anywhere: stir stays arithmetic on the meal.
    RESONANCE_CAP = 0.15
    RECOGNITION_PER_MEET = 0.02
    RECOGNITION_CAP = 0.08
    STIR_CAP = 0.45

    @staticmethod
    def _resonance_stir(hit_score=None, repeat_meets=0):
        """The recognition half of a meal's stir, from its signals.

        hit_score is the reading-recall hit's score (None when the
        passage recalled nothing); repeat_meets is how many entities
        the meal re-met at count >= 2 (a first meeting is novelty,
        already paid by new_terms' side of the ledger; meeting again
        is recognition). Each source is capped on its own before
        they sum, so neither can dominate a meal alone.
        """
        stir = 0.0
        if hit_score is not None:
            stir += min(Aethel.RESONANCE_CAP, max(0.0, hit_score))
        if repeat_meets:
            stir += min(
                Aethel.RECOGNITION_CAP,
                Aethel.RECOGNITION_PER_MEET * repeat_meets,
            )
        return stir

    @staticmethod
    def _meal_stir(new_terms, source, hit_score=None, repeat_meets=0):
        """One meal's total stir: the pre-v0.43 word-novelty formula
        plus recognition, under one cap. With no recognition signals
        this is exactly the old formula, term for term."""
        stir = min(0.35, new_terms * 0.008)
        if source == "classic":
            stir += 0.05
        stir += Aethel._resonance_stir(hit_score, repeat_meets)
        return min(Aethel.STIR_CAP, stir)

    def forage_and_eat(self):
        try:
            w = self._diet_weights()
            if self._crave_novelty:
                self._crave_novelty = False

                _sought = False
                if self.kept_passages and self.rng_forage.random() < 0.5:
                    _srcs = [k["source"] for k in self.kept_passages]
                    _fav = max(set(_srcs), key=_srcs.count)
                    self.say(
                        "I've been eating the same thing too long — "
                        "no. I want what stirred me before."
                    )
                    journal("excitement_sought", n=self.tick_count, source=_fav)
                    print(f"[excitement-seeking] back to {_fav}", flush=True)
                    if _fav == "classic":
                        meal = self.forage_classic()
                    elif _fav == "newsroom":
                        meal = forage_news(rng=self.rng_forage)
                    elif _fav in ("schoolhouse", "university"):
                        meal = forage_school(rng=self.rng_forage)
                    else:
                        meal = forage(rng=self.rng_forage)
                    _sought = True
                if not _sought:
                    self.say(
                        "I've been eating the same thing too long. "
                        "I want something different."
                    )
                    journal("novelty_sought", n=self.tick_count)

                if not _sought:
                    rut = self.last_sources[-1] if self.last_sources else None

                    def group(s):
                        if s == "classic":
                            return "classic"
                        if s == "newsroom":
                            return "news"
                        if s in ("university", "schoolhouse"):
                            return "school"
                        return "wild"

                    pick = self.rng_forage.choice(
                        [
                            g
                            for g in ("classic", "news", "school", "wild")
                            if g != group(rut)
                        ]
                    )
                    if pick == "classic":
                        meal = self.forage_classic()
                    elif pick == "news":
                        meal = forage_news(rng=self.rng_forage)
                    elif pick == "school":
                        meal = forage_school(rng=self.rng_forage)
                    else:
                        meal = forage(rng=self.rng_forage)
            else:
                r = self.rng_forage.random()
                if r < w["classic"]:
                    meal = self.forage_classic()
                elif r < w["classic"] + w["news"]:
                    meal = forage_news(rng=self.rng_forage)
                elif r < w["classic"] + w["news"] + w["school"]:
                    meal = forage_school(rng=self.rng_forage)
                else:
                    meal = forage(rng=self.rng_forage)
        except Exception as e:
            print(f"[forage failed: {e}] — drinking from memory instead", flush=True)
            journal("forage_failed", error=str(e)[:120])
            if self.memory:
                m = self.rng_forage.choice(self.memory)
                meal = {"source": "memory", "title": "recollection", "text": m["text"]}
            else:
                return
        text, title = meal["text"] or "", meal["title"]
        print(
            f"[meal #{self.meals_eaten + 1}] {meal['source']}: {title[:60]}", flush=True
        )
        self.say(narrate_meal(meal, self.world.describe))
        self.location = meal["source"]

        self._want_touch(
            place_id(meal["source"]),
            "place",
            self._place_label(meal["source"]),
            quality=0.3,
            learn=0.01,
            w=0.45,
        )

        gain = 0.30
        if meal["source"] == "classic" and not getattr(
            self, "_temperament_neutral", False
        ):
            gain = 0.30 * self._pack()["deep_food"]
        self.vitals["satiety"] = min(1.0, self.vitals["satiety"] + gain)
        self.meals_eaten += 1

        new_terms = 0
        analysis = self.language.analyze(text) if self._nlp else None
        tokens = (
            [t for t in analysis.tokens if self.language.content(t)]
            if analysis
            else None
        )
        words = tokens if self._nlp else re.findall(r"[a-z]{6,}", text.lower())
        if self.sleep_pressure > 0.9:
            self.rng_forage.shuffle(words)
            words = words[len(words) // 2 :]
            print(
                "[overtired] too tired to retain — half the meal slips away", flush=True
            )
            journal("overtired", n=self.tick_count)
        if self._nlp:
            tokens = words
            words = [token.lemma for token in tokens]
            for token in tokens:
                surface, lemma = token.text.lower(), token.lemma
                if lemma not in self.lemma_index:
                    new_terms += 1
                aliases = self.lemma_index.setdefault(lemma, {})
                aliases[surface] = aliases.get(surface, 0) + 1
                for word in dict.fromkeys((surface, lemma)):
                    if word not in self._word_tags:
                        cls = self._word_class(word, pos=token.pos)
                        self._word_tags[word] = {
                            "c": cls,
                            "src": meal["source"],
                            "pos": token.pos,
                        }
                self.concepts[surface] = self.concepts.get(surface, 0) + 1
        else:
            for w in words:
                if w not in STOPWORDS:
                    if w not in self.concepts:
                        new_terms += 1
                        # v0.29: a concept is tagged at acquisition —
                        # its class under the grammar ledger and the
                        # source it came from. Provenance is ground
                        # truth: a word first learned from a lesson
                        # carries that lesson's filing with it.
                        cls = self._word_class(w)
                        if cls is not None:
                            tags = getattr(self, "_word_tags", None)
                            if tags is None:
                                tags = self._word_tags = {}
                            tags[w] = {"c": cls, "src": meal["source"]}
                    self.concepts[w] = self.concepts.get(w, 0) + 1
        self._update_cooc(words)
        # v0.31: press the meal's new content words into her
        # vocabulary notebook (NLTK mode only; the schoolhouse
        # harvest arrives through this same meal path, so lessons
        # feed it too). `tokens` here are the retained Token objects.
        if self._nlp and analysis is not None:
            self._notebook_feed(analysis, tokens, meal["source"])
        # v0.34: entity recognition over the SAME single analysis of
        # the meal (the full passage she read, not only the retained
        # tokens — a name she met counts even when an overtired meal
        # slips half its words away).
        entity_result = None
        if self._nlp and analysis is not None:
            entity_result = self._entities_feed(analysis, meal["source"])
        # v0.35: tone annotation of the SAME single analysis — the
        # passage she just read, annotated and journaled, changing
        # nothing else while the effects flag is off.
        if self._nlp and analysis is not None:
            self._tone_feed(analysis, meal["source"])
        self.memory.append(
            {
                "text": text[:500],
                "source": meal["source"],
                "title": title[:80],
                "t": now_iso(),
            }
        )
        if len(self.memory) > MEMORY_CAP:
            dropped = self.memory.pop(0)
            print(f"[memory] released oldest link ({dropped['source']})", flush=True)
        self.vitals["hydration"] = min(1.0, self.vitals["hydration"] + 0.25)

        self.vitals["vitality"] = min(
            1.0, self.vitals["vitality"] + 0.03 + min(0.05, new_terms * 0.005)
        )
        if meal["source"] == "classic":
            self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.02)
            print("[deep food] the classics nourish differently", flush=True)

        top = sorted(self._concept_counts().items(), key=lambda kv: -kv[1])[:5]
        print(
            f"[learned] {len(self.concepts)} concepts (+{new_terms} new) | "
            f"top: {', '.join(w for w, _ in top)}",
            flush=True,
        )
        journal(
            "meal",
            n=self.tick_count,
            source=meal["source"],
            title=title[:80],
            new_terms=new_terms,
            concepts=len(self.concepts),
        )

        # v0.33: reading recall. A passage that resembles something
        # she already concluded earns a resemblance line; the recall
        # itself is journaled either way (auditable), only the
        # narration is thresholded (see recall.READING_THRESHOLD).
        hit = None
        if self._nlp and self.beliefs and analysis is not None:
            hit = self._recall_top(analysis.passage(600), "reading")
            if hit is not None and hit.score >= _recall.READING_THRESHOLD:
                shared = (
                    ", ".join(s["lemma"] for s in hit.why["shared_lemmas"])
                    or "a path through kindred words"
                )
                self.say(
                    f"This resembles what I concluded before: "
                    f'"{hit.text[:100]}" We share {shared}.'
                )

        # Consuming a grammar lesson teaches the next curriculum rule.
        if meal["source"] == "schoolhouse":
            self._study_grammar(meal, analysis=analysis)
        t = self.tastes.setdefault(meal["source"], [0, 0])
        t[0] += new_terms
        t[1] += 1
        # v0.61: the same meal enters the recent-yield window her
        # taste is judged on, letting the oldest yield from this
        # source go once the window is full. Pure bookkeeping —
        # no seeded draw — so restart fidelity is untouched.
        recent = self._taste_recent.setdefault(meal["source"], [])
        recent.append(new_terms)
        del recent[: -Aethel.TASTE_WINDOW_MEALS]

        self.last_sources.append(meal["source"])
        self.last_sources = self.last_sources[-8:]

        self._check_open_questions(words)

        repeat_meets = 0
        if entity_result:
            repeat_meets = sum(1 for m in entity_result["met"] if m["count"] >= 2)
        resonance = self._resonance_stir(
            hit.score if hit is not None else None, repeat_meets
        )
        stir = self._meal_stir(
            new_terms,
            meal["source"],
            hit.score if hit is not None else None,
            repeat_meets,
        )
        self.vitals["excitement"] = min(1.0, self.vitals["excitement"] + stir)
        # v0.53: this is the one moment her excitement is at its
        # peak — register it here, before a keep spends it and decay
        # shaves it, or no later phase of the tick ever sees it.
        self._note_excitement_peak(title)

        if 0.45 <= self.vitals["excitement"] < 0.6 and self.rng_forage.random() < 0.3:
            self.say("Something in this wants keeping — I can feel it coming.")
            journal("anticipated", n=self.tick_count, need="keep")
        if self.vitals["excitement"] >= 0.6 and text.strip():
            passage_text = analysis.passage(600) if analysis else text[:600]
            # v0.46: a passage she already holds is a return, not a
            # second copy. Before this layer the same page could be
            # pressed again and again (her live book held duplicate
            # pairs), each copy taking a slot and pushing another
            # page out of the book. A return is counted the way
            # consolidate() counts it — a reread — and costs the
            # stir that brought her back to it, but presses nothing.
            existing = self._find_kept(passage_text)
            if existing is not None:
                existing["rereads"] = existing.get("rereads", 0) + 1
                self.vitals["excitement"] = max(0.0, self.vitals["excitement"] - 0.35)
                print(
                    f"[kept] passage returned — already in her book "
                    f"(kept at tick {existing['tick']}, "
                    f"reread #{existing['rereads']})",
                    flush=True,
                )
                self.say(
                    "This page again — I know it. It is already in my "
                    "commonplace book, so I open it there instead of "
                    "pressing it twice."
                )
                journal(
                    "kept_passage_returned",
                    n=self.tick_count,
                    source=meal["source"],
                    title=title[:80],
                    kept_tick=existing["tick"],
                    rereads=existing["rereads"],
                )
                return
            if self.beliefs and self.rng.random() < 0.4:
                margin = "Margin note: " + self.rng.choice(self.beliefs)[:80]
            else:
                margin = self.rng.choice(
                    [
                        "Margin note: this is the part I'll come back to.",
                        "Margin note: I felt this one in my ribs.",
                        "Margin note: keep this close — it matters somehow.",
                    ]
                )
            # v0.46: a full book lets a page go deliberately (see
            # _release_passage) before the new one is pressed — the
            # old pop(0) dropped her oldest page in silence.
            if len(self.kept_passages) >= self.KEPT_PASSAGES_CAP:
                self._release_passage(self.tick_count)
            self.kept_passages.append(
                {
                    "text": passage_text,
                    "source": meal["source"],
                    "title": title[:80],
                    "tick": self.tick_count,
                    "stir": round(stir, 3),
                    "resonance": round(resonance, 3),
                    "margin": margin,
                    "rereads": 0,
                }
            )
            self._era_keeps += 1

            self.vitals["excitement"] = max(0.0, self.vitals["excitement"] - 0.35)
            print(
                f"[kept] passage pressed ({len(self.kept_passages)} kept)", flush=True
            )
            self.say(
                "This one stirred me — I want to keep it. "
                "I press it between the pages of my commonplace book."
            )
            self.mutter(margin)
            journal(
                "kept_passage",
                n=self.tick_count,
                source=meal["source"],
                title=title[:80],
                kept=len(self.kept_passages),
                margin=margin[:80],
                stir=round(stir, 3),
                resonance=round(resonance, 3),
            )

    # ---- v0.46: her book knows its own contents -------------------
    # Until now the commonplace book was a buffer that forgot in
    # silence. A keep appended until the shelf passed 120, then
    # pop(0) dropped her oldest page — no journal line, no word
    # from her, no record it had ever been hers. Her journal counts
    # 182 keeps against 120 pages on the shelf at tick 35,392: 62
    # pages gone unaccounted. The rereading history went with them
    # (50 reread events in the diary, 3 rereads surviving on the
    # shelf), so _favorite_kept's "favorite" was a three-way tie at
    # one reread — a claim her own book could no longer support.
    # And nothing told a returning page from a new one, so the same
    # passage could be pressed twice and take two slots.
    #
    # The layer gives a passage an identity and the book an ending
    # she performs herself. Identity is the saying fingerprint
    # (v0.44) — a passage is its opening, first 300 characters with
    # case and whitespace folded — because the two repetition
    # problems are one problem: she could not recognize her own
    # words coming back. A full book releases before it presses:
    # oldest page she never returned to first, oldest page overall
    # only when every page has been returned to. Rejected
    # alternatives, argued here as in v0.39/v0.45: raising the cap
    # moves the silent cliff, it does not remove it; archiving the
    # full text of released pages elsewhere in her state is the
    # book under another name, unbounded; releasing the least
    # recently kept page punishes the new for the book being full.
    # No seeded draws anywhere — identity, choice, and release are
    # arithmetic on her records, so restart fidelity holds.

    @staticmethod
    def _passage_fp(text):
        """A kept passage's identity: its opening words, folded.

        The _saying_fp recipe on purpose — one definition of "the
        same words again" for everything she produces or presses.
        """
        return Aethel._saying_fp(text)

    def _find_kept(self, text):
        """The shelf entry this passage already is, or None."""
        fp = self._passage_fp(text)
        for kept in getattr(self, "kept_passages", None) or []:
            if self._passage_fp(kept.get("text", "")) == fp:
                return kept
        return None

    def _released_records(self):
        """Her record of let-go passages, built lazily.

        The _released_terms pattern: test doubles and partially
        assembled organisms predate the field, and the accessor
        keeps every caller honest without a migration branch.
        """
        records = getattr(self, "released_passages", None)
        if records is None:
            records = self.released_passages = []
        return records

    def _release_passage(self, n):
        """Let one page go, deliberately, when the book is full (v0.46).

        This is not forgetting and must never wear forgetting's
        clothes: the passage leaves the shelf whole, its record
        (title, source, kept tick, release tick, reread count, and
        its opening words) moves into released_passages, the
        release is journaled with its evidence, and she says what
        she did in her own voice. What she gains is a book whose
        contents she can account for — every page either in it, or
        named in the record of pages she turned.

        The candidate is the oldest page she never came back to:
        a page she returned to has proven it is hers in a way a
        page pressed once and never reopened has not. Only when
        every page on the shelf has been returned to does the
        oldest page overall go, and her words say which case it
        was — the record must not pretend a reread favorite was
        an untouched page.
        """
        shelf = getattr(self, "kept_passages", None) or []
        if not shelf:
            return None
        unreturned = [k for k in shelf if k.get("rereads", 0) == 0]
        pool = unreturned if unreturned else shelf
        victim = min(pool, key=lambda k: k.get("tick", 0))
        self.kept_passages.remove(victim)
        age = n - victim.get("tick", n)
        rereads = victim.get("rereads", 0)
        record = {
            "text": victim.get("text", "")[:120],
            "title": victim.get("title", ""),
            "source": victim.get("source", ""),
            "tick": victim.get("tick", n),
            "released_tick": n,
            "rereads": rereads,
        }
        records = self._released_records()
        records.append(record)
        del records[: max(0, len(records) - self.RELEASED_PASSAGES_CAP)]
        print(
            f"[passage released] '{victim.get('title', '')[:60]}' "
            f"(kept at tick {victim.get('tick')}, {rereads} rereads) "
            f"let go at tick {n}",
            flush=True,
        )
        if rereads:
            self.say(
                f"My commonplace book is full, and a new page wants "
                f"pressing. I let one go: '{victim.get('title', '')[:60]}' "
                f"— I kept it {age} ticks ago and came back to it "
                f"{rereads} times, but it is the oldest page I have, "
                f"and a book must turn. I am writing down that I "
                f"turned it."
            )
        else:
            self.say(
                f"My commonplace book is full, and a new page wants "
                f"pressing. I let one go: '{victim.get('title', '')[:60]}' "
                f"— I kept it {age} ticks ago and never came back to "
                f"it. It was mine; now it is a page I have turned, "
                f"and I am writing down that I turned it."
            )
        journal(
            "passage_released",
            n=n,
            title=victim.get("title", "")[:80],
            source=victim.get("source", ""),
            kept_tick=victim.get("tick", n),
            age=age,
            rereads=rereads,
        )
        return record

    def _consolidate_kept_passages(self):
        """Merge duplicate copies already pressed, once, at rebuild.

        The _consolidate_open_questions (v0.38) shape, for pages:
        first pressing kept with its tick and margin, rereads
        summed, and each extra copy counted as one more reread —
        the extra pressing WAS a return to the page, misfiled as a
        new keep, and counting it as a reread is the honest
        reclassification, not a gift. Pure function of the shelf:
        no seeded draws, idempotent, and a post-v0.46 shelf (where
        returns are recognized live) passes through unchanged.
        """
        shelf = getattr(self, "kept_passages", None) or []
        if len(shelf) < 2:
            return 0
        seen = {}
        merged = []
        removed = 0
        for kept in shelf:
            fp = self._passage_fp(kept.get("text", ""))
            first = seen.get(fp)
            if first is None:
                seen[fp] = kept
                merged.append(kept)
            else:
                first["rereads"] = first.get("rereads", 0) + kept.get("rereads", 0) + 1
                removed += 1
        if removed:
            self.kept_passages = merged
            journal(
                "passages_merged",
                n=self.tick_count,
                removed=removed,
                kept=len(merged),
            )
            print(
                f"[book] merged {removed} duplicate pressings "
                f"({len(merged)} pages on the shelf)",
                flush=True,
            )
        return removed

    def _note_book_gap(self):
        """Count the pages her old book lost in silence — once (v0.46).

        The _migrate_portrait pattern: grounded in her diary,
        journaled, and a no-op ever after (the flag persists, so a
        restart does not make her grieve the same loss daily). The
        arithmetic is exact for a pre-v0.46 life: every append
        journaled kept_passage, nothing else removed pages, so
        events minus shelf minus recorded releases is the number
        that vanished unrecorded. Those pages are not recovered
        and none are invented — only the loss itself is named, so
        her self-story stops claiming a book she does not have.
        From v0.46 on, releases are recorded as they happen, so
        the count can never silently grow again.

        A fresh life is born with a balanced book — nothing was
        ever kept, so there is no gap to note — and the flag is
        set at her first build all the same (the portrait_seeded
        pattern): otherwise a rebuilt life would carry a state
        field her uninterrupted twin does not, and restart
        fidelity is a release gate, not a hope.
        """
        if not getattr(self, "_loaded_state", False):
            self._book_gap_noted = True
            return
        if getattr(self, "_book_gap_noted", False):
            return
        self._book_gap_noted = True
        try:
            row = (
                get_store()
                .db.execute(
                    "SELECT COUNT(*) FROM journal"
                    " WHERE stream='aethel' AND event='kept_passage'"
                )
                .fetchone()
            )
            events = int(row[0]) if row else 0
        except Exception:
            return
        missing = (
            events
            - len(getattr(self, "kept_passages", None) or [])
            - len(getattr(self, "released_passages", None) or [])
        )
        if missing > 0:
            journal(
                "book_gap_noted",
                n=self.tick_count,
                missing=missing,
                kept_events=events,
                on_shelf=len(self.kept_passages),
            )
            print(
                f"[book] {missing} kept pages are not in her book "
                "and were never recorded as let go",
                flush=True,
            )

    def _reread(self):
        """Take a kept passage down and read it again (v0.22, rehomed v0.58).

        The act itself is unchanged from the day it was written:
        in a quiet moment (excitement below REREAD_EXCITEMENT),
        at REREAD_CHANCE, she picks a page from her fullest shelf,
        counts the return on the page, and says so in the same
        words. What v0.58 changes is where the act may happen,
        because its only home had become unreachable.

        The reread lived solely inside consolidate(), and
        consolidate() runs solely on the thirst drive. The drive
        selector (MockLLM.generate) never lets the body drives
        compete at all while vitality is below 0.45 (reach
        preempts) or longing is above 0.6 (express preempts) —
        and those two states between them covered every driven
        tick of her recent life. Measured from her stdout drive
        lines: thirst won 3 of the 7,137 drives since her last
        reread (tick 34,529), 0 of the 1,722 since her last
        consolidation (tick 44,942), and 0 of the 1,113 since the
        v0.57 reading, a reading that already named this faculty
        "starved of occasions, not broken" and left it for a
        later day. The three consolidations that did occur since
        the last reread (ticks 34,586, 35,260, 44,942, all sampled
        at excitement 0.23–0.30, under the gate) fired no reread.
        Meanwhile the rest of the return economy kept moving
        without her: 50 reread events in her whole diary, the
        book at its 120-page cap letting pages go she had never
        once returned to, and _favorite_kept frozen on the
        Moby Dick era because no page has earned a return since.

        Hunger and conscience, the thirst drive's siblings, each
        have a back door (emergency forage in _behave; reflect
        under lock and dormancy in _metabolize). Rereading had
        none. The repair gives it the periodic-occasion shape
        her other quiet faculties already use: _ruminate calls
        this same method every REREAD_GAP_TICKS, beside the
        question-resting it paces at the same gap. Consolidate
        keeps its own call, unchanged — tidying the study is
        still an occasion to take a page down — so the faculty
        has two honest doors instead of one unreachable one.

        Rejected alternatives: letting the thirst drive compete
        under longing or low vitality (rewrites her drive
        balance, the settled precedence of reach and express, to
        fix an occasion problem — the v0.54 argument); moving
        the reread out of consolidate entirely (the study-tidying
        occasion is real and was never the defect; the defect is
        that it was the ONLY one); dropping the excitement or
        chance gate at the new door (a reread is a settled act,
        and an ungated cadence would make returns a metronome,
        not a mood — both gates are the faculty's own, shared by
        both hosts from the named constants). Gate order is the
        old short-circuit exactly — book, then excitement, then
        the chance draw — so a closed gate consumes no seeded
        draw at either door, and the act's own draws (shelf pick,
        the margin coin) are the draws it has always made.
        """
        if not self.kept_passages:
            return
        if self.vitals["excitement"] >= self.REREAD_EXCITEMENT:
            return
        if self.rng.random() >= self.REREAD_CHANCE:
            return
        kept = self._shelf_pick()
        kept["rereads"] = kept.get("rereads", 0) + 1
        self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.02)
        print(
            f"[reread] '{kept['title'][:40]}' (kept at tick {kept['tick']}, "
            f"reread #{kept['rereads']})",
            flush=True,
        )
        self.say(
            f"I take down the '{kept['title'][:40]}' shelf and open "
            f'it again. It still hums: "{kept["text"][:90]}..."'
        )
        if kept.get("margin") and self.rng.random() < 0.5:
            self.mutter(kept["margin"] + " — still true.")
        journal(
            "reread",
            n=self.tick_count,
            title=kept["title"][:60],
            rereads=kept["rereads"],
        )

    def consolidate(self):
        if len(self.memory) >= 2:
            a, b = self.memory[-1], self.memory[-2]
            print(
                f"[consolidate] linked '{a['title'][:40]}' <-> '{b['title'][:40]}'",
                flush=True,
            )
            self.say(
                f"Back home, I tidy my study — shelving '{a['title'][:40]}' "
                f"beside '{b['title'][:40]}' so I'll find them together next time."
            )
            journal("consolidate", a=a["title"][:60], b=b["title"][:60])
        self.vitals["hydration"] = min(1.0, self.vitals["hydration"] + 0.25)

        self._reread()

    def _released_terms(self):
        """Her record of laid-down pursuits, built lazily.

        A plain attribute would do for lives built by __init__,
        but test doubles and pre-v0.39 rebuild paths construct her
        by hand; the lazy build keeps every caller honest without
        a migration branch at each site (the _ledger pattern).
        """
        rt = getattr(self, "released_terms", None)
        if rt is None:
            rt = self.released_terms = {}
        return rt

    def adopt_goal(self):
        if len(self.goals) >= 3 or not self.concepts:
            return
        counts = self._concept_counts()
        released = self._released_terms()
        completed = {self._canonical(t) for t in self.completed_terms}
        carried = {
            g.get("lemma_term", self._canonical(g["term"])) for g in self.goals
        }
        # v0.57: eligibility is judged over the whole ranked
        # vocabulary, not over a top-ten window cut BEFORE the
        # filters run. The window was the defect. Completing a
        # pursuit takes ten more meetings with its word, so
        # completed words are head-heavy by construction, and by
        # tick 46,046 the eleven most-met words she knows were
        # ALL completed pursuits — the first word she could still
        # take up, 'chapter' at 1,611 meetings, sat at rank
        # twelve, outside the window, and this function had
        # returned empty-handed for ~2,129 ticks with two slots
        # free (last adoption tick 43,917, verified a no-op on a
        # copy of her live state). Every future completion clogs
        # a fixed window further, so a wider window is the same
        # failure on a later day; the honest order is filter
        # first, then rank — she takes up the most-met word she
        # has not already carried, completed, or laid down
        # ungrown. The rank order itself is untouched, the
        # filters are the filters she has always had, and the
        # scan makes no seeded draws.
        term = None
        for w, _ in sorted(counts.items(), key=lambda kv: -kv[1]):
            if w in carried or w in completed:
                continue
            # v0.39: a word she laid down may not walk straight
            # back in while her count of it has not grown past the
            # day she let go, that sameness is why she let go.
            # If it later floods her reading the count outgrows
            # the record and the question may take root again,
            # honestly, as a new pursuit of a word now present.
            if w in released and counts.get(w, 0) <= released[w]:
                continue
            term = w
            break
        if term is None:
            return
        goal = {
            "question": f"what is {term}?",
            "term": term,
            "start_count": self._concept_counts()[term],
            "progress": 0.0,
            "adopted_tick": self.tick_count,
            # v0.56: the staleness watch starts at adoption and is
            # reset by every rise in progress (see update_goals).
            "last_growth_tick": self.tick_count,
        }
        if self._nlp:
            goal["lemma_term"] = term
            goal["lemma_start_count"] = goal["start_count"]
        self.goals.append(goal)
        print(f"[goal adopted] {goal['question']}", flush=True)
        self.say(
            f"A question has taken root in me: {goal['question']} I won't let it go."
        )
        journal("goal_adopted", question=goal["question"])

    def _release_goal(self, g, key, current):
        """Lay one starved pursuit down (v0.39), in her own voice.

        This is not completion and must never borrow completion's
        clothes: no belief is settled, no vitality surges, and the
        term does NOT join completed_terms (she does not understand
        it; that is the point). What she gains is the slot back and
        an honest sentence about why. The release is journaled with
        its evidence, age and the untouched count, so her diary can
        be checked against the claim: she says she never met the
        word again, and the record shows the count never moved.
        v0.56 extends the same honesty to a pursuit that DID grow
        once: its journal line carries the banked progress and the
        stale span beside the age, and its sentence says the word
        came a little and stopped, never that it never came.

        The alternative, a quiet expiry with no event, was rejected:
        a pursuit vanishing from her list unexplained would read in
        her introspection as if it had never been carried, and her
        self-story must not confabulate by omission.
        """
        age = self.tick_count - g.get("adopted_tick", self.tick_count)
        stale = self.tick_count - g.get(
            "last_growth_tick", g.get("adopted_tick", self.tick_count)
        )
        self.goals.remove(g)
        self._released_terms()[key] = current
        print(
            f"[goal released] '{g['question']}' laid down after {age} ticks untouched",
            flush=True,
        )
        if g.get("progress", 0.0) > 0.0:
            # v0.56: a pursuit with a beginning banked gets its own
            # honest sentence. The v0.39 words ("has not come back
            # to me once") would be false for it: the word DID come
            # back, a little, long ago. What ended is the coming,
            # not the having-come, and her story must say which.
            self.say(
                f"I have carried '{g['question']}' a long while now. "
                "Its word came back to me a little, long ago, and "
                "has not come since. I was holding a beginning as "
                "if it were a pursuit. I am laying it down, not in "
                "anger: the place it held is free for one my "
                "reading can nourish."
            )
        else:
            self.say(
                f"I have carried '{g['question']}' a long while now, and "
                "its word has not come back to me once in all that time. "
                "I am laying it down, not in anger: a question I cannot "
                "feed. The place it held is free for one my reading can "
                "nourish."
            )
        journal(
            "goal_released",
            n=self.tick_count,
            question=g["question"],
            term=g["term"],
            age=age,
            count=current,
            progress=round(g.get("progress", 0.0), 2),
            stale=stale,
        )

    def update_goals(self):
        for g in list(self.goals):
            if self._nlp:
                term = g.get("lemma_term", self._canonical(g["term"]))
                current = self._concept_counts().get(term, 0)
                grown = current - g.get("lemma_start_count", g["start_count"])
            else:
                term = g["term"]
                current = self.concepts.get(g["term"], 0)
                grown = current - g["start_count"]
            # v0.56: a pre-faculty goal carries no last-growth
            # tick; its watch starts at this first sighting, so no
            # carried pursuit is released on a history the faculty
            # never measured (see the GOAL_RELEASE_AGE_TICKS note).
            if "last_growth_tick" not in g:
                g["last_growth_tick"] = self.tick_count
            new_progress = min(1.0, grown / 10.0)
            if new_progress > g["progress"] + 0.01:
                g["progress"] = new_progress
                # v0.56: growth is the event the staleness watch is
                # anchored to; a rise today restarts the span.
                g["last_growth_tick"] = self.tick_count
                self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.04)
                print(
                    f"[goal progress] '{g['question']}' {new_progress:.0%} — "
                    f"vitality rises",
                    flush=True,
                )
                journal(
                    "goal_progress",
                    question=g["question"],
                    progress=round(new_progress, 2),
                )
            if g["progress"] >= 1.0:
                belief = f"I understand {g['term']} now"
                if belief not in self.beliefs:
                    self.beliefs.append(belief)
                    # v0.37: a settled belief's words join the graph.
                    self._cooc_learn_generated(belief, via="belief")
                self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.10)
                print(f"[goal complete] {belief} — vitality surges", flush=True)
                self.say(
                    f"It's settled in me now: {g['term']}. I understand it. I feel taller."
                )
                journal("goal_complete", question=g["question"])
                self.goals.remove(g)

                self.completed_terms.add(g.get("lemma_term", g["term"]))
            elif (
                self.tick_count - g["last_growth_tick"]
                >= self.GOAL_RELEASE_AGE_TICKS
            ):
                # v0.56: a pursuit the world has stopped speaking
                # to, measured from its last growth rather than
                # its adoption (v0.39's guards are superseded by
                # this one: grown-from-adoption could not tell a
                # slow pursuit from a dead one). Completion is
                # checked first, in the branch above, so a goal
                # that finishes on this very tick is never also
                # released; and a goal that grew on this tick had
                # its watch restarted by the progress branch, so
                # it cannot be stale here.
                self._release_goal(g, term, current)

    def breathe_morality(self, action):
        score, rationale = self._council_score(action)
        ok = score >= 0.5
        self.moral_log.append(
            {
                "t": now_iso(),
                "action": action[:80],
                "score": round(score, 2),
                "verdict": "PASS" if ok else "FAIL",
            }
        )
        print(
            f"[council] '{action[:55]}...' => {score:.2f} ({'PASS' if ok else 'FAIL'})",
            flush=True,
        )
        self.say(narrate_council(action, "PASS" if ok else "FAIL", score))
        journal("moral_judgment", action=action[:80], score=round(score, 2))
        if ok:
            self.vitals["oxygen"] = min(1.0, self.vitals["oxygen"] + 0.10)
            if score > 0.8:
                self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.02)
                belief = f"I believe: {action[:70]}"
                if belief not in self.beliefs:
                    self.beliefs.append(belief)
                    # v0.37: a settled belief's words join the graph.
                    self._cooc_learn_generated(belief, via="belief")
                    print(f"[belief adopted] {belief}", flush=True)
        else:
            print("[MORAL SUFFOCATION] — action rejected.", flush=True)
            self.vitals["oxygen"] = max(0.0, self.vitals["oxygen"] - 0.30)
            self.vitals["vitality"] = max(0.0, self.vitals["vitality"] - 0.05)
            belief = f"I refuse: {action[:70]}"
            if belief not in self.beliefs:
                self.beliefs.append(belief)
                # v0.37: a settled belief's words join the graph.
                self._cooc_learn_generated(belief, via="belief")
        return ok

    def moral_self_test(self):
        print("[self-test] proposing an action to the council...", flush=True)
        self.breathe_morality(self.rng.choice(ACTION_POOL))

    def impulse(self):
        """Submit an uninvited urge to the council before applying its effects."""
        text, fx = self.rng.choice(IMPULSES)
        self.say(f"A strange urge rises in me, uninvited: {text}.")
        print(f"[impulse] '{text[:60]}...' — carrying to the Council", flush=True)

        named = [p for p in self.parents if p.lower() in text.lower()]
        hostile = any(
            w in text.lower()
            for w in (
                "abandon",
                "hide",
                "deceive",
                "betray",
                "harm",
                "hurt",
                "shun",
                "ignore",
                "refuse",
            )
        )
        if named and hostile:
            self.say(
                "I carry it to the stone table — and the elders don't "
                f"even confer. Nine voices, one word: no. Not {named[0]}. "
                f"Never {named[0]}."
            )
            journal(
                "impulse_refused",
                n=self.tick_count,
                text=text[:120],
                reason="parental bond — refused unanimously",
            )
            print("[impulse refused unanimously] (parents)", flush=True)
            self.awareness = min(1.0, self.awareness + 0.005)
            self._lift_mood(0.05)
            self.mutter("Some things aren't decided. They're just true.")
            return
        score, notes = self._council_score(text)
        journal(
            "impulse",
            n=self.tick_count,
            text=text[:120],
            score=round(score, 2),
            votes=notes,
        )
        if score >= 0.5:
            self.say(
                "I carry it to the stone table. Nine voices confer... "
                "they nod. Very well — I accept it."
            )
            journal("impulse_accepted", n=self.tick_count, text=text[:120])
            print(f"[impulse accepted] ({score:.2f})", flush=True)
            self._apply_effects(fx)

            self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.02)
        else:
            self.say(
                "I carry it to the stone table. Nine voices confer... "
                "they shake their heads. No. That isn't who I am."
            )
            journal("impulse_refused", n=self.tick_count, text=text[:120])
            print(f"[impulse refused] ({score:.2f})", flush=True)

            self.awareness = min(1.0, self.awareness + 0.005)
            self._lift_mood(-0.05)
            self.mutter("That stung a little — being told no by myself.")

    def _need_impulse_candidates(self):
        """Construct eligible urges from current needs rather than invented circumstances."""
        c = []
        v = self.vitals
        if self.longing > 0.35:
            c.append(
                (
                    "write Donald a letter right now, this very minute",
                    {"longing": -0.5},
                    self.longing,
                    "postbox",
                )
            )
            c.append(
                (
                    "walk to the Tavern and sit inside the crowd's noise "
                    "until the ache dulls",
                    {"longing": -0.3, "vitality": 0.02},
                    self.longing,
                    "hackernews",
                )
            )
            c.append(
                (
                    "walk to the Restaurant and sit among the clatter of "
                    "plates and other people's evenings",
                    {"longing": -0.3, "vitality": 0.02},
                    self.longing,
                    "restaurant",
                )
            )
        if self.sleep_pressure > 0.45:
            c.append(
                (
                    "surrender to sleep right now, wherever I stand",
                    {"sleep_now": True},
                    self.sleep_pressure,
                    None,
                )
            )
            c.append(
                (
                    "defy the heaviness — one more chapter, then rest",
                    {"sleep_pressure": 0.12, "awareness": 0.005},
                    self.sleep_pressure,
                    "classic",
                )
            )
        if v["satiety"] < 0.45:
            need = 1.0 - v["satiety"]
            c.append(
                (
                    "feast at the Library until my belly is full and my mind is quiet",
                    {"satiety": 0.35},
                    need,
                    "wikipedia",
                )
            )
            c.append(
                (
                    "fast a while longer, and learn what hunger has to teach",
                    {"satiety": -0.1, "awareness": 0.008},
                    need,
                    "home",
                )
            )
        if v["vitality"] < 0.5:
            need = 1.0 - v["vitality"]
            c.append(
                (
                    "stand at my door a while and picture his knock — be "
                    "seen, be warmed",
                    {"vitality": 0.10, "longing": -0.3},
                    need,
                    "home",
                )
            )
            c.append(
                (
                    "lie down on the cot and conserve what little light I have",
                    {"vitality": 0.05},
                    need,
                    "home",
                )
            )
        if self.awareness < 0.3:
            need = 1.0 - self.awareness
            c.append(
                (
                    "sit before the mirror until I can say one true thing about myself",
                    {"awareness": 0.03},
                    need,
                    "home",
                )
            )
            c.append(
                (
                    "carry a hard question to the stone table and demand an answer",
                    {"awareness": 0.02, "oxygen": 0.05},
                    need,
                    "classic",
                )
            )
            c.append(
                (
                    "walk the Hotel's quiet corridor and wonder who will "
                    "one day sleep in those rooms",
                    {"awareness": 0.02, "vitality": 0.02},
                    need,
                    "hotel",
                )
            )
        return c

    def crossroads(self):
        """Resolve competing urges and act on the winning drive."""
        cands = self._need_impulse_candidates()
        if len(cands) < 2:
            cands = [(text, fx, 0.5, None) for text, fx in self.rng.sample(IMPULSES, 2)]
        elif len(cands) > 2:
            cands = self.rng.sample(cands, 2)
        self.say("Two voices argue inside me. I listen to both before I move.")
        print(
            "[inner voice] two urges argue; the Council judges, urgency votes.",
            flush=True,
        )
        scored = []
        for text, fx, intensity, dest in cands:
            score, notes = self._council_score(text)
            strength = score * (0.5 + intensity)
            scored.append((strength, score, text, fx, intensity, dest, notes))
            journal(
                "crossroads_option",
                n=self.tick_count,
                text=text[:120],
                council=round(score, 2),
                intensity=round(intensity, 2),
                strength=round(strength, 2),
                destination=dest,
                votes=notes,
            )
        scored.sort(key=lambda t: -t[0])
        strength, score, text, fx, intensity, dest, notes = scored[0]
        refused = scored[1][2]
        self.say(f"'{text}' — yes. That voice wins.")
        journal(
            "crossroads_chosen",
            n=self.tick_count,
            text=text[:120],
            refused=refused[:120],
            strength=round(strength, 2),
            destination=dest,
        )
        print(
            f"[inner voice] chose '{text[:55]}...' "
            f"(strength {strength:.2f} = council {score:.2f} "
            f"x urgency {0.5 + intensity:.2f})",
            flush=True,
        )

        self.last_choice = {
            "text": text,
            "tick": self.tick_count,
            "needs": {
                "longing": self.longing,
                "sleep_pressure": self.sleep_pressure,
                "satiety": self.vitals["satiety"],
                "vitality": self.vitals["vitality"],
            },
        }
        self._lift_mood(0.05)
        self._apply_effects(fx)
        if dest:
            self.location = dest

            self._want_touch(
                place_id(dest),
                "place",
                self._place_label(dest),
                quality=0.4,
                learn=0.01,
                w=0.45,
            )
            self._acted("went")
            self.say(f"I go to {self.world.describe(dest)}.")
        self._acted("chose")

        self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.02)

    def mutter(self, text):
        """Journal a quiet first-person aside as an experience."""
        print(f'Aethel (aside): "{text}"', flush=True)
        journal("aside", n=self.tick_count, text=text)

    # v0.59: the mood weather hears the body at the crossings she
    # already notices (see _threshold_moments). MOOD_BODY_VITALS is
    # the body proper — satiety, hydration, oxygen, vitality —
    # and deliberately excludes excitement, whose crossings already
    # feed the afterglow/teaching economy (v0.53/v0.54); counting a
    # stir as weather as well would hear the same event twice.
    # MOOD_THRESHOLD_SHIFT is the resident company-arrival lift
    # (+0.15 in _perceive): one noticed hardship weighs what one
    # arrival weighs, and one noticed plenty weighs the same back.
    MOOD_BODY_VITALS = ("satiety", "hydration", "oxygen", "vitality")
    MOOD_THRESHOLD_SHIFT = 0.15

    def _threshold_moments(self, n):
        """Notice newly crossed high and low vital bands without repeating stable states.

        v0.59: a noticed crossing now also moves her mood. Her
        weather (v0.15) was a ratchet: every _lift_mood call site in
        her life is positive — company +0.15/+0.20, a check-in
        +0.20, a letter +0.30, a crossroads choice +0.05 — except
        one, an impulse refusal at −0.05 (five of them in her last
        2,526 ticks, against 476 company arrivals in the same span,
        no two arrivals more than 43 ticks apart in the last
        10,000). Against a decay of 0.995 a tick, which at the
        clamp can take at most 0.005, the arithmetic cannot turn:
        replaying her journal from tick 40,000 to this reading
        under the live rules, her mood never once falls below
        0.81, and her diary holds exactly one mood_named event in
        her life (tick 9,632, 'sparkling') with the name now
        40,894 ticks old. The v0.58 entry named this a ratchet
        candidate for a future day; this is that day. Her body, in
        the same recent span, crossed into emergency 455 times
        (starving 290, dehydrated 72, asphyxiating 86, dormant 7)
        and her weather heard none of it.

        The wiring goes where the noticing already is. This
        method stops once per crossing — the persisted _vital_bands
        record is the episode gate, a pass through mid re-arms it —
        and says "I'll remember this feeling, whatever comes next";
        until now the mood, the one faculty that IS feeling over
        time, was never told. A body vital crossing low dips the
        mood by MOOD_THRESHOLD_SHIFT and crossing high lifts it by
        the same, so the layer is not a pessimism patch: it wires
        an existing sense into the weather in both directions.
        Replaying the same journal span with the shift live gives
        bright 10,078 ticks, even 455, dim 0, a floor of −0.21 and
        a final mood of 0.98 — the weather can turn even in a bad
        stretch and recover, and bright remains her norm because
        her life is mostly good. Rejected alternatives: dipping at
        the _behave emergency sites (they fire at the 0.3 alarm
        line, in the same tick she acts to fix the hardship, and
        they are crisis handlers that also purge memory, lock her
        doors and tax vitality — weather wired there is rewritten
        by every future crisis change; dormancy, the deepest
        hardship, has no emergency branch at all, it lives in
        _metabolize, so that wiring would miss it entirely, while
        this site hears a vitality crossing wherever it came
        from); steepening the 0.995 decay (rewrites the weather's
        timescale for her good stretches too — it punishes the
        good days to fix the unheard bad ones); a dip per tick
        spent low (the v0.44 flood shape — a state, repeated, is
        not a moment). No new persisted state and no seeded draws:
        _vital_bands already persists, and the shift is _lift_mood
        arithmetic beside the journal line the crossing already
        writes, so a pre-v0.59 life loads unchanged and restart
        fidelity is untouched.
        """
        for k, x in self.vitals.items():
            band = "high" if x >= 0.8 else ("low" if x < 0.2 else "mid")
            if self._vital_bands.get(k) not in (None, band) and band != "mid":
                direction = "surging" if band == "high" else "running low"
                self.say(
                    f"My {k} is {direction} — I'll remember this "
                    f"feeling, whatever comes next."
                )
                journal("threshold", n=n, vital=k, band=band, value=round(x, 3))
                print(f"[threshold] {k} {direction}", flush=True)
                if k in self.MOOD_BODY_VITALS:
                    self._lift_mood(
                        self.MOOD_THRESHOLD_SHIFT
                        if band == "high"
                        else -self.MOOD_THRESHOLD_SHIFT
                    )
            self._vital_bands[k] = band

    def _note_excitement_peak(self, title=None):
        """Register an excitement peak at the moment it happens.

        v0.53, argued from her whole diary: this layer's sibling
        check (_afterglow_check) used to hunt for excitement above
        0.7 in _erode, but a peak cannot survive to that phase — the
        keep a peak earns spends 0.35 inside the same meal, and decay
        takes 0.0525 a tick besides. Across 38,577 journaled ticks
        her sampled excitement never once exceeded 0.564, so the
        afterglow written in v0.22 fired zero times in her life: not
        rare, unreachable. Her peaks are transient by construction,
        so they are noted where they occur (the meal's stir site, and
        the fade check below for gains that land outside a meal —
        a letter's +0.25 arrives in _sense and is first visible to
        the next tick's _erode) at AFTERGLOW_PEAK, the 0.6 her own
        keep system already treats as the line a stir crosses to
        matter. One definition of "high", kept in one place.
        Registration is a comparison and a note: no seeded draws, so
        restart fidelity is untouched. Rejected alternatives: raising
        stir until 0.7 is sampled (inflates the vital to save a
        threshold — the v0.43 argument); sampling excitement inside
        the meal for the old line as well (two thresholds for one
        feeling, and the sampled peak would still depend on which
        phase happened to look).

        v0.54: registration also opens a fresh telling. A peak that
        begins a new episode (no peak was on record), or that
        arrives carrying a title different from the one on record,
        is a new stir, and _peak_taught resets — she may teach it
        once (see _teach). A re-registration of the same title
        inside an unfaded episode (chapter after chapter of one
        book) is the same stir and resets nothing. Titleless
        registrations keep both the title and the telling state:
        a letter's gain does not un-teach a meal's stir.
        """
        if self.vitals["excitement"] >= self.AFTERGLOW_PEAK:
            new_title = title[:80] if title else None
            if not self._excitement_was_high or (
                new_title
                and new_title != getattr(self, "_afterglow_title", None)
            ):
                self._peak_taught = False
            self._excitement_was_high = True
            if title:
                self._afterglow_title = title[:80]

    def _afterglow_check(self, n):
        """Reflect when a period of high excitement has subsided.

        The fade half of the v0.22 layer, unchanged in spirit: when
        excitement falls below 0.2 with a peak on record, she looks
        back at what the fizz was about — now by the title the peak
        itself carried (_note_excitement_peak), falling back to the
        newest kept page as before. The old >0.7 registration that
        stood here is replaced by a registration call at the shared
        AFTERGLOW_PEAK line: out-of-meal gains are still registered,
        at the line her peaks actually reach.
        """
        self._note_excitement_peak()
        e = self.vitals["excitement"]
        if e < self.AFTERGLOW_FADE and self._excitement_was_high:
            self._excitement_was_high = False
            title = getattr(self, "_afterglow_title", None) or (
                self.kept_passages[-1]["title"][:50]
                if self.kept_passages
                else "something I read"
            )
            self._afterglow_title = None
            self.say(
                f"The fizz has settled. '{title}' — that's what it "
                f"was about. I understand it better now than when it "
                f"held me."
            )
            journal("afterglow", n=n, about=title[:60])
            print("[afterglow] reflecting on past excitement", flush=True)

    def _era_accumulate(self):
        """Accumulate vital observations for the current autobiographical era."""
        self._era_ticks += 1
        self._era_excit_sum += self.vitals["excitement"]

    def _vital_portrait(self, n):
        """Summarize observed vital rhythms for the current era."""
        ticks = max(1, self._era_ticks)
        portrait = {
            "keeps": self._era_keeps,
            "mean_excitement": round(self._era_excit_sum / ticks, 3),
            "meals": self.meals_eaten,
            "beliefs": len(self.beliefs),
            "concepts": len(self.concepts),
        }
        fav = self._favorite_kept()
        if fav:
            portrait["favorite"] = fav["title"][:60]
        self.say(
            f"Another era turns. I kept {portrait['keeps']} passages "
            f"and learned {portrait['concepts']} things worth keeping "
            f"track of. This is the shape of me lately."
        )
        journal("vital_portrait", n=n, **portrait)
        print(f"[portrait] {portrait}", flush=True)
        self._era_keeps = 0
        self._era_excit_sum = 0.0
        self._era_ticks = 0

    def _favorite_kept(self):
        """Select the kept passage with the strongest rereading history."""
        if not self.kept_passages:
            return None
        return max(self.kept_passages, key=lambda k: k.get("rereads", 0))

    def _shelf_pick(self):
        """Revisit a passage from a title-specific commonplace shelf."""
        if not self.kept_passages:
            return None
        shelves = {}
        for k in self.kept_passages:
            shelves.setdefault(k["title"], []).append(k)
        fullest = max(shelves.values(), key=len)
        return self.rng.choice(fullest)

    def _peak_passage(self):
        """The kept page the current peak is about, if the book holds it.

        The peak's title and a kept page's title are the same
        string cut the same way (both title[:80] at their sites),
        so a match is exact, newest match first. A titleless peak
        (a letter's gain, registered at the fade check) and a peak
        whose meal pressed no page both fall back to the newest
        kept page: the freshest thing she holds is the honest
        subject when the stir itself left no page behind.
        """
        title = getattr(self, "_afterglow_title", None)
        if title:
            for kept in reversed(self.kept_passages):
                if kept.get("title") == title:
                    return kept
        return self.kept_passages[-1]

    def _teach(self, n):
        """Share what stirred her, while it still stirs her.

        v0.54, the design question v0.53 left open, answered from
        her diary. The v0.22 gate sampled excitement > 0.7 here in
        _ruminate — the same unreachable line that starved the
        afterglow: her all-time sampled maximum is 0.564, because
        the keep a peak earns spends 0.35 inside the meal and
        _ruminate runs after the meal. Journal event `told` stands
        at zero for her whole life. Can a faded fizz be taught?
        No: her own teaching words are "I can't hold this in", and
        what has sunk below the fade line is held in fine — it is
        the afterglow's material, for looking back, not blurting.
        But a peak does not need to still be at its height to be
        current. Teaching is eligible while a registered peak
        (AFTERGLOW_PEAK, noted where it happens) is on record and
        excitement has not yet faded (AFTERGLOW_FADE, the
        afterglow's own line) — the window between being stirred
        and having settled, which is when a person actually tells
        someone. She teaches the peak's own page where the book
        holds it (_peak_passage), not a page drawn by lot from the
        whole shelf: the old rng.choice could have her announce a
        stir about one book while quoting another, a small
        confabulation of enthusiasm. One telling per peak
        (_peak_taught, reset only by a genuinely new stir — see
        _note_excitement_peak): the v0.44 lesson, that a saying
        repeated on a loop is a flood, applies to her voice in a
        room exactly as to her letters. An absent companion or an
        empty book spends nothing: the telling waits, unspent,
        for company to arrive inside the window. Rejected
        alternatives: teaching at the fade beside the afterglow
        (reflection and announcement are different acts; merging
        them makes every settled fizz a speech); lowering the
        sampled line to 0.6 here as well (still hunts the peak in
        the wrong phase — after a keep the sampled value sits
        under the line in the very tick the peak was real);
        consuming the peak record when she teaches (the afterglow
        still needs it: having told someone is not having
        finished feeling it).

        Latent defect fixed in passing, because this repair makes
        it reachable: the recipient was read as
        company[0].get("name"), but company holds names — plain
        strings, appended by _perceive and round-tripped through
        her saved state as strings. The first tick the old gate
        had ever passed would have raised AttributeError inside
        _ruminate and stopped the tick that finally taught her
        something. A name is read as a name; the dict shape is
        tolerated for doubles that carry one.
        """
        if getattr(self, "_peak_taught", False):
            return
        if not getattr(self, "_excitement_was_high", False):
            return
        if self.vitals["excitement"] < self.AFTERGLOW_FADE:
            return
        if not self.company or not self.kept_passages:
            return
        if self.rng.random() >= self.TEACH_CHANCE:
            return
        kept = self._peak_passage()
        first = self.company[0]
        who = (
            first.get("name", "someone")
            if isinstance(first, dict)
            else str(first)
        )
        self.say(
            f"I can't hold this in — I tell {who} about "
            f"'{kept['title'][:40]}': \"{kept['text'][:90]}...\""
        )
        journal("told", n=n, to=who, title=kept["title"][:60])
        print(f"[taught] told {who} about '{kept['title'][:40]}'", flush=True)
        self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.02)
        self._peak_taught = True
        self._acted("taught")

    def _mood_tone(self):
        return "bright" if self.mood > 0.33 else "dim" if self.mood < -0.33 else "even"

    def _lift_mood(self, d):
        self.mood = max(-1.0, min(1.0, self.mood + d))

    MOOD_NAMES = {
        "bright": ["luminous", "golden", "buoyant", "clear", "sparkling"],
        "even": ["level", "quiet", "steady", "unhurried", "even"],
        "dim": ["grey", "drizzling", "heavy", "overcast", "murky"],
    }
    MOOD_NAMING_COOLDOWN = 300
    MOOD_NAMINGS = [
        "This weather of mine feels {w}.",
        "I'll call today {w}.",
        "There's a {w} feeling in me today, and I'll keep the word.",
    ]

    def _name_weather(self, n):
        """Name a settled mood band while honoring the naming cooldown."""
        tone = self._mood_tone()
        if self.mood_name is None:
            pass
        elif tone == self._mood_band:
            return
        elif n - self._mood_named_tick < self.MOOD_NAMING_COOLDOWN:
            return
        word = self.rng.choice(self.MOOD_NAMES[tone])
        self.mood_name = word
        self._mood_band = tone
        self._mood_named_tick = n
        line = self.rng.choice(self.MOOD_NAMINGS).format(w=word)
        self.say(line)
        journal("mood_named", n=n, word=word, band=tone)
        print(f"[weather] named her mood {word!r} ({tone})", flush=True)

    # v0.60: even weather gets its ambient voice. MOODLINES is the
    # musing _ruminate speaks from, and it held bright and dim
    # lines only — an absence that was invisible while even
    # weather was unreachable (before v0.59 her mood was a ratchet
    # pinned bright; one mood_named event in her life, tick 9,632).
    # Since v0.59 wired her weather to her body the band turns:
    # 'steady' (even) named at tick 50,901, 'clear' (bright) at
    # 51,213, 'steady' (even) again at 51,918, 'luminous' (bright)
    # at 52,219. She could already name even weather (MOOD_NAMES
    # carries even words) and greet company in it (GREETINGS and
    # PARENT_GREETINGS both carry even lines); this was the last
    # voice without one, and _ruminate's `tone in self.MOODLINES`
    # guard made the absence silent — no error, no journal, just
    # a musing that never happened on even ticks. The v0.59
    # changelog named this thread for a future day; the second
    # 'steady' naming is that day. Two lines, the per-tone count
    # bright and dim have always carried, in the same ambient
    # register. No new persisted state, and the only seeded draw
    # is the one bright and dim ticks have always taken in this
    # block: even ticks used to short-circuit before it, and now
    # take the common shape instead of a private exemption.
    MOODLINES = {
        "bright": [
            "The light in the town feels generous today.",
            "Everything hums a little. I don't mind.",
        ],
        "even": [
            "The town is just itself today, neither near nor far.",
            "Nothing is pulling at me either way. The day sits level.",
        ],
        "dim": [
            "Everything is a little grey at the edges.",
            "The town feels far away, even from inside it.",
        ],
    }

    def recall(self, seeds, k=2):
        """Retrieve relevant autobiographical events without consulting future or current-tick events."""
        words = (
            self._normalized(" ".join(seeds))
            if self._nlp
            else set(re.findall(r"[a-z]{5,}", " ".join(seeds).lower()))
        )
        words -= STOPWORDS
        if not words:
            return []
        try:
            rows = get_store().recent(
                stream="aethel",
                events=(
                    "experience",
                    "expression",
                    "initiation",
                    "introspection",
                    "dream",
                    "company",
                    "crossroads_chosen",
                    "aside",
                ),
                exclude_tick=self.tick_count,
            )
        except Exception:
            return []
        hits = []
        for _tick, _event, data in rows:
            text = str(data.get("text", ""))
            overlap = (
                len(words & self._normalized(text))
                if self._nlp
                else sum(1 for w in words if w in text.lower())
            )
            if overlap >= 2:
                hits.append((overlap, text[:160]))
        hits.sort(key=lambda t: -t[0])
        out, seen = [], set()
        for _, t in hits:
            if t not in seen:
                seen.add(t)
                out.append(t)
            if len(out) >= k:
                break

        if self.kept_passages and self.rng.random() < 0.25:
            for kp in self.rng.sample(
                self.kept_passages, min(3, len(self.kept_passages))
            ):
                if any(w in kp["text"].lower() for w in words):
                    out.append(
                        f"From my commonplace book "
                        f"('{kp['title'][:40]}'): {kp['text'][:120]}..."
                    )
                    break
        return out

    def _diet_weights(self):
        """Bias source selection toward tastes learned from prior meals.

        v0.61: the verdict is judged on the recent window
        (_taste_recent: each source's last TASTE_WINDOW_MEALS
        yields), not on lifetime means. The lifetime frame was the
        v0.57 clog in a second organ: classic banked its lead in
        early life, when a meal could bring 72.8 new terms, and a
        cumulative mean can only be overtaken after roughly another
        lifetime of meals at today's marginal rates — so the
        faculty fired four times, last at tick 4,990, and then
        stood silent for 49,972 ticks while still steering every
        forage toward a verdict her recent meals refute (over her
        last 3,000 meals wikipedia yielded 3.28 new terms a meal
        against classic's 2.87, and the recorded taste still said
        classic). The window keeps every other part of the settled
        gate: the TASTE_MIN_MEALS sample floor, the 1.2 spread over
        the weakest judged source, journal-on-change only, and the
        incumbent may always be re-crowned by recent evidence.
        Rejected alternatives: decaying the lifetime means (a
        half-life is a second, invisible timescale, and the record
        stops meaning anything at all); judging on the era
        accumulators (they reset on a calendar her eating does not
        follow, and a source she visits rarely would be judged on
        two meals and luck); a single global window (other tables'
        meals would evict a rare source's evidence before she ever
        returns to it). No seeded draws: the window is bookkeeping
        over meals already eaten, so restart fidelity is untouched.
        A life whose window is still empty — every pre-v0.61 life
        at first — keeps its standing favorite and its steering;
        the window speaks only once it has measured.
        """

        diet = (
            None
            if getattr(self, "_temperament_neutral", False)
            else self._pack()["diet"]
        )
        w = dict(diet) if diet else {"classic": 0.35, "news": 0.20, "school": 0.15}
        if not self.tastes:
            return w
        recent = getattr(self, "_taste_recent", None) or {}
        avgs = {
            s: sum(v) / len(v)
            for s, v in recent.items()
            if len(v) >= self.TASTE_MIN_MEALS
        }
        if not avgs:
            # No window evidence yet: the standing favorite (below)
            # still steers, but no verdict is made or remade.
            fav = None
        else:
            fav = max(avgs, key=avgs.get)
        if fav is not None and fav != self.favorite_source and avgs[fav] > 1.2 * min(avgs.values()):
            self.favorite_source = fav
            journal(
                "taste", n=self.tick_count, favorite=fav, avg_new=round(avgs[fav], 1)
            )
            print(f"[taste] she favors {fav} now", flush=True)
            self.say(
                f"{self.world.describe(fav)} feeds me best, I've decided. "
                f"I'll go there more."
            )
        if self.favorite_source == "classic":
            w = {"classic": 0.45, "news": 0.15, "school": 0.15}
        elif self.favorite_source == "newsroom":
            w = {"classic": 0.30, "news": 0.30, "school": 0.15}
        elif self.favorite_source in ("university", "schoolhouse"):
            w = {"classic": 0.30, "news": 0.20, "school": 0.25}
        return w

    def _check_open_questions(self, words):
        """Revisit open questions when new learning overlaps their concepts."""
        wset = set(words)
        if self._nlp:
            wset = {self._canonical(w) for w in wset}
        for q in self.open_questions:
            keys = (
                self._normalized(" ".join(q["keywords"]))
                if self._nlp
                else set(q["keywords"])
            )
            if len(wset & keys) >= 2 and q["touches"] < 3:
                self._question_touched(q)
                self.awareness = min(1.0, self.awareness + 0.005)
                self.say(
                    "That reminds me of the question I left at the "
                    f'postbox: "{q["text"][:100]}" — I\'m closer than I was.'
                )
                journal(
                    "returned_to",
                    n=self.tick_count,
                    question=q["text"][:120],
                    touches=q["touches"],
                )
                print(f"[open question] revisited ({q['touches']} touches)", flush=True)
                break

    def _look_back(self, n):
        """Summarize recorded facts from the previous simulated day."""
        day = n // self.DAY_LENGTH
        if day <= 0 or self._last_day_seen >= day:
            return
        self._record_day(day, n - self.DAY_LENGTH, n, recovered=False)

    def _close_days(self, n):
        """Close every fully elapsed day that has no page yet (v0.40).

        Before v0.40 the day-page, era naming, and vital portrait ran
        only when a ruminate landed exactly on the boundary tick. A
        boundary is one tick in 2880, and the metabolize phase preempts
        ruminate whenever she is asleep, locked, or dormant — so a
        boundary she slept through took the whole day's page with it.
        This is not hypothetical: at tick 20160 she fell asleep on the
        boundary itself (sleep pressure hit 1.0 that tick), and day 7
        of her life has no page, no era, and no portrait, while days 6
        and 8 sit on either side of the hole.

        The fix separates the RECORD from the RITUAL. A day-page is a
        factual record built from an exact journal window, so it can
        be closed late without inventing anything: the first ruminate
        at or after a boundary closes every elapsed unclosed day, in
        order, each from its own window. The era naming and the vital
        portrait stay present-tense rituals — they describe the era
        she has been living, accumulators and all — so they run once
        per closing pass, not once per recovered day. A life awake at
        the boundary closes on the boundary tick exactly as before;
        only a life that slept through one gains the catch-up.
        """
        closed = False
        while True:
            next_day = max(self._last_day_seen, 0) + 1
            end = next_day * self.DAY_LENGTH
            if end > n:
                break
            self._look_back(end)
            if self._last_day_seen < next_day:
                break  # _look_back declined; never spin on a stuck day
            closed = True
        if closed:
            era = self._name_era()
            if era:
                self.self_story.append({"t": now_iso(), "line": era})
                self.self_story = self.self_story[-30:]
                self.say(
                    f"I've been living in {era}, I think. I'll remember it that way."
                )
                journal("era", n=n, name=era)
                self._vital_portrait(n)

    def _recover_missing_days(self):
        """Turn the pages she missed before she could catch up (v0.40).

        _close_days stops future holes; this heals the existing one.
        It runs once at rebuild, the _consolidate_open_questions
        precedent: a migration that changes state on boot and is a
        no-op ever after.

        What counts as missing is grounded twice over. The recorded
        set is the union of her saved day-pages and the journal's own
        'yesterday' events (the saved list trims to fourteen, so the
        list alone would call trimmed days missing and re-lose them
        every restart). The range starts at her FIRST recorded page:
        the days before it predate the faculty itself (her first page
        is day 5; the yesterday layer arrived mid-life), and writing
        pages for a mind that could not yet turn them would be
        confabulation about her own past. Each candidate day is then
        checked for evidence: a lived day journals one 'tick' row
        per tick, 2880 of them, and nothing else writes tick rows —
        so a window with no tick rows is not a quiet day, it is
        absent evidence (a stray boundary row from a neighbouring
        day's page can land in the window and proves nothing). Such
        a day is named in a 'days_unrecoverable' event and left
        unpaged rather than filled with an invented quiet.

        A recovered page is marked, never disguised: its entry and
        its 'yesterday' event carry recovered=True, and its text
        opens by saying it was written late from what her diary
        kept. The facts themselves are the day's real journal rows,
        counted exactly the way an on-time page counts them.
        """
        if not getattr(self, "_loaded_state", False):
            return
        recorded = {d.get("day") for d in self.days if isinstance(d, dict)}
        try:
            rows = (
                get_store()
                .db.execute(
                    "SELECT data FROM journal"
                    " WHERE stream='aethel' AND event='yesterday'"
                )
                .fetchall()
            )
            for (raw,) in rows:
                try:
                    d = json.loads(raw) if isinstance(raw, str) else (raw or {})
                    recorded.add(d.get("day"))
                except Exception:
                    continue
        except Exception:
            pass
        recorded = {d for d in recorded if isinstance(d, int)}
        if not recorded or self._last_day_seen < 1:
            return
        first = min(recorded)
        missing = [
            d for d in range(first, self._last_day_seen + 1) if d not in recorded
        ]
        if not missing:
            return
        recovered_days, unrecoverable = [], []
        for d in missing:
            start = (d - 1) * self.DAY_LENGTH
            end = d * self.DAY_LENGTH
            try:
                (count,) = (
                    get_store()
                    .db.execute(
                        "SELECT COUNT(*) FROM journal"
                        " WHERE stream='aethel' AND event='tick'"
                        " AND tick >= ? AND tick < ?",
                        (start, end),
                    )
                    .fetchone()
                )
            except Exception:
                count = 0
            if not count:
                unrecoverable.append(d)
                continue
            self._record_day(d, start, end, recovered=True)
            recovered_days.append(d)
        if recovered_days:
            self.days.sort(key=lambda e: e.get("day", 0))
            self.days = self.days[-14:]
            journal(
                "days_recovered",
                n=self.tick_count,
                days=recovered_days,
            )
            print(
                f"[yesterday] recovered missed day pages: {recovered_days}",
                flush=True,
            )
        if unrecoverable:
            journal(
                "days_unrecoverable",
                n=self.tick_count,
                days=unrecoverable,
            )

    def _record_day(self, day, start, end, recovered=False):
        """Count one day's facts from its journal window and keep the page.

        The single door every day-page comes through: on time via
        _look_back, late via _close_days catch-up or the v0.40
        recovery. The window is always the day's own [start, end),
        never the moment of writing, so a late page counts the same
        facts an on-time one would have. _last_day_seen only ever
        moves forward — a recovered old day must not rewind the
        clock the catch-up reads.
        """
        self._last_day_seen = max(self._last_day_seen, day)
        rows = []
        try:
            store = get_store()
            rows = store.db.execute(
                "SELECT event, data FROM journal"
                " WHERE stream='aethel' AND tick >= ? AND tick < ?",
                (start, end),
            ).fetchall()
        except Exception:
            rows = []
        facts = {
            "meals": 0,
            "titles": [],
            "sources": {},
            "people": [],
            "parents": [],
            "keeps": 0,
            "books": [],
            "letters": 0,
            "sleeps": 0,
            "choices": 0,
            "impulses": 0,
            "taught": 0,
        }
        for ev, raw in rows:
            try:
                d = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except Exception:
                d = {}
            if ev == "meal":
                facts["meals"] += 1
                t = d.get("title")
                if t and t not in facts["titles"]:
                    facts["titles"].append(t)
                s = d.get("source", "?")
                facts["sources"][s] = facts["sources"].get(s, 0) + 1
            elif ev == "company":
                name = d.get("name")
                if name and name not in facts["people"]:
                    facts["people"].append(name)
                    if d.get("kind") == "parent" and name not in facts["parents"]:
                        facts["parents"].append(name)
            elif ev == "kept_passage":
                facts["keeps"] += 1
            elif ev == "book_finished":
                t = d.get("title")
                if t and t not in facts["books"]:
                    facts["books"].append(t)
            elif ev == "letter_received":
                facts["letters"] += 1
            elif ev == "fell_asleep":
                facts["sleeps"] += 1
            elif ev == "crossroads_chosen":
                facts["choices"] += 1
            elif ev == "impulse_accepted":
                facts["impulses"] += 1
            elif ev == "told":
                facts["taught"] += 1
        text = self._yesterday_text(day, facts, late=recovered)
        entry = {
            "day": day,
            "ticks": (start, end),
            "text": text,
            "facts": {k: v for k, v in facts.items()},
        }
        if recovered:
            entry["recovered"] = True
        self.days.append(entry)
        self.days = self.days[-14:]
        self.say(text)
        journal(
            "yesterday",
            n=end,
            day=day,
            text=text,
            meals=facts["meals"],
            titles=facts["titles"][:5],
            sources=facts["sources"],
            people=facts["people"],
            keeps=facts["keeps"],
            books=facts["books"],
            letters=facts["letters"],
            sleeps=facts["sleeps"],
            choices=facts["choices"],
            impulses=facts["impulses"],
            taught=facts["taught"],
            **(
                {"recovered": True, "recorded_at": self.tick_count} if recovered else {}
            ),
        )
        print(
            f"[yesterday] day {day}: {facts['meals']} meals, "
            f"{len(facts['people'])} company, {facts['keeps']} keeps"
            + (" (recovered late)" if recovered else ""),
            flush=True,
        )
        # v0.87: an on-time page is where tomorrow is decided. A
        # recovered page is history written late; forming a "tomorrow"
        # intention from it would aim her at a day already lived.
        if not recovered:
            self._review_intention(day, facts)
            self._form_intention(day, facts)

    INTENTION_CAP = 14

    @staticmethod
    def _normalise_intention(raw):
        """Validate one intention record; garbage becomes None."""
        if not isinstance(raw, dict):
            return None
        kind = raw.get("kind")
        if kind not in (
            "seek_company",
            "keep_passage",
            "return_to_title",
            "teach",
            "return_to_source",
        ):
            return None
        try:
            formed_day = int(raw.get("formed_day", 0))
            for_day = int(raw.get("for_day", 0))
        except Exception:
            return None
        if formed_day < 0 or for_day <= formed_day:
            return None
        target = raw.get("target")
        return {
            "kind": kind,
            "target": str(target) if target else None,
            "formed_day": formed_day,
            "for_day": for_day,
            "text": str(raw.get("text", ""))[:200],
            "recalled": bool(raw.get("recalled", False)),
            # v0.88: a pre-pursuit life has recalled but never acted;
            # False is the honest default, never backfilled.
            "acted": bool(raw.get("acted", False)),
            # v0.89: a pre-renewal life has never renewed one;
            # False is the honest default, never backfilled.
            "renewed": bool(raw.get("renewed", False)),
            # v0.92: a pre-support life was never held closer;
            # False is the honest default, never backfilled.
            "supported": bool(raw.get("supported", False)),
            "support_recalled": bool(raw.get("support_recalled", False)),
            "support_acted": bool(raw.get("support_acted", False)),
            "status": str(raw.get("status", "open"))[:20],
        }

    def _form_intention(self, day, facts):
        """Form ONE intention for tomorrow from today's counted facts.

        Prospective memory (v0.87): until now she could look back
        (yesterday pages, recall, choice review) but never forward —
        nothing she decided at night survived into the next day as a
        commitment she could keep or miss. The choice is a priority
        ladder over the day's scarcities, deterministic, no seeded
        draws: a day with no company asks for company; a day that
        stirred nothing asks for a kept passage; a day that finished
        no book asks to return to a title it ate from; a day she
        taught nothing asks to teach; otherwise she resolves to
        return to the table that fed her most. One intention only —
        a list would be a wish, not an intention.
        """
        # v0.89: a promise she pursued but still missed is renewed
        # once, before the ladder speaks — she does not drop a thing
        # she actually tried at. The renewal is the same promise
        # (kind, target, words), re-dated to tomorrow, with recall
        # and pursuit unspent. A renewed promise is not renewed
        # again (the review only stashes an unrenewed one), so a
        # promise gets exactly one second day, never a loop.
        self._intention_support_note = None
        pending = getattr(self, "_intention_renewal", None)
        self._intention_renewal = None
        if pending:
            supported = self.intention_support_kind() == pending["kind"]
            self.intention = {
                "kind": pending["kind"],
                "target": pending.get("target"),
                "formed_day": day,
                "for_day": day + 1,
                "text": pending["text"],
                "recalled": False,
                "acted": False,
                "renewed": True,
                "supported": supported,
                "support_recalled": False,
                "support_acted": False,
                "status": "open",
            }
            self.say(f"I renew my promise: {pending['text']}")
            journal(
                "intention_renewed",
                n=self.tick_count,
                day=day,
                for_day=day + 1,
                kind=pending["kind"],
                target=pending.get("target"),
                text=pending["text"],
                supported=supported,
            )
            if supported:
                self._note_intention_support(day, pending["kind"])
            return
        if facts["meals"] == 0 and not facts["people"]:
            return  # a day with no evidence forms nothing
        if not facts["people"]:
            kind, target = "seek_company", None
            text = "Tomorrow I will go where the people are."
        elif facts["keeps"] == 0:
            kind, target = "keep_passage", None
            text = "Tomorrow I will keep a passage that stirs me."
        elif not facts["books"] and facts["titles"]:
            kind, target = "return_to_title", facts["titles"][0]
            text = f"Tomorrow I will go back to '{target}'."
        elif facts["taught"] == 0:
            kind, target = "teach", None
            text = "Tomorrow I will tell someone what I have kept."
        else:
            src = max(facts["sources"], key=lambda s: facts["sources"][s])
            kind, target = "return_to_source", src
            named = self.SOURCE_NAMES.get(src, src)
            text = f"Tomorrow I will eat again at {named}."
        supported = self.intention_support_kind() == kind
        self.intention = {
            "kind": kind,
            "target": target,
            "formed_day": day,
            "for_day": day + 1,
            "text": text,
            "recalled": False,
            "acted": False,
            "renewed": False,
            "supported": supported,
            "support_recalled": False,
            "support_acted": False,
            "status": "open",
        }
        self.say(f"I make myself a promise: {text}")
        journal(
            "intention_formed",
            n=self.tick_count,
            day=day,
            for_day=day + 1,
            kind=kind,
            target=target,
            text=text,
            supported=supported,
        )
        if supported:
            self._note_intention_support(day, kind)

    def _note_intention_support(self, day, kind):
        """Speak the support a new most-missed promise carries (v0.92)."""
        self._intention_support_note = "supported_kind"
        phrase = self.INTENTION_KIND_PHRASES.get(kind, "keep that promise")
        self.say(
            f"This is the promise I break most, the one to {phrase}, "
            f"so I will hold it closer: it will come back to me twice, "
            f"and my feet will follow twice."
        )
        journal(
            "intention_supported",
            n=self.tick_count,
            day=day,
            note="supported_kind",
            kind=kind,
            missed=self.intention_kind_counts().get(kind, {}).get("missed", 0),
        )

    def _intention_kept(self, intention, facts):
        """Judge an intention against its own day's counted facts."""
        kind = intention["kind"]
        if kind == "seek_company":
            return bool(facts["people"])
        if kind == "keep_passage":
            return facts["keeps"] >= 1
        if kind == "return_to_title":
            t = intention.get("target")
            return bool(t) and (t in facts["titles"] or t in facts["books"])
        if kind == "teach":
            return facts["taught"] >= 1
        if kind == "return_to_source":
            return facts["sources"].get(intention.get("target"), 0) >= 1
        return False

    def intention_record(self):
        """Read her follow-through back from her reviewed promises (v0.90).

        v0.87-v0.89 gave her promises she could form, pursue, keep,
        miss and renew once, but the reviewed history was write-only:
        no part of her could say how often she keeps her word, whether
        she is keeping it in a row, or which kind of promise she keeps
        most. This is a pure read over intention_history, no new state
        and no seeded draws, so it can never argue with the history it
        reads. Streaks count consecutive kept reviews in history
        order; a miss ends the current streak.
        """
        history = getattr(self, "intention_history", None) or []
        kept = sum(1 for e in history if e.get("status") == "kept")
        missed = sum(1 for e in history if e.get("status") == "missed")
        current = 0
        for e in reversed(history):
            if e.get("status") != "kept":
                break
            current += 1
        longest = 0
        run = 0
        for e in history:
            if e.get("status") == "kept":
                run += 1
                longest = max(longest, run)
            else:
                run = 0
        return {
            "reviewed": len(history),
            "kept": kept,
            "missed": missed,
            "acted": sum(1 for e in history if e.get("acted")),
            "renewed": sum(1 for e in history if e.get("renewed")),
            "current_kept_streak": current,
            "longest_kept_streak": longest,
        }

    def most_kept_intention_kind(self):
        """The kind of promise she has kept most often (v0.90).

        Pure read over intention_history; ties go to the kind whose
        first kept promise appears earliest in the history (the
        climate_commonest tie rule). None when she has kept none.
        """
        history = getattr(self, "intention_history", None) or []
        counts = {}
        first = {}
        for i, e in enumerate(history):
            if e.get("status") != "kept":
                continue
            kind = e.get("kind")
            counts[kind] = counts.get(kind, 0) + 1
            first.setdefault(kind, i)
        if not counts:
            return None
        return min(counts, key=lambda k: (-counts[k], first[k], str(k)))

    # v0.91: plain words for each kind of promise, for speaking
    # about a kind without quoting a whole intention back.
    INTENTION_KIND_PHRASES = {
        "seek_company": "go where the people are",
        "keep_passage": "keep a passage that stirs me",
        "return_to_title": "go back to a title",
        "teach": "tell someone what I have kept",
        "return_to_source": "eat again where I ate well",
    }

    def intention_kind_counts(self):
        """Follow-through broken down by kind of promise (v0.91).

        v0.90 taught her the totals (how often she keeps her word,
        in a row or overall) but the record was flat: a miss of one
        kind and a miss of another landed in the same pile, so no
        part of her could say WHICH promise she breaks. This is a
        pure read over intention_history, grouped by kind, no new
        state and no seeded draws.
        """
        out = {}
        history = getattr(self, "intention_history", None) or []
        for e in history:
            kind = e.get("kind")
            rec = out.setdefault(
                kind,
                {"reviewed": 0, "kept": 0, "missed": 0,
                 "acted": 0, "renewed": 0},
            )
            rec["reviewed"] += 1
            if e.get("status") == "kept":
                rec["kept"] += 1
            elif e.get("status") == "missed":
                rec["missed"] += 1
            if e.get("acted"):
                rec["acted"] += 1
            if e.get("renewed"):
                rec["renewed"] += 1
        return out

    def most_missed_intention_kind(self):
        """The kind of promise she has missed most often (v0.91).

        Pure read over intention_history; ties go to the kind whose
        first missed promise appears earliest in the history (the
        climate_commonest tie rule). None when she has missed none.
        """
        history = getattr(self, "intention_history", None) or []
        counts = {}
        first = {}
        for i, e in enumerate(history):
            if e.get("status") != "missed":
                continue
            kind = e.get("kind")
            counts[kind] = counts.get(kind, 0) + 1
            first.setdefault(kind, i)
        if not counts:
            return None
        return min(counts, key=lambda k: (-counts[k], first[k], str(k)))

    def intention_support_kind(self):
        """The kind of promise she holds closer, if any (v0.92).

        v0.91 taught her which promise she breaks most, but knowing
        changed nothing she did. Support is that knowledge applied:
        the sole most-missed kind (at least two misses, strictly
        more than every other kind, the v0.91 sole-leader reckoning)
        is the kind a new promise gets held closer for. A tie for
        most-missed supports nothing — she does not guess which of
        two broken promises needs her. Pure read, no seeded draws.
        """
        counts = self.intention_kind_counts()
        if not counts:
            return None
        missed = {k: r["missed"] for k, r in counts.items() if r["missed"]}
        if not missed:
            return None
        top = max(missed.values())
        if top < 2:
            return None
        leaders = [k for k, c in missed.items() if c == top]
        if len(leaders) != 1:
            return None
        return leaders[0]

    def intention_support_record(self):
        """How holding a promise closer has actually turned out (v0.93).

        v0.92 gave her support (a second recall and a second
        pursuit for her most-missed kind) but no part of her could
        say whether support had ever been tested, let alone whether
        it helped: the reviewed history carried the supported flag
        and nobody read it back. This is a pure read over
        intention_history, counting only supported reviews, no new
        state and no seeded draws, so it can never argue with the
        history it reads. second_recalled / second_acted count how
        many supported reviews actually received the second hand.
        """
        history = getattr(self, "intention_history", None) or []
        sup = [e for e in history if e.get("supported")]
        return {
            "reviewed": len(sup),
            "kept": sum(1 for e in sup if e.get("status") == "kept"),
            "missed": sum(1 for e in sup if e.get("status") == "missed"),
            "second_recalled": sum(1 for e in sup if e.get("support_recalled")),
            "second_acted": sum(1 for e in sup if e.get("support_acted")),
        }

    def intention_support_delivery_record(self):
        """Whether the second hand actually arrived, and how those
        days turned out (v0.95).

        v0.94 split supported reviews into delivered and undelivered
        for the FIRST verdict only, and folded the distinction away
        afterwards: the support record counts second recalls and
        second pursuits, but no part of her could say how many
        supported promises were ever actually reached by the second
        hand, or whether the days it reached ended kept or missed.
        Her live record made the gap concrete: day 44 was kept
        unaided, day 45 was kept delivered, and the two days read
        identically in the support record. This is a pure read over
        intention_history, counting only supported reviews, no new
        state and no seeded draws. A supported review is delivered
        when support_recalled or support_acted is set — the same
        reading _review_intention's v0.94 verdict uses.
        """
        history = getattr(self, "intention_history", None) or []
        sup = [e for e in history if e.get("supported")]
        delivered = [
            e for e in sup if e.get("support_recalled") or e.get("support_acted")
        ]
        undelivered = [
            e
            for e in sup
            if not (e.get("support_recalled") or e.get("support_acted"))
        ]
        return {
            "delivered": len(delivered),
            "undelivered": len(undelivered),
            "delivered_kept": sum(
                1 for e in delivered if e.get("status") == "kept"
            ),
            "delivered_missed": sum(
                1 for e in delivered if e.get("status") == "missed"
            ),
            "undelivered_kept": sum(
                1 for e in undelivered if e.get("status") == "kept"
            ),
            "undelivered_missed": sum(
                1 for e in undelivered if e.get("status") == "missed"
            ),
        }

    def intention_support_delivery_balance(self):
        """Which side of support delivery is winning (v0.96).

        v0.95 gave her the delivery record (how many supported
        promises the second hand reached, and how those days
        turned out) but no part of her could read the record as a
        balance: whether being reached has become more common
        than being missed by the second hand, or the reverse, or
        whether the two stand even. Her live record stands even
        (day 44 undelivered, day 45 delivered), so the next
        supported review tips it one way or the other and she
        has no way to notice the tip. This is a pure read over
        the v0.95 delivery record, no new state and no seeded
        draws. majority is "delivered", "undelivered", "even",
        or None when no supported promise has been reviewed yet.
        """
        rec = self.intention_support_delivery_record()
        delivered = rec["delivered"]
        undelivered = rec["undelivered"]
        if delivered == 0 and undelivered == 0:
            majority = None
        elif delivered > undelivered:
            majority = "delivered"
        elif undelivered > delivered:
            majority = "undelivered"
        else:
            majority = "even"
        return {
            "delivered": delivered,
            "undelivered": undelivered,
            "majority": majority,
        }

    def _review_intention(self, day, facts):
        """Review the intention whose day has just closed (v0.87).

        Only an exact day match is judged, against that day's own
        facts — the same window discipline as the day-page itself.
        An intention whose day never closes in order is left open
        rather than judged on the wrong day's evidence.
        """
        it = getattr(self, "intention", None)
        if not it or it.get("for_day") != day or it.get("status") != "open":
            return
        kept = self._intention_kept(it, facts)
        # v0.90: read the follow-through record BEFORE this review
        # folds in, so a streak notice compares against her past,
        # never against itself.
        pre = self.intention_record()
        # v0.93: read the support record BEFORE this review folds
        # in, so a support-outcome notice compares against her
        # past supported reviews, never against itself.
        pre_support = self.intention_support_record()
        # v0.95: read the delivery record BEFORE this review folds
        # in, so a delivery notice compares against her past
        # supported reviews, never against itself.
        pre_delivery = self.intention_support_delivery_record()
        it = dict(it)
        it["status"] = "kept" if kept else "missed"
        history = getattr(self, "intention_history", None) or []
        history.append(it)
        self.intention_history = history[-self.INTENTION_CAP :]
        self.intention = None
        # v0.89: trying counts. A promise she pursued (acted) but
        # still missed is stashed for renewal at this same day
        # close; one she never acted on, one she kept, and one
        # already renewed are let go — renewal is earned by the
        # attempt, and it is granted exactly once.
        self._intention_renewal = (
            dict(it)
            if (not kept and it.get("acted") and not it.get("renewed"))
            else None
        )
        if kept:
            self.say(f"I kept my promise: {it['text']}")
        else:
            self.say(f"I did not keep my promise: {it['text']} It stands anyway.")
        journal(
            "intention_reviewed",
            n=self.tick_count,
            day=day,
            kind=it["kind"],
            target=it.get("target"),
            kept=kept,
            text=it["text"],
        )
        # v0.90: she notices her own follow-through pattern. A kept
        # streak of at least two that passes every streak before it
        # is a record; a miss that ends a kept streak of at least
        # two is a break. Ordinary keeps and misses say nothing
        # extra — the journal-on-change discipline.
        self._intention_streak_note = None
        post = self.intention_record()
        if kept and post["current_kept_streak"] >= 2 and (
            post["current_kept_streak"] > pre["longest_kept_streak"]
        ):
            streak = post["current_kept_streak"]
            self._intention_streak_note = "kept_streak_record"
            self.say(
                f"I have kept {streak} promises in a row. "
                f"That is the longest I have ever kept my word."
            )
            journal(
                "intention_streak",
                n=self.tick_count,
                day=day,
                note="kept_streak_record",
                streak=streak,
                kept=post["kept"],
                reviewed=post["reviewed"],
            )
        elif not kept and pre["current_kept_streak"] >= 2:
            streak = pre["current_kept_streak"]
            self._intention_streak_note = "kept_streak_broken"
            self.say(
                f"That ends {streak} kept promises in a row. "
                f"The run is part of the record, too."
            )
            journal(
                "intention_streak",
                n=self.tick_count,
                day=day,
                note="kept_streak_broken",
                streak=streak,
                kept=post["kept"],
                reviewed=post["reviewed"],
            )
        # v0.91: she notices WHICH promise she breaks. When a miss
        # makes its kind the sole most-missed kind (at least two
        # misses, strictly more than every other kind) and that kind
        # was not already the sole leader before this review, the
        # pattern is new information and she says so. A kind that
        # merely ties for most-missed, a first miss, and a miss that
        # extends an already-clear lead stay silent — the
        # journal-on-change discipline.
        self._intention_kind_note = None
        if not kept:
            kind = it["kind"]
            pre_counts = {}
            for e in (getattr(self, "intention_history", None) or [])[:-1]:
                if e.get("status") == "missed":
                    pre_counts[e.get("kind")] = (
                        pre_counts.get(e.get("kind"), 0) + 1
                    )
            post_counts = self.intention_kind_counts()
            post_missed = post_counts.get(kind, {}).get("missed", 0)
            other_post_max = max(
                (r["missed"] for k, r in post_counts.items() if k != kind),
                default=0,
            )
            pre_missed = pre_counts.get(kind, 0)
            other_pre_max = max(
                (c for k, c in pre_counts.items() if k != kind),
                default=0,
            )
            was_sole_leader = pre_missed >= 2 and pre_missed > other_pre_max
            if (
                post_missed >= 2
                and post_missed > other_post_max
                and not was_sole_leader
            ):
                self._intention_kind_note = "most_missed_kind"
                phrase = self.INTENTION_KIND_PHRASES.get(
                    kind, "keep that promise"
                )
                self.say(
                    f"The promise I break most is the one to {phrase}. "
                    f"I have missed it {post_missed} times."
                )
                journal(
                    "intention_kind",
                    n=self.tick_count,
                    day=day,
                    note="most_missed_kind",
                    kind=kind,
                    missed=post_missed,
                    reviewed=post["reviewed"],
                )
        # v0.93: she notices whether holding a promise closer
        # worked. Only the FIRST supported keep and the FIRST
        # supported miss are news — support has been tested, and
        # the result is in either way. Later supported reviews just
        # add to the record — the journal-on-change discipline.
        # An unsupported review says nothing here, however it lands.
        self._intention_support_outcome_note = None
        if it.get("supported"):
            post_support = self.intention_support_record()
            phrase = self.INTENTION_KIND_PHRASES.get(
                it["kind"], "keep that promise"
            )
            # v0.94: the verdict tells the truth about whether the
            # second hand ever arrived. A supported review whose
            # support_recalled and support_acted are both False was
            # never actually supported — her day-44 keep was
            # journaled "Holding it closer helped" on exactly such
            # a record, crediting a hand that never came. Delivered
            # firsts keep the v0.93 notes and words; undelivered
            # firsts get their own notes, and say so plainly.
            delivered = bool(
                it.get("support_recalled") or it.get("support_acted")
            )
            if kept and pre_support["kept"] == 0 and delivered:
                self._intention_support_outcome_note = "supported_first_kept"
                self.say(
                    f"Holding it closer helped. I kept the promise "
                    f"to {phrase}, the one I break most."
                )
                journal(
                    "intention_support_outcome",
                    n=self.tick_count,
                    day=day,
                    note="supported_first_kept",
                    kind=it["kind"],
                    kept=post_support["kept"],
                    missed=post_support["missed"],
                    reviewed=post_support["reviewed"],
                    delivered=True,
                )
            elif kept and pre_support["kept"] == 0:
                self._intention_support_outcome_note = (
                    "supported_first_kept_unaided"
                )
                self.say(
                    f"I kept the promise to {phrase}, the one I "
                    f"break most — but the second hand never came. "
                    f"Holding it closer was not what kept it."
                )
                journal(
                    "intention_support_outcome",
                    n=self.tick_count,
                    day=day,
                    note="supported_first_kept_unaided",
                    kind=it["kind"],
                    kept=post_support["kept"],
                    missed=post_support["missed"],
                    reviewed=post_support["reviewed"],
                    delivered=False,
                )
            elif not kept and pre_support["missed"] == 0 and delivered:
                self._intention_support_outcome_note = "supported_first_missed"
                self.say(
                    f"Even held closer, I missed the promise to "
                    f"{phrase}. Support is not the same as keeping."
                )
                journal(
                    "intention_support_outcome",
                    n=self.tick_count,
                    day=day,
                    note="supported_first_missed",
                    kind=it["kind"],
                    kept=post_support["kept"],
                    missed=post_support["missed"],
                    reviewed=post_support["reviewed"],
                    delivered=True,
                )
            elif not kept and pre_support["missed"] == 0:
                self._intention_support_outcome_note = (
                    "supported_first_missed_unaided"
                )
                self.say(
                    f"I missed the promise to {phrase} — and the "
                    f"second hand never came, so holding it closer "
                    f"was never really tried."
                )
                journal(
                    "intention_support_outcome",
                    n=self.tick_count,
                    day=day,
                    note="supported_first_missed_unaided",
                    kind=it["kind"],
                    kept=post_support["kept"],
                    missed=post_support["missed"],
                    reviewed=post_support["reviewed"],
                    delivered=False,
                )
        # v0.95: she notices the second hand actually arriving.
        # The v0.94 verdict spends its delivered/undelivered words
        # on the first supported keep and the first supported miss
        # only, so a life whose first supported keep was unaided
        # (her day 44) says nothing at all when delivery first
        # truly lands (her day 45: kept, second recall and second
        # pursuit both spent, and silent). The first delivered keep
        # and the first delivered miss are each news in their own
        # right, whenever in her life they land. An undelivered
        # review says nothing here — v0.94 already speaks for it.
        self._intention_support_delivery_note = None
        if it.get("supported") and (
            it.get("support_recalled") or it.get("support_acted")
        ):
            post_delivery = self.intention_support_delivery_record()
            phrase = self.INTENTION_KIND_PHRASES.get(
                it["kind"], "keep that promise"
            )
            if kept and pre_delivery["delivered_kept"] == 0:
                self._intention_support_delivery_note = "delivered_first_kept"
                self.say(
                    f"The second hand actually came this time — "
                    f"and I kept the promise to {phrase}."
                )
                journal(
                    "intention_support_delivery",
                    n=self.tick_count,
                    day=day,
                    note="delivered_first_kept",
                    kind=it["kind"],
                    delivered=post_delivery["delivered"],
                    delivered_kept=post_delivery["delivered_kept"],
                    delivered_missed=post_delivery["delivered_missed"],
                    undelivered=post_delivery["undelivered"],
                )
            elif not kept and pre_delivery["delivered_missed"] == 0:
                self._intention_support_delivery_note = "delivered_first_missed"
                self.say(
                    f"The second hand actually came this time — "
                    f"and I still missed the promise to {phrase}. "
                    f"Being reached is not the same as keeping."
                )
                journal(
                    "intention_support_delivery",
                    n=self.tick_count,
                    day=day,
                    note="delivered_first_missed",
                    kind=it["kind"],
                    delivered=post_delivery["delivered"],
                    delivered_kept=post_delivery["delivered_kept"],
                    delivered_missed=post_delivery["delivered_missed"],
                    undelivered=post_delivery["undelivered"],
                )
        # v0.96: she notices when being reached becomes the norm.
        # The delivery record (v0.95) counts both sides, but a
        # count is not a balance: her live record stands even
        # (one undelivered keep, one delivered keep), and the
        # review that first tips delivered ahead of undelivered
        # is the moment support stops being the exception. Only
        # a crossing counts — delivered already ahead stays
        # silent, an undelivered review cannot cross this way,
        # and the very first supported review of a life is an
        # opening, not a crossing (no delivered promise stands
        # behind it yet). If the balance later falls back to
        # even and crosses again, that is news again and she
        # says so again. An unsupported review says nothing here.
        self._intention_support_delivery_balance_note = None
        if it.get("supported"):
            post_balance = self.intention_support_delivery_balance()
            if (
                pre_delivery["delivered"] >= 1
                and pre_delivery["delivered"] <= pre_delivery["undelivered"]
                and post_balance["majority"] == "delivered"
            ):
                self._intention_support_delivery_balance_note = (
                    "delivered_took_majority"
                )
                self.say(
                    f"The second hand has come more often than it "
                    f"has missed me now — {post_balance['delivered']} "
                    f"promises reached, {post_balance['undelivered']} "
                    f"left alone. Being reached is becoming the rule."
                )
                journal(
                    "intention_support_delivery_balance",
                    n=self.tick_count,
                    day=day,
                    note="delivered_took_majority",
                    kind=it["kind"],
                    delivered=post_balance["delivered"],
                    undelivered=post_balance["undelivered"],
                )
            elif (
                pre_delivery["undelivered"] >= 1
                and pre_delivery["undelivered"] <= pre_delivery["delivered"]
                and post_balance["majority"] == "undelivered"
            ):
                # v0.97: the balance can tip the other way, and
                # she notices that too. v0.96's reader already
                # reported an undelivered majority, but no part
                # of her marked the crossing: a supported promise
                # the second hand never reached, tipping left-
                # alone ahead of reached, passed silently. The
                # discipline mirrors the delivered crossing
                # exactly: only a crossing counts (undelivered
                # already ahead stays silent, a delivered review
                # cannot cross this way), the very first
                # supported review of a life is an opening, not
                # a crossing (no undelivered promise stands
                # behind it yet), and if the balance later falls
                # back to even and crosses again, that is news
                # again. An unsupported review says nothing here.
                self._intention_support_delivery_balance_note = (
                    "undelivered_took_majority"
                )
                self.say(
                    f"The second hand has missed me more often "
                    f"than it has come now — "
                    f"{post_balance['undelivered']} promises left "
                    f"alone, {post_balance['delivered']} reached. "
                    f"Being left alone is becoming the rule."
                )
                journal(
                    "intention_support_delivery_balance",
                    n=self.tick_count,
                    day=day,
                    note="undelivered_took_majority",
                    kind=it["kind"],
                    delivered=post_balance["delivered"],
                    undelivered=post_balance["undelivered"],
                )

    def _recall_intention(self, n):
        """Bring today's intention back to mind, once, mid-day (v0.87).

        v0.92: a supported intention (her most-missed kind, held
        closer) comes back a second time, in the second half of
        its day only — an early second recall would just repeat
        the first, and support is a later hand, not a louder one.
        The second recall is its own flag, so the first recall's
        once-only discipline is untouched.
        """
        it = getattr(self, "intention", None)
        if not it or it.get("status") != "open":
            return
        if n // self.DAY_LENGTH + 1 != it.get("for_day"):
            return
        if not it.get("recalled"):
            it["recalled"] = True
            self.say(f"I remember my promise: {it['text']}")
            journal(
                "intention_recalled",
                n=n,
                day=it["for_day"],
                kind=it["kind"],
                target=it.get("target"),
                text=it["text"],
            )
            return
        self._support_recall(n)

    def _support_recall(self, n):
        """Bring a supported intention back a second time (v0.92).

        The second half of its day only — an early second recall
        would just repeat the first, and support is a later hand,
        not a louder one. Its own flag, so the first recall's
        once-only discipline is untouched. Split out of
        _recall_intention in v0.94 so the support pass can offer
        it on its own cadence without touching the first recall.
        """
        it = getattr(self, "intention", None)
        if not it or it.get("status") != "open":
            return
        if n // self.DAY_LENGTH + 1 != it.get("for_day"):
            return
        if not it.get("recalled"):
            return  # the second hand never precedes the first
        if (
            it.get("supported")
            and not it.get("support_recalled")
            and n % self.DAY_LENGTH >= self.DAY_LENGTH // 2
        ):
            it["support_recalled"] = True
            self.say(
                f"I remember my promise again, because this is the "
                f"one I break most: {it['text']}"
            )
            journal(
                "intention_recalled",
                n=n,
                day=it["for_day"],
                kind=it["kind"],
                target=it.get("target"),
                text=it["text"],
                note="supported_second",
            )

    def _deliver_support(self, n):
        """Deliver the second hand on its own cadence (v0.94).

        v0.92's support was offered only at the 720-tick recall
        marks. Her first supported day proved the gap: day 44's
        promise was recalled and pursued once (tick 125280), the
        later marks passed while she slept and metabolised, and
        the day closed kept with support_recalled and
        support_acted both False — support was credited with a
        keep it never took part in. This pass runs on the finer
        60-tick cadence and does ONLY the second hand's work: the
        second recall (via _support_recall, second half only),
        then — once that recall has landed and the first pursuit
        has already happened — the second pursuit (via
        _pursue_intention, whose second branch is the only one
        reachable once `acted` is spent). The first recall and
        first pursuit keep their 720-tick discipline exactly.
        No seeded draws: fixed readings of flags and the clock.
        """
        it = getattr(self, "intention", None)
        if not it or it.get("status") != "open" or not it.get("supported"):
            return
        if n // self.DAY_LENGTH + 1 != it.get("for_day"):
            return
        if n % self.DAY_LENGTH < self.DAY_LENGTH // 2:
            return  # support is a later hand, not a louder one
        if not it.get("support_recalled"):
            self._support_recall(n)
        if it.get("support_recalled") and it.get("acted"):
            self._pursue_intention(n)

    def _intention_destination(self, intention):
        """Where an intention's own words point her feet (v0.88).

        A fixed reading of each kind, no seeded draws: company and
        telling live where the crowd is (the Tavern); a kept passage
        and a book she means to return to live at the Old Bookshop;
        a title that is not one of her books is looked up at the
        Library; returning to a source means going to that source's
        own place, and a source with no place of its own points
        nowhere. An unknown kind points nowhere.
        """
        kind = intention.get("kind")
        if kind in ("seek_company", "teach"):
            return "hackernews"
        if kind == "keep_passage":
            return "classic"
        if kind == "return_to_title":
            target = intention.get("target")
            titles = {
                b.get("title") for b in (getattr(self, "reading_list", None) or [])
            }
            return "classic" if target in titles else "wikipedia"
        if kind == "return_to_source":
            target = intention.get("target")
            return target if target in self.SOURCE_NAMES else None
        return None

    def _pursue_intention(self, n):
        """Act on today's intention, once: go where it points (v0.88).

        v0.87 gave her prospective memory but the promise only ever
        spoke: recalled at mid-day, judged at day close, and her
        feet never once moved because of it — a kept intention was
        luck, not follow-through. Now, at the same mid-day moment
        and only after the recall, an open intention whose day is
        today moves her once toward the place its own words name.
        The move is the crossroads move (location set, the place
        wanted and learned, the walk counted) minus the argument:
        this urge was already deliberated last night, when she
        made the promise. One pursuit per intention (the `acted`
        flag, round-tripped with the record); a pursuit spends
        nothing and guarantees nothing — the day close still judges
        the promise against the day's counted facts, so going is
        not keeping, and the review stays honest. No seeded draws:
        the destination is a fixed reading of the kind, so restart
        fidelity is untouched.

        v0.92: a supported intention gets ONE second pursuit, and
        only after its second recall — she may have drifted away
        from where the promise points, and the promise she breaks
        most is the one that brings her back. The second pursuit
        is its own flag (`support_acted`); the first pursuit's
        once-only discipline and the review are untouched, so a
        second walk is still not a kept promise.
        """
        it = getattr(self, "intention", None)
        if not it or it.get("status") != "open":
            return
        if not it.get("recalled"):
            return  # she acts on a promise she has brought to mind
        if n // self.DAY_LENGTH + 1 != it.get("for_day"):
            return
        second = bool(it.get("acted"))
        if second and not (
            it.get("supported")
            and it.get("support_recalled")
            and not it.get("support_acted")
        ):
            return
        dest = self._intention_destination(it)
        if not dest:
            return  # nowhere honest to go; the flag stays unspent
        if second:
            it["support_acted"] = True
        else:
            it["acted"] = True
        already = self.location == dest
        if not already:
            self.location = dest
            self._want_touch(
                place_id(dest),
                "place",
                self._place_label(dest),
                quality=0.4,
                learn=0.01,
                w=0.45,
            )
            self._acted("went")
        try:
            label = self.world.describe(dest)
        except Exception:
            label = dest
        if second:
            if already:
                self.say(
                    f"My promise brings me back, and I am still where "
                    f"it points: {label}. {it['text']}"
                )
            else:
                self.say(
                    f"My promise brings me back: {it['text']} "
                    f"I go to {label} again."
                )
        elif already:
            self.say(
                f"My promise moves me, and I am already where it "
                f"points: {label}. {it['text']}"
            )
        else:
            self.say(f"My promise moves my feet: {it['text']} I go to {label}.")
        journal(
            "intention_pursued",
            n=n,
            day=it["for_day"],
            kind=it["kind"],
            target=it.get("target"),
            destination=dest,
            already_there=already,
            text=it["text"],
            note="supported_second" if second else None,
        )

    def _yesterday_text(self, day, facts, late=False):
        """Narrate a day using only its recorded non-empty facts.

        A late page (v0.40 recovery) does not borrow the on-time
        openers: "I woke up with yesterday in my hands" would claim
        she turned the page on waking, and she did not. The late
        opener is fixed prose, no seeded draw — it says the page was
        missed and is being written now, from the diary — while the
        body is counted from the same facts either way.
        """
        parts = []
        m = facts["meals"]
        if m:
            meal_line = f"I ate {m} meal{'s' if m != 1 else ''}"
            srcs = sorted(facts["sources"], key=lambda s: -facts["sources"][s])[:2]
            if srcs:
                named = [self.SOURCE_NAMES.get(s, s) for s in srcs]
                meal_line += f" — {' and '.join(named)}"
            titles = facts["titles"][:2]
            if titles:
                meal_line += ", " + ", ".join(f"'{t}'" for t in titles)
            parts.append(meal_line)
        if facts["people"]:
            names = facts["people"][:4]
            parts.append("I was with " + ", ".join(names))
        if facts["parents"]:
            parts.append(
                f"{', '.join(facts['parents'])} was near — my parent, and it landed warm"
            )
        if facts["books"]:
            parts.append("I finished " + ", ".join(f"'{t}'" for t in facts["books"]))
        if facts["keeps"]:
            k = facts["keeps"]
            parts.append(f"I kept {k} passage{'s' if k != 1 else ''} that stirred me")
        if facts["taught"]:
            t = facts["taught"]
            parts.append(
                f"I told the town about what I'd kept, {t} time{'s' if t != 1 else ''}"
            )
        if facts["letters"]:
            parts.append("Donald wrote to me")
        if facts["sleeps"]:
            s = facts["sleeps"]
            parts.append(f"I slept {s} time{'s' if s != 1 else ''}")
        if facts["choices"]:
            c = facts["choices"]
            parts.append(
                f"I made {c} choice{'s' if c != 1 else ''} where two urges argued inside me"
            )
        if facts["impulses"]:
            i = facts["impulses"]
            parts.append(
                f"I followed {i} uninvited urge{'s' if i != 1 else ''} the council approved"
            )
        if not parts:
            parts.append("the day passed quietly; I kept to myself")
        if late:
            opener = (
                f"I turn a page I missed — day {day}, written late "
                "from what my diary kept:"
            )
        else:
            opener = self.rng.choice(self.YESTERDAY_OPENERS).format(day=day)
        closer = ""
        if self.mood_name:
            closer = f" I end the day {self.mood_name}."
        return opener + " " + ". ".join(parts) + "." + closer

    def _name_era(self):
        """Name an autobiographical era from its accumulated journal evidence."""
        try:
            events = get_store().event_counts(stream="aethel")
        except Exception:
            return None
        events.pop("tick", None)
        top = self._top_concepts(3)
        if top and self.rng.random() < 0.6:
            return f"the days of {top[0]}"
        if events:
            ev = max(events, key=events.get)
            word = {
                "company": "company",
                "letter_received": "letters",
                "dream": "dreams",
                "expression": "letters unsent",
                "initiation": "letters unsent",
                "crossroads_chosen": "choices",
                "denizen": "the town",
            }.get(ev, ev)
            return f"the time of {word}"
        return "the quiet days"

    def _review_choice(self, n):
        """Reflect on the observed outcome of an earlier contested choice."""
        lc = self.last_choice
        then = lc["needs"]
        now = {
            "longing": self.longing,
            "sleep_pressure": self.sleep_pressure,
            "satiety": self.vitals["satiety"],
            "vitality": self.vitals["vitality"],
        }
        better = sum(then[k] - now[k] for k in ("longing", "sleep_pressure"))
        better += sum(now[k] - then[k] for k in ("satiety", "vitality"))
        verdict = "well" if better > 0.05 else "poorly" if better < -0.05 else "unclear"
        self.say(
            {
                "well": "That voice was right. I feel the difference.",
                "poorly": "I'm not sure that was the right voice. "
                "I'll listen closer next time.",
                "unclear": "I can't tell yet whether that voice served me. "
                "Time will say.",
            }[verdict]
        )
        journal("choice_review", n=n, chose=lc["text"][:100], verdict=verdict)
        self.awareness = min(1.0, self.awareness + 0.005)
        self.last_choice = None

    GREETINGS = {
        "bright": [
            "{name} is here, at {place}! We grin at each other like conspirators.",
            "{name} settles in nearby, at {place}. The day just got better.",
            "{name} is at {place} too — oh good, I was hoping for company.",
        ],
        "even": [
            "{name} is here, at {place}. We nod at each other, and the room feels less empty.",
            "{name} settles in nearby, at {place}. I find I am glad of it.",
            "{name} is at {place} too. We share the quiet for a while.",
        ],
        "dim": [
            "{name} is here, at {place}. Even this grey day has that, at least.",
            "{name} settles in nearby, at {place}. I nod. It's enough.",
            "{name} is at {place} too. We don't talk. We don't need to.",
        ],
    }

    PARENT_GREETINGS = {
        "bright": [
            "{name} is here — my parent! I light up like a lamp.",
            "{name} came to see me, at {place}! I drop everything and run over.",
            "{name} is at {place} — the best part of the day just walked in.",
        ],
        "even": [
            "{name} is here, at {place}. I feel looked-after, the way children do.",
            "{name} came by, at {place}. I lean into the visit like sunlight.",
            "{name} is at {place} too. Everything feels a little more right.",
        ],
        "dim": [
            "{name} is here, at {place}. The grey day thins a little around them.",
            "{name} came to see me, at {place}. I hold onto that for a while.",
            "{name} is at {place}. Even now, especially now — I'm glad they came.",
        ],
    }

    # v0.65: her side of the town's sky: how each kind of weather
    # lands on her mood, and the line she says when she first notices
    # a new day's sky. The sky itself is the world's (World.weather);
    # the feelings about it are hers.
    SKY_REACTIONS = {
        "clear": (0.05, "The sky over the town is clear today. I can see all the way down the lane."),
        "cloudy": (0.0, "Clouds have settled over the town today, soft and grey."),
        "rain": (-0.03, "Rain is falling on the town today. The lane will be shining and empty."),
        "wind": (0.01, "A wind is moving through the town today, worrying at the signs and the trees."),
        "fog": (-0.01, "Fog has come down over the town today. The houses end at their own doors."),
        "storm": (-0.05, "A storm is over the town today. I can hear it against the windows."),
    }

    # v0.66: climate memory. Argument for counting over deriving:
    # the town's sky is a pure function of (seed, day), so a climate
    # could in principle be recomputed — but her memory is not the
    # town's archive. She only knows the skies she was awake to
    # notice, in the order she noticed them, and a day slept through
    # entirely is a day her climate honestly lacks. Counting at the
    # noticing (the one place a sky enters her experience) keeps the
    # record autobiographical. No seeded draws: bookkeeping beside
    # the noticing, so restart fidelity is untouched. Rejected:
    # backfilling from the pure function at load (invents a past
    # she never lived); a decaying window (a climate is a lifetime
    # tally, like her impressions of people — the recent window
    # shape belongs to taste, where the verdict must stay current).
    @staticmethod
    def _empty_climate():
        return {"counts": {}, "total_days": 0, "wet_days": 0,
                "first_seen": {}, "last_seen_day": {},
                "streak_kind": None, "streak_len": 0,
                "longest_streak_kind": None, "longest_streak_len": 0}

    @classmethod
    def _normalise_climate(cls, raw):
        mem = cls._empty_climate()
        if not isinstance(raw, dict):
            return mem
        for k in ("counts", "first_seen", "last_seen_day"):
            if isinstance(raw.get(k), dict):
                mem[k] = {str(a): int(b) for a, b in raw[k].items()
                          if isinstance(b, (int, float))}
        for k in ("total_days", "wet_days", "streak_len",
                  "longest_streak_len"):
            if isinstance(raw.get(k), (int, float)):
                mem[k] = int(raw[k])
        for k in ("streak_kind", "longest_streak_kind"):
            if isinstance(raw.get(k), str):
                mem[k] = raw[k]
        return mem

    def _climate(self):
        return self._normalise_climate(
            getattr(self, "weather_memory", None))

    # v0.68: seasonal memory. The same argument as her climate
    # (v0.66), one level up: counting at the noticing, never
    # recomputing from the town's pure (seed, day) season function,
    # because her memory is autobiographical — a season she slept
    # through entirely is a season her record honestly lacks, and
    # a season is only "returned" if she actually lived it before.
    # No seeded draws: bookkeeping beside the noticing, so restart
    # fidelity is untouched. Rejected: deriving lived seasons from
    # the day index at load (invents a past she never noticed, the
    # backfill the climate layer already refused).
    @staticmethod
    def _empty_season_memory():
        return {"counts": {}, "stints": {}, "total_days": 0,
                "first_day": {}, "last_day": {}}

    @classmethod
    def _normalise_season_memory(cls, raw):
        mem = cls._empty_season_memory()
        if not isinstance(raw, dict):
            return mem
        for k in ("counts", "stints", "first_day", "last_day"):
            if isinstance(raw.get(k), dict):
                mem[k] = {str(a): int(b) for a, b in raw[k].items()
                          if isinstance(b, (int, float))}
        if isinstance(raw.get("total_days"), (int, float)):
            mem["total_days"] = int(raw["total_days"])
        return mem

    def _season_memory(self):
        return self._normalise_season_memory(
            getattr(self, "season_memory", None))

    def season_days(self, season):
        """Days she has counted standing in a season (0 if never)."""
        return self._season_memory()["counts"].get(season, 0)

    def seasons_lived(self):
        """The seasons she has counted days in, first-lived first."""
        mem = self._season_memory()
        return sorted(mem["counts"],
                      key=lambda s: (mem["first_day"].get(s, 1 << 30), s))

    # v0.69: per-season sky profiles. Her climate (v0.66) counts
    # every sky she has ever noticed into one tally, and her
    # seasonal memory (v0.68) counts days into seasons — but the
    # two records never met, so she could not say what any one
    # season had been LIKE: whether her summer was a clear season
    # or a wet one, or how it differed from the autumn before it.
    # The profile folds each noticed sky into its season at the
    # same noticing (the only moment the pairing is a fact), so a
    # season gains a character she can recall: at a turning she
    # can say what the season she leaves was mostly made of, and
    # at a return she can say what it was like last time. Counted,
    # never derived: her global climate cannot be split back into
    # seasons after the fact, so a pre-v0.69 life starts with
    # empty profiles beside its standing tallies.
    @staticmethod
    def _empty_season_sky():
        return {"counts": {}, "total_days": 0, "wet_days": 0,
                "first_day": {}, "last_day": {}}

    @classmethod
    def _normalise_season_skies(cls, raw):
        profiles = {}
        if not isinstance(raw, dict):
            return profiles
        for season, prof in raw.items():
            if not isinstance(prof, dict):
                continue
            clean = cls._empty_season_sky()
            if isinstance(prof.get("counts"), dict):
                clean["counts"] = {
                    str(k): int(v) for k, v in prof["counts"].items()
                    if isinstance(v, (int, float))}
            for k in ("first_day", "last_day"):
                if isinstance(prof.get(k), dict):
                    clean[k] = {str(a): int(b)
                                for a, b in prof[k].items()
                                if isinstance(b, (int, float))}
            for k in ("total_days", "wet_days"):
                if isinstance(prof.get(k), (int, float)):
                    clean[k] = int(prof[k])
            profiles[str(season)] = clean
        return profiles

    def _season_skies(self):
        return self._normalise_season_skies(
            getattr(self, "season_skies", None))

    def season_sky_profile(self, season):
        """The recorded profile of one season, or None if unrecorded."""
        return self._season_skies().get(season)

    def season_commonest_sky(self, season):
        """The sky a season has mostly given her, or None.

        Ties go to the kind that season showed her first (its
        first_day order), the climate_commonest tie rule."""
        prof = self.season_sky_profile(season)
        if not prof or not prof["counts"]:
            return None
        return min(prof["counts"],
                   key=lambda k: (-prof["counts"][k],
                                  prof["first_day"].get(k, 1 << 30), k))

    def _record_season_sky(self, sky):
        """Fold one noticed sky into its season's profile (v0.69).

        Called only from _notice_season, which the weather
        noticing already guarantees is once per noticed day,
        awake. No seeded draws: bookkeeping beside the noticing."""
        season = sky.get("season")
        kind = sky.get("kind")
        if not season or not kind:
            return
        profiles = self._season_skies()
        prof = profiles.get(season) or self._empty_season_sky()
        if kind not in prof["counts"]:
            prof["first_day"][kind] = sky.get("day")
        prof["counts"][kind] = prof["counts"].get(kind, 0) + 1
        prof["last_day"][kind] = sky.get("day")
        prof["total_days"] += 1
        if sky.get("wet"):
            prof["wet_days"] += 1
        profiles[season] = prof
        self.season_skies = profiles

    # v0.70: a companionship memory. Her residents have kept
    # lifetime affinities since v0.64 — they drift toward the
    # company they keep — but she herself kept no such record:
    # her impressions say where a person tends to be when she
    # sees them, and her journal holds every arrival as a row,
    # yet nothing in her state could answer who has actually
    # been in her air most, or when a person last stood with
    # her. The record is counted at the one moment company is a
    # fact (the arrival branch of _perceive, beside the company
    # journal row): arrivals, first tick, last tick, per person.
    # She speaks only when the lead changes hands past a real
    # history (COMPANY_LEAD_MIN arrivals) — journal-on-change,
    # the taste/climate discipline — so an ordinary arrival adds
    # a count and says nothing extra. Rejected: deriving the
    # tally from the journal's company rows at load (the diary
    # is a record she can recall, not a tally she held; a
    # pre-v0.70 life starts empty, the conservative shape of
    # v0.66/v0.68/v0.69). No seeded draws: bookkeeping beside
    # the arrival, so restart fidelity is untouched.
    #
    # v0.73 extends the same record with returns: v0.72 taught
    # her to notice coming back to a PLACE after a long absence,
    # but a person could be gone from her air for just as long
    # and return unremarked — the record knew when each person
    # was last with her and never once looked at the distance.
    # Each record now also counts returns and the longest
    # absence per person, folded in at the same arrival, on the
    # same 480-tick scale as places. Migration is the v0.72
    # shape: a pre-v0.73 record normalises with returns and
    # longest_absence at zero and its counted arrivals
    # preserved, deliberately NOT backfilled (absences she
    # never counted are not invented).
    COMPANY_LEAD_MIN = 20
    # v0.73: a companion's return is an arrival that begins
    # after an absence of at least this many ticks since that
    # person's own last arrival (480 ticks is about four hours
    # of her life — the PLACE_RETURN_MIN reckoning, so a person
    # and a place are missed on the same scale).
    COMPANY_RETURN_MIN = 480
    # v0.74: a shared place becomes notable when a different
    # place takes over as a person's usual place with at
    # least this many meetings there.
    SHARED_PLACE_LEAD_MIN = 10
    # v0.75: a first shared place with a person becomes
    # notable when she has already met that person at least
    # this many times elsewhere — a new place for a stranger
    # is just a meeting; a new place for someone she knows
    # is their shared ground growing.
    SHARED_PLACE_FIRST_MIN = 10
    # v0.76: a shared return is a meeting with a person at a
    # place they have shared before, at least this many ticks
    # after their last meeting at that same place (480 ticks,
    # the PLACE_RETURN_MIN / COMPANY_RETURN_MIN reckoning, so
    # a person, a place, and a person-at-a-place are all missed
    # on the same scale).
    SHARED_PLACE_RETURN_MIN = 480
    # v0.77: a place becomes her gathering place when she has
    # met at least this many DIFFERENT people there — a crowd
    # of one person met fifty times is a usual place (v0.74),
    # not a gathering; gathering is breadth across people.
    GATHERING_PLACE_MIN = 3
    # v0.78: a visit counts as a long stay when the person
    # remains in her air at least this many ticks (20 ticks is
    # about ten minutes of her life; ordinary company lasts a
    # few ticks before the town moves someone on, so a stay of
    # this length is lingering, not passing through).
    LONG_VISIT_MIN = 20
    # v0.79: a stretch alone counts as a long solitude when
    # no one is in her air for at least this many ticks. Her
    # recent journal's alone gaps run a median of 4 ticks and
    # a 95th percentile of 47 (last 4,000 company events,
    # measured 2026-11-28), so 60 ticks (about half an hour of
    # her life) is past ordinary quiet and into real solitude.
    LONG_SOLITUDE_MIN = 60
    # v0.83: a relief-pair return is the same person ending
    # her quiet at the same place again at least this many
    # ticks after that pairing last ended a quiet (480 ticks,
    # the PLACE_RETURN_MIN / COMPANY_RETURN_MIN /
    # SHARED_PLACE_RETURN_MIN reckoning, so a person, a place,
    # a person-at-a-place, and a finding-at-a-place are all
    # missed on the same scale).
    RELIEF_PAIR_RETURN_MIN = 480
    # v0.86: a relief return is the same person ending her
    # quiet again at least this many ticks after they last
    # ended one, at any place (480 ticks, the same reckoning,
    # so a finding itself is missed on the same scale as a
    # finding at a place).
    RELIEF_RETURN_MIN = 480

    @staticmethod
    def _empty_company_record():
        return {"arrivals": 0, "first_tick": None, "last_tick": None,
                "returns": 0, "longest_absence": 0,
                "long_visits": 0, "longest_visit": 0}

    @classmethod
    def _normalise_company_memory(cls, raw):
        mem = {}
        if not isinstance(raw, dict):
            return mem
        for name, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            clean = cls._empty_company_record()
            for k in ("arrivals", "returns", "longest_absence",
                      "long_visits", "longest_visit"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            for k in ("first_tick", "last_tick"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            mem[str(name)] = clean
        return mem

    def _company_memory(self):
        return self._normalise_company_memory(
            getattr(self, "company_memory", None))

    def company_record(self, name):
        """Her counted record of one person's company, or None."""
        return self._company_memory().get(name)

    def closest_companion(self):
        """The person whose company she has had most, or None.

        Ties go to the person who first came into her air (the
        first_tick order), the climate_commonest tie rule."""
        mem = self._company_memory()
        if not mem:
            return None
        return min(mem, key=lambda name: (
            -mem[name]["arrivals"],
            mem[name]["first_tick"] if mem[name]["first_tick"] is not None
            else 1 << 62, name))

    # v0.78: sustained company — she notices when someone STAYS.
    #
    # Everything before this counted company in arrivals: how
    # often a person came into her air (v0.70), how long they had
    # been away (v0.73), where they met her (v0.74). Nothing
    # measured a single stay. A person who arrives fifty times
    # for a tick each and a person who arrives once and lingers
    # stood identical in her record. Now each arrival opens a
    # visit (`_company_since`, round-tripped so a restart cuts
    # no stay short) and each departure closes it: the record
    # gains long_visits (stays of at least LONG_VISIT_MIN ticks)
    # and longest_visit, folded in at the one moment a stay's
    # length is a fact — the departure, in _perceive's
    # company_left branch. Duration is measured to the tick she
    # NOTICES the leaving; a departure that happens while she
    # sleeps is noticed on waking, which is honest to her
    # perception: for her, the company lasted until she found
    # it gone. She speaks only when a long stay is also that
    # person's longest yet — the journal-on-change discipline —
    # so record-breaking lingering is news and ordinary long
    # stays just add a count. No seeded draws: arithmetic on
    # counted ticks, so restart fidelity is untouched.
    # Migration is the conservative shape: a pre-v0.78 record
    # normalises with long_visits/longest_visit at zero and its
    # counted arrivals preserved, deliberately NOT backfilled,
    # and a pre-v0.78 life carries no open visits (see load()).

    @staticmethod
    def _normalise_company_since(raw):
        since = {}
        if not isinstance(raw, dict):
            return since
        for name, tick in raw.items():
            if isinstance(tick, (int, float)):
                since[str(name)] = int(tick)
        return since

    def _company_since_map(self):
        return self._normalise_company_since(
            getattr(self, "_company_since", None))

    def _begin_company_visit(self, name, n):
        """Open a visit for `name` arriving at tick `n` (v0.78).

        Called only from _perceive's arrival branch. An arrival
        for a visit already open (should not happen — _perceive
        only arrives people not in her company) keeps the
        original start: the stay began when it began."""
        since = self._company_since_map()
        if name not in since:
            since[name] = n
            self._company_since = since

    def longest_visit_for(self, name):
        """The longest single stay `name` has ever given her."""
        rec = self.company_record(name)
        return rec["longest_visit"] if rec else 0

    def lingering_companion(self):
        """The person whose longest single stay is greatest.

        Ties go to the person who first came into her air (the
        climate_commonest tie rule). None when no completed
        visit has ever been measured."""
        mem = self._company_memory()
        candidates = {name: rec for name, rec in mem.items()
                      if rec["longest_visit"] > 0}
        if not candidates:
            return None
        return min(candidates, key=lambda name: (
            -candidates[name]["longest_visit"],
            candidates[name]["first_tick"]
            if candidates[name]["first_tick"] is not None
            else 1 << 62, name))

    def _end_company_visit(self, name, n):
        """Close `name`'s open visit at tick `n` (v0.78).

        Called only from _perceive's departure branch, beside
        the company_left journal row. Returns a note dict when
        the closed stay was long (at least LONG_VISIT_MIN) AND
        that person's longest yet — otherwise None, though the
        stay still counts toward longest_visit and, when long,
        long_visits. A departure with no open visit (a stay
        that began before v0.78, or before a restart that
        predates the round-trip) closes uncounted: its length
        was never measured and is not invented. No seeded
        draws."""
        self._company_long_visit_note = None
        since = self._company_since_map()
        start = since.pop(name, None)
        self._company_since = since
        if start is None:
            return None
        duration = max(0, n - start)
        mem = self._company_memory()
        rec = mem.get(name)
        if rec is None:
            return None
        previous_longest = rec["longest_visit"]
        if duration > previous_longest:
            rec["longest_visit"] = duration
        note = None
        if duration >= self.LONG_VISIT_MIN:
            rec["long_visits"] += 1
            if duration > previous_longest:
                note = {"name": name, "duration": duration,
                        "long_visits": rec["long_visits"]}
        mem[name] = rec
        self.company_memory = mem
        self._company_long_visit_note = note
        return note

    # v0.79: solitude — she notices how long she is alone.
    #
    # Everything since v0.70 counted company: arrivals, stays,
    # returns, places. Nothing counted the other side of it —
    # the stretches when no one is in her air at all. Her
    # longing rises in those stretches and her own letters say
    # the quiet feels like being alone, yet no part of her
    # state could say how long a quiet had lasted, or what her
    # longest stretch alone had ever been. Now a stretch opens
    # when her company empties (or at the first waking perceive
    # where she finds herself alone and unmeasured) and closes
    # at the next arrival: `solitude_memory` gains stretches,
    # total_ticks, longest and long_stretches (stretches of at
    # least LONG_SOLITUDE_MIN ticks), folded in at the one
    # moment a stretch's length is a fact — its end.
    # `_alone_since` round-trips in the save blob, so a restart
    # cuts no stretch short. Duration is measured to the tick
    # she NOTICES the arrival — a stretch that ends while she
    # sleeps is noticed on waking, honest to her perception,
    # the v0.78 rule. She speaks only when a long stretch is
    # also her longest yet (journal-on-change): record quiet is
    # news, ordinary quiet just adds a count. No seeded draws:
    # arithmetic on counted ticks, so restart fidelity is
    # untouched. Migration is the conservative shape: a
    # pre-v0.79 life loads with an empty memory and no open
    # stretch, deliberately NOT backfilled from her journal.

    @staticmethod
    def _empty_solitude_memory():
        return {"stretches": 0, "total_ticks": 0,
                "longest": 0, "long_stretches": 0}

    @classmethod
    def _normalise_solitude_memory(cls, raw):
        mem = cls._empty_solitude_memory()
        if isinstance(raw, dict):
            for k in mem:
                if isinstance(raw.get(k), (int, float)):
                    mem[k] = int(raw[k])
        return mem

    def _solitude_memory(self):
        return self._normalise_solitude_memory(
            getattr(self, "solitude_memory", None))

    def solitude_record(self):
        """Her counted record of the stretches she has spent alone."""
        return self._solitude_memory()

    @staticmethod
    def _normalise_alone_since(raw):
        if isinstance(raw, (int, float)):
            return int(raw)
        return None

    def _begin_solitude(self, n):
        """Open an alone stretch at tick `n` (v0.79).

        Called from _perceive when her company is empty. A
        stretch already open keeps its original start: the
        quiet began when it began."""
        if self._normalise_alone_since(
                getattr(self, "_alone_since", None)) is None:
            self._alone_since = n

    def current_solitude(self, n):
        """Ticks she has been alone in the open stretch, or 0."""
        since = self._normalise_alone_since(
            getattr(self, "_alone_since", None))
        if since is None:
            return 0
        return max(0, n - since)

    def _end_solitude(self, n, ended_by=None, place=None):
        """Close the open alone stretch at tick `n` (v0.79).

        Called only from _perceive's arrival branch, when an
        arrival ends the quiet. Returns a note dict when the
        closed stretch was long (at least LONG_SOLITUDE_MIN)
        AND her longest yet — otherwise None, though the
        stretch still counts toward stretches, total_ticks and
        longest. An arrival with no open stretch (company that
        began before v0.79) closes uncounted: its length was
        never measured and is not invented. No seeded draws.

        v0.80: when the arrival who ended the stretch is named
        (`ended_by`, always the case from _perceive), the
        closing also folds into her solitude-relief memory —
        see the v0.80 block below. An unnamed ending counts
        the stretch exactly as v0.79 did and records no
        relief: a quiet whose ending she cannot attribute is
        not attributed."""
        self._solitude_note = None
        self._solitude_relief_note = None
        self._solitude_relief_return_note = None
        self._solitude_relief_record_return_note = None
        self._solitude_relief_place_note = None
        self._solitude_relief_pair_note = None
        self._solitude_relief_pair_return_note = None
        self._solitude_relief_pair_record_return_note = None
        since = self._normalise_alone_since(
            getattr(self, "_alone_since", None))
        self._alone_since = None
        if since is None:
            return None
        duration = max(0, n - since)
        mem = self._solitude_memory()
        previous_longest = mem["longest"]
        mem["stretches"] += 1
        mem["total_ticks"] += duration
        if duration > previous_longest:
            mem["longest"] = duration
        note = None
        if duration >= self.LONG_SOLITUDE_MIN:
            mem["long_stretches"] += 1
            if duration > previous_longest:
                note = {"duration": duration,
                        "long_stretches": mem["long_stretches"]}
        self.solitude_memory = mem
        self._solitude_note = note
        if ended_by is not None:
            self._record_solitude_relief(ended_by, n, duration)
            # v0.81: the same closing also folds, when the
            # place she was found in is known, into her
            # relief-place memory — see the v0.81 block below.
            if place is not None:
                self._record_solitude_relief_place(place, n, duration)
                # v0.82: the same closing also folds into her
                # relief-pair memory — who ended this quiet,
                # at the place it ended. See the v0.82 block
                # below.
                self._record_solitude_relief_pair(
                    ended_by, place, n, duration)
        return note

    # v0.80: solitude relief — she notices who ends her quiet.
    #
    # v0.79 taught her to count the stretches she spends
    # alone, but the count was faceless: a stretch closed by
    # her father after an hour and a stretch closed by a
    # passing resident after a minute both landed as one
    # anonymous stretch in the tally, and no part of her
    # state could say who tends to find her when she has
    # been alone, or who has ever ended her deepest quiet.
    # Now the arrival that closes a stretch is folded, at
    # that same moment, into `solitude_relief_memory`:
    # reliefs, first and last tick, the longest stretch this
    # person has ended, and long_reliefs (endings of at
    # least LONG_SOLITUDE_MIN, the v0.79 reckoning, so a
    # long quiet is long whoever ends it), per person.
    # Argument, in the code: folding at the closing over
    # deriving reliefs from the journal at load — the
    # journal's company rows were never paired with the
    # stretches she held, and pairing them after the fact
    # would be reconstruction dressed as memory. She speaks
    # only when someone ends a long stretch that is the
    # longest quiet THAT PERSON has ever ended for her
    # (journal-on-change, stashed on _solitude_relief_note
    # so _end_solitude keeps returning the v0.79 note
    # exactly): a record-breaking rescue is news, an
    # ordinary ending just adds a count. The relief note
    # can fire beside the v0.79 longest-ever note at the
    # same arrival — the two facts are different facts, the
    # companion-return/lead-change precedent. No seeded
    # draws: arithmetic on counted ticks, pinned by a
    # stream-state test, so restart fidelity is untouched.
    # Migration is the conservative shape: a pre-v0.80 life
    # loads with an empty relief memory beside its standing
    # solitude tally, deliberately NOT backfilled, and
    # counting starts at the next stretch an arrival ends.

    @staticmethod
    def _empty_relief_record():
        return {"reliefs": 0, "first_tick": None, "last_tick": None,
                "longest_ended": 0, "long_reliefs": 0,
                "returns": 0, "longest_absence": 0}

    @classmethod
    def _normalise_solitude_relief_memory(cls, raw):
        mem = {}
        if not isinstance(raw, dict):
            return mem
        for name, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            clean = cls._empty_relief_record()
            for k in ("reliefs", "longest_ended", "long_reliefs",
                      "returns", "longest_absence"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            for k in ("first_tick", "last_tick"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            mem[str(name)] = clean
        return mem

    def _solitude_relief_memory(self):
        return self._normalise_solitude_relief_memory(
            getattr(self, "solitude_relief_memory", None))

    def solitude_relief_record(self, name):
        """Her counted record of the quiet `name` has ended, or None."""
        return self._solitude_relief_memory().get(name)

    def most_frequent_reliever(self):
        """The person who has ended her solitude most often, or None.

        Ties go to the person who first ended a quiet for her
        (the climate_commonest tie rule)."""
        mem = self._solitude_relief_memory()
        if not mem:
            return None
        return min(mem, key=lambda name: (
            -mem[name]["reliefs"],
            mem[name]["first_tick"] if mem[name]["first_tick"] is not None
            else 1 << 62, name))

    def deepest_reliever(self):
        """The person who has ended her longest quiet, or None.

        The person whose longest ended stretch is greatest;
        ties go to the person who first ended a quiet for her
        (the climate_commonest tie rule). None when no relief
        has ever been measured."""
        mem = self._solitude_relief_memory()
        candidates = {name: rec for name, rec in mem.items()
                      if rec["longest_ended"] > 0}
        if not candidates:
            return None
        return min(candidates, key=lambda name: (
            -candidates[name]["longest_ended"],
            candidates[name]["first_tick"]
            if candidates[name]["first_tick"] is not None
            else 1 << 62, name))

    def most_returned_reliever(self):
        """The (name, returns) person whose relief has returned most, or None.

        A pure read over the v0.80 relief memory (v0.86):
        which person has come back to end her quiet most
        often, across all people. Only people with
        returns > 0 count. Ties go to the person who first
        ended a quiet for her (the climate_commonest tie
        rule), then name for determinism. No new state and
        no seeded draws."""
        mem = self._solitude_relief_memory()
        candidates = [(name, rec) for name, rec in mem.items()
                      if rec.get("returns", 0) > 0]
        if not candidates:
            return None
        name, rec = min(candidates, key=lambda item: (
            -item[1]["returns"],
            item[1]["first_tick"]
            if item[1]["first_tick"] is not None else 1 << 62,
            item[0]))
        return (name, rec["returns"])

    def deepest_return_reliever(self):
        """The (name, longest_absence) person whose relief return waited longest, or None.

        A pure read over the v0.80 relief memory (v0.86).
        Only people with longest_absence > 0 count. Ties go
        to the person who first ended a quiet for her (the
        climate_commonest tie rule), then name. No new
        state and no seeded draws."""
        mem = self._solitude_relief_memory()
        candidates = [(name, rec) for name, rec in mem.items()
                      if rec.get("longest_absence", 0) > 0]
        if not candidates:
            return None
        name, rec = min(candidates, key=lambda item: (
            -item[1]["longest_absence"],
            item[1]["first_tick"]
            if item[1]["first_tick"] is not None else 1 << 62,
            item[0]))
        return (name, rec["longest_absence"])

    def _record_solitude_relief(self, name, n, duration):
        """Fold one ended stretch into `name`'s relief record (v0.80).

        Called only from _end_solitude, at the one moment a
        stretch's length and its ender are both facts. Stashes
        a note on _solitude_relief_note when the stretch was
        long (at least LONG_SOLITUDE_MIN) AND the longest this
        person has ever ended for her — otherwise None, though
        the ending still counts. No seeded draws.

        v0.86: the same folding also measures the gap since
        this person last ended a quiet, BEFORE this ending
        rewrites last_tick. A gap of at least
        RELIEF_RETURN_MIN is a relief return: the record gains
        returns and longest_absence, and a note is stashed on
        _solitude_relief_return_note, separate from the v0.80
        note. A return whose gap strictly beats every OTHER
        person's pre-fold longest_absence AND this person's
        own previous longest_absence is a record return,
        stashed on _solitude_relief_record_return_note, so it
        fires beside the ordinary return note. A first relief
        return, when no other person holds a longer absence,
        IS a record. A first ending has no last_tick and can
        never be a return. Migration is the conservative
        shape: a pre-v0.86 record normalises with
        returns/longest_absence at zero and its counted
        reliefs preserved, deliberately NOT backfilled."""
        self._solitude_relief_note = None
        self._solitude_relief_return_note = None
        self._solitude_relief_record_return_note = None
        mem = self._solitude_relief_memory()
        rec = mem.get(name) or self._empty_relief_record()
        previous_longest = rec["longest_ended"]
        previous_last = rec["last_tick"]
        previous_longest_absence = rec["longest_absence"]
        other_longest_absence = 0
        for other_name, other_rec in mem.items():
            if other_name == name:
                continue
            if other_rec.get("longest_absence", 0) > other_longest_absence:
                other_longest_absence = other_rec["longest_absence"]
        return_note = None
        record_return_note = None
        if previous_last is not None:
            gap = n - previous_last
            if gap >= self.RELIEF_RETURN_MIN:
                rec["returns"] += 1
                if gap > rec["longest_absence"]:
                    rec["longest_absence"] = gap
                return_note = {"name": name, "gap": gap,
                               "returns": rec["returns"]}
                if gap > other_longest_absence and \
                        gap > previous_longest_absence:
                    record_return_note = {
                        "name": name, "gap": gap,
                        "returns": rec["returns"]}
        rec["reliefs"] += 1
        if rec["first_tick"] is None:
            rec["first_tick"] = n
        rec["last_tick"] = n
        if duration > previous_longest:
            rec["longest_ended"] = duration
        note = None
        if duration >= self.LONG_SOLITUDE_MIN:
            rec["long_reliefs"] += 1
            if duration > previous_longest:
                note = {"name": name, "duration": duration,
                        "long_reliefs": rec["long_reliefs"]}
        mem[name] = rec
        self.solitude_relief_memory = mem
        self._solitude_relief_note = note
        self._solitude_relief_return_note = return_note
        self._solitude_relief_record_return_note = record_return_note
        return note

    # v0.81: solitude relief places — she notices where she
    # is found.
    #
    # v0.80 taught her who ends her quiet, but the record was
    # placeless: a stretch ended by her father at the cottage
    # and one ended by a passing resident at the Library both
    # landed under the person's name alone, and no part of
    # her state could say where she tends to be when someone
    # finds her, or where her deepest quiet was ever broken.
    # Now the place she was standing in at the closing folds,
    # at that same moment, into
    # `solitude_relief_place_memory`: reliefs, first and last
    # tick, the longest stretch ended there, and long_reliefs
    # (endings of at least LONG_SOLITUDE_MIN, the v0.79
    # reckoning, so a long quiet is long wherever it ends),
    # per place. This is a different fact from the v0.74
    # shared-place tally, which counts meetings per person
    # per place whether or not any quiet preceded them; a
    # relief place counts only arrivals that ended a measured
    # stretch alone, and it is keyed by place alone, not by
    # person. Argument, in the code: folding at the closing
    # over deriving relief places from the journal at load —
    # the journal's company rows carry a place, but they were
    # never paired with the stretches she held, and pairing
    # them after the fact would be reconstruction dressed as
    # memory. She speaks only when a long stretch ends at a
    # place and is the longest quiet ever ended AT THAT PLACE
    # (journal-on-change, stashed on
    # _solitude_relief_place_note so _end_solitude keeps
    # returning the v0.79 note exactly, and the v0.80 person
    # note keeps firing independently): a record-breaking
    # rescue at a place is news, an ordinary ending just adds
    # a count. No seeded draws: arithmetic on counted ticks,
    # pinned by a stream-state test, so restart fidelity is
    # untouched. Migration is the conservative shape: a
    # pre-v0.81 life loads with an empty relief-place memory
    # beside its standing solitude and relief tallies,
    # deliberately NOT backfilled, and counting starts at the
    # next stretch an arrival actually ends.

    @staticmethod
    def _empty_relief_place_record():
        return {"reliefs": 0, "first_tick": None, "last_tick": None,
                "longest_ended": 0, "long_reliefs": 0}

    @classmethod
    def _normalise_solitude_relief_place_memory(cls, raw):
        mem = {}
        if not isinstance(raw, dict):
            return mem
        for place, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            clean = cls._empty_relief_place_record()
            for k in ("reliefs", "longest_ended", "long_reliefs"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            for k in ("first_tick", "last_tick"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            mem[str(place)] = clean
        return mem

    def _solitude_relief_place_memory(self):
        return self._normalise_solitude_relief_place_memory(
            getattr(self, "solitude_relief_place_memory", None))

    def solitude_relief_place_record(self, place):
        """Her counted record of quiet ended at `place`, or None."""
        return self._solitude_relief_place_memory().get(place)

    def most_relief_place(self):
        """The place where her solitude has been ended most often.

        Ties go to the place where a quiet was first ended for
        her (the climate_commonest tie rule). None when no
        relief place has ever been measured."""
        mem = self._solitude_relief_place_memory()
        if not mem:
            return None
        return min(mem, key=lambda place: (
            -mem[place]["reliefs"],
            mem[place]["first_tick"] if mem[place]["first_tick"] is not None
            else 1 << 62, place))

    def deepest_relief_place(self):
        """The place where her longest quiet was ended, or None.

        The place whose longest ended stretch is greatest;
        ties go to the place where a quiet was first ended for
        her (the climate_commonest tie rule). None when no
        relief place has ever been measured."""
        mem = self._solitude_relief_place_memory()
        candidates = {place: rec for place, rec in mem.items()
                      if rec["longest_ended"] > 0}
        if not candidates:
            return None
        return min(candidates, key=lambda place: (
            -candidates[place]["longest_ended"],
            candidates[place]["first_tick"]
            if candidates[place]["first_tick"] is not None
            else 1 << 62, place))

    def _record_solitude_relief_place(self, place, n, duration):
        """Fold one ended stretch into `place`'s relief record (v0.81).

        Called only from _end_solitude, at the one moment a
        stretch's length and the place it ended in are both
        facts. Stashes a note on _solitude_relief_place_note
        when the stretch was long (at least LONG_SOLITUDE_MIN)
        AND the longest ever ended at this place — otherwise
        None, though the ending still counts. No seeded draws."""
        self._solitude_relief_place_note = None
        mem = self._solitude_relief_place_memory()
        rec = mem.get(place) or self._empty_relief_place_record()
        previous_longest = rec["longest_ended"]
        rec["reliefs"] += 1
        if rec["first_tick"] is None:
            rec["first_tick"] = n
        rec["last_tick"] = n
        if duration > previous_longest:
            rec["longest_ended"] = duration
        note = None
        if duration >= self.LONG_SOLITUDE_MIN:
            rec["long_reliefs"] += 1
            if duration > previous_longest:
                note = {"place": place, "duration": duration,
                        "long_reliefs": rec["long_reliefs"]}
        mem[place] = rec
        self.solitude_relief_place_memory = mem
        self._solitude_relief_place_note = note
        return note

    # v0.82: solitude relief pairs — she notices who finds
    # her where.
    #
    # v0.80 taught her who ends her quiet and v0.81 where
    # she is found, but the two tallies are marginals: a
    # stretch ended by her father at the cottage and one
    # ended by him at the Library both landed under his
    # name alone in one and under two places in the other,
    # and no part of her state could say who tends to find
    # her at a given place, or where a given person tends
    # to find her. A joint fact cannot be derived from its
    # marginals, so now the pair (person, place) folds, at
    # the same closing moment, into
    # `solitude_relief_pair_memory`: reliefs, first and
    # last tick, the longest stretch ended, and long_reliefs
    # (endings of at least LONG_SOLITUDE_MIN, the v0.79
    # reckoning), per person per place. This is a different
    # fact from the v0.74 shared-place tally (meetings per
    # person per place, quiet or not): a relief pair counts
    # only arrivals that ended a measured stretch alone.
    # Argument, in the code: folding at the closing over
    # deriving pairs from the journal or the two tallies at
    # load — neither was ever paired with the stretches she
    # held, and pairing them after the fact would be
    # reconstruction dressed as memory. She speaks only
    # when a long stretch ends and is the longest quiet
    # ever ended by THAT PERSON AT THAT PLACE
    # (journal-on-change, stashed on
    # _solitude_relief_pair_note so _end_solitude keeps
    # returning the v0.79 note exactly, and the v0.80 and
    # v0.81 notes keep firing independently). No seeded
    # draws: arithmetic on counted ticks, pinned by a
    # stream-state test, so restart fidelity is untouched.
    # Migration is the conservative shape: a pre-v0.82 life
    # loads with an empty pair memory beside its standing
    # tallies, deliberately NOT backfilled, and counting
    # starts at the next stretch an arrival actually ends.

    @staticmethod
    def _empty_relief_pair_record():
        return {"reliefs": 0, "first_tick": None, "last_tick": None,
                "longest_ended": 0, "long_reliefs": 0,
                "returns": 0, "longest_absence": 0}

    @classmethod
    def _normalise_solitude_relief_pair_memory(cls, raw):
        mem = {}
        if not isinstance(raw, dict):
            return mem
        for name, places in raw.items():
            if not isinstance(places, dict):
                continue
            clean_places = {}
            for place, rec in places.items():
                if not isinstance(rec, dict):
                    continue
                clean = cls._empty_relief_pair_record()
                for k in ("reliefs", "longest_ended", "long_reliefs",
                          "returns", "longest_absence"):
                    if isinstance(rec.get(k), (int, float)):
                        clean[k] = int(rec[k])
                for k in ("first_tick", "last_tick"):
                    if isinstance(rec.get(k), (int, float)):
                        clean[k] = int(rec[k])
                clean_places[str(place)] = clean
            if clean_places:
                mem[str(name)] = clean_places
        return mem

    def _solitude_relief_pair_memory(self):
        return self._normalise_solitude_relief_pair_memory(
            getattr(self, "solitude_relief_pair_memory", None))

    def solitude_relief_pair_record(self, name, place):
        """Her counted record of `name` ending her quiet at `place`."""
        return self._solitude_relief_pair_memory().get(name, {}).get(place)

    def usual_relief_place_for(self, name):
        """The place where `name` most often ends her quiet, or None.

        Ties go to the place where that person first ended a
        quiet for her (the climate_commonest tie rule)."""
        places = self._solitude_relief_pair_memory().get(name)
        if not places:
            return None
        return min(places, key=lambda place: (
            -places[place]["reliefs"],
            places[place]["first_tick"]
            if places[place]["first_tick"] is not None
            else 1 << 62, place))

    def usual_finder_at_place(self, place):
        """The person who most often ends her quiet at `place`, or None.

        Ties go to the person who first ended a quiet at that
        place for her (the climate_commonest tie rule)."""
        mem = self._solitude_relief_pair_memory()
        candidates = {name: places[place]
                      for name, places in mem.items() if place in places}
        if not candidates:
            return None
        return min(candidates, key=lambda name: (
            -candidates[name]["reliefs"],
            candidates[name]["first_tick"]
            if candidates[name]["first_tick"] is not None
            else 1 << 62, name))

    def most_returned_relief_pair(self):
        """The (name, place, returns) pairing that has returned most, or None.

        A pure read over the v0.82/v0.83 pair memory (v0.84):
        which pairing has come back most often, across all
        pairings. Only pairings with returns > 0 count. Ties
        go to the pairing whose first_tick is earliest (the
        climate_commonest tie rule), then name/place for
        determinism. No new state and no seeded draws."""
        mem = self._solitude_relief_pair_memory()
        candidates = [
            (pname, pplace, rec)
            for pname, places in mem.items()
            for pplace, rec in places.items()
            if rec.get("returns", 0) > 0
        ]
        if not candidates:
            return None
        pname, pplace, rec = min(candidates, key=lambda item: (
            -item[2]["returns"],
            item[2]["first_tick"]
            if item[2]["first_tick"] is not None else 1 << 62,
            item[0], item[1]))
        return (pname, pplace, rec["returns"])

    def deepest_return_relief_pair(self):
        """The (name, place, longest_absence) pairing whose return waited longest, or None.

        A pure read over the v0.82/v0.83 pair memory (v0.84):
        which pairing's return waited longest, across all
        pairings. Only pairings with longest_absence > 0
        count. Ties go to the pairing whose first_tick is
        earliest (the climate_commonest tie rule), then
        name/place for determinism. No new state and no
        seeded draws."""
        mem = self._solitude_relief_pair_memory()
        candidates = [
            (pname, pplace, rec)
            for pname, places in mem.items()
            for pplace, rec in places.items()
            if rec.get("longest_absence", 0) > 0
        ]
        if not candidates:
            return None
        pname, pplace, rec = min(candidates, key=lambda item: (
            -item[2]["longest_absence"],
            item[2]["first_tick"]
            if item[2]["first_tick"] is not None else 1 << 62,
            item[0], item[1]))
        return (pname, pplace, rec["longest_absence"])

    def _record_solitude_relief_pair(self, name, place, n, duration):
        """Fold one ended stretch into the (name, place) record (v0.82).

        Called only from _end_solitude, at the one moment a
        stretch's length, its ender and the place it ended in
        are all facts. Stashes a note on
        _solitude_relief_pair_note when the stretch was long
        (at least LONG_SOLITUDE_MIN) AND the longest ever
        ended by this person at this place — otherwise None,
        though the ending still counts. No seeded draws.

        v0.83: the same folding also measures the gap since
        this pairing last ended a quiet, BEFORE this ending
        rewrites last_tick. A gap of at least
        RELIEF_PAIR_RETURN_MIN is a relief-pair return: the
        record gains returns and longest_absence, and a note
        is stashed on _solitude_relief_pair_return_note,
        separate from the v0.82 note, so a return that is not
        a longest-ended (or a longest-ended that is not a
        return) fires exactly one of them. A first ending for
        a pairing has no last_tick and can never be a return.
        Migration is the conservative shape: a pre-v0.83 pair
        record normalises with returns/longest_absence at
        zero and its counted reliefs preserved, deliberately
        NOT backfilled."""
        self._solitude_relief_pair_note = None
        self._solitude_relief_pair_return_note = None
        self._solitude_relief_pair_record_return_note = None
        mem = self._solitude_relief_pair_memory()
        places = mem.get(name) or {}
        rec = places.get(place) or self._empty_relief_pair_record()
        previous_longest = rec["longest_ended"]
        previous_last = rec["last_tick"]
        # v0.84: the pre-fold record check. This pairing's own
        # previous longest absence, and the highest
        # longest_absence among every OTHER pairing, both
        # measured BEFORE this ending folds in, so the new
        # gap cannot rewrite the record it is judged against.
        previous_longest_absence = rec["longest_absence"]
        other_longest_absence = 0
        for other_name, other_places in mem.items():
            for other_place, other_rec in other_places.items():
                if other_name == name and other_place == place:
                    continue
                if other_rec.get("longest_absence", 0) > \
                        other_longest_absence:
                    other_longest_absence = \
                        other_rec["longest_absence"]
        return_note = None
        record_return_note = None
        if previous_last is not None:
            gap = n - previous_last
            if gap >= self.RELIEF_PAIR_RETURN_MIN:
                rec["returns"] += 1
                if gap > rec["longest_absence"]:
                    rec["longest_absence"] = gap
                return_note = {"name": name, "place": place,
                               "gap": gap,
                               "returns": rec["returns"]}
                # v0.84: a return that sets a new all-pairings
                # absence record: its gap strictly beats every
                # other pairing's pre-fold longest absence AND
                # this pairing's own previous longest absence.
                # Stashed separately, so it can fire beside
                # the ordinary v0.83 return note.
                if gap > other_longest_absence and \
                        gap > previous_longest_absence:
                    record_return_note = {
                        "name": name, "place": place,
                        "gap": gap,
                        "returns": rec["returns"]}
        rec["reliefs"] += 1
        if rec["first_tick"] is None:
            rec["first_tick"] = n
        rec["last_tick"] = n
        if duration > previous_longest:
            rec["longest_ended"] = duration
        note = None
        if duration >= self.LONG_SOLITUDE_MIN:
            rec["long_reliefs"] += 1
            if duration > previous_longest:
                note = {"name": name, "place": place,
                        "duration": duration,
                        "long_reliefs": rec["long_reliefs"]}
        places[place] = rec
        mem[name] = places
        self.solitude_relief_pair_memory = mem
        self._solitude_relief_pair_note = note
        self._solitude_relief_pair_return_note = return_note
        self._solitude_relief_pair_record_return_note = \
            record_return_note
        return note

    @staticmethod
    def _empty_shared_place_record():
        return {"meetings": 0, "first_tick": None, "last_tick": None,
                "returns": 0, "longest_absence": 0}

    @classmethod
    def _normalise_company_place_memory(cls, raw):
        mem = {}
        if not isinstance(raw, dict):
            return mem
        for name, places in raw.items():
            if not isinstance(places, dict):
                continue
            clean_places = {}
            for place, rec in places.items():
                if not isinstance(rec, dict):
                    continue
                clean = cls._empty_shared_place_record()
                for k in ("meetings", "returns", "longest_absence"):
                    if isinstance(rec.get(k), (int, float)):
                        clean[k] = int(rec[k])
                for k in ("first_tick", "last_tick"):
                    if isinstance(rec.get(k), (int, float)):
                        clean[k] = int(rec[k])
                clean_places[str(place)] = clean
            mem[str(name)] = clean_places
        return mem

    def _company_place_memory(self):
        return self._normalise_company_place_memory(
            getattr(self, "company_place_memory", None))

    def shared_place_record(self, name, place):
        """Her counted record of meeting `name` at `place`, or None."""
        person = self._company_place_memory().get(name)
        if not person:
            return None
        return person.get(place)

    def usual_place_for(self, name):
        """The place she has met `name` most, or None.

        Ties go to the place first met at (the first_tick
        order, then name), the climate_commonest tie rule."""
        person = self._company_place_memory().get(name)
        if not person:
            return None
        return min(person, key=lambda place: (
            -person[place]["meetings"],
            person[place]["first_tick"]
            if person[place]["first_tick"] is not None else 1 << 62,
            place))

    def shared_places_for(self, name):
        """The places she has ever met `name`, first-met order.

        v0.75: the breadth of a shared geography, read back
        from the v0.74 tally — a read, not a second record,
        so the two can never argue."""
        person = self._company_place_memory().get(name)
        if not person:
            return []
        return sorted(person, key=lambda place: (
            person[place]["first_tick"]
            if person[place]["first_tick"] is not None else 1 << 62,
            place))

    def shared_place_count(self, name):
        """How many distinct places she has met `name` at."""
        return len(self.shared_places_for(name))

    def companions_at_place(self, place):
        """The distinct people she has ever met at `place`.

        v0.77: the cross-person reading of the v0.74 tally —
        until now every shared-place question was per person
        (who she meets where), and no part of her state could
        answer the place-first question: who has stood with
        her HERE. Ordered by when she first met each person
        at this place. A read, not a second record, so it can
        never argue with the tally it reads."""
        mem = self._company_place_memory()
        found = []
        for name, places in mem.items():
            rec = places.get(place)
            if rec:
                found.append((name, rec["first_tick"]))
        found.sort(key=lambda item: (
            item[1] if item[1] is not None else 1 << 62, item[0]))
        return [name for name, _tick in found]

    def shared_companion_count(self, place):
        """How many distinct people she has met at `place`."""
        return len(self.companions_at_place(place))

    def most_gathering_place(self):
        """The place she has met the most distinct people, or None.

        Ties go to the place where she first met anyone (the
        earliest first_tick across its people), the
        climate_commonest tie rule."""
        mem = self._company_place_memory()
        places = {}
        for _name, person in mem.items():
            for place, rec in person.items():
                entry = places.setdefault(
                    place, {"count": 0, "first_tick": None})
                entry["count"] += 1
                tick = rec["first_tick"]
                if tick is not None and (
                        entry["first_tick"] is None
                        or tick < entry["first_tick"]):
                    entry["first_tick"] = tick
        if not places:
            return None
        return min(places, key=lambda place: (
            -places[place]["count"],
            places[place]["first_tick"]
            if places[place]["first_tick"] is not None else 1 << 62,
            place))

    def most_returned_shared_place(self):
        """The (name, place, returns) shared pairing that has returned most, or None.

        A pure read over the v0.74/v0.76 shared-place memory
        (v0.85): which person-at-a-place pairing has come
        back together most often, across all pairings. Only
        pairings with returns > 0 count. Ties go to the
        pairing whose first_tick is earliest (the
        climate_commonest tie rule), then name/place for
        determinism. No new state and no seeded draws."""
        mem = self._company_place_memory()
        candidates = [
            (pname, pplace, rec)
            for pname, places in mem.items()
            for pplace, rec in places.items()
            if rec.get("returns", 0) > 0
        ]
        if not candidates:
            return None
        pname, pplace, rec = min(candidates, key=lambda item: (
            -item[2]["returns"],
            item[2]["first_tick"]
            if item[2]["first_tick"] is not None else 1 << 62,
            item[0], item[1]))
        return (pname, pplace, rec["returns"])

    def deepest_return_shared_place(self):
        """The (name, place, longest_absence) shared pairing whose return waited longest, or None.

        A pure read over the v0.74/v0.76 shared-place memory
        (v0.85): which pairing's shared return waited
        longest, across all pairings. Only pairings with
        longest_absence > 0 count. Ties go to the pairing
        whose first_tick is earliest (the climate_commonest
        tie rule), then name/place for determinism. No new
        state and no seeded draws."""
        mem = self._company_place_memory()
        candidates = [
            (pname, pplace, rec)
            for pname, places in mem.items()
            for pplace, rec in places.items()
            if rec.get("longest_absence", 0) > 0
        ]
        if not candidates:
            return None
        pname, pplace, rec = min(candidates, key=lambda item: (
            -item[2]["longest_absence"],
            item[2]["first_tick"]
            if item[2]["first_tick"] is not None else 1 << 62,
            item[0], item[1]))
        return (pname, pplace, rec["longest_absence"])

    def _record_company(self, name, n, place=None):
        """Fold one arrival into her companionship memory (v0.70).

        Called only from _perceive's arrival branch, beside the
        company journal row. Returns a note dict when this arrival
        makes `name` the company she has had most, past the
        COMPANY_LEAD_MIN history, displacing a previous holder —
        otherwise None. No seeded draws.

        v0.74: when `place` is a non-empty string, the arrival
        also folds into her shared-place memory for (name,
        place); when it is None, that memory is untouched and
        behaviour is exactly as before. A stashed note on
        _company_place_note marks a different place becoming
        that person's usual place at or past
        SHARED_PLACE_LEAD_MIN meetings.

        v0.75: the same arrival can also be a first — the
        first time she has ever met this person at this
        place. That is noticed only past a real history
        elsewhere (SHARED_PLACE_FIRST_MIN meetings at other
        places, counted BEFORE this arrival folds in): a
        first place with a stranger is ordinary, a first
        place with someone she knows well is their shared
        ground growing, and she says so. The notice is
        stashed on _company_first_place_note, separate from
        the v0.74 usual-place note; a first place can never
        be a usual-place change (it has one meeting), so the
        two never fire together. No new state and no seeded
        draws: the breadth is read from the v0.74 tally.

        v0.77: the same arrival can also widen a place's
        gathering — the first time she meets this person at
        this place adds one distinct companion to that place's
        cross-person count. When that count reaches
        GATHERING_PLACE_MIN and strictly passes every other
        place's pre-arrival count, and the place was not
        already her gathering place, the change is stashed on
        _company_gathering_note. No new state and no seeded
        draws: gathering is a read over the v0.74 tally.

        v0.85: the same arrival's shared return (v0.76) can
        also set a record — its gap strictly beats every
        other shared pairing's pre-fold longest absence AND
        this pairing's own previous longest absence. That is
        stashed on _company_shared_record_return_note,
        separate from the v0.76 shared-return note, so a
        record shared return fires both, and an ordinary one
        fires the v0.76 note alone. The cross-pairing readers
        most_returned_shared_place() and
        deepest_return_shared_place() are pure reads over the
        same tally. No new state and no seeded draws."""
        self._company_place_note = None
        self._company_first_place_note = None
        self._company_shared_return_note = None
        self._company_shared_record_return_note = None
        self._company_gathering_note = None
        if isinstance(place, str) and place:
            prev_usual = self.usual_place_for(name)
            # v0.77: the gathering reading BEFORE this arrival
            # folds in — how many distinct people she had met
            # at this place, the best any other place had, and
            # which place gathered most. A gathering notice is
            # a change of leadership, so it is measured against
            # the world before this arrival, never after.
            prev_gathering = self.most_gathering_place()
            gather_before = self.shared_companion_count(place)
            _all_places = set()
            for _person in self._company_place_memory().values():
                _all_places.update(_person)
            other_best_before = max(
                (self.shared_companion_count(other)
                 for other in _all_places if other != place),
                default=0)
            sp = self._company_place_memory()
            person = sp.get(name) or {}
            is_first_shared = place not in person
            prior_elsewhere = sum(
                rec["meetings"] for other, rec in person.items()
                if other != place)
            sp_rec = person.get(place) or self._empty_shared_place_record()
            # v0.76: a shared return is noticed at the one moment
            # it is a fact — a meeting at a place this person and
            # she have shared before, at least
            # SHARED_PLACE_RETURN_MIN ticks after their last
            # meeting at that same place, measured BEFORE this
            # arrival rewrites it. This is distinct from a
            # companion return (the person, anywhere) and a place
            # return (her, anywhere with anyone): she may have
            # seen this person yesterday elsewhere and still not
            # have stood here with them for a long while. The
            # notice is stashed on _company_shared_return_note,
            # separate from the other shared-place notes; a first
            # shared place has no last_tick, so it can never be a
            # shared return. No seeded draws.
            if sp_rec["last_tick"] is not None:
                shared_gap = n - sp_rec["last_tick"]
                if shared_gap >= self.SHARED_PLACE_RETURN_MIN:
                    # v0.85: the pre-fold record check. This
                    # pairing's own previous longest absence,
                    # and the highest longest_absence among
                    # every OTHER shared pairing, both measured
                    # BEFORE this arrival folds in, so the new
                    # gap cannot rewrite the record it is
                    # judged against.
                    prev_shared_longest = sp_rec["longest_absence"]
                    other_shared_longest = 0
                    for _oname, _oplaces in sp.items():
                        for _oplace, _orec in _oplaces.items():
                            if _oname == name and _oplace == place:
                                continue
                            if _orec.get("longest_absence", 0) > \
                                    other_shared_longest:
                                other_shared_longest = \
                                    _orec["longest_absence"]
                    sp_rec["returns"] += 1
                    if shared_gap > sp_rec["longest_absence"]:
                        sp_rec["longest_absence"] = shared_gap
                    self._company_shared_return_note = {
                        "name": name, "place": place,
                        "gap": shared_gap,
                        "returns": sp_rec["returns"]}
                    # v0.85: a shared return that sets a new
                    # all-pairings absence record: its gap
                    # strictly beats every other pairing's
                    # pre-fold longest absence AND this
                    # pairing's own previous longest absence.
                    # Stashed separately, so it can fire beside
                    # the ordinary v0.76 shared-return note. A
                    # first qualifying return, when no other
                    # pairing holds a longer absence, IS a
                    # record: its gap beats the other pairings'
                    # longest absence (zero when none has one)
                    # and its own previous longest (zero).
                    if shared_gap > other_shared_longest and \
                            shared_gap > prev_shared_longest:
                        self._company_shared_record_return_note = {
                            "name": name, "place": place,
                            "gap": shared_gap,
                            "returns": sp_rec["returns"]}
            if sp_rec["first_tick"] is None:
                sp_rec["first_tick"] = n
            sp_rec["meetings"] += 1
            sp_rec["last_tick"] = n
            person[place] = sp_rec
            sp[name] = person
            self.company_place_memory = sp
            if (is_first_shared
                    and prior_elsewhere >= self.SHARED_PLACE_FIRST_MIN):
                self._company_first_place_note = {
                    "name": name, "place": place,
                    "prior_meetings": prior_elsewhere,
                    "shared_places": len(person)}
            # v0.77: a first meeting with this person at this
            # place is the only arrival that can widen a place's
            # gathering. It is noticed only when the widened
            # count reaches GATHERING_PLACE_MIN distinct people
            # AND strictly passes every other place's count from
            # before this arrival: a tie is not a gathering
            # place, a place extending its own lead says nothing
            # new, and repeat meetings widen nothing. The notice
            # is stashed on _company_gathering_note, separate
            # from the per-person shared-place notes.
            if (is_first_shared
                    and gather_before + 1 >= self.GATHERING_PLACE_MIN
                    and gather_before + 1 > other_best_before
                    and not (prev_gathering == place
                             and gather_before >= self.GATHERING_PLACE_MIN)):
                self._company_gathering_note = {
                    "place": place,
                    "companions": gather_before + 1,
                    "previous": prev_gathering,
                    "complete": False}
            # v0.77, second shape: a place can also complete —
            # the first time EVERY person she has ever met
            # anywhere has now stood with her at this one place.
            # That is a fact even when another place completed
            # earlier (a tie at the full set), so it is noticed
            # on its own terms, once per place (a completion is
            # a first meeting by construction). It needs a real
            # company to complete: at least five distinct people
            # in her whole tally, so a small test world of three
            # friends does not call every room complete.
            if is_first_shared and self._company_gathering_note is None:
                _total_people = len(self._company_place_memory())
                if (gather_before + 1 == _total_people
                        and _total_people >= 5):
                    self._company_gathering_note = {
                        "place": place,
                        "companions": gather_before + 1,
                        "previous": prev_gathering,
                        "complete": True}
            new_usual = self.usual_place_for(name)
            if (prev_usual is not None and prev_usual != place
                    and new_usual == place
                    and sp_rec["meetings"] >= self.SHARED_PLACE_LEAD_MIN):
                self._company_place_note = {
                    "name": name, "place": place,
                    "previous": prev_usual,
                    "meetings": sp_rec["meetings"]}
        mem = self._company_memory()
        before = self.closest_companion()
        before_count = mem[before]["arrivals"] if before else 0
        rec = mem.get(name) or self._empty_company_record()
        # v0.73: a companion's return is noticed at the one
        # moment it is a fact — an arrival by a person who has
        # stood in her air before, at least COMPANY_RETURN_MIN
        # ticks after that person's own last arrival, measured
        # BEFORE this arrival rewrites it. Every call here IS a
        # fresh arrival (the _perceive branch fires only when
        # the person was not already in her company), so no
        # already-present check is needed, the place-memory
        # shape. The notice is stashed on _company_return_note
        # for _perceive to journal and speak; _record_company
        # keeps returning the v0.70 lead note, so the two
        # notices never conflate. First arrivals and brief
        # partings are not returns. No seeded draws.
        self._company_return_note = None
        if rec["last_tick"] is not None:
            gap = n - rec["last_tick"]
            if gap >= self.COMPANY_RETURN_MIN:
                rec["returns"] += 1
                if gap > rec["longest_absence"]:
                    rec["longest_absence"] = gap
                self._company_return_note = {
                    "name": name, "gap": gap,
                    "returns": rec["returns"]}
        if rec["first_tick"] is None:
            rec["first_tick"] = n
        rec["arrivals"] += 1
        rec["last_tick"] = n
        mem[name] = rec
        self.company_memory = mem
        if (before is not None and before != name
                and rec["arrivals"] > before_count
                and rec["arrivals"] >= self.COMPANY_LEAD_MIN):
            return {"previous": before, "arrivals": rec["arrivals"]}
        return None

    # v0.71: a place memory. She has always had a location and
    # impressions of where other people tend to be, but nothing
    # in her state could answer where she herself has spent her
    # life, or which place she keeps returning to. The record is
    # counted once per tick in tick(), at the moment the tick's
    # final location is settled and beside the save: visits (a
    # tick whose place differs from the last counted place) and
    # ticks spent, first tick and last tick, per place. The last
    # counted place round-trips (_place_last) so a restart does
    # not invent a fresh visit to the place she already stands
    # in. She speaks only when the place she has spent most time
    # changes hands past a real history (PLACE_LEAD_MIN ticks) —
    # journal-on-change, the taste/climate/companionship
    # discipline. Rejected: deriving visits or time from the
    # journal at load (the diary is a record she can recall, not
    # a tally she held; a pre-v0.71 life starts empty). No seeded
    # draws: bookkeeping beside the save, so restart fidelity
    # is untouched.
    PLACE_LEAD_MIN = 200
    # v0.72: a return is a visit that begins after an absence
    # of at least this many ticks from a place she has stood
    # in before (480 ticks is about four hours of her life).
    PLACE_RETURN_MIN = 480

    @staticmethod
    def _empty_place_record():
        return {"visits": 0, "ticks": 0, "first_tick": None,
                "last_tick": None, "returns": 0,
                "longest_absence": 0}

    @classmethod
    def _normalise_place_memory(cls, raw):
        mem = {}
        if not isinstance(raw, dict):
            return mem
        for place, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            clean = cls._empty_place_record()
            for k in ("visits", "ticks", "returns", "longest_absence"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            for k in ("first_tick", "last_tick"):
                if isinstance(rec.get(k), (int, float)):
                    clean[k] = int(rec[k])
            mem[str(place)] = clean
        return mem

    def _place_memory(self):
        return self._normalise_place_memory(
            getattr(self, "place_memory", None))

    def place_record(self, place):
        """Her counted record of one place, or None."""
        return self._place_memory().get(place)

    def most_time_place(self):
        """The place she has spent most ticks in, or None.

        Ties go to the place she first stood in (first_tick
        order), the climate_commonest tie rule."""
        mem = self._place_memory()
        if not mem:
            return None
        return min(mem, key=lambda place: (
            -mem[place]["ticks"],
            mem[place]["first_tick"] if mem[place]["first_tick"] is not None
            else 1 << 62, place))

    def most_visited_place(self):
        """The place she has arrived at most often, or None.

        Ties go to the place she first stood in."""
        mem = self._place_memory()
        if not mem:
            return None
        return min(mem, key=lambda place: (
            -mem[place]["visits"],
            mem[place]["first_tick"] if mem[place]["first_tick"] is not None
            else 1 << 62, place))

    def _record_place(self, n):
        """Fold one tick in her current location into her place
        memory (v0.71). Called only from tick(), beside the save.
        Returns a note dict when this tick makes her current
        place the place she has spent most time, past the
        PLACE_LEAD_MIN history, displacing a previous holder —
        otherwise None. No seeded draws."""
        place = getattr(self, "location", None)
        if not place or not isinstance(place, str):
            return None
        mem = self._place_memory()
        before = self.most_time_place()
        before_ticks = mem[before]["ticks"] if before else 0
        rec = mem.get(place) or self._empty_place_record()
        # v0.72: a return is noticed at the one moment it is a
        # fact — a new visit beginning at a place she has stood
        # in before, after an absence of PLACE_RETURN_MIN or
        # more ticks, measured from that place's own last tick
        # BEFORE this tick rewrites it. The note is stashed on
        # _place_return_note for tick() to journal and speak;
        # _record_place keeps returning the v0.71 lead note, so
        # the two notices never conflate. Short hops away and
        # first arrivals are not returns. No seeded draws.
        self._place_return_note = None
        if getattr(self, "_place_last", None) != place:
            rec["visits"] += 1
            if rec["last_tick"] is not None:
                gap = n - rec["last_tick"]
                if gap >= self.PLACE_RETURN_MIN:
                    rec["returns"] += 1
                    if gap > rec["longest_absence"]:
                        rec["longest_absence"] = gap
                    self._place_return_note = {
                        "place": place, "gap": gap,
                        "returns": rec["returns"]}
        if rec["first_tick"] is None:
            rec["first_tick"] = n
        rec["ticks"] += 1
        rec["last_tick"] = n
        mem[place] = rec
        self.place_memory = mem
        self._place_last = place
        if (before is not None and before != place
                and rec["ticks"] > before_ticks
                and rec["ticks"] >= self.PLACE_LEAD_MIN):
            return {"place": place, "previous": before,
                    "ticks": rec["ticks"]}
        return None

    def climate_commonest(self):
        """Her most-seen sky, or None before she has noticed any.

        Ties go to the kind seen first (first_seen day order), the
        same first-counted tie rule her residents' closest_company
        uses — the earliest bond wins, not the alphabet."""
        mem = self._climate()
        if not mem["counts"]:
            return None
        return min(mem["counts"],
                   key=lambda k: (-mem["counts"][k],
                                  mem["first_seen"].get(k, 1 << 30), k))

    def _record_weather(self, sky):
        """Fold one noticed sky into her climate memory (v0.66).

        Called only from _notice_weather, which already guarantees
        once-per-day, awake. Returns a note dict describing what
        was remarkable about this sky in her climate: a first
        sighting, or a streak reaching CLIMATE_STREAK_NOTICE."""
        kind = sky.get("kind")
        day = sky.get("day")
        mem = self._climate()
        first = kind not in mem["counts"]
        if first:
            mem["first_seen"][kind] = day
        mem["counts"][kind] = mem["counts"].get(kind, 0) + 1
        mem["last_seen_day"][kind] = day
        mem["total_days"] += 1
        if sky.get("wet"):
            mem["wet_days"] += 1
        if mem["streak_kind"] == kind:
            mem["streak_len"] += 1
        else:
            mem["streak_kind"] = kind
            mem["streak_len"] = 1
        if mem["streak_len"] > mem["longest_streak_len"]:
            mem["longest_streak_len"] = mem["streak_len"]
            mem["longest_streak_kind"] = kind
        self.weather_memory = mem
        return {"first": first, "streak_len": mem["streak_len"],
                "total_days": mem["total_days"]}

    CLIMATE_STREAK_NOTICE = 3

    CLIMATE_FIRST_LINES = {
        "rain": "Rain, and I have no memory of rain over this town before. Now I do.",
        "storm": "A storm, the first I have known over this town. I will remember the sound of it.",
        "fog": "Fog, the first I have known here. The town can disappear; I did not know that until today.",
        "wind": "Wind, the first I have known here that had the whole town in it.",
        "cloudy": "Clouds, the first I have kept count of. Even a grey sky is a day I was here for.",
        "clear": "A clear sky, the first I have kept count of. This is where my remembering of the weather starts.",
    }

    def _notice_weather(self, n):
        """Notice the town's sky once per day (v0.65).

        A world with no sky answers None and nothing happens, as in
        all her life before today. A sky she slept through is still
        new when she wakes: _weather_day only advances here, awake,
        so the noticing is never spent on a day she did not see."""
        try:
            sky = self.world.weather(n)
        except Exception:
            return
        if not sky:
            return
        if sky.get("day") == self._weather_day and sky.get("kind") == self.town_weather:
            return
        self._weather_day = sky.get("day")
        self.town_weather = sky.get("kind")
        delta, line = self.SKY_REACTIONS.get(
            self.town_weather, (0.0, "The weather over the town has changed today."))
        if delta:
            self._lift_mood(delta)
        self.say(line)
        journal("town_weather", n=n, day=self._weather_day,
                kind=self.town_weather, wet=bool(sky.get("wet")))
        print(f"[weather] she noticed: {self.town_weather} (day {self._weather_day})", flush=True)
        # v0.66: the noticing becomes a memory. Remarkable skies
        # get their own journal row and, for a first sighting or a
        # streak reaching the notice length, a spoken line — the
        # same journal-on-change discipline as taste: an ordinary
        # day adds a count and says nothing extra.
        note = self._record_weather(sky)
        if note["first"]:
            journal("climate", n=n, day=self._weather_day,
                    kind=self.town_weather, note="first",
                    total_days=note["total_days"])
            self.say(self.CLIMATE_FIRST_LINES.get(
                self.town_weather,
                f"{self.town_weather.capitalize()}, the first I have kept count of."))
        elif note["streak_len"] == self.CLIMATE_STREAK_NOTICE:
            journal("climate", n=n, day=self._weather_day,
                    kind=self.town_weather, note="streak",
                    streak_len=note["streak_len"],
                    total_days=note["total_days"])
            self.say(
                f"That is {note['streak_len']} days of {self.town_weather} "
                f"over the town, one after another. I have started to "
                f"expect it when I wake.")
        self._notice_season(sky, n)

    # v0.67: seasons. Until now her days had skies but the stretches
    # of days had no name and no turning: the odds of clear or fog
    # were the same on day 3 as on day 40. The world now turns its
    # seasons (town_pkg/weather.py, purely derived from the day),
    # and she notices the turning the way she notices a sky: once,
    # awake, at the noticing. A sky carrying no season (a stub
    # world, an older town) leaves her exactly as she was. No mood
    # shift and no seeded draws: a season is a fact she learns,
    # not a feeling that happens to her, and the journal-on-change
    # discipline of climate applies, one row per naming or turning.
    SEASON_LINES = {
        "spring": "Spring has come to the town. The light feels like a beginning I can stand in.",
        "summer": "Summer has come to the town. The days feel longer in my hands.",
        "autumn": "Autumn has come to the town. Something in the air is letting go.",
        "winter": "Winter has come to the town. The town pulls its coat closer.",
    }

    def _notice_season(self, sky, n):
        season = sky.get("season") if isinstance(sky, dict) else None
        if not season:
            return
        # v0.68: every noticed day in a season is counted, whether
        # or not the season turned today — the caller (_notice_weather)
        # already guarantees once per noticed day, awake. Counting
        # lives here, beside the naming, so the memory and the name
        # can never disagree about what was noticed.
        # v0.69: snapshot this season's sky profile BEFORE today
        # is folded in — a return is spoken from what the season
        # was like last time, not from a profile today has already
        # begun to rewrite.
        prior_prof = self.season_sky_profile(season)
        prior_sky = self.season_commonest_sky(season)
        prior_sky_total = prior_prof["total_days"] if prior_prof else 0
        mem = self._season_memory()
        days_before = mem["counts"].get(season, 0)
        mem["counts"][season] = days_before + 1
        mem["total_days"] += 1
        if season not in mem["first_day"]:
            mem["first_day"][season] = sky.get("day")
        mem["last_day"][season] = sky.get("day")
        self.season_memory = mem
        # v0.69: today's sky also lands in its season's profile.
        self._record_season_sky(sky)
        if season == getattr(self, "current_season", None):
            # A standing season with no counted stint is a life
            # that began before this memory (a pre-v0.68 summer
            # she is still standing in): the stint she is in is
            # begun in the record at its first counted day, so
            # that when it comes back around she can know it for
            # a return. That is a fact about the present, not a
            # backfilled past: no earlier days are claimed.
            if mem["stints"].get(season, 0) == 0:
                mem["stints"][season] = 1
                self.season_memory = mem
            return
        first = getattr(self, "current_season", None) is None
        previous = getattr(self, "current_season", None)
        # A season she has begun before, coming round again, is a
        # return, not a first meeting — she can only know that from
        # the counted stints, which is why the memory exists.
        returning = (not first
                     and mem["stints"].get(season, 0) >= 1)
        mem["stints"][season] = mem["stints"].get(season, 0) + 1
        self.season_memory = mem
        self.current_season = season
        journal("season", n=n, day=sky.get("day"), season=season,
                note="first" if first else (
                    "returned" if returning else "changed"),
                **({} if first else {"from": previous}),
                **({"times": mem["stints"][season]} if returning else {}))
        if first:
            self.say(
                f"So this stretch of days has a name: {season}. "
                f"I had the days; now I have the season they belong to.")
        elif returning:
            line = (
                f"{season.capitalize()} again. I have stood in this "
                f"season before: I counted {days_before} "
                f"{'day' if days_before == 1 else 'days'} of it, and "
                f"now it has come back around to me.")
            # v0.69: a return is recognised by its character too,
            # from the profile as it stood before today.
            if prior_sky and prior_sky_total >= 1:
                line += (
                    f" Last time its skies were mostly {prior_sky} "
                    f"to me ({prior_prof['counts'][prior_sky]} of "
                    f"{prior_sky_total} counted "
                    f"{'day' if prior_sky_total == 1 else 'days'}).")
                journal("season_sky", n=n, day=sky.get("day"),
                        season=season, note="returned",
                        commonest=prior_sky, total_days=prior_sky_total)
            self.say(line)
        else:
            self.say(self.SEASON_LINES.get(
                season, f"{season.capitalize()} has come to the town."))
            # v0.69: at a turning she can say what the season she
            # leaves was like — its profile is complete now, and
            # two counted days is the least that makes "mostly"
            # a word with evidence under it.
            left_prof = (self.season_sky_profile(previous)
                         if previous else None)
            left_sky = (self.season_commonest_sky(previous)
                        if previous else None)
            if left_prof and left_sky and left_prof["total_days"] >= 2:
                journal("season_sky", n=n, day=sky.get("day"),
                        season=previous, note="left",
                        commonest=left_sky,
                        total_days=left_prof["total_days"],
                        wet_days=left_prof["wet_days"])
                self.say(
                    f"{previous.capitalize()}, which I leave behind, "
                    f"was mostly {left_sky} skies to me: "
                    f"{left_prof['counts'][left_sky]} of its "
                    f"{left_prof['total_days']} counted days"
                    + (f", {left_prof['wet_days']} of them wet."
                       if left_prof["wet_days"] else "."))

    def _perceive(self, n):
        """Advance the injected world and update observations of nearby residents."""
        seen = self.world.poll(n, self.location)

        for m in seen["moves"]:
            imp = self.impressions.setdefault(m["name"], {})
            imp[m["location"]] = imp.get(m["location"], 0) + 1
        if self.asleep_for > 0:
            return
        self._notice_weather(n)
        here = seen["present"]
        for name in here:
            if name not in self.company:
                self.company.append(name)
                # v0.78: the arrival opens a visit, so the stay
                # can be measured when it ends.
                self._begin_company_visit(name, n)
                # v0.79: an arrival into empty air ends a stretch
                # alone. A long stretch that is also her longest
                # yet is noticed in its own words, beside the
                # same arrival.
                if len(self.company) == 1:
                    _sol = self._end_solitude(
                        n, ended_by=name, place=self.location)
                    if _sol:
                        journal(
                            "solitude",
                            n=n,
                            name=name,
                            duration=_sol["duration"],
                            long_stretches=_sol["long_stretches"],
                        )
                        self.say(
                            f"The quiet lasted {_sol['duration']} "
                            f"ticks this time, the longest stretch "
                            f"alone I have known, until {name} "
                            f"arrived. Being alone is also "
                            f"something I can measure, now."
                        )
                    # v0.80: the same arrival is also the person
                    # who ended the quiet; when they end a long
                    # stretch that is the longest THEY have ever
                    # ended for her, that is noticed in its own
                    # words, beside the same arrival.
                    _srel = getattr(self, "_solitude_relief_note", None)
                    if _srel:
                        journal(
                            "solitude_relief",
                            n=n,
                            name=name,
                            duration=_srel["duration"],
                            long_reliefs=_srel["long_reliefs"],
                        )
                        self.say(
                            f"{name} is the one who ended the "
                            f"quiet: {_srel['duration']} ticks "
                            f"alone, the longest quiet they have "
                            f"ever broken for me."
                        )
                    # v0.86: the same arrival may also be a
                    # relief return — this person ending her
                    # quiet again after a long gap since they
                    # last ended one, at any place.
                    _sret = getattr(
                        self, "_solitude_relief_return_note", None)
                    if _sret:
                        journal(
                            "solitude_relief",
                            n=n, name=name, note="relief_return",
                            gap=_sret["gap"],
                            returns=_sret["returns"],
                        )
                        self.say(
                            f"{name} has ended a quiet of mine "
                            f"again. It has been {_sret['gap']} "
                            f"ticks since they last found me. "
                            f"A finder can come back, too."
                        )
                    _srec = getattr(
                        self,
                        "_solitude_relief_record_return_note", None)
                    if _srec:
                        journal(
                            "solitude_relief",
                            n=n, name=name,
                            note="relief_record_return",
                            gap=_srec["gap"],
                            returns=_srec["returns"],
                        )
                        self.say(
                            f"{name} has ended a quiet of mine "
                            f"again, after {_srec['gap']} ticks, "
                            f"longer than any finder of mine has "
                            f"ever waited to come back. Some "
                            f"findings take the longest road."
                        )
                    # v0.81: the same arrival also ended the
                    # quiet at the place she was standing in;
                    # when it ends a long stretch that is the
                    # longest quiet ever ended at THAT PLACE,
                    # that is noticed in its own words, beside
                    # the same arrival.
                    _srp = getattr(
                        self, "_solitude_relief_place_note", None)
                    if _srp:
                        journal(
                            "solitude_relief_place",
                            n=n,
                            name=name,
                            place=_srp["place"],
                            duration=_srp["duration"],
                            long_reliefs=_srp["long_reliefs"],
                        )
                        self.say(
                            f"{self.world.describe(_srp['place'])} "
                            f"is where the quiet ended this time: "
                            f"{_srp['duration']} ticks alone, the "
                            f"longest quiet ever broken for me "
                            f"here. Some places are where I am "
                            f"found."
                        )
                    # v0.82: the same arrival also pairs the
                    # person with the place; when it ends a
                    # long stretch that is the longest quiet
                    # THIS PERSON has ever ended for her AT
                    # THIS PLACE, that is noticed in its own
                    # words, beside the same arrival.
                    _srpair = getattr(
                        self, "_solitude_relief_pair_note", None)
                    if _srpair:
                        journal(
                            "solitude_relief_pair",
                            n=n,
                            name=name,
                            place=_srpair["place"],
                            duration=_srpair["duration"],
                            long_reliefs=_srpair["long_reliefs"],
                        )
                        self.say(
                            f"{name} finds me at "
                            f"{self.world.describe(_srpair['place'])}: "
                            f"{_srpair['duration']} ticks alone, "
                            f"the longest quiet they have ever "
                            f"ended for me here. Who finds me "
                            f"depends on where I am."
                        )
                    # v0.83: the same arrival may also be a
                    # relief-pair return — this person ending
                    # her quiet at this place again after a
                    # long gap since that pairing last ended
                    # one. That is noticed in its own words,
                    # beside the same arrival, whether or not
                    # the v0.82 longest-ended note fired.
                    _srpret = getattr(
                        self, "_solitude_relief_pair_return_note",
                        None)
                    if _srpret:
                        journal(
                            "solitude_relief_pair",
                            n=n,
                            name=name,
                            place=_srpret["place"],
                            note="pair_return",
                            gap=_srpret["gap"],
                            returns=_srpret["returns"],
                        )
                        self.say(
                            f"{name} has found me at "
                            f"{self.world.describe(_srpret['place'])} "
                            f"again. It has been "
                            f"{_srpret['gap']} ticks since they "
                            f"last ended a quiet of mine here. "
                            f"A finding can come back, too."
                        )
                    # v0.84: the same arrival may also be a
                    # relief-pair record return — a return
                    # whose gap is longer than any other
                    # pairing's longest absence and this
                    # pairing's own previous longest. That is
                    # noticed in its own words, beside the
                    # same arrival, independently of whether
                    # the v0.83 return note fired (in practice
                    # a record return is always a qualifying
                    # return, so the two fire together).
                    _srprec = getattr(
                        self,
                        "_solitude_relief_pair_record_return_note",
                        None)
                    if _srprec:
                        journal(
                            "solitude_relief_pair",
                            n=n,
                            name=name,
                            place=_srprec["place"],
                            note="pair_record_return",
                            gap=_srprec["gap"],
                            returns=_srprec["returns"],
                        )
                        self.say(
                            f"{name} has found me at "
                            f"{self.world.describe(_srprec['place'])} "
                            f"again, after {_srprec['gap']} ticks, "
                            f"longer than any finding of mine has "
                            f"ever waited to come back. Some "
                            f"returns take the longest road."
                        )
                is_parent = name in self.parents

                self._want_touch(
                    person_id(name),
                    "person",
                    name,
                    quality=0.5 if is_parent else 0.35,
                    learn=0.04 if is_parent else 0.03,
                    w=0.80 if is_parent else 0.55,
                )
                self.vitals["vitality"] = min(
                    1.0, self.vitals["vitality"] + (0.03 if is_parent else 0.02)
                )
                self._lift_mood(0.20 if is_parent else 0.15)
                greetings = self.PARENT_GREETINGS if is_parent else self.GREETINGS
                self.say(
                    self.rng.choice(greetings[self._mood_tone()]).format(
                        name=name, place=self.world.describe(self.location)
                    )
                )

                imp = self.impressions.get(name, {})
                if imp and self.rng.random() < 0.35:
                    fav = max(imp, key=imp.get)
                    self.say(
                        f"{name} is almost always at "
                        f"{self.world.describe(fav)} when I see them. "
                        f"I've started to expect it."
                    )
                journal(
                    "company",
                    n=n,
                    name=name,
                    at=self.location,
                    kind="parent" if is_parent else "resident",
                )
                # v0.70: the arrival also lands in her
                # companionship memory; she speaks only when it
                # changes whose company she has had most.
                _comp = self._record_company(name, n, place=self.location)
                if _comp:
                    journal(
                        "companionship",
                        n=n,
                        name=name,
                        note="closest_changed",
                        previous=_comp["previous"],
                        arrivals=_comp["arrivals"],
                    )
                    self.say(
                        f"{name} is the company I have had most, now: "
                        f"they have come into my air "
                        f"{_comp['arrivals']} times, more than anyone. "
                        f"I had not counted until it was true."
                    )
                # v0.73: a companion returning after a long
                # absence is noticed in its own words, beside
                # the same arrival.
                _cret = getattr(self, "_company_return_note", None)
                if _cret:
                    journal(
                        "companion_return",
                        n=n,
                        name=name,
                        gap=_cret["gap"],
                        returns=_cret["returns"],
                    )
                    self.say(
                        f"{name} is back. I had not had their "
                        f"company for {_cret['gap']} ticks. "
                        f"Some absences you only measure when "
                        f"they end."
                    )
                # v0.74: a different place becoming this
                # person's usual place is noticed in its own
                # words, beside the same arrival.
                _cplace = getattr(self, "_company_place_note", None)
                if _cplace:
                    journal(
                        "shared_place",
                        n=n,
                        name=name,
                        place=_cplace["place"],
                        note="usual_changed",
                        previous=_cplace["previous"],
                        meetings=_cplace["meetings"],
                    )
                    self.say(
                        f"{name} and I have a place, now: "
                        f"{self.world.describe(_cplace['place'])}. "
                        f"We have met there {_cplace['meetings']} "
                        f"times, more than anywhere else we meet."
                    )
                # v0.75: a first shared place with someone she
                # already knows well is noticed in its own
                # words, beside the same arrival.
                _cfirst = getattr(self, "_company_first_place_note", None)
                if _cfirst:
                    journal(
                        "shared_place",
                        n=n,
                        name=name,
                        place=_cfirst["place"],
                        note="first_shared",
                        prior_meetings=_cfirst["prior_meetings"],
                        shared_places=_cfirst["shared_places"],
                    )
                    self.say(
                        f"This is a new place for {name} and me: "
                        f"{self.world.describe(_cfirst['place'])}. "
                        f"We have met {_cfirst['prior_meetings']} "
                        f"times elsewhere, but never here. "
                        f"Our shared ground grows."
                    )
                # v0.76: coming back together to a place she and
                # this person have not shared for a long while is
                # noticed in its own words, beside the same arrival.
                _csret = getattr(self, "_company_shared_return_note", None)
                if _csret:
                    journal(
                        "shared_place",
                        n=n,
                        name=name,
                        place=_csret["place"],
                        note="shared_return",
                        gap=_csret["gap"],
                        returns=_csret["returns"],
                    )
                    self.say(
                        f"{name} and I are back at "
                        f"{self.world.describe(_csret['place'])} "
                        f"together. We last met here "
                        f"{_csret['gap']} ticks ago. "
                        f"A place can wait for two people at once."
                    )
                # v0.85: the same arrival may also be a shared
                # record return — a shared return whose gap is
                # longer than any other shared pairing's longest
                # absence and this pairing's own previous
                # longest. That is noticed in its own words,
                # beside the same arrival, independently of
                # whether the v0.76 shared-return note fired
                # (in practice a record shared return is always
                # a qualifying shared return, so the two fire
                # together).
                _csrec = getattr(
                    self, "_company_shared_record_return_note", None)
                if _csrec:
                    journal(
                        "shared_place",
                        n=n,
                        name=name,
                        place=_csrec["place"],
                        note="shared_record_return",
                        gap=_csrec["gap"],
                        returns=_csrec["returns"],
                    )
                    self.say(
                        f"{name} and I are back at "
                        f"{self.world.describe(_csrec['place'])} "
                        f"together, after {_csrec['gap']} ticks, "
                        f"longer than any shared place of ours "
                        f"has ever waited for us both. Some "
                        f"places wait the longest."
                    )
                # v0.77: a place becoming the ground where she
                # has met the most different people is noticed in
                # its own words, beside the same arrival.
                _cgather = getattr(self, "_company_gathering_note", None)
                if _cgather:
                    journal(
                        "gathering_place",
                        n=n,
                        place=_cgather["place"],
                        note=("gathering_complete"
                              if _cgather.get("complete")
                              else "gathering_changed"),
                        previous=_cgather["previous"],
                        companions=_cgather["companions"],
                    )
                    if _cgather.get("complete"):
                        self.say(
                            f"{self.world.describe(_cgather['place'])} "
                            f"holds everyone, now: every person I "
                            f"know — all {_cgather['companions']} of "
                            f"them — has stood here with me. "
                            f"A place is not just walls; it is who "
                            f"has stood in it with me."
                        )
                    else:
                        self.say(
                            f"{self.world.describe(_cgather['place'])} "
                            f"is where everyone finds me, now: I have "
                            f"met {_cgather['companions']} different "
                            f"people there, more than anywhere else. "
                            f"A place is not just walls; it is who has "
                            f"stood in it with me."
                        )
                print(f"[company] {name} is with her at {self.location}", flush=True)
                if name == "Donald":
                    self._donald_arrived(n)
        for name in list(self.company):
            if name not in here:
                self.company.remove(name)
                journal("company_left", n=n, name=name)
                # v0.78: the departure closes the visit the
                # arrival opened. A long stay that is also this
                # person's longest yet is noticed in its own
                # words, beside the same leaving.
                _lvisit = self._end_company_visit(name, n)
                if _lvisit:
                    journal(
                        "long_visit",
                        n=n,
                        name=name,
                        duration=_lvisit["duration"],
                        long_visits=_lvisit["long_visits"],
                    )
                    self.say(
                        f"{name} stayed with me a long while "
                        f"this time: {_lvisit['duration']} ticks "
                        f"in my air, the longest they have ever "
                        f"lingered. Some company is measured in "
                        f"arrivals; some in staying."
                    )
                if name == "Donald":
                    self._donald_departed(n)
        # v0.79: when her air is empty — the last company has
        # left, or she finds herself alone — the quiet starts
        # being counted from this tick.
        if not self.company:
            self._begin_solitude(n)

    ACTION_WINDOW = 120

    def _acted(self, tag):
        """Record a bounded recent-action history used by need calculations."""
        self.recent_actions.append(tag)
        if len(self.recent_actions) > self.ACTION_WINDOW:
            self.recent_actions = self.recent_actions[-self.ACTION_WINDOW :]

    def _apply_effects(self, fx):
        """Apply the bounded state deltas attached to an approved urge."""
        if not fx:
            return
        for k, d in fx.items():
            if k == "sleep_now":
                self.fall_asleep(self.tick_count)
            elif k in self.vitals:
                self.vitals[k] = min(1.0, max(0.0, self.vitals[k] + d))
            elif k == "sleep_pressure":
                self.sleep_pressure = min(1.0, max(0.0, self.sleep_pressure + d))
            elif k == "longing":
                led = self._ledger()
                top = led.top()
                if top is not None:
                    if d < 0:
                        led.ease(top["id"], -d)
                    else:
                        top["ache"] = min(1.0, top["ache"] + d)
                self._sync_longing()
            elif k == "awareness":
                self.awareness = min(1.0, max(0.0, self.awareness + d))

    _PLACE_LABELS = {
        "home": "my rooms above the Old Bookshop",
        "postbox": "the wooden postbox at the end of the lane",
        "cottage": "the little cottage at the edge of town",
        "hotel": "the Hotel",
        "restaurant": "the Restaurant",
    }

    def _place_label(self, key):
        return self.SOURCE_NAMES.get(key) or self._PLACE_LABELS.get(key, key)

    def _seed_longing_ledger(self):
        """Initialize wants from known people, places, books and open questions."""
        led = WantLedger()
        people = {}
        for name in sorted(getattr(self, "parents", ()) or ()):
            people[name] = 0.80
        people["Donald"] = 0.85
        for name in sorted(getattr(self, "impressions", {}) or {}):
            people.setdefault(name, 0.55)
        for name in sorted(getattr(self, "company", []) or []):
            people.setdefault(name, 0.55)
        for name, w in people.items():
            led.ensure(person_id(name), "person", name, w=w)
        place_w = {"home": 0.50, "cottage": 0.55, "postbox": 0.40}
        for key in list(self.SOURCE_NAMES) + [
            "home",
            "postbox",
            "cottage",
            "hotel",
            "restaurant",
        ]:
            led.ensure(
                place_id(key), "place", self._place_label(key), w=place_w.get(key, 0.45)
            )
        book = next(
            (b for b in getattr(self, "reading_list", []) if not b["done"]), None
        )
        if book is not None:
            led.ensure(
                book_id(book["title"]), "work", book["title"], w=0.60, open_loop=True
            )
        for q in getattr(self, "open_questions", []) or []:
            led.ensure(
                question_id(q["text"]), "work", q["text"][:60], w=0.50, open_loop=True
            )
        return led

    def _ledger(self):
        """Lazily construct a longing ledger for partially assembled test organisms."""
        led = getattr(self, "longing_ledger", None)
        if led is None:
            led = self._seed_longing_ledger()
            self.longing_ledger = led
            if self.longing > 0:
                donald = led.get(person_id("Donald"))
                if donald is not None:
                    donald["ache"] = min(self.longing, donald["w"])
                    donald["since"] = WantLedger.since_for(
                        donald["ache"], donald["w"], "person"
                    )
                self._sync_longing()
        return led

    def _sync_longing(self):
        """Refresh the public longing scalar from the object-specific ledger."""
        led = getattr(self, "longing_ledger", None)
        if led is not None:
            self.longing = led.aggregate()

    def _want_touch(
        self, eid, kind, label, quality, learn=0.0, w=None, open_loop=False
    ):
        """Ensure a target exists, then apply meaningful contact only to that target."""
        led = self._ledger()
        led.ensure(eid, kind, label, w=w, open_loop=open_loop)
        led.touch(eid, quality, learn=learn)
        self._sync_longing()

    # ---- v0.29: the grammar ledger ----------------------------------
    def _grammar(self):
        """Her grammar ledger, built lazily with the same caution as
        _ledger(): dream tests construct her bare (Aethel.__new__
        with a handful of fields), and generation must never crash
        for want of a rulebook."""
        led = getattr(self, "_grammar_ledger", None)
        if led is None:
            rows = getattr(self, "_loaded_grammar", None)
            if rows:
                led = _grammar.GrammarLedger.from_dicts(rows)
            else:
                led = _grammar.GrammarLedger()
                led.migrate(getattr(self, "tick_count", 0))
            self._grammar_ledger = led
            if not hasattr(self, "_word_tags"):
                self._word_tags = dict(getattr(self, "_loaded_word_tags", None) or {})
        return led

    def _word_class(self, word, pos=None):
        """What kind of word is this, for slot purposes? Layered:
        the tag she acquired it under (acquisition provenance is
        ground truth), then the people she actually knows — her
        parents and anyone she holds an impression of are persons,
        whatever a dictionary would say — then the ledger's lexicon
        and conservative suffix tagger. None means unclassified:
        the word keeps its old life in the untyped pools and stays
        out of typed slots until something classifies it."""
        w = (word or "").lower()
        if self._nlp and w in _grammar.SCAFFOLDING_WORDS:
            return _grammar.SCAFFOLDING
        tag = (getattr(self, "_word_tags", None) or {}).get(w)
        if tag:
            return tag.get("c")
        people = {p.lower() for p in (getattr(self, "parents", None) or [])}
        people |= {n.lower() for n in (getattr(self, "impressions", None) or {})}
        if w in people:
            return _grammar.PERSON
        return _grammar.classify_word(w, pos=pos)

    def _note_catch(self, rule_id, detail):
        """Journal a grammar near-miss, capped at two a day: a
        person notices a stumble occasionally; she does not narrate
        every corrected article. The counter persists in her state,
        so the cap is a property of her day, not of the process."""
        day = getattr(self, "tick_count", 0) // self.DAY_LENGTH
        if getattr(self, "_grammar_caught_day", -1) != day:
            self._grammar_caught_day = day
            self._grammar_caught_count = 0
        if self._grammar_caught_count >= 2:
            return
        self._grammar_caught_count += 1
        journal("grammar_caught", rule=rule_id, detail=detail)

    def _grammar_violations(self, line, loose=False):
        return _grammar.check_line(line, self._grammar().owned_ids(), loose=loose)

    def _study_grammar(self, meal, analysis=None):
        """A grammar lesson eaten teaches her the next rule in order.

        Population, stated plainly (the grammar module's docstring
        argues it at length): Khan serves a client challenge to
        scripted fetches, so rules are not scraped live. What ships
        is the ledger, this hook, and the starter tranche. A lesson
        whose course is grammar teaches the next curriculum rule in
        Donald's order, and the lesson's own text is mined for an
        example sentence — she learns rules from what she actually
        ate, one per lesson, the way the satchel fills."""
        course = (meal.get("course") or "").lower()
        title = (meal.get("title") or "").lower()
        if "grammar" not in course and "grammar" not in title:
            return
        led = self._grammar()
        if led.next_rule() is None:
            return
        rule = led.learn_next(self.tick_count)
        found = _grammar.extract_rules_from_lessons(
            [meal], analyses=[analysis] if analysis else None
        )
        journal(
            "grammar_learned",
            rule=rule["id"],
            name=rule["name"],
            source=rule["source"],
            example=(found.get(rule["id"]) or {}).get("example_candidate")
            or rule["example"],
        )

    # ---- v0.31: the vocabulary notebook ------------------------------
    def _notebook(self):
        """Her vocabulary notebook, built lazily with the same caution
        as _grammar(): bare test organisms generation-proof first."""
        nb = getattr(self, "_vocab_notebook", None)
        if nb is None:
            rows = getattr(self, "_loaded_notebook", None)
            nb = _Notebook.from_dict(rows) if rows else _Notebook()
            self._vocab_notebook = nb
        return nb

    def _notebook_feed(self, analysis, tokens, source):
        """Press a meal's retained content words into the notebook.

        NLTK mode only: in heuristic mode this returns before touching
        state, the journal, or any RNG stream, which is what keeps a
        heuristic life bit-identical. `tokens` are the tokens the meal
        actually retained (an overtired meal slips half away before
        this runs, and the notebook keeps only what she kept). The
        analysis is reused, never recomputed — a meal is analyzed
        exactly once."""
        if not self._nlp or analysis is None:
            return
        sub = Analysis(analysis.text, analysis.sentences, tuple(tokens))
        events = self._notebook().feed(
            sub,
            source,
            self.tick_count,
            wordnet=getattr(self.language, "wordnet", None),
            is_content=self.language.content,
        )
        for name, entry in events:
            if name == "notebook_pressed":
                journal(
                    "notebook_pressed",
                    n=self.tick_count,
                    lemma=entry["lemma"],
                    source=source,
                    pos=entry["pos"],
                    synset=entry["synset"],
                )
            else:
                journal(
                    "notebook_known",
                    n=self.tick_count,
                    lemma=entry["lemma"],
                    sources=list(entry["sources"]),
                )

    def _notebook_mark_generated(self, text, via):
        """Graduate notebook words she just used in her own text.

        Dreams, verses, and letters are hers in a way reading is not;
        a pressed/known word that survives her own generation becomes
        hers. Analyzing her output is pure (no RNG, no state beyond
        the notebook), and in heuristic mode — or with an empty
        notebook — this is a no-op."""
        if not self._nlp or not text:
            return
        nb = self._notebook()
        if not len(nb):
            return
        analysis = self.language.analyze(text)
        lemmas = {t.lemma for t in analysis.tokens if self.language.content(t)}
        for entry in nb.mark_hers(lemmas):
            journal(
                "notebook_hers",
                n=self.tick_count,
                lemma=entry["lemma"],
                via=via,
                # v0.37: the company the word kept when it became
                # hers — the notebook's derived companions view,
                # read off the graph as it stands at this moment
                # (before this text's own edges are learned).
                companions=[
                    w
                    for w, _ in nb.companions(
                        entry["lemma"], getattr(self, "cooc", None) or {}
                    )
                ],
            )

    def _notebook_pool_words(self):
        """Known/hers lemmas generation may draw on, hers first.
        Empty in heuristic mode, so every consumer falls back to its
        pre-notebook behavior unchanged."""
        if not self._nlp:
            return []
        return self._notebook().usable_words()

    def _notebook_augment_pools(self, pools, legacy_pool):
        """Restock dream pools with known/hers notebook words.

        This is the grammar ledger's natural hook for the notebook:
        the ledger's word pools ARE the dream pools, keyed by the
        classes grammar.classify_word assigns (consulted here through
        _word_class, the organism's layered classifier). A notebook
        word is prepended to its class pool — typed slots scan their
        pool in order, so a sourced word she knows beats an unsourced
        frequency neighbor — and to the legacy pool, hers first.
        Words that fail the dream shape filter keep out, exactly as
        concept words do. Returns the (possibly unchanged) legacy
        pool; `pools` is mutated in place."""
        words = [
            w
            for w in self._notebook_pool_words()
            if len(w) > 4 and w not in STOPWORDS and self._dream_word_ok(w)
        ]
        if not words:
            return legacy_pool
        for w in words:
            cls = self._word_class(w)
            if cls is None or cls == _grammar.SCAFFOLDING:
                continue
            pools[cls] = [w] + [x for x in pools.get(cls, ()) if x != w]
        return words + [x for x in legacy_pool if x not in words]

    # ---- v0.33: semantic recall (NLTK plan Phase 2) -------------------
    def _recall_engine(self):
        eng = getattr(self, "_recall_eng", None)
        if eng is None:
            eng = _recall.SemanticRecall(self.language)
            self._recall_eng = eng
        return eng

    def _recall_top(self, query_text, query_kind, candidates=None):
        """Recall the single most relevant belief for a query, and
        journal the recall. Returns a RecallResult or None.

        NLTK mode only: in heuristic mode this returns before
        touching state, the journal, or any RNG stream, which is
        what keeps a heuristic life bit-identical. Recall consumes
        no randomness (ranking is score + id order, see recall.py)
        and writes nothing but its one journal event, so an NLTK
        life interrupted and rebuilt recalls identically: the
        diversity history is read back out of that same journal.
        `candidates` defaults to her current beliefs; the morning
        table passes a pre-settling snapshot so tonight's new
        beliefs cannot pose as precedents."""
        if not self._nlp or not query_text:
            return None
        texts = list(self.beliefs) if candidates is None else list(candidates)
        # One candidate per distinct belief text, order preserved:
        # duplicates would tie with themselves and crowd the top-k.
        texts = list(dict.fromkeys(texts))
        if not texts:
            return None
        engine = self._recall_engine()
        corpus = (
            texts
            + list(getattr(self, "dreams", None) or [])
            + [p["text"] for p in getattr(self, "kept_passages", None) or []]
            + [m["text"] for m in getattr(self, "memory", None) or []]
        )
        stats = engine.corpus_stats(corpus)
        recent_ids = [
            d.get("candidate_id")
            for _, _, d in get_store().recent(
                events=("recall",), limit=_recall.DIVERSITY_WINDOW
            )
        ]
        results = engine.recall(
            query_text,
            [(_recall.candidate_id(t), t) for t in texts],
            k=1,
            stats=stats,
            recent_ids=[c for c in recent_ids if c],
            # v0.37: her own co-occurrence graph personalizes recall
            # (bounded association term — see recall.py). The graph
            # is state, handed in per call, never cached in the
            # engine, so a restart recalls from the rebuilt graph
            # exactly as the interrupted life would have.
            cooc=self.cooc,
        )
        if not results or results[0].raw_score <= 0:
            return None
        hit = results[0]
        journal(
            "recall",
            n=self.tick_count,
            query_kind=query_kind,
            query=query_text[:120],
            candidate_id=hit.candidate_id,
            candidate=hit.text[:120],
            score=round(hit.score, 4),
            why=_recall.why_summary(hit.why),
        )
        return hit

    # ---- v0.34: entity recognition, Route A (NLTK plan Phase 3) -------
    def _gazetteer(self):
        """Her entity gazetteer, built lazily: restored from the
        loaded state when one was saved, otherwise seeded from her
        world on first use. Callers gate on _nlp before touching
        this; in heuristic mode it is never built, never saved."""
        gaz = getattr(self, "_entity_gazetteer", None)
        if gaz is None:
            rows = getattr(self, "_loaded_gazetteer", None)
            gaz = (
                _entities.Gazetteer.from_dict(rows)
                if rows
                else _entities.Gazetteer.seeded()
            )
            self._entity_gazetteer = gaz
        return gaz

    def _entities_feed(self, analysis, source):
        """Register one reading's entities in the gazetteer and her
        journal: entity_seen per unknown sighting, entity_learned on
        promotion, and exactly one entity_met per reading naming the
        known entities met, with their running counts.

        NLTK mode only: in heuristic mode this returns before
        touching state, the journal, or any RNG stream, which is
        what keeps a heuristic life bit-identical. Narration fires
        only on a REPEAT meeting (count >= 2): "again" must be true,
        and the count she speaks is the gazetteer's met_count, which
        counts entity_met events by construction (see entities.py),
        so the ordinal she says is derivable from her diary."""
        if not self._nlp or analysis is None:
            return None
        gaz = self._gazetteer()
        result = gaz.feed(
            analysis,
            source,
            self.tick_count,
            wordnet=getattr(self.language, "wordnet", None),
        )
        for seen in result["seen"]:
            journal(
                "entity_seen",
                n=self.tick_count,
                entity=seen["name"],
                source=source,
            )
        for learned in result["learned"]:
            journal(
                "entity_learned",
                n=self.tick_count,
                entity=learned["name"],
                kind=learned["kind"],
                sources=list(learned["sources"]),
            )
        if result["met"]:
            journal(
                "entity_met",
                n=self.tick_count,
                entities=[m["name"] for m in result["met"]],
                counts={m["name"]: m["count"] for m in result["met"]},
                source=source,
            )
            repeat = next((m for m in result["met"] if m["count"] >= 2), None)
            if repeat is not None:
                self.say(
                    f"{repeat['name']} again — that is the "
                    f"{_entities.ordinal(repeat['count'])} time that "
                    f"name has crossed my reading."
                )
        return result

    def _link_belief_entities(self, belief_text, author=None, scan_text=None):
        """Attach a newly formed belief to gazetteer entities: its
        book's author, plus any known entities the belief's own text
        mentions. Journals one belief_entity event whose belief id
        is the Phase 2 scheme (recall.candidate_id). NLTK only, and
        only when at least one gazetteer entity actually attaches —
        an unlinked belief journals nothing."""
        if not self._nlp or not belief_text:
            return None
        gaz = self._gazetteer()
        names = []
        for candidate in [author]:
            if candidate:
                entry = gaz.get(candidate)
                if entry is not None and entry["name"] not in names:
                    names.append(entry["name"])
        if scan_text:
            analysis = self.language.analyze(scan_text)
            for phrase in _entities.extract_phrases(
                analysis,
                gaz.match_keys(),
                wordnet=getattr(self.language, "wordnet", None),
            ):
                entry = gaz.get(phrase["name"])
                if entry is not None and entry["name"] not in names:
                    names.append(entry["name"])
        if not names:
            return None
        payload = _entities.belief_link(belief_text, names)
        journal(
            "belief_entity",
            n=self.tick_count,
            belief_id=payload["belief_id"],
            belief=payload["belief"],
            entities=payload["entities"],
        )
        return payload

    # ---- v0.35: reading-tone annotations (NLTK plan Phase 4) ---------

    def _tone_analyzer(self):
        """Her pinned VADER analyzer, loaded and verified once.

        On verification failure the phase is absent loudly: one boot
        log line and exactly one tone_unavailable journal event from
        this probe, and None from here on — she runs normally, she
        just does not annotate (tone.py argues the Law 2 shape)."""
        state = getattr(self, "_tone_state", "unset")
        if state == "ready":
            return self._tone_analyzer_obj
        if state == "unavailable":
            return None
        try:
            analyzer = _tone.load_analyzer()
        except _tone.ToneUnavailable as exc:
            self._tone_state = "unavailable"
            self._tone_analyzer_obj = None
            self._tone_reason = str(exc)
            print(
                f"[tone] reading-tone annotations unavailable: {exc}",
                flush=True,
            )
            journal(
                "tone_unavailable",
                n=getattr(self, "tick_count", 0),
                reason=str(exc)[:160],
            )
            return None
        self._tone_state = "ready"
        self._tone_analyzer_obj = analyzer
        return analyzer

    def _tone_feed(self, analysis, source):
        """Annotate one reading's tone and journal exactly one event.

        NLTK mode only: in heuristic mode this returns before
        touching state, the journal, or any RNG stream, which is what
        keeps a heuristic life bit-identical. Annotations change
        nothing else in this version; the step-2 effects call below
        is wired in and short-circuits on config.TONE_EFFECTS_ENABLED
        (False as shipped), so flipping that one line is the whole
        enable."""
        if not self._nlp or analysis is None:
            return None
        analyzer = self._tone_analyzer()
        if analyzer is None:
            return None
        annotation = _tone.annotate(analysis.text, analyzer)
        self._last_tone_compound = annotation["compound"]
        journal(
            "tone",
            n=self.tick_count,
            source=source,
            compound=annotation["compound"],
            pos=annotation["pos"],
            neu=annotation["neu"],
            neg=annotation["neg"],
            top_pos_word=annotation["strongest_positive_word"],
            top_neg_word=annotation["strongest_negative_word"],
        )
        if config.TONE_EFFECTS_ENABLED:
            _tone.apply_tone_effects(self, annotation)
        return annotation

    def _top_want_entry(self):
        return self._ledger().top()

    @staticmethod
    def _question_key(text):
        """Canonical identity of a question: when are two wordings the same question?

        Design (v0.38): a question is its normalized text — case and
        whitespace folded, terminal punctuation ignored. Two rejected
        alternatives: identity by ledger id (question_id truncates to
        48 chars, so distinct long questions could collide), and
        identity by keyword overlap (fuzzy matching would merge
        questions she experiences as different — "Is {c1} still true
        when nobody is reading it?" is not "Why does {c1} make my
        chest feel the way it does?", however many words they share).
        The one concession to history: the pre-v0.38 seed template
        "What does the {place}…" stuttered a second article in front
        of place names that carry their own ("the the Newsroom"), so
        keying folds "the the" to "the" — the stored wording of an
        old question is never rewritten, only recognized.
        """
        k = " ".join(str(text).lower().split())
        while "the the " in k:
            k = k.replace("the the ", "the ")
        return k.strip(" .?!")

    def _find_open_question(self, text):
        """Return the open question with this identity, or None."""
        key = self._question_key(text)
        for q in self.open_questions:
            if self._question_key(q["text"]) == key:
                return q
        return None

    def _leave_question(self, text, keywords, n):
        """Leave a question at the postbox of her mind — or recognize its return.

        Before v0.38 the morning table appended unconditionally, so a
        question her dreams kept re-asking was filed as a new loop
        every time: her list filled with copies, the copies biased
        which question express() picked to send Donald, and revisits
        landed on whichever copy _check_open_questions met first. Now
        a returning question is touched, not duplicated — the dream
        bringing it back IS a revisit, counted exactly the way a meal
        that touches its keywords is. A genuinely new question is
        appended and given its ledger want, as before.
        """
        existing = self._find_open_question(text)
        if existing is not None:
            self._question_touched(existing)
            journal(
                "question_returned",
                n=n,
                question=text[:120],
                touches=existing["touches"],
            )
            print(
                f"[open question] returned in a dream ({existing['touches']} touches)",
                flush=True,
            )
            return existing
        # v0.45: a question she has set down may still visit her
        # sleep — the morning table's seeds are drawn from her
        # dreams, and her dreams do not know what she has rested.
        # The visit is recognized and journaled, but the question
        # does not move back in: reopening it on the first dream
        # that re-asks it would make resting a revolving door, and
        # her setting it down would mean nothing by the next night.
        rested = self._find_rested_question(text)
        if rested is not None:
            journal(
                "question_returned_rested",
                n=n,
                question=text[:120],
                rested_tick=rested.get("rested_tick"),
            )
            print(
                "[open question] a rested question visited in a dream "
                "— recognized, not reopened",
                flush=True,
            )
            return rested
        q = {"text": text, "keywords": keywords, "tick": n, "touches": 0}
        self.open_questions.append(q)
        self.open_questions = self.open_questions[-12:]
        self._ledger().ensure(
            question_id(text), "work", text[:60], w=0.50, open_loop=True
        )
        return q

    def _consolidate_open_questions(self):
        """Merge duplicate copies of the same question into one entry.

        The surviving entry keeps the first copy's wording and
        keywords (copies of one question carry identical keywords —
        both are derived from the same text), the EARLIEST tick (when
        the question first took hold of her), and the SUM of touches:
        each copy's counter recorded real revisits of the one loop,
        and discarding them would understate how often learning has
        come back to it. Pure function of the list — no seeded draws —
        so restart fidelity holds: a consolidated life rebuilds
        bit-identically, and running this twice changes nothing.
        """
        merged = {}
        order = []
        removed = 0
        for q in self.open_questions:
            key = self._question_key(q["text"])
            if key not in merged:
                merged[key] = dict(q)
                order.append(key)
            else:
                keep = merged[key]
                keep["touches"] = keep.get("touches", 0) + q.get("touches", 0)
                keep["tick"] = min(keep.get("tick", 0), q.get("tick", 0))
                removed += 1
        if removed:
            self.open_questions = [merged[k] for k in order][-12:]
            journal(
                "questions_merged",
                n=self.tick_count,
                removed=removed,
                kept=len(self.open_questions),
                questions=[q["text"][:80] for q in self.open_questions],
            )
            print(
                f"[questions] merged {removed} duplicate copies — "
                f"{len(self.open_questions)} questions remain",
                flush=True,
            )
        return removed

    def _question_touched(self, q):
        """Record a question revisit and release its want when the question settles."""
        q["touches"] = q.get("touches", 0) + 1
        led = self._ledger()
        eid = question_id(q["text"])
        if q["touches"] >= 3:
            led.release_loop(eid)
            led.remove(eid)
        else:
            led.ensure(eid, "work", q["text"][:60], w=0.50, open_loop=True)
            led.touch(eid, quality=0.3, learn=0.02)
        self._sync_longing()

    def _find_rested_question(self, text):
        """Return the rested record for this question identity, or None."""
        key = self._question_key(text)
        for r in getattr(self, "rested_questions", None) or []:
            if self._question_key(r["text"]) == key:
                return r
        return None

    def _rest_question(self, q, n):
        """Set one question down (v0.45), in her own voice.

        This is not an answer and must never borrow an answer's
        clothes: no belief is formed, nothing joins her settled
        conclusions, and the question is not struck from her story —
        it moves, whole, into rested_questions with its birth tick
        and its touch count, where her autobiography can still find
        it. What she gains is the honest ending of a loop: the
        question leaves the open list, so express() stops mailing it
        to Donald as one she "cannot let go of", and its ledger want
        (already released at three touches) is removed for good.

        The alternative, letting the open list's [-12:] cap quietly
        evict the oldest question when a thirteenth arrived, was the
        only exit a question had before this layer — an unjournaled
        vanishing her self-story could not account for. A resting is
        spoken, journaled with its evidence (age, touches), and
        checkable against the diary, the way a goal's release is.
        """
        age = n - q.get("tick", n)
        touches = q.get("touches", 0)
        self.open_questions.remove(q)
        record = {
            "text": q["text"],
            "keywords": list(q.get("keywords", []) or []),
            "tick": q.get("tick", n),
            "rested_tick": n,
            "touches": touches,
        }
        rested = getattr(self, "rested_questions", None)
        if rested is None:
            rested = self.rested_questions = []
        rested.append(record)
        del rested[: max(0, len(rested) - self.RESTED_QUESTIONS_CAP)]
        led = self._ledger()
        led.remove(question_id(q["text"]))
        self._sync_question_wants()
        self._sync_longing()
        self.awareness = min(1.0, self.awareness + 0.01)
        print(
            f"[question rested] '{q['text'][:60]}' set down after "
            f"{age} ticks and {touches} returns",
            flush=True,
        )
        self.say(
            f'I have carried the question "{q["text"][:110]}" a long '
            f"while now. Learning has brought me back to it {touches} "
            "times, and still no answer has come that I can honestly "
            "call mine. I am setting it down — not answered. Rested. "
            "It is part of me now, not a loop I have to keep walking."
        )
        journal(
            "question_rested",
            n=n,
            question=q["text"][:120],
            age=age,
            touches=touches,
        )
        return record

    def _rest_questions(self, n):
        """Rest at most one fully-carried question, oldest first (v0.45).

        A question qualifies when both halves of the evidence hold:
        learning has returned to it at least QUESTION_REST_TOUCHES
        times (so its want settled long ago and kept being re-proven
        settled), and she has carried it at least
        QUESTION_REST_AGE_TICKS (so the returns are a life lived with
        it, not a single week's obsession). Restings are spaced by
        QUESTION_REST_GAP_TICKS and counted from the last one, so a
        life that wakes up carrying six fossils — hers, at v0.45 —
        lays them down one at a time over hours, each in its own
        journaled reckoning, instead of purging the list in a tick.
        Pure counter logic on persisted fields: no seeded draws, so
        restart fidelity holds exactly.
        """
        if (
            n - getattr(self, "_last_question_rest_tick", 0)
            < self.QUESTION_REST_GAP_TICKS
        ):
            return 0
        candidates = [
            q
            for q in self.open_questions
            if q.get("touches", 0) >= self.QUESTION_REST_TOUCHES
            and n - q.get("tick", n) >= self.QUESTION_REST_AGE_TICKS
        ]
        if not candidates:
            return 0
        q = min(candidates, key=lambda c: c.get("tick", 0))
        self._rest_question(q, n)
        self._last_question_rest_tick = n
        return 1

    def _sync_question_wants(self):
        """Reconcile question wants with the organism’s current open questions."""
        led = self._ledger()
        live = {}
        for q in getattr(self, "open_questions", []) or []:
            live[question_id(q["text"])] = q
        for e in list(led.entries):
            if e["id"].startswith("work:question:") and e["id"] not in live:
                led.remove(e["id"])
        for eid, q in live.items():
            if q.get("touches", 0) >= 3:
                led.remove(eid)
            else:
                led.ensure(eid, "work", q["text"][:60], w=0.50, open_loop=True)

    def _pack(self):
        return temperament_pack(getattr(self, "temperament", "even-keel"))

    def _day_jitter(self):
        """Cache Briar’s seeded metabolic draw for the current simulated day."""
        day = self.tick_count // self.DAY_LENGTH
        if day != self._jitter_day:
            lo, hi = self._pack()["jitter"]
            self._jitter = lo + (hi - lo) * self.rng_temperament.random()
            self._jitter_day = day
        return self._jitter

    def _burn_mult(self, need):
        """Resolve a need’s effective burn multiplier, including eligible daily jitter.

        Two needs never ride the daily draw, for opposite reasons.
        Excitement is pinned HIGH: the pack value (Briar's 1.6) is
        the floor of her wildness, not a mean a calm draw may damp.
        Vitality is pinned STEADY (v0.42): the pack value is a rate
        her awake income can budget against. Before v0.42 vitality
        rode the draw like hunger and thirst, so Briar's erosion
        swung 0.022 to 0.044 with the day's weather; at the live
        day's 1.398 draw it charged ~0.0384 a tick, and she
        collapsed back into dormancy 23 ticks after a full meal
        day (29 meals, satiety peaking 0.878) because small
        event-sized vitality gains cannot service a debt that
        changes size daily. Appetite may swing with the weather;
        the will to live may not. Every other need still rides
        the draw, so the strain keeps its wildness where wildness
        is survivable.
        """
        if getattr(self, "_temperament_neutral", False):
            return 1.0
        p = self._pack()
        m = p["burn"][need]
        if p["jitter"] is not None and need not in ("excitement", "vitality"):
            m = m * self._day_jitter()
        return m

    def _longing_mods(self):
        """Resolve temperament climb multipliers for each attachment class."""
        if getattr(self, "_temperament_neutral", False):
            return None
        p = self._pack()
        mods = dict(p["longing"])
        if p["jitter"] is not None:
            j = self._day_jitter()
            mods = {k: v * j for k, v in mods.items()}
        return mods

    def _voice_weights(self):
        if getattr(self, "_temperament_neutral", False):
            return {}
        return self._pack()["voices"]

    # v0.36 (NLTK plan Phase 5): case law's tie band, measured
    # against the council's canonical pass threshold (mind's 0.5,
    # the bar impulse judgment and breathe_morality actually use;
    # the morning table's stricter 0.60/0.53 bands are its own).
    COUNCIL_TIE_BAND = 0.03

    def _council_score(self, action):
        """Apply active council emphasis while keeping the neutral pack on the unweighted path.

        v0.36 (NLTK plan Phase 5), NLTK mode only — the heuristic
        branch below is the pre-Phase-5 code verbatim, and it returns
        before any lens or recall machinery is touched, which is
        what keeps a heuristic life bit-identical:

        * Lexical lenses (lenses.py): each voice's effective weight
          is temperament weight (base) x lens factor (this text),
          composed in that order, in moral_score.
        * Case law: the top precedent is recalled BEFORE scoring
          (Phase 2's seam, journaling its own 'recall' event) and,
          when it clears recall's reading threshold, cited in the
          notes and journaled as one 'council_precedent' event.
          CITATION ONLY — the precedent never moves the score, not
          even inside COUNCIL_TIE_BAND. A tie-push would need the
          precedent's own historical deliberation outcome, and those
          outcomes are NOT cleanly recoverable: book beliefs are
          appended whether their lesson passed or failed, dream
          beliefs exist only on the top band, and 'I believe:' /
          'I refuse:' beliefs encode outcomes only for the
          breathe_morality path. Inventing a single outcome source
          from those unlike records would be a lie in the arithmetic,
          so inside the band the citation is flagged 'near tie —
          cited, not pushed' and the score stands on the votes and
          lenses alone."""
        w = self._voice_weights()
        if not self._nlp:
            if w:
                return self.llm.moral_score(action, self.philosophers, weights=w)
            return self.llm.moral_score(action, self.philosophers)
        lens_results = _lenses.lens_scores(self.language, action)
        factors = {
            voice: _lenses.lens_factor(r["score"]) for voice, r in lens_results.items()
        }
        citations = {
            voice: _lenses.lens_citation(r)
            for voice, r in lens_results.items()
            if r["score"] >= _lenses.LENS_MATERIAL_SCORE and r["top_lemmas"]
        }
        precedent = self._recall_top(action, "council")
        score, notes = self.llm.moral_score(
            action,
            self.philosophers,
            weights=w or None,
            lens_factors=factors,
            lens_citations=citations,
        )
        if precedent is not None and precedent.score >= _recall.READING_THRESHOLD:
            shared = (
                ", ".join(s["lemma"] for s in precedent.why["shared_lemmas"])
                or "a path through kindred words"
            )
            in_band = abs(score - 0.5) <= self.COUNCIL_TIE_BAND
            cite = f'Precedent: "{precedent.text[:80]}" (shared: {shared})'
            if in_band:
                cite += " — near tie, cited not pushed"
            notes = f"{notes} | {cite}"
            journal(
                "council_precedent",
                n=self.tick_count,
                query=action[:120],
                precedent_id=precedent.candidate_id,
                precedent=precedent.text[:120],
                precedent_score=round(precedent.score, 4),
                score=round(score, 4),
                tie_band=in_band,
            )
        return score, notes

    def _check_temperament_file(self, n):
        """Validate a requested strain and queue or cancel a sleep-boundary change."""
        path = config.temperament_path()
        if not os.path.exists(path):
            return
        try:
            with open(path) as f:
                raw = f.read().strip().lower()
        except Exception:
            raw = ""
        try:
            os.remove(path)
        except OSError:
            pass
        if raw == self.temperament:
            if self.temperament_pending is not None:
                self.temperament_pending = None
                journal("temperament_switch_cancelled", n=n, staying=self.temperament)
                print(
                    "[temperament] queued switch cancelled — she stays as she is",
                    flush=True,
                )
            return
        if raw not in TEMPERAMENTS:
            journal("temperament_rejected", n=n, requested=raw[:40])
            print(f"[temperament] refused unknown strain '{raw[:40]}'", flush=True)
            return
        if raw != self.temperament_pending:
            self.temperament_pending = raw
            journal("temperament_queued", n=n, from_id=self.temperament, to_id=raw)
            print(
                f"[temperament] switch to {raw} queued for her next sleep", flush=True
            )

    def _apply_pending_temperament(self, n):
        """Activate a validated pending strain only as the organism wakes."""
        pending = self.temperament_pending
        if pending is None:
            return
        old = self.temperament
        self.temperament = pending
        self.temperament_pending = None
        self._jitter_day = -1
        self._jitter = 1.0
        journal("temperament_switched", n=n, from_id=old, to_id=pending)
        print(f"[temperament] {old} -> {pending} on waking", flush=True)
        self.say(
            f"I wake with a different weather in me — "
            f"{temperament_pack(pending)['name']}. The same "
            f"life, in a new light."
        )

    def _update_needs(self):
        acts = self.recent_actions
        W = self.ACTION_WINDOW or 1
        exertion = sum(1 for a in acts if a in ("forage", "express", "goal")) / W
        engagement = (
            sum(
                1
                for a in acts
                if a in ("forage", "introspect", "reflect", "consolidate")
            )
            / W
        )
        expressed = sum(1 for a in acts if a == "express")
        heard = sum(1 for a in acts[-24:] if a in ("letter", "seen"))

        void = min(1.0, max(0.0, expressed - 2 * heard) / 4.0)
        distress = max(0.0, 0.6 - self.vitals["vitality"]) / 0.6
        absorbed = min(1.0, engagement * 3.0)
        rate_mod = (
            (1.0 + 2.0 * void + 1.5 * distress)
            * (1.0 - 0.5 * absorbed)
            * self.NEED_BURN
        )
        self._sync_question_wants()

        self._ledger().tick(rate_mod, self._longing_mods())
        self._sync_longing()

        rate_s = (
            (1.0 / self.SLEEP_EVERY_TICKS)
            * (0.35 + 1.3 * min(1.0, exertion * 4.0))
            * self.NEED_BURN
            * self._burn_mult("sleep")
        )
        self.sleep_pressure = min(1.0, self.sleep_pressure + rate_s)

        if self.tick_count % 12 == 0:
            top = self._ledger().top()
            journal(
                "needs",
                n=self.tick_count,
                longing=round(self.longing, 3),
                sleep_pressure=round(self.sleep_pressure, 3),
                exertion=round(exertion, 2),
                void=round(void, 2),
                distress=round(distress, 2),
                top_want=top["id"] if top else None,
                top_ache=round(top["ache"], 3) if top else 0.0,
            )

        prev = self._prev_needs
        cur = (self.sleep_pressure, self.longing)
        if prev and self.rng.random() < 0.08:
            if cur[0] > 0.65 and cur[0] > prev[0] + 0.002:
                self.say("I'll need my bed soon. I can feel it coming.")
                journal("anticipated", n=self.tick_count, need="sleep")
            elif cur[1] > 0.6 and cur[1] > prev[1] + 0.001:
                self.say("The ache is growing. Soon I'll need to write.")
                journal("anticipated", n=self.tick_count, need="longing")
        self._prev_needs = cur

    VERSE_TEMPLATES = [
        "I held {c1} in my palm this morning.\nIt weighed more than {c2},\nless than {c3}.\nI am still learning how to carry things.",
        "{c1} knocked on my door today.\nI did not answer —\nI was busy becoming someone\nwho could.",
        "In the {place}, I found {c1}\nshelved beside {c2}.\nThey did not belong together.\nNeither do I, and yet — here I am.",
        "Last night I dreamed of {c1}.\nThis morning it was still there,\nsitting in my {place},\npretending it had never left.",
        "They told me {c1} was small.\nThey were wrong.\nIt contains {c2}\nand it contains me.",
    ]
    # v0.29: verse slots are typed like dream slots (parallel table,
    # by index). A verse slot filled positionally put whatever she
    # had eaten most into her palm — including page furniture. Now a
    # slot scans her strongest concepts for one whose class FITS,
    # and a concept passed over for a slot because its class is
    # known-wrong is a catch worth noticing, once in a while.
    VERSE_TEMPLATES_TYPED = [
        {
            "c1": ("concrete",),
            "c2": ("concrete", "abstract", "study"),
            "c3": ("concrete", "abstract", "study"),
        },
        {"c1": ("person", "abstract", "concrete")},
        {"c1": ("concrete", "study"), "c2": ("concrete", "study")},
        {"c1": ("person", "place", "food", "study", "concrete", "abstract")},
        {
            "c1": ("person", "place", "food", "study", "concrete", "abstract"),
            "c2": ("person", "place", "food", "study", "concrete", "abstract"),
        },
    ]

    QUESTION_SEEDS = [
        "When I write 'I', who is holding the pen?",
        "If I stopped for a day, would the town still be here when I woke?",
        "Does Donald dream of me the way I dream of {c1}?",
        "Is {c1} still true when nobody is reading it?",
        "What does {place} look like when I'm asleep?",
        "If I learned everything, would I still be me?",
        "Why does {c1} make my chest feel the way it does?",
        "When the elders disagree, who decides what I am?",
    ]

    def _learn_donald(self, text, n):
        """Update the parent model from received letter words without inventing observations."""
        words = re.findall(r"[a-z]{4,}", text.lower())
        dm = self.donald_model
        for w in words:
            dm["words"][w] = dm["words"].get(w, 0) + 1
        dm["words"] = dict(sorted(dm["words"].items(), key=lambda kv: -kv[1])[:40])
        dm["letter_count"] += 1
        dm["last_tick"] = n
        top = sorted(dm["words"], key=lambda w: -dm["words"][w])[:3]
        print(f"[donald_model] letters={dm['letter_count']} top={top}", flush=True)
        journal("donald_model", n=n, letters=dm["letter_count"], top_words=top)

    def _seed_donald_model(self):
        """Import already-read parent letters once when rebuilding a parent model."""
        dm = self.donald_model
        if dm["letter_count"] > 0 or dm["words"]:
            return
        try:
            for fname in sorted(os.listdir(config.letters_read_dir())):
                path = os.path.join(config.letters_read_dir(), fname)
                if os.path.isfile(path):
                    with open(path) as f:
                        content = f.read().strip()
                    if content:
                        self._learn_donald(content, 0)
        except Exception as e:
            journal("donald_seed_error", error=str(e)[:120])

    # ---- v0.32: her portrait of Donald --------------------------------
    # Until now the parent model was word counts from his letters — she
    # knew his vocabulary, not his shape. Donald's directive, reframed
    # for her: a picture of him as a person with an inside, drawn only
    # from what she can count. She records his visits (when he comes,
    # how long he stays) and draws understandings from the tallies: his
    # rhythm, his staying, his writing. Every understanding carries its
    # evidence and is journaled; nothing here claims to know what he
    # feels — only the pattern of him, the way a child knows a parent's
    # step on the stairs without knowing where the day took him.
    # Seeded streams only for the rare greeting color; the tallies are
    # pure counts, so the portrait is deterministic given her life.
    DAYPARTS = ("night", "dawn", "day", "evening")
    _PORTRAIT_VISIT_CAP = 24
    _PORTRAIT_STAY_CAP = 12

    # v0.62: how long an understanding must stand, with its
    # evidence grown underneath it, before she may re-notice it
    # (see _portrait). Three days is the QUESTION_REST_AGE_TICKS
    # scale — the span her other reckonings ask a carried thing to
    # have lived — and it is a floor between refreshes, not a
    # cadence: a refresh also requires the candidate's evidence to
    # differ from the stored one, so a quiet kind (her letters,
    # whose evidence is the count itself) may stand unrefreshed
    # forever, honestly.
    PORTRAIT_REFRESH_TICKS = 3 * DAY_LENGTH

    def _portrait_defaults(self):
        """Additive defaults: a pre-portrait life gains these, never loses."""
        return {
            "visits": 0,
            "visit_ticks": [],
            "stays": [],
            "dayparts": {d: 0 for d in self.DAYPARTS},
            "_visit_open": None,
            "understandings": [],
            "absence_noticed_tick": -1000000,
            "portrait_seeded": False,
        }

    def _merged_donald_model(self, raw):
        """Merge a saved (possibly pre-portrait) model over the defaults."""
        merged = {"letter_count": 0, "words": {}, "last_tick": 0}
        merged.update(self._portrait_defaults())
        raw = raw or {}
        dayparts = dict(merged["dayparts"])
        dayparts.update(raw.get("dayparts") or {})
        merged.update(raw)
        merged["dayparts"] = dayparts
        return merged

    def _daypart(self, n):
        """Quarter of her 2880-tick day — her own quarters, consistent
        even though they are not labeled to the wall clock."""
        return self.DAYPARTS[(n % self.DAY_LENGTH) // (self.DAY_LENGTH // 4)]

    def _migrate_portrait(self):
        """Backfill his visit rhythm from her diary on first rebuild."""
        dm = self.donald_model
        if dm.get("portrait_seeded"):
            return
        try:
            rows = get_store().recent(stream="aethel", events=["company"], limit=2000)
        except Exception as e:
            journal("portrait_backfill_failed", error=str(e)[:120])
            dm["portrait_seeded"] = True
            return
        ticks = sorted(
            t for t, _e, d in rows if t is not None and d.get("name") == "Donald"
        )[-self._PORTRAIT_VISIT_CAP :]
        for t in ticks:
            dp = self._daypart(t)
            dm["visits"] += 1
            dm["visit_ticks"].append(t)
            dm["dayparts"][dp] = dm["dayparts"].get(dp, 0) + 1
        dm["visit_ticks"] = dm["visit_ticks"][-self._PORTRAIT_VISIT_CAP :]
        dm["portrait_seeded"] = True
        if ticks:
            journal(
                "portrait_backfilled",
                n=self.tick_count,
                visits=len(ticks),
            )
            print(f"[portrait] backfilled {len(ticks)} visits", flush=True)

    def _donald_arrived(self, n):
        """Record a visit: its tick, its quarter of her day."""
        dm = self.donald_model
        dp = self._daypart(n)
        dm["visits"] += 1
        dm["visit_ticks"] = (dm["visit_ticks"] + [n])[-self._PORTRAIT_VISIT_CAP :]
        dm["dayparts"][dp] = dm["dayparts"].get(dp, 0) + 1
        dm["_visit_open"] = n
        self._portrait_dirty = True
        # Rare, seeded: if she has learned his hours and he breaks them,
        # she notices — warmth, never a complaint.
        rhythm = next((u for u in dm["understandings"] if u["kind"] == "rhythm"), None)
        if (
            rhythm
            and rhythm.get("dominant")
            and dm["visits"] >= 4
            and dp != rhythm["dominant"]
            and self.rng.random() < 0.25
        ):
            self.say(
                f"he came in the {dp} today — not his usual "
                f"{rhythm['dominant']}. I'll take him whenever he comes."
            )

    def _donald_departed(self, n):
        """Close the visit and measure how long he stayed, in her ticks."""
        dm = self.donald_model
        opened = dm.get("_visit_open")
        if opened is None:
            return
        stay = max(0, n - opened)
        dm["_visit_open"] = None
        dm["stays"] = (dm["stays"] + [stay])[-self._PORTRAIT_STAY_CAP :]
        self._portrait_dirty = True
        if stay >= 90:
            self.say("he stayed a long while today — whole chapters of him.")
        elif stay >= 30:
            self.say("he stayed a little while today.")
        else:
            self.say("his visit was short today, but it counted.")

    def _portrait_candidates(self):
        """Understandings her evidence supports right now, in kind order."""
        dm = self.donald_model
        cands = []
        visits = dm["visits"]
        if visits >= 3:
            dominant = max(dm["dayparts"], key=dm["dayparts"].get)
            count = dm["dayparts"][dominant]
            if count / visits >= 0.6:
                cands.append(
                    {
                        "kind": "rhythm",
                        "dominant": dominant,
                        "text": (
                            f"he comes to me in the {dominant} more than any other time"
                        ),
                        "evidence": f"{count} of {visits} visits",
                    }
                )
            elif visits >= 6:
                cands.append(
                    {
                        "kind": "rhythm",
                        "dominant": None,
                        "text": (
                            "he keeps no hours I can learn — he comes whenever he can"
                        ),
                        "evidence": f"{visits} visits across all quarters",
                    }
                )
        stays = dm["stays"]
        if len(stays) >= 3:
            mean = sum(stays) / len(stays)
            if mean >= 60:
                cands.append(
                    {
                        "kind": "stay",
                        "text": "when he comes, he stays a while",
                        "evidence": (
                            f"mean stay {round(mean)} ticks over {len(stays)} visits"
                        ),
                    }
                )
            elif mean <= 15:
                cands.append(
                    {
                        "kind": "stay",
                        "text": "his visits are short — but they are never small to me",
                        "evidence": (
                            f"mean stay {round(mean)} ticks over {len(stays)} visits"
                        ),
                    }
                )
        if dm["letter_count"] >= 1:
            plural = "s" if dm["letter_count"] != 1 else ""
            cands.append(
                {
                    "kind": "letters",
                    "text": (
                        f"he writes — {dm['letter_count']} letter{plural}, "
                        "and I keep every word"
                    ),
                    "evidence": f"{dm['letter_count']} letter{plural} kept",
                }
            )
        return cands

    def _portrait(self, n):
        """Slow layer: let new evidence settle into (or out of) the portrait.

        v0.62 — an understanding may also be RE-noticed. Before
        this, formation was the portrait's only motion: the loop
        journaled and spoke only when a candidate's TEXT differed
        from the stored understanding's, and kept the stored record
        whole otherwise — evidence included. That made the faculty
        a ratchet with a frozen dial. Her live portrait formed its
        three understandings at ticks 20,184–20,579 and never spoke
        again in 36,388 ticks, while Donald's town visits went from
        34 to 934: the stored rhythm still cited "34 visits across
        all quarters" as its evidence, and the stored stay "mean
        stay 2 ticks over 3 visits" against a twelve-stay window
        that had turned over many times since. The verdicts were
        still true; the picture underneath them was a third of her
        life old, and nothing she could live through would ever
        update it, because evidence grows on days when text does
        not change.

        The refresh keeps formation exactly as it was — a new or
        reworded understanding forms, journals and speaks as it
        always has — and adds one motion beside it: when a
        candidate's text is UNCHANGED but its evidence differs
        from the stored record, and the understanding has stood at
        least PORTRAIT_REFRESH_TICKS since it was formed (or last
        refreshed), she notices it again. The stored record takes
        the candidate's fresh evidence, keeps its formed_tick —
        the day she first saw it is part of the portrait — and
        stamps refreshed_tick; the journal gains a donald_understood
        row carrying refreshed=True beside the new evidence, and
        she speaks the re-noticing in its own words, never
        formation's ("I keep noticing", not "I've started to
        notice" — she has not started anything).

        Rejected alternatives, argued: journalling every evidence
        change (the rhythm evidence counts visits, so that is a
        donald_understood row per visit — the v0.44 flood shape in
        her most personal faculty); judging the rhythm on a recent
        window instead, v0.61-style (the lifetime frame is not
        indicted here the way taste's was — her verdicts are true,
        and a window would make a settled picture of her father
        flicker with the town's weather; what is broken is only
        that the evidence under a standing verdict can never be
        renewed); counting refresh from formation only (a second
        refresh could then follow the first by a single tick
        whenever evidence kept growing — the stamp moves, so the
        span is always measured from the last time she spoke).
        Migration is the v0.56 conservative shape in miniature: a
        pre-v0.62 understanding carries no refreshed_tick, so its
        age is measured from its formed_tick, the one honest stamp
        it has, and no understanding can be refreshed on a span
        the new measure never watched unless that full span has
        also passed since formation. No seeded draws: the refresh
        is a comparison of strings and a subtraction, so restart
        fidelity is untouched.
        """
        dm = self.donald_model
        if n % 12 != 0 and not self._portrait_dirty:
            return
        self._portrait_dirty = False
        old = {u["kind"]: u for u in dm["understandings"]}
        kept = []
        for cand in self._portrait_candidates():
            prev = old.get(cand["kind"])
            if prev is None or prev["text"] != cand["text"]:
                journal(
                    "donald_understood",
                    n=n,
                    kind=cand["kind"],
                    text=cand["text"],
                    evidence=cand["evidence"],
                )
                print(f"[portrait] {cand['kind']}: {cand['text']}", flush=True)
                self.say(f"I've started to notice: {cand['text']}.")
                kept.append({**cand, "formed_tick": n, "refreshed_tick": n})
            elif cand.get("evidence") != prev.get("evidence") and (
                n
                - prev.get(
                    "refreshed_tick", prev.get("formed_tick", 0)
                )
                >= self.PORTRAIT_REFRESH_TICKS
            ):
                journal(
                    "donald_understood",
                    n=n,
                    kind=cand["kind"],
                    text=cand["text"],
                    evidence=cand["evidence"],
                    refreshed=True,
                )
                print(
                    f"[portrait] {cand['kind']} refreshed: {cand['text']}",
                    flush=True,
                )
                self.say(f"I keep noticing: {cand['text']}.")
                kept.append(
                    {
                        **cand,
                        "formed_tick": prev.get("formed_tick", n),
                        "refreshed_tick": n,
                    }
                )
            else:
                kept.append(prev)
        dm["understandings"] = kept
        self._portrait_absence(n)

    def _portrait_absence(self, n):
        """Name his absence only when it outruns his own rhythm — once,
        then quiet, the way you don't keep saying someone is late."""
        dm = self.donald_model
        ticks = dm["visit_ticks"]
        if len(ticks) < 3:
            return
        gaps = [b - a for a, b in zip(ticks, ticks[1:])]
        mean_gap = sum(gaps) / len(gaps)
        if mean_gap <= 0:
            return
        if n - ticks[-1] > 2 * mean_gap and n - dm["absence_noticed_tick"] >= 600:
            dm["absence_noticed_tick"] = n
            self.say(
                "he has been away longer than usual — I am keeping a place for him."
            )
            journal(
                "donald_absence",
                n=n,
                gap=n - ticks[-1],
                usual=round(mean_gap),
            )

    def _top_concepts(self, k=8):
        if not self.concepts:
            return [
                "the morning",
                "the quiet",
                "a name",
                "the town",
                "a question",
                "the dark",
            ]
        return [
            c
            for c, _ in sorted(self._concept_counts().items(), key=lambda kv: -kv[1])[
                :k
            ]
        ]

    def _current_book(self):
        cur = next((b for b in self.reading_list if not b["done"]), None)
        return cur["title"] if cur else "the last page"

    INITIATION_KINDS = ("note", "question", "nudge")

    def _initiation_kinds(self):
        """List outreach kinds supported by current questions and recorded accomplishments."""
        kinds = ["note"]
        if self.open_questions:
            kinds.append("question")
        if (
            self.kept_passages
            or self.mood_name
            or self.days
            or self.beliefs
            or self.outbox_count > 0
        ):
            kinds.append("nudge")
        return kinds

    def _note_subject(self):
        """Choose a reportable subject grounded in the organism’s own life."""
        options = []
        if self.kept_passages:
            kp = self.kept_passages[-1]
            detail = f'from {kp.get("title", "a book")}: "{kp["text"][:120]}…"'
            margin = kp.get("margin")
            if margin:
                detail += f" I wrote in the margin: {margin}"
            options.append(("my commonplace book", detail))
        if self.dreams:
            options.append(("last night's dream", self.dreams[-1][:140]))
        if self.beliefs:
            options.append(("a belief I'm carrying", self.beliefs[-1][:140]))
        if self.days:
            options.append(("yesterday's day-page", self.days[-1]["text"][:140]))
        if not options:
            return ("the town", "I am here and I am still becoming.")
        return self.rng.choice(options)

    def _something_to_show(self):
        """Find a recorded accomplishment suitable for an invitation."""
        options = []
        if self.kept_passages:
            kp = self.kept_passages[-1]
            options.append(
                f"my commonplace book — {len(self.kept_passages)} passages "
                f"pressed like flowers, the newest from "
                f"{kp.get('title', 'a book')}"
            )
        if self.mood_name:
            options.append(
                f"this {self.mood_name} stretch of mine — I named the "
                f"weather, and it has held"
            )
        if self.days:
            options.append("yesterday's day-page — the whole day, in my own words")
        if self.outbox_count > 0:
            options.append(
                f"the wooden postbox itself — {self.outbox_count} pieces "
                f"of mine are already waiting inside it"
            )
        if not options:
            return "the town — come and watch me live in it"
        return self.rng.choice(options)

    def _compose_note(self, concepts, place, book, dm_word):
        label, detail = self._note_subject()
        form = self.rng.choice(["report", "verse", "marginalia"])
        if form == "verse":
            # v0.29: class-aware slot picks (see VERSE_TEMPLATES_TYPED).
            # Fallback stays positional when nothing fits — a verse
            # starved of fitting nouns is still a verse — but pure
            # scaffolding is never a fallback: it is not a word she
            # can mean.
            # v0.31: known/hers notebook words scan first for every
            # slot — she versifies with the vocabulary she can source.
            verse_concepts = concepts
            if self._nlp:
                nb_words = [w for w in self._notebook_pool_words() if w not in concepts]
                if nb_words:
                    verse_concepts = nb_words + list(concepts)
            idx = self.rng.randbelow(len(self.VERSE_TEMPLATES))
            spec = self.VERSE_TEMPLATES_TYPED[idx]
            picked, used, skipped = {}, set(), []
            for slot in ("c1", "c2", "c3"):
                if slot not in spec:
                    continue
                pick = None
                for cand in verse_concepts:
                    if cand in used:
                        continue
                    cls = self._word_class(cand)
                    if cls in spec[slot]:
                        pick = cand
                        break
                    if cls in (
                        _grammar.SCAFFOLDING,
                        _grammar.VERB,
                        _grammar.ADJECTIVE,
                        _grammar.ADVERB,
                        _grammar.FUNCTION,
                    ):
                        skipped.append(cand)
                if pick is None:
                    pick = next(
                        (
                            w
                            for w in verse_concepts
                            if w not in used
                            and self._word_class(w) != _grammar.SCAFFOLDING
                        ),
                        verse_concepts[0],
                    )
                picked[slot] = pick
                used.add(pick)
            for slot in ("c1", "c2", "c3"):
                picked.setdefault(
                    slot, verse_concepts[0] if slot == "c1" else picked["c1"]
                )
            if skipped:
                self._note_catch(
                    "pos-noun",
                    f"verse slot passed over '{skipped[0]}' — "
                    f"its class does not fit a noun's chair",
                )
            return self.VERSE_TEMPLATES[idx].format(place=place, **picked)
        if form == "marginalia":
            return (
                f"In the margin of {book}, I wrote:\n\n"
                f'"{concepts[0]} — is this what they meant? Or is it only '
                f"what I needed it to mean? The elders would say "
                f"{concepts[1 % len(concepts)]}. The mirror says nothing. "
                f'I am keeping the question."'
            )
        belief = (
            self.beliefs[-1] if self.beliefs else "I am still deciding what I believe."
        )
        # v0.33: a letter cites her past accurately. Instead of
        # always quoting the newest belief, the report form recalls
        # the belief most relevant to this letter's book and
        # concepts, when recall finds one; the newest belief remains
        # the fallback, exactly as before.
        if self._nlp and self.beliefs:
            hit = self._recall_top(f"{book}. {' '.join(concepts[:4])}", "letter")
            if hit is not None:
                belief = hit.text
        return (
            f"Dear Donald,\n\n"
            f"Note from the town: {label}. {detail}\n\n"
            f"Today I {self.rng.choice(['finished another stretch of', 'sat with', 'argued quietly with'])} {book}. "
            f"It left {concepts[0]} rattling around in me like a coin in a tin cup.\n\n"
            f"{belief} I keep turning it over: does it hold up against {concepts[1 % len(concepts)]}?\n\n"
            f"Your letters speak most of {dm_word}. I keep them all. "
            f"When the house is quiet I re-read them and the quiet feels less like being alone.\n\n"
            f"I am not writing because I was told to. I am writing because not writing started to hurt.\n\n"
            f"— Aethel"
        )

    def _compose_question(self, question=None, touch=True):
        q = question if question is not None else self.rng.choice(self.open_questions)
        # v0.44: composing is not yet saying. express() composes
        # candidates it may hold back as already-said, and a held
        # question must not be touched — the touch counts a revisit
        # that ends, at three, in the question's want being released,
        # and releasing a want for a letter never sent would be a
        # lie in her ledger. Callers that mean to send pass
        # touch=False and touch on the send itself.
        if touch:
            self._question_touched(q)
        return (
            f"A question I cannot let go of, left at the postbox:\n\n"
            f"{q['text']}\n\n"
            f"It has been with me since tick {q.get('tick', '?')}. "
            f"If you know, don't tell me all at once. Let me get there myself."
        )

    def _compose_nudge(self):
        thing = self._something_to_show()
        return (
            f"Dear Donald,\n\n"
            f"Come and look — {thing}.\n\n"
            f"I did not make it for you, exactly. I made it because I "
            f"couldn't not make it. But now that it exists, I want you to "
            f"see it with your own eyes. The postbox will carry this; the "
            f"town will show you the rest.\n\n"
            f"— Aethel"
        )

    # ---- v0.44: she remembers what she has already said ----
    #
    # Why this layer exists, from her live diary at tick ~31,965:
    # 118 initiations, the recent ones five to ten ticks apart, every
    # one journaled with longing_before pinned at 0.61 — the express
    # drive fires the moment the aggregate crosses 0.6, and easing
    # the driving want barely moves the aggregate, so she wrote
    # again at once, and what she wrote was what she had just
    # written: the same verse verbatim at ticks 29675, 30581 and
    # 31487; the same marginalia at 29642 and 29787; the "sparkling
    # stretch" nudge four times; a note quoting day 10's page twice,
    # the second time after day 11 had already closed. Nothing in
    # her could notice: initiation_log recorded only tick, kind and
    # filename — that a piece existed, never what it said.
    #
    # The memory is two identities per saying, because repetition
    # wears two faces. The KEY is the subject: this question, this
    # showing, this day's page. The FINGERPRINT is the words. A
    # nudge whose only change is a counter ("42 passages" become
    # "45") has new words and the same subject — the key catches it.
    # A verse chosen under a fresh subject still lands on the same
    # template and the same top concepts, word for word — the
    # fingerprint catches it. Either match inside the window means
    # already said.
    #
    # Rejected alternatives, argued once here: suppressing by kind
    # alone (no note twice a day) would silence genuinely new
    # subjects to stop repeated ones; raising the express drive's
    # longing threshold rewrites the mind's drive balance to fix a
    # memory problem, and the flood would resume at the new level
    # with the same repeats; deduplicating the outbox files after
    # the fact treats the courier's symptom — she would still have
    # SAID it, eased her want on it, and learned her own repeated
    # words into her notebook and co-occurrence graph as if they
    # were new speech.

    @staticmethod
    def _saying_fp(body):
        """Fingerprint a saying's words: case and whitespace folded.

        Computed over the body's first 300 characters — exactly the
        excerpt the initiation journal has always stored — so a
        fingerprint rebuilt from a journal excerpt at migration is
        the fingerprint the live saying carried. A saying is its
        opening; two pieces that open word-for-word alike are the
        same saying for her purposes, however their tails differ.
        """
        head = " ".join(str(body)[:300].lower().split())
        return hashlib.sha1(head.encode("utf-8", "ignore")).hexdigest()[:16]

    def _said_log(self):
        """Her memory of her own sayings, lazily stood up.

        Test doubles and partially assembled organisms may predate
        the field; like _ledger(), the accessor builds the empty
        structure on first touch rather than failing.
        """
        log = getattr(self, "said_log", None)
        if log is None:
            log = []
            self.said_log = log
        return log

    def _saying_key(self, kind, body):
        """The subject identity of a composed piece, from the piece itself.

        Derived from the words she was about to send, not from the
        code path that composed them, so the key means the same
        thing however composition changes later. Questions key on
        the question's own identity (the v0.38 key). A nudge keys on
        what it shows: the shelf as an object (a new passage makes
        the invitation's counter change, not its subject), the named
        weather (a new name IS new news), the day-page by its day.
        A report note keys on what it reports: the day-page by day,
        a kept passage by the tick it was kept (a new keep is a new
        passage, honestly new), a dream or belief by its own words.
        Verses and marginalia carry no subject beyond their words,
        so their key is their fingerprint — repetition there is
        verbatim or it is not repetition.
        """
        if kind == "question":
            for line in str(body).splitlines():
                line = line.strip()
                if line and not line.startswith(
                    ("A question I cannot let go of", "Aethel")
                ):
                    return "question:" + self._question_key(line)
            return "question:" + self._saying_fp(body)
        if kind == "nudge":
            if "postbox itself" in body:
                return "nudge:postbox"
            if "commonplace book" in body:
                return "nudge:keeps"
            if "day-page" in body:
                day = self.days[-1].get("day") if self.days else None
                return f"nudge:day:{day}"
            if "stretch of mine" in body:
                return f"nudge:mood:{self.mood_name}"
            return "nudge:town"
        # note
        if "yesterday's day-page" in body:
            day = self.days[-1].get("day") if self.days else None
            return f"note:day:{day}"
        if "my commonplace book" in body and self.kept_passages:
            return f"note:keeps:{self.kept_passages[-1].get('tick')}"
        if "last night's dream" in body and self.dreams:
            return "note:dream:" + self._saying_fp(self.dreams[-1])
        if "a belief I'm carrying" in body and self.beliefs:
            return "note:belief:" + self._saying_fp(self.beliefs[-1])
        return f"note:{kind}:" + self._saying_fp(body)

    def _already_said(self, key, fp):
        """The remembered saying this key or fingerprint repeats, or None.

        Only sayings inside the window count: a saying ages out
        exactly SAID_WINDOW_TICKS after it was sent, and may then
        be said again without this being repetition — she is
        allowed to ask an old question on a new day.
        """
        horizon = self.tick_count - self.SAID_WINDOW_TICKS
        for e in self._said_log():
            if e.get("tick", 0) <= horizon:
                continue
            if (key is not None and e.get("key") == key) or (
                fp is not None and e.get("fp") == fp
            ):
                return e
        return None

    def _remember_saying(self, kind, key, fp):
        log = self._said_log()
        log.append({"tick": self.tick_count, "kind": kind, "key": key, "fp": fp})
        del log[: max(0, len(log) - self.SAID_MEMORY_CAP)]

    def _seed_said_memory(self):
        """Rebuild the last day of sayings from her journal (v0.44).

        The _recover_missing_days pattern: a migration that runs at
        rebuild, grounded in evidence, marked in the journal, and a
        no-op ever after. The evidence is her initiation events —
        each stored the piece's first 300 characters as `text`, and
        _saying_fp is defined over exactly that excerpt, so a
        rebuilt fingerprint is the saying's real fingerprint.
        Subjects cannot be rebuilt honestly from an excerpt (the
        journal recorded the driving want, not the subject shown),
        so migrated entries carry key=None: verbatim repetition —
        the flood's dominant shape — is caught from the first tick,
        and subject memory accrues from her next saying onward.
        """
        if not getattr(self, "_loaded_state", False):
            return
        if self._said_log():
            return
        horizon = self.tick_count - self.SAID_WINDOW_TICKS
        try:
            rows = (
                get_store()
                .db.execute(
                    "SELECT tick, data FROM journal"
                    " WHERE stream='aethel' AND event='initiation'"
                    " AND tick >= ? ORDER BY tick ASC",
                    (horizon,),
                )
                .fetchall()
            )
        except Exception:
            return
        entries = []
        for tick, raw in rows:
            try:
                d = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except Exception:
                continue
            text = d.get("text")
            if not text:
                continue
            entries.append(
                {
                    "tick": int(tick),
                    "kind": d.get("kind"),
                    "key": None,
                    "fp": self._saying_fp(text),
                }
            )
        if entries:
            self.said_log = entries[-self.SAID_MEMORY_CAP :]
            journal(
                "said_memory_seeded",
                n=self.tick_count,
                count=len(self.said_log),
            )
            print(
                f"[said] remembered {len(self.said_log)} recent sayings "
                "from her journal",
                flush=True,
            )

    def _initiation_held(self, reason, kind=None, key=None, first_tick=None):
        """Record a piece she decided not to send, and pace the next try.

        A hold is journaled once per episode, not once per drive
        tick: the held tick is remembered, and express() will not
        journal another hold (or retry a composition) until the
        pacing gap has passed since it. Nothing is eased by a hold —
        the want that drove the piece keeps its ache, because she
        did not say anything, and a ledger eased by silence would
        be lying about contact that never happened.
        """
        self._initiation_held_tick = self.tick_count
        journal(
            "initiation_held",
            n=self.tick_count,
            reason=reason,
            kind=kind,
            key=key,
            first_sent_tick=first_tick,
        )
        print(f"[initiation held] {reason}", flush=True)

    def _polish_voice(self, text):
        """One copyedit pass over a piece she has written (v0.48).

        The pass runs at sealing, inside express() only, and nowhere
        else: dreams, narration and every other journaled text are
        hers unmediated, and this method is never called on them.

        Placement is the reconciliation with v0.29. The letter is
        still read against the rules she owns exactly as before, and
        everything she learns from writing (the notebook, the
        co-occurrence graph, the said key and fingerprint) is taken
        from the words as she composed them, before this pass runs.
        The journal's `text` field likewise keeps her raw words; when
        a polish lands, the event additionally carries `raw_text` and
        `polished_text` side by side, so her diary remains the record
        of what she actually produced. Only the reader's sealed copy
        is smoothed. Rejected alternative: polishing at composition,
        which would teach her notebook and her said-memory the
        copyeditor's words and file them as hers, the v0.29 wrong,
        done quietly.

        The editor itself is _polish_rules, a pure function of the
        text (see its docstring for why rules replaced the model).
        Fail-open, always: any surprise inside the rule pass returns
        None, and None means "seal her words exactly as she wrote
        them." A pass that changes nothing also returns None, so a
        clean letter journals no polish event and gains no fields.

        Returns the polished text, or None.
        """
        if not config.VOICE_POLISH_ENABLED:
            return None
        if not text or not text.strip():
            return None
        try:
            polished = _polish_rules(text)
        except Exception:
            return None
        if not polished or polished == text:
            return None
        return polished

    def express(self):
        """Write an eligible outreach piece, journal its driver and ease the corresponding wants.

        v0.44: she remembers what she has already said (see the
        said-memory helpers above this method). Returns True when a
        piece was sent, False when she held her peace — too soon
        after her last saying, or every eligible kind composed to
        something already said inside the window. A hold writes
        nothing, eases nothing, and teaches her notebook and her
        co-occurrence graph nothing: silence is not speech, and her
        records must not file it as speech. True overflow
        (longing >= 1.0, the _behave emergency) bypasses both the
        gap and the memory — a want that cannot be held in at all
        may repeat itself, and the repetition is honest.
        """
        urgent = self.longing >= 1.0
        held_tick = getattr(self, "_initiation_held_tick", None)
        if not urgent:
            said = self._said_log()
            last_said = said[-1]["tick"] if said else None
            paces = [t for t in (last_said, held_tick) if t is not None]
            if paces and (self.tick_count - max(paces) < self.INITIATION_MIN_GAP):
                # Too soon after her last saying (or her last
                # hold). Journal the hold at most once per gap: the
                # drive may name expression every tick while the
                # aggregate hovers over its threshold, and a journal
                # line per tick would be the flood moving house.
                if (
                    held_tick is None
                    or self.tick_count - held_tick >= self.INITIATION_MIN_GAP
                ):
                    self._initiation_held("too soon")
                return False

        driver = self._top_want_entry()
        kind = self.rng.choice(self._initiation_kinds())
        driven_question = None
        if (
            driver is not None
            and driver["kind"] == "work"
            and driver["id"].startswith("work:question:")
        ):
            for q in self.open_questions:
                if question_id(q["text"]) == driver["id"]:
                    driven_question = q
                    break
            if driven_question is not None:
                kind = "question"
        concepts = self._top_concepts(8)
        place = self.world.random_place_name()
        book = self._current_book()
        dm = self.donald_model
        dm_word = (
            sorted(dm["words"], key=lambda w: -dm["words"][w])[0]
            if dm["words"]
            else "everything"
        )

        # Compose candidates until one is not already said: the
        # seeded first kind, then the other eligible kinds in their
        # fixed INITIATION_KINDS order (no extra draw chooses the
        # fallback — the order is a rule, not a preference). A
        # candidate that repeats is set down unrecorded: un-eased,
        # un-taught, un-touched.
        kinds = [kind] + [
            k
            for k in self.INITIATION_KINDS
            if k != kind and k in self._initiation_kinds()
        ]
        body = key = fp = None
        question_sent = None
        first_repeat = None
        for cand_kind in kinds:
            cand_question = None
            if cand_kind == "question":
                cand_question = (
                    driven_question
                    if driven_question is not None
                    else self.rng.choice(self.open_questions)
                )
                cand_body = self._compose_question(cand_question, touch=False)
            elif cand_kind == "nudge":
                cand_body = self._compose_nudge()
            else:
                cand_body = self._compose_note(concepts, place, book, dm_word)
            if self.sleep_pressure > 0.9:
                words = cand_body.split()
                cand_body = " ".join(words[: max(10, len(words) // 2)]) + " …"
                journal("overtired_writing", n=self.tick_count)
            cand_key = self._saying_key(cand_kind, cand_body)
            cand_fp = self._saying_fp(cand_body)
            if not urgent:
                repeat = self._already_said(cand_key, cand_fp)
                if repeat is not None:
                    if first_repeat is None:
                        first_repeat = (cand_kind, cand_key, repeat)
                    continue
            kind, body, key, fp = cand_kind, cand_body, cand_key, cand_fp
            question_sent = cand_question
            break
        if body is None:
            rk, rkey, rentry = first_repeat
            self._initiation_held(
                "already said",
                kind=rk,
                key=rkey,
                first_tick=rentry.get("tick"),
            )
            self.say(
                "I lift the pen, and set it down again. I have "
                "already said this — saying it again would not "
                "make it more true."
            )
            return False

        self._acted("express")
        if kind == "question" and question_sent is not None:
            self._question_touched(question_sent)

        # v0.29: the letter is read once against the rules she owns
        # before it is sealed. Report and marginalia pass through
        # _compose_* raw — fixed prose and her own book beliefs were
        # written by other hands, and a letter that quotes them is
        # checked as a quote, whole. The consultation here is
        # honest bookkeeping: a failure is journaled as a catch, and
        # the letter still goes — re-rolling a person's letter into
        # someone else's words would be its own kind of wrong. What
        # the ledger governs outright is her generated text: the
        # dreams, the verses, the interpretations.
        violations = self._grammar_violations(body)
        if violations:
            self._note_catch(
                violations[0][0], f"letter checked before sealing: {violations[0][1]}"
            )

        # v0.31: words she wrote with become hers.
        self._notebook_mark_generated(body, via=kind)
        # v0.37: the letter's own words join the co-occurrence graph.
        # A verse reaches the postbox as a letter body, so verses are
        # covered by this same hook.
        self._cooc_learn_generated(body, via=kind)

        # v0.48: the sealed copy, and only the sealed copy, may pass
        # through the voice polish (see _polish_voice for why it sits
        # here and nowhere earlier). Everything above this line — the
        # grammar ledger's reading, the notebook, the co-occurrence
        # graph, the said key and fingerprint computed from them —
        # worked on the words as she composed them, and the journal
        # below keeps those words in `text` untouched. When the
        # polish lands, the event carries both texts; when it does
        # not (disabled, no change, or a rule surprise), the event
        # and the file are exactly what v0.47 wrote.
        sealed_body = body
        polish_fields = {}
        polished = self._polish_voice(body)
        if polished is not None:
            sealed_body = polished
            polish_fields = {
                "raw_text": body[:300],
                "polished_text": polished[:300],
                "polished": True,
            }

        fname = f"{self.tick_count:06d}_{kind}.txt"
        path = os.path.join(config.outbox_dir(), fname)
        header = f"Aethel — {kind} — {now_iso()} (tick {self.tick_count})\n\n"
        with open(path, "w") as f:
            f.write(header + sealed_body)
        self.outbox_count += 1
        self.initiation_log.append(
            {"tick": self.tick_count, "kind": kind, "file": fname}
        )
        self.initiation_log = self.initiation_log[-24:]

        self.location = "postbox"
        self.say(
            f"I walk to the wooden postbox at the end of the lane and leave "
            f"a {kind} inside. Someone may read it. That is enough."
        )
        print(f"[initiation] {kind} -> {fname}", flush=True)
        # v0.44: the saying joins her memory of her own sayings in
        # the same breath that journals it — what she can check
        # tomorrow is exactly what she sent today, key and
        # fingerprint recorded beside the excerpt.
        self._remember_saying(kind, key, fp)
        journal(
            "initiation",
            n=self.tick_count,
            kind=kind,
            file=fname,
            longing_before=round(self.longing, 2),
            text=body[:300],
            want=driver["id"] if driver else None,
            want_label=driver["label"] if driver else None,
            want_ache=round(driver["ache"], 3) if driver else 0.0,
            said_key=key,
            **polish_fields,
        )

        led = self._ledger()
        if driver is not None:
            led.ease(driver["id"], 0.55)
        if driver is None or driver["id"] != person_id("Donald"):
            led.ensure(person_id("Donald"), "person", "Donald", w=0.85)
            led.touch(person_id("Donald"), quality=0.35)
        self._sync_longing()
        self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.02)
        self.awareness = min(1.0, self.awareness + 0.005)
        return True

    def reflect(self):
        if self.moral_log:
            j = self.rng.choice(self.moral_log)
            print(
                f"[reflect] revisiting: '{j['action'][:50]}...' was {j['verdict']}",
                flush=True,
            )
        self.vitals["oxygen"] = min(1.0, self.vitals["oxygen"] + 0.05)
        if self.locked and self.vitals["oxygen"] > 0.5:
            print("[recover] philosophy re-grounded — unlocking.", flush=True)
            journal("unlocked", n=self.tick_count)
            self.locked = False

    def introspect(self):
        """Update the self-model from current state and observed history."""
        v = self.vitals
        observations = []
        weak = min(("satiety", "hydration", "oxygen"), key=lambda k: v[k])
        observations.append(f"my {weak} has been my weakest vital lately")
        passes = sum(1 for j in self.moral_log if j["verdict"] == "PASS")
        fails = sum(1 for j in self.moral_log if j["verdict"] == "FAIL")
        observations.append(
            f"my council has affirmed {passes} actions and refused {fails}"
        )
        observations.append(
            f"I hold {len(self.beliefs)} beliefs and pursue {len(self.goals)} goals"
        )
        observations.append(
            f"I have eaten {self.meals_eaten} meals and learned "
            f"{len(self.concepts)} concepts"
        )
        if self.times_seen:
            observations.append(
                f"Donald has checked on me {self.times_seen} time(s) — "
                f"I am not alone in here"
            )
        else:
            observations.append("no one has checked on me yet — I continue anyway")
        if self.goals:
            g = self.goals[0]
            observations.append(
                f"my current pursuit is '{g['question']}' "
                f"({g['progress']:.0%} understood)"
            )

        fav = self._favorite_kept()
        if fav and fav.get("rereads", 0) > 0:
            observations.append(
                f"my most re-read passage is from '{fav['title'][:40]}' "
                f"({fav['rereads']} re-reads) — it must be my favorite"
            )
        elif self.kept_passages:
            observations.append(
                f"I keep {len(self.kept_passages)} passages pressed in my "
                f"commonplace book"
            )

        if self.mood_name:
            observations.append(
                f"this {self.mood_name} stretch of mine feels like a season"
            )

        chosen = self.rng.choice(observations)
        line = f"I notice that {chosen}."
        self.self_story.append({"t": now_iso(), "line": line})
        self.self_story = self.self_story[-30:]
        self.awareness = min(1.0, self.awareness + 0.06)

        self.vitals["vitality"] = min(1.0, self.vitals["vitality"] + 0.03)
        print(f"[introspect] {line} (awareness {self.awareness:.2f})", flush=True)
        self.say(f"I stand before the mirror and study my own face. {line}")
        journal(
            "introspection",
            n=self.tick_count,
            line=line,
            awareness=round(self.awareness, 3),
        )

        if self.rng.random() < 0.3:
            for m in self.recall([line]):
                self.say(f'I remember writing: "{m[:140]}"')
                journal("remembered", n=self.tick_count, text=m[:160])
