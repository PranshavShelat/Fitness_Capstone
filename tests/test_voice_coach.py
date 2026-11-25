"""Checks the rep-driven voice coach (voice_coach.py + coach_phrases.py).

Part 1 - the phrase book: every fault message the engine can emit has words,
         and every sentence follows the house rules.
Part 2 - one check per coaching rule, on synthetic frame streams.
Part 3 - pacing (SpeechQueue): no cut-offs, the ~1 s gap, one line waiting,
         stale lines dropped.
Part 4 - noise: golden recordings with flickering FALSE faults injected, and
         with the camera corruptions from test_robustness.py.
Part 5 - every golden recording replayed through engine + coach, old coach vs
         new: utterances per minute, most mentions of any one fault, and the
         spoken transcript of a few sets so you can read how a set "sounds".

Run: python tests/test_voice_coach.py
"""
import os
import random
import sys
from collections import Counter

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
sys.path.insert(0, os.path.join(REPO, "tests", "legacy"))
os.chdir(REPO)

from calibration import read_frames                                   # noqa: E402
from exercise_specs import GOLDEN_CSV                                 # noqa: E402
from engine import ALL_SPECS, SPECS, REP_TRANSITIONS, HOLD_MODES      # noqa: E402
from injury_knowledge import MISHAP_EXPLANATIONS                      # noqa: E402
from spec_framework import GREEN, ORANGE, RED, WHITE, YELLOW, analyze  # noqa: E402
import coach_phrases                                                  # noqa: E402
import voice_coach as vc                                              # noqa: E402
from voice_coach import SpeechQueue, VoiceCoach                       # noqa: E402
from voice_coach_legacy import VoiceCoach as LegacyVoiceCoach         # noqa: E402
from test_robustness import corrupt                                   # noqa: E402

FPS = 30.0
EPS = 1e-6
FAILS = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{'  -> ' + str(detail) if not ok else ''}")
    if not ok:
        FAILS.append(name)


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def new_coach(seed=1, **kw):
    return VoiceCoach(clock=FakeClock(), seed=seed, **kw)


def feed(coach, frames, is_hold=False, mode=None):
    """frames: (feedback, color[, rep_completed[, visibility]]). Returns
    [(time, cue)] for every line the coach started."""
    cues = []
    for f in frames:
        coach.clock.t += 1 / FPS
        cue = coach.observe(f[0], f[1], f[2] if len(f) > 2 else False, is_hold=is_hold,
                            mode=mode, visibility=f[3] if len(f) > 3 else 1.0)
        if cue:
            cues.append((round(coach.clock.t, 2), cue))
    return cues


def texts(cues):
    return [c["text"] for _, c in cues]


def corrections(cues):
    return [(t, c) for t, c in cues if c["kind"] in ("form", "injury")]


def back_to_back(cues):
    """Sentences that were said twice in a row (must be empty)."""
    said = texts(cues)
    return [a for a, b in zip(said, said[1:]) if a == b]


def pacing_violations(cues):
    """Non-urgent lines that started before the previous sentence had finished
    (by the coach's own estimate) plus the ~1 s gap."""
    bad = []
    for (t1, c1), (t2, c2) in zip(cues, cues[1:]):
        earliest = t1 + vc.estimate_speech_seconds(c1["text"]) + vc.GAP_AFTER_SPEECH_SECONDS
        if not c2["urgent"] and t2 < earliest - 1 / FPS - 0.011:
            bad.append((t1, c1["text"], t2, c2["text"]))
    return bad


# --- synthetic lateral raises (the engine's real message sequence) -----------
RAISE = ("RAISE ARMS HIGHER", ORANGE)          # range cue; ALSO the rest message
TOP = ("PERFECT HEIGHT", GREEN)
LOWER = ("LOWER ARMS", YELLOW)
BENT = "STRAIGHTEN ARMS (TOO BENT)"            # technique fault
BACK = "KEEP LOWER BACK PRESSED DOWN"          # technique fault, long sentences
CAVE = "KNEES CAVING IN! (PUSH OUT)"           # injury fault
DEEP = "TOO DEEP - COME UP A LITTLE"           # squat depth: technique fault, not injury
GATE = ("STEP BACK - CAN'T SEE YOUR KNEES / FEET", YELLOW)


def rep(top, rest=15):
    """One lateral raise: 12 frames up, `top` (a list of (msg, color, n[, vis]))
    at the top, 14 frames down, then `rest` frames at the start position. The
    rep completes on the first rest frame. ~2 s with the default rest."""
    frames = [RAISE] * 12
    for seg in top:
        vis = seg[3] if len(seg) > 3 else 1.0
        frames += [(seg[0], seg[1], False, vis)] * seg[2]
    frames += [LOWER] * 14
    frames += [RAISE + (True,)] + [RAISE] * (rest - 1)
    return frames


def good(rest=15):
    return rep([TOP + (18,)], rest)


def bad(fault=BENT, rest=15, color=RED):
    return rep([(fault, color, 18)], rest)


def blip(fault=BENT):
    return rep([TOP + (7,), (fault, RED, 5), TOP + (6,)])


def low_vis(fault=BENT):
    return rep([(fault, RED, 18, 0.3)])


# =============================================================================
def phrase_checks():
    print("\nPhrase book")
    # Every message that can be a fault or coaching cue: all injury messages,
    # all technique faults, and every coloured (RED/ORANGE/YELLOW) rule message
    # in every spec - including the specs that are not enabled yet.
    need = set(MISHAP_EXPLANATIONS) | set(vc.TECHNIQUE_FAULTS)
    for spec in ALL_SPECS.values():
        for msg, color in [(r.message, r.color) for r in spec.rules] + [spec.default]:
            if tuple(color) in (RED, ORANGE, YELLOW):
                need.add(msg)
    missing = sorted(need - set(coach_phrases.FAULT_PHRASES))
    check(f"every fault message has a phrase entry ({len(need)} messages)", not missing, missing)

    thin = [m for m, e in coach_phrases.FAULT_PHRASES.items()
            if not (2 <= len(e["first"]) <= 3 and 1 <= len(e["again"]) <= 2)]
    check("2-3 first-mention and 1-2 second-mention variants each", not thin, thin)
    same = [m for m, e in coach_phrases.FAULT_PHRASES.items() if set(e["first"]) & set(e["again"])]
    check("second mention is worded differently from the first", not same, same)

    sentences = coach_phrases.all_sentences()
    long_ = [s for s in sentences if len(s.split()) > coach_phrases.MAX_WORDS]
    check(f"no sentence over {coach_phrases.MAX_WORDS} words ({len(sentences)} sentences)", not long_, long_)
    shouty = [s for s in sentences if "!" in s or s.upper() == s]
    check("no exclamation marks, no capitals shouting", not shouty, shouty)
    unfinished = [s for s in sentences if not s.endswith(".")]
    check("every sentence ends with a full stop", not unfinished, unfinished)
    jargon = ("lumbar", "spine", "scapula", "glute", "valgus", "capsule", "tricep",
              "deltoid", "quad", "hamstring", "rotator", "cervical", "pelvi")
    hits = [s for s in sentences if any(j in s.lower() for j in jargon)]
    check("no anatomy jargon", not hits, hits)

    for pool in ("FIXED_PHRASES", "PRAISE_REP_PHRASES", "PRAISE_HOLD_PHRASES",
                 "MILESTONE_PHRASES", "LAST_REPS_PHRASES"):
        check(f"{pool} has at least 3 lines", len(getattr(coach_phrases, pool)) >= 3)
    areas = {coach_phrases.camera_area(m) for m in (
        "STEP BACK - CAN'T SEE YOUR KNEES / FEET", "STEP BACK - CAN'T SEE YOUR HANDS",
        "ADJUST CAMERA - BODY NOT FULLY VISIBLE (r hip / r shoulder)",
        "STEP BACK - CAN'T SEE YOUR SHOULDERS", "ADJUST CAMERA - BODY NOT FULLY VISIBLE")}
    check("camera prompts name the body part that is out of view",
          areas == {"legs", "arms", "hips", "upper", "body"}, areas)


# =============================================================================
def rule_checks():
    all_cues = []          # every scenario's transcript, for the global invariants

    def run(coach, frames, **kw):
        cues = feed(coach, frames, **kw)
        all_cues.append(cues)
        return cues

    print("\nWhen to speak")
    # --- 1. confirmed fault -> one correction at the end of the rep ---------
    c = new_coach()
    cues = run(c, bad())
    check("confirmed fault -> one correction", len(cues) == 1 and cues[0][1]["kind"] == "form", cues)
    if cues:
        t, cue = cues[0]
        check("...spoken as the rep ends, not mid-rep", abs(t - 45 / FPS) < 0.05, t)
        check("...using a first-mention phrase for that fault",
              cue["source"] == BENT and cue["text"] in coach_phrases.FAULT_PHRASES[BENT]["first"], cue)

    # --- evidence: short or badly-seen faults are not spoken ----------------
    c = new_coach()
    cues = run(c, blip() * 6)
    check("5-frame fault blip -> silence (no correction, no praise)", cues == [], cues)
    c = new_coach()
    cues = run(c, low_vis() * 6)
    check("fault on poorly visible joints -> silence", cues == [], cues)
    c = new_coach()
    cues = run(c, rep([TOP + (30,), (BENT, RED, 14)]))           # 0.47 s but only 24% of the rep
    check("fault under 40% of the rep -> silence", cues == [], cues)
    c = new_coach()
    scattered = [(BENT, RED)] * 5 + [RAISE] * 10                   # 6 separate blips = 1 s in total
    cues = run(c, (rep([TOP + (6,)], rest=1) + scattered * 6) * 4)
    check("many separate blips never add up to a confirmed fault", cues == [], cues)
    c = new_coach()
    cues = run(c, good() + [RAISE] * 150 + bad())                # 5 s pause before the bad rep
    check("pausing between reps does not hide a real fault", len(corrections(cues)) == 1, cues)

    # --- the worked example: wrong, right, wrong, right, right --------------
    c = new_coach()
    cues = run(c, bad() + good() + bad() + good() + good())
    kinds = [q["kind"] for _, q in cues]
    check("wrong-right-wrong-right-right -> correction, then 'that's better'",
          kinds == ["form", "fixed"], cues)
    if len(cues) == 2:
        check("...'that's better' only after the 2nd clean rep (rep 5)", cues[1][0] > 4 * 2 + 1, cues[1][0])
        check("...and it is one of the fixed-it lines", cues[1][1]["text"] in coach_phrases.FIXED_PHRASES)

    c = new_coach()
    cues = run(c, bad() + good())
    check("one clean rep after a fault is not enough to say 'that's better'",
          [q["kind"] for _, q in cues] == ["form"], cues)
    c = new_coach()
    cues = run(c, low_vis() + good() + good())
    check("no 'that's better' for a fault that was never spoken", cues == [], cues)

    # --- 3. clean streak -> brief, varied praise every 3-4 reps -------------
    c = new_coach()
    cues = run(c, good() * 9)
    praise = [(t, q) for t, q in cues if q["kind"] == "praise"]
    check("clean reps -> only praise, never a correction", cues and len(praise) == len(cues), cues)
    first_rep = round((praise[0][0] + 0.5) / 2) if praise else 0
    check("first praise after 3-4 clean reps", first_rep in (3, 4), first_rep)
    for seed in (1, 2, 3):
        c = new_coach(seed=seed)
        cues = run(c, good(rest=61) * 8)                           # 3.5 s reps, before any milestone
        praise = [t for t, q in cues if q["kind"] == "praise"]
        gaps = [round((b - a) / 3.5) for a, b in zip(praise, praise[1:])]
        check(f"at a normal rep speed, praise comes every 3-4 clean reps (seed {seed})",
              len(praise) == 2 and all(3 <= g <= 4 for g in gaps), (praise, gaps))
    c = new_coach()
    cues = run(c, good() * 60)                                     # fast 2 s reps, 2 minutes
    praise = [(t, q) for t, q in cues if q["kind"] in ("praise", "milestone")]
    gaps = [b - a for (a, _), (b, _) in zip(praise, praise[1:])]
    check("on fast reps, praise lines are never closer than ~12 s",
          all(g >= vc.PRAISE_MIN_GAP_SECONDS - 0.1 or q["kind"] == "milestone"
              for g, (_, q) in zip(gaps, praise[1:])), gaps)
    check("...and no praise in the couple of reps before a milestone",
          all(g >= 2 * vc.MILESTONE_QUIET_REPS - 0.1
              for g, (_, q) in zip(gaps, praise[1:]) if q["kind"] == "milestone"), gaps)
    said = [q["text"] for _, q in cues if q["kind"] == "praise"]
    check("praise wording varies", len(set(said)) >= 3, said)
    miles = [(t, q) for t, q in cues if q["kind"] == "milestone"]
    check("rep 10 gets a milestone line instead of praise",
          miles and "10" in miles[0][1]["text"] and 19.0 < miles[0][0] < 22.5, miles)
    check("...and it replaces praise, not adds to it (no praise within 12 s after)",
          miles and not [t for t, q in cues if q["kind"] == "praise"
                         and 0 < t - miles[0][0] < vc.PRAISE_MIN_GAP_SECONDS - 0.1], cues[:8])
    c = new_coach()
    phase_only = ([("GO LOWER", ORANGE)] * 10 + [("PERFECT SQUAT!", GREEN)] * 10
                  + [("STAND UP", WHITE)] * 8 + [("STAND READY", WHITE, True)]
                  + [("STAND READY", WHITE)] * 11)
    cues = run(c, phase_only * 8)
    check("phase cues on good reps ('GO LOWER' on the way down) never become corrections",
          not corrections(cues), cues)

    # --- 4. injury interrupt ------------------------------------------------
    print("\nInjury interrupt")
    c = new_coach()
    cues = run(c, [RAISE] * 20 + [(CAVE, RED)] * 400)             # held 13 s, no rep completes
    urgent = [(t, q) for t, q in cues if q["urgent"]]
    check("sustained injury fault -> immediate interrupt", len(urgent) == 1, cues)
    if urgent:
        check("...within ~0.3 s of the fault starting",
              urgent[0][0] <= (20 + vc.URGENT_STREAK) / FPS + 0.02, urgent[0][0])
    check("...said once, not repeated while it persists", len(cues) == 1, cues)
    c = new_coach()
    cues = run(c, [RAISE] * 20 + [(CAVE, RED, False, 0.3)] * 90)
    check("injury fault on poorly visible joints -> no interrupt", cues == [], cues)
    c = new_coach()
    cues = run(c, ([TOP] * 29 + [(CAVE, RED)]) * 20)
    check("single-frame injury noise -> silence", not corrections(cues), cues)
    c = new_coach()
    cues = run(c, [RAISE] * 12 + [(CAVE, RED)] * 30 + [LOWER] * 10 + [RAISE + (True,)] + [RAISE] * 14)
    check("interrupted mid-rep -> not said again when that rep ends", len(cues) == 1, cues)

    c = new_coach()
    first = run(c, bad(BACK, rest=1))                              # every BACK sentence is >= 2.7 s
    t0 = first[0][0]
    ends = t0 + vc.estimate_speech_seconds(first[0][1]["text"])
    cues = run(c, [(CAVE, RED)] * 120)
    check("an injury interrupt may cut off the sentence that is playing",
          cues and cues[0][1]["urgent"] and cues[0][0] < ends, (t0, ends, cues))
    check("...but never within 2.5 s of the previous line starting",
          cues and cues[0][0] - t0 >= vc.URGENT_MIN_GAP_SECONDS - EPS, (t0, cues))

    # --- squat depth is a technique cue, never an injury interrupt ---------
    check("squat depth is classified as a technique fault, not an injury",
          vc.classify(DEEP, YELLOW) == vc.TECHNIQUE and DEEP not in MISHAP_EXPLANATIONS)
    c = new_coach()
    cues = run(c, [RAISE] * 20 + [(DEEP, YELLOW)] * 400)          # held 13 s, no rep completes
    check("squat depth held mid-rep -> no interrupt, spoken once as 'stuck' at ~3 s",
          len(cues) == 1 and not cues[0][1]["urgent"] and cues[0][1]["kind"] == "form"
          and abs(cues[0][0] - (20 / FPS + vc.STUCK_SECONDS)) < 0.15, cues)
    c = new_coach()
    cues = run(c, bad(DEEP, color=YELLOW))
    check("squat depth confirmed in a rep -> one technique correction as the rep ends",
          len(cues) == 1 and cues[0][1]["kind"] == "form" and not cues[0][1]["urgent"]
          and abs(cues[0][0] - 45 / FPS) < 0.05, cues)

    # --- 5. stuck mid-rep ---------------------------------------------------
    print("\nStuck mid-rep, camera, holds")
    c = new_coach()
    cues = run(c, [RAISE] * 12 + [(BENT, RED)] * 400)             # 13 s, rep never completes
    check("technique fault held ~3 s with no rep -> spoken once",
          len(cues) == 1 and cues[0][1]["source"] == BENT, cues)
    if cues:
        check("...at about 3 s", abs(cues[0][0] - (12 / FPS + vc.STUCK_SECONDS)) < 0.15, cues[0][0])
    c = new_coach()
    cues = run(c, [RAISE] * 12 + [(BENT, RED)] * 60 + [LOWER] * 14 + [RAISE + (True,)] + [RAISE] * 14)
    check("fault held 2 s then the rep completes -> one correction, at the rep end",
          len(cues) == 1 and cues[0][0] > 2.8, cues)
    c = new_coach()
    cues = run(c, [RAISE] * 600)
    check("standing at the start position for 20 s -> silent (range cue is not 'stuck')",
          cues == [], cues)
    c = new_coach()
    check("idle standing -> silent", run(c, [("STAND READY", WHITE)] * 600) == [])

    # --- 6. camera ----------------------------------------------------------
    c = new_coach()
    cues = run(c, [GATE] * 900)                                   # 30 s out of view
    check("body out of view -> one camera prompt", len(cues) == 1 and cues[0][1]["kind"] == "camera", cues)
    if cues:
        check("...calm and specific", cues[0][1]["text"] in coach_phrases.CAMERA_PHRASES["legs"], cues)
        check("...after ~1.5 s, not on the first frame", 1.4 < cues[0][0] < 1.7, cues[0][0])
    check("...not repeated while the problem continues", len(cues) == 1, cues)
    more = run(c, [TOP] * 200 + [GATE] * 100)
    check("back in view for 5 s+, then out again -> prompted again", len(more) == 1, more)
    c = new_coach()
    cues = run(c, ([GATE] * 10 + [TOP] * 50) * 10)
    check("camera flicker (10 frames) -> no prompt",
          not [q for _, q in cues if q["kind"] == "camera"], cues)

    # --- 7. hold exercises --------------------------------------------------
    plank = ("PERFECT PLANK", GREEN)
    c = new_coach()
    cues = run(c, [plank] * 1800, is_hold=True)                   # 60 s
    check("steady plank -> praise only", cues and all(q["kind"] == "praise" for _, q in cues), cues)
    check("...from the hold pool", all(q["text"] in coach_phrases.PRAISE_HOLD_PHRASES for _, q in cues))
    check("...first praise at the 2nd or 3rd 10 s check-in",
          cues and round(cues[0][0] / 10) in (2, 3), cues)
    check("...at most 3 in a minute", len(cues) <= 3, len(cues))

    knees = ("STRAIGHTEN KNEES", ORANGE)
    c = new_coach()
    cues = run(c, ([plank] * 12 + [knees] * 18) * 40, is_hold=True)     # 40 s, 60% fault
    fixes = corrections(cues)
    check("hold: fault in 60% of a check-in -> correction at the 10 s check-in",
          fixes and abs(fixes[0][0] - 10.0) < 0.1 and fixes[0][1]["source"] == "STRAIGHTEN KNEES", cues)
    check("hold: capped at 2 mentions, the 2nd at least 15 s later and worded differently",
          len(fixes) == 2 and fixes[1][0] - fixes[0][0] >= 15
          and fixes[1][1]["text"] in coach_phrases.FAULT_PHRASES["STRAIGHTEN KNEES"]["again"], fixes)
    c = new_coach()
    cues = run(c, ([plank] * 295 + [knees] * 5) * 6, is_hold=True)
    check("hold: fault blip inside a check-in -> no correction", not corrections(cues), cues)
    c = new_coach()
    cues = run(c, [knees] * 300 + [plank] * 610, is_hold=True)
    check("hold: fault, then 2 clean check-ins -> 'that's better'",
          [q["kind"] for _, q in cues] == ["form", "fixed"] and abs(cues[1][0] - 30.0) < 0.2, cues)
    c = new_coach()
    cues = run(c, [plank] * 20 + [("STRAIGHTEN HIPS", RED)] * 60, is_hold=True)
    check("hold: sustained injury fault -> immediate interrupt",
          len(cues) == 1 and cues[0][1]["urgent"] and cues[0][0] < 1.0, cues)
    c = new_coach()
    cues = run(c, [("STAND READY", WHITE)] * 900, is_hold=True)
    check("hold: not in position -> silent", cues == [], cues)

    # --- anti-nagging -------------------------------------------------------
    print("\nAnti-nagging")
    c = new_coach()
    cues = run(c, bad() * 20)                                      # 40 s of the same fault
    fixes = corrections(cues)
    check("same fault every rep for 40 s -> spoken exactly twice, then muted", len(fixes) == 2, cues)
    if len(fixes) == 2:
        check("...2nd mention at least 15 s after the 1st",
              fixes[1][0] - fixes[0][0] >= vc.SECOND_MENTION_MIN_SECONDS, fixes)
        check("...2nd mention uses a differently-worded phrase",
              fixes[1][1]["text"] in coach_phrases.FAULT_PHRASES[BENT]["again"], fixes)
    more = run(c, good() * 2 + bad() * 3)
    check("muted fault: clear for only 2 reps, then back -> still muted", not corrections(more), more)
    more = run(c, good() * 3 + bad())
    check("muted fault: clear for 3 reps, then back -> may be spoken again",
          len(corrections(more)) == 1, more)

    c = new_coach()
    slow = 220                                                     # ~8.8 s reps
    cues = run(c, bad(rest=slow) + good(rest=slow) + good(rest=slow) + bad(rest=slow))
    check("2nd mention needs the fault on 2 of the last 3 reps (1 of 3 -> silent)",
          len(corrections(cues)) == 1, cues)
    more = run(c, bad(rest=slow))
    check("...and is spoken once it is 2 of the last 3", len(corrections(more)) == 1, more)

    c = new_coach()
    cues = run(c, bad() * 20 + [RAISE] * int(FPS * (vc.SET_BREAK_SECONDS + 5)) + bad())
    check("a long rest starts a new set with fresh caps", len(corrections(cues)) == 3, cues)

    # Both faults fill >40% of the rep. The injury one comes in runs of 7
    # frames - sustained, but one short of the mid-rep interrupt - so this
    # checks the end-of-rep choice.
    c = new_coach()
    both = [RAISE] * 12 + ([(BENT, RED)] * 7 + [(CAVE, RED)] * 7) * 2 + [TOP] * 4 \
        + [RAISE + (True,)] + [RAISE] * 14
    cues = run(c, both)
    check("two confirmed faults -> only one is spoken, the injury risk",
          len(cues) == 1 and cues[0][1]["source"] == CAVE and cues[0][1]["kind"] == "injury"
          and not cues[0][1]["urgent"], cues)
    c = new_coach()
    legs, back = "STRAIGHTEN YOUR LEGS", "KEEP LOWER BACK PRESSED DOWN"
    two = [RAISE] * 12 + [(legs, ORANGE)] * 14 + [(back, ORANGE)] * 14 \
        + [("FULL RAISE - HOLD", GREEN)] * 4 + [RAISE + (True,)] + [RAISE] * 14
    cues = run(c, two, mode="LEGRAISE")
    check("two coaching faults -> the engine's rule order decides (back before legs)",
          len(cues) == 1 and cues[0][1]["source"] == back, cues)

    c = new_coach()
    cues = run(c, ([RAISE] * 30 + [LOWER + (True,)] + [LOWER] * 9) * 3)
    check("reps cut short of the target -> told to go further, not praised",
          cues and cues[0][1]["source"] == "RAISE ARMS HIGHER"
          and all(q["kind"] != "praise" for _, q in cues), cues)

    # --- global budget ------------------------------------------------------
    print("\nGlobal budget")
    many = sorted(set(MISHAP_EXPLANATIONS) | vc.TECHNIQUE_FAULTS)[:30]
    c = new_coach()
    frames = []
    for i in range(45):                                            # 90 s, a NEW fault every 2 s
        frames += rep([(many[i % len(many)], ORANGE, 18)])
    cues = run(c, frames)
    times = [t for t, _ in cues]
    worst = max(sum(1 for u in times if t <= u < t + 60) for t in times)
    check(f"never more than {vc.HARD_MAX_PER_MINUTE} lines in any 60 s (45 distinct faults in 90 s)",
          worst <= vc.HARD_MAX_PER_MINUTE, worst)
    check("...injury interrupts were among them (they may exceed the soft budget)",
          any(q["urgent"] for _, q in cues), cues)

    tips = sorted(vc.TECHNIQUE_FAULTS)
    c = new_coach()
    frames = []
    for i in range(30):                                            # 60 s, a NEW coaching fault every 2 s
        frames += rep([(tips[i % len(tips)], ORANGE, 18)])
    cues = run(c, frames)
    times = [t for t, _ in cues]
    in_20 = sum(1 for t in times if t < 20)
    allowed = vc.BUDGET_BURST + int(20 // vc.BUDGET_SECONDS_PER_UTTERANCE)
    check(f"soft budget: at most {allowed} lines in the first 20 s (30 distinct faults in 60 s)",
          in_20 <= allowed, times)
    check(f"...and at most {vc.HARD_MAX_PER_MINUTE - vc.URGENT_RESERVE} non-injury lines in the minute",
          len(times) <= vc.HARD_MAX_PER_MINUTE - vc.URGENT_RESERVE, times)
    # Token bucket: in ANY stretch of T seconds, at most burst + T/7 lines.
    over = [(a, b) for i, a in enumerate(times) for j, b in enumerate(times[i:], i)
            if j - i + 1 > vc.BUDGET_BURST + (b - a) / vc.BUDGET_SECONDS_PER_UTTERANCE + 0.02]
    check("...and never more than the burst + one line per 7 s, over any stretch", not over, over)
    print(f"         (lines started at {times} s)")
    check("lines that could not be said in time were dropped, not played late", c.queue.dropped > 0)

    c = new_coach()
    frames = []
    for i in range(12):                                            # non-injury lines use up the minute...
        frames += rep([(sorted(vc.TECHNIQUE_FAULTS)[i], ORANGE, 18)], rest=100)
    cues = run(c, frames)
    non_urgent = len(cues)
    cues = run(c, [(CAVE, RED)] * 30)                              # ...an injury still gets through
    check("the budget keeps one slot a minute free for an injury interrupt",
          non_urgent >= vc.HARD_MAX_PER_MINUTE - vc.URGENT_RESERVE
          and len(cues) == 1 and cues[0][1]["urgent"], (non_urgent, cues))

    # --- invariants over every scenario above -------------------------------
    print("\nInvariants over every scenario above")
    repeats = [r for cues in all_cues for r in back_to_back(cues)]
    check("the same sentence is never said twice in a row", not repeats, repeats)
    cut = [v for cues in all_cues for v in pacing_violations(cues)]
    check("no line starts before the previous one finished + ~1 s (except injury)", not cut, cut[:3])
    counts = [n for cues in all_cues
              for n in Counter(q["source"] for _, q in corrections(cues)).values()]
    check("cues carry id and ttl for the browser",
          all({"text", "kind", "urgent", "source", "id", "ttl"} <= set(q) for cues in all_cues for _, q in cues))
    return counts


# =============================================================================
def pacing_checks():
    print("\nPacing (SpeechQueue)")
    a, b, d = ({"text": "first line", "urgent": False}, {"text": "second line", "urgent": False},
               {"text": "third line", "urgent": False})
    hurt = {"text": "watch your knees", "urgent": True}

    # server mode: the queue estimates when a sentence ends
    k = FakeClock()
    q = SpeechQueue(clock=k, estimate=lambda text: 2.0)
    q.offer(a)
    check("idle -> a line starts at once", q.poll() is a)
    q.offer(b)
    k.t = 1.9
    check("never cut off: nothing starts while a sentence is playing", q.poll() is None and q.speaking)
    k.t = 2.5
    check("~1 s gap: nothing starts 0.5 s after it ends", q.poll() is None and not q.speaking)
    k.t = 3.0
    check("...and the waiting line starts 1 s after it ends", q.poll() is b)

    k.t = 3.1
    q.offer(d)
    q.offer(a)
    k.t = 6.05
    got = q.poll()
    check("one line waits: a newer line replaces the older one", got is a and q.pending is None, got)

    k = FakeClock()
    q = SpeechQueue(clock=k, estimate=lambda text: 6.0)
    q.offer(a); q.poll()
    k.t = 0.5
    q.offer(b)
    k.t = 3.4
    check("a line still waiting just before 3 s is kept", q.poll() is None and q.pending is b)
    k.t = 3.6
    check("a line that waited over 3 s is dropped", q.poll() is None and q.pending is None and q.dropped == 1)
    k.t = 9.0
    check("...and is not played late once speech is free", q.poll() is None)

    k = FakeClock()
    q = SpeechQueue(clock=k, estimate=lambda text: 4.0)
    q.offer(a); q.poll()
    k.t = 1.0
    q.offer(hurt)
    check("an urgent line interrupts the sentence that is playing", q.poll() is hurt)

    # desktop mode: the speaker reports when playback really finished
    k = FakeClock()
    q = SpeechQueue(clock=k)
    q.offer(a)
    check("desktop: idle -> starts at once", q.poll() is a)
    k.t = 1.0
    q.offer(b)
    k.t = 2.0
    check("desktop: waits for the real end of playback, however long", q.poll() is None)
    q.finished()
    k.t = 2.9
    check("desktop: ~1 s gap after playback ends", q.poll() is None)
    k.t = 3.05
    check("desktop: then the waiting line plays", q.poll() is b)


# =============================================================================
def engine_stream(mode, frames):
    """Run frames through the real engine -> [(feedback, color, rep_done, landmarks, side)]."""
    spec = SPECS[mode]
    state = spec.initial_state()
    out = []
    for lms in frames:
        prev = state.get("stage")
        fb, clr, state, _ = analyze(spec, lms, state)
        done = mode in REP_TRANSITIONS and prev == REP_TRANSITIONS[mode][0] \
            and state.get("stage") == REP_TRANSITIONS[mode][1]
        out.append((fb, clr, done, lms, state.get("side")))
    return out


def looped(mode, seconds):
    frames = read_frames(os.path.join("golden_dataset", GOLDEN_CSV[mode]))
    if not frames:
        return []
    loops = max(1, int(seconds * FPS / len(frames)) + 1)
    return frames * loops


def run_new(mode, stream, seed=1):
    coach = new_coach(seed=seed)
    cues = []
    for fb, clr, done, lms, side in stream:
        coach.clock.t += 1 / FPS
        cue = coach.observe(fb, clr, done, is_hold=mode in HOLD_MODES,
                            landmarks=lms, mode=mode, side=side)
        if cue:
            cues.append((round(coach.clock.t, 2), cue))
    return cues


def run_legacy(mode, stream):
    clock = FakeClock()
    coach = LegacyVoiceCoach(clock=clock)
    cues = []
    for fb, clr, done, _lms, _side in stream:
        clock.t += 1 / FPS
        cue = coach.observe(fb, clr, done, is_hold=mode in HOLD_MODES)
        if cue:
            cues.append((round(clock.t, 1), cue))
    return cues


def mention_counts(cues):
    return Counter(q["source"] for _, q in cues if q["kind"] in ("form", "injury") and q["source"])


def noise_checks():
    print("\nNoise: golden recordings with flickering FALSE faults injected (40 s each)")
    print(f"  {'ID':<10}{'CLEAN':>6}{'NOISY':>6}  corrections with noise")
    worst_extra, repeats, cut = [], [], []
    added = frames_injected = 0
    for mode in SPECS:
        if mode in HOLD_MODES:
            continue
        stream = engine_stream(mode, looped(mode, 40))
        if not stream:
            continue
        spec = SPECS[mode]
        fakes = sorted({r.message for r in spec.rules
                        if r.message in MISHAP_EXPLANATIONS or r.message in vc.TECHNIQUE_FAULTS})
        if not fakes:
            continue
        # Flicker = bursts of 1-5 wrong frames (the "5-frame blip"), about one
        # every second, each followed by at least 3 real frames so that bursts
        # never chain into a SUSTAINED false call. (8+ consecutive frames of an
        # injury message is what the engine has always treated as sustained;
        # the per-fault cap, not this test, is what limits that case.)
        rnd = random.Random(11)
        noisy, i, injected = [], 0, 0
        while i < len(stream):
            if rnd.random() < 0.04:
                fake = rnd.choice(fakes)
                for _ in range(rnd.randint(1, 5)):
                    if i < len(stream):
                        _fb, _c, done, lms, side = stream[i]
                        noisy.append((fake, RED, done, lms, side))
                        i += 1
                        injected += 1
                noisy += stream[i:i + 3]
                i += 3
            else:
                noisy.append(stream[i])
                i += 1
        clean_cues, noisy_cues = run_new(mode, stream), run_new(mode, noisy)
        base, got = mention_counts(clean_cues), mention_counts(noisy_cues)
        # A fault the engine itself reports on the clean recording may already
        # be spoken (up to the cap of 2); the injected noise must add nothing.
        for fault, n in got.items():
            if n > max(1, base.get(fault, 0)):
                worst_extra.append((mode, fault, n))
        added += sum(max(0, n - base.get(fault, 0)) for fault, n in got.items())
        frames_injected += injected
        repeats += back_to_back(noisy_cues)
        cut += pacing_violations(noisy_cues)
        print(f"  {mode:<10}{sum(base.values()):>6}{sum(got.values()):>6}  "
              + (", ".join(f"{m} x{n}" for m, n in got.items()) or "-"))
    print(f"  {frames_injected} false fault frames injected -> {added} extra correction(s) spoken")
    check("flickering false faults: at most one correction per fault", not worst_extra, worst_extra)
    check("flickering false faults: the noise itself is never spoken", added == 0, added)
    check("flickering false faults: no sentence repeated back to back", not repeats, repeats)
    check("flickering false faults: no cut-offs", not cut, cut[:3])

    print("\nNoise: camera corruptions from test_robustness.py (40 s each)")
    over, repeats, cut, total = [], [], [], Counter()
    for kind in ("jitter", "glitch", "legs_hidden", "side_flicker"):
        for mode in SPECS:
            frames = looped(mode, 40)
            if not frames:
                continue
            cues = run_new(mode, engine_stream(mode, corrupt(frames, kind)))
            total[kind] += len(cues)
            over += [(kind, mode, m, n) for m, n in mention_counts(cues).items()
                     if n > vc.MAX_MENTIONS_PER_SET]
            repeats += back_to_back(cues)
            cut += pacing_violations(cues)
            worst = max((sum(1 for u, _ in cues if t <= u < t + 60) for t, _ in cues), default=0)
            if worst > vc.HARD_MAX_PER_MINUTE:
                over.append((kind, mode, "per-minute", worst))
    print("  lines spoken across all exercises: "
          + ", ".join(f"{k} {n}" for k, n in total.items()))
    check("corrupted camera: no fault spoken more than twice, never over 6 lines a minute", not over, over)
    check("corrupted camera: no sentence repeated back to back", not repeats, repeats)
    check("corrupted camera: no cut-offs", not cut, cut[:3])


def golden_replay(seconds=60, show=("SQUAT", "PUSHUP", "LATERAL", "LEGRAISE", "PRESS", "PLANK")):
    print(f"\nGolden recordings, looped to ~{seconds} s: old coach (5 s windows) vs new coach")
    print(f"  {'ID':<10}{'SECS':>5} | {'OLD/min':>8}{'max same fault':>16} | {'NEW/min':>8}{'max same fault':>16}")
    print("  " + "-" * 70)
    transcripts, tot_old, tot_new, tot_secs = {}, 0, 0, 0.0
    worst_old = worst_new = 0
    repeats, cut = [], []
    for mode in SPECS:
        stream = engine_stream(mode, looped(mode, seconds))
        if not stream:
            continue
        secs = len(stream) / FPS
        old, new = run_legacy(mode, stream), run_new(mode, stream)
        m_old = max(mention_counts(old).values(), default=0)
        m_new = max(mention_counts(new).values(), default=0)
        tot_old += len(old); tot_new += len(new); tot_secs += secs
        worst_old, worst_new = max(worst_old, m_old), max(worst_new, m_new)
        repeats += back_to_back(new)
        cut += pacing_violations(new)
        transcripts[mode] = (old, new)
        print(f"  {mode:<10}{secs:>5.0f} | {len(old) * 60 / secs:>8.1f}{m_old:>16} | "
              f"{len(new) * 60 / secs:>8.1f}{m_new:>16}")
    print("  " + "-" * 70)
    print(f"  {'ALL':<10}{tot_secs:>5.0f} | {tot_old * 60 / tot_secs:>8.1f}{worst_old:>16} | "
          f"{tot_new * 60 / tot_secs:>8.1f}{worst_new:>16}")

    for mode in show:
        if mode not in transcripts:
            continue
        old, new = transcripts[mode]
        print(f"\n  --- {SPECS[mode].name}: how the set sounds now ---")
        for t, q in new:
            flag = " (interrupts)" if q["urgent"] else ""
            print(f"    {t:5.1f}s  {q['text']}{flag}")
        if not new:
            print("    (silent)")
        print(f"  --- {SPECS[mode].name}: before ---")
        print("    " + " | ".join(f"{t:.0f}s {q['text']}" for t, q in old))

    check("golden replays: no fault spoken more than twice per set",
          worst_new <= vc.MAX_MENTIONS_PER_SET, worst_new)
    check("golden replays: no sentence repeated back to back", not repeats, repeats)
    check("golden replays: no cut-offs", not cut, cut[:3])
    check("golden replays: the new coach talks less than the old one", tot_new < tot_old, (tot_new, tot_old))


if __name__ == "__main__":
    phrase_checks()
    rule_checks()
    pacing_checks()
    noise_checks()
    golden_replay()
    print(f"\n{len(FAILS)} check(s) failed: {FAILS}" if FAILS else "\nAll voice-coach checks passed")
    sys.exit(1 if FAILS else 0)
