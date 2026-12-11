"""Rep-driven voice coaching: talk like a calm personal trainer.

The form engine produces a message every frame (~20-30 per second). The first
voice layer spoke every change of that text; the second judged a 5 s window and
said one thing per window - better, but still a metronome: something every 5 s,
"Still: ..." on repeat, no memory of what had already been said.

This version is driven by REP EVENTS, not a timer, and SILENCE IS THE DEFAULT.
The coach speaks only when:

  1. a rep ends with a CONFIRMED fault       -> one short correction
  2. a spoken fault is followed by 2 clean reps -> "That's better, keep going"
  3. a streak of 3-4 clean reps                -> brief, varied praise
                                                  (at most one per ~12 s)
  4. an injury-risk fault is held mid-rep      -> immediate interrupt
  5. a technique fault is held ~3 s mid-rep    -> spoken once (stuck)
  6. the camera cannot see the body            -> one calm prompt per episode
  7. hold exercises (plank): the same rules, with a 10 s check-in as the "rep"

Pose tracking makes mistakes, and a wrong call that gets REPEATED is worse than
a missed call. So a fault must be CONFIRMED before it is spoken - held for a
meaningful share of the rep, on joints the camera could actually see - and each
fault can be mentioned at most twice per set. Anything short of that is still
logged to SQLite by server.py exactly as before; it is just not spoken.

Two more layers sit between "decided to say it" and "said it":

  budget   ~1 utterance per 7 s on average, never more than 6 a minute
  pacing   a sentence is never cut off (except by an injury interrupt), there is
           a ~1 s pause after it, and at most ONE line waits its turn - a newer
           line replaces it, and a line that has waited 3 s is dropped rather
           than played late (see SpeechQueue)

Pure logic, no audio: server.py sends the cue to the browser, main.py speaks it
with gTTS, and both enforce the same pacing against REAL playback. The words
themselves live in coach_phrases.py. Unit-tested in tests/test_voice_coach.py.
"""
import random
import time
from collections import deque

from coach_phrases import (CAMERA_PHRASES, FAULT_PHRASES, FIXED_PHRASES,
                           LAST_REPS_PHRASES, MILESTONE_PHRASES,
                           PRAISE_HOLD_PHRASES, PRAISE_REP_PHRASES, camera_area)
from injury_knowledge import MISHAP_EXPLANATIONS
from pose_math import Landmarks, pick_side
from spec_framework import GREEN, ORANGE, RED, YELLOW

# ---------------------------------------------------------------------------
# Evidence: when is a fault CONFIRMED enough to be spoken?
# ---------------------------------------------------------------------------
# Share of the rep's ACTIVE time the fault must fill. "Active" = the frames in
# which the athlete is working the rep (target position, tempo phase, any
# fault) - NOT the frames spent waiting at the start position or travelling
# towards the target. Measured on the golden recordings, the engine reports the
# rest position for 1-2 s between reps ("ARMS EXTENDED" x42, "RAISE ARMS HIGHER"
# x49); counting those would dilute every real fault below any sane threshold
# for anyone who pauses between reps.
CONFIRM_SHARE = 0.40
# ...and it must be held at least this long in total, so that a 5-frame blip
# can never be "40% of the rep" just because the rep itself was short.
CONFIRM_MIN_SECONDS = 0.40
# Only runs of the same fault at least this long count towards the two numbers
# above. Without it, several separate blips scattered through a long pause
# between reps add up to "0.4 s of fault" (seen in the noise test on leg
# extensions, where the working part of a rep is only ~0.3 s long). 0.2 s is
# 6 frames at 30 fps - one more than the 5-frame blip the engine already
# treats as noise when logging (server.FAULT_MIN_STREAK).
SUSTAINED_RUN_SECONDS = 0.20
# Only frames where the fault's own joints are at least this visible count as
# evidence. Stricter than the engine's 0.25 analysis gate on purpose: the
# engine may analyse a half-guessed joint, the coach will not SPEAK about one.
SPEECH_MIN_VISIBILITY = 0.5
# A fault seen for at least this long / this share - but not confirmed - makes
# the rep "unclear": not praised as clean, not corrected either.
HELD_MIN_SECONDS = 0.13
HELD_SHARE = 0.15
# A "rep" shorter than this is a stage-machine artifact, not a rep to judge.
MIN_REP_SECONDS = 0.25

# ---------------------------------------------------------------------------
# Anti-nagging
# ---------------------------------------------------------------------------
# Each distinct fault is spoken at most this many times per set.
MAX_MENTIONS_PER_SET = 2
# The 2nd mention needs the fault confirmed on SECOND_MENTION_REPS of the last
# SECOND_MENTION_WINDOW reps, and this long since the 1st mention.
SECOND_MENTION_REPS = 2
SECOND_MENTION_WINDOW = 3
SECOND_MENTION_MIN_SECONDS = 15.0
# A muted fault (spoken twice) may be spoken again only if it stayed away for
# this many reps and then came back.
MUTE_RESET_CLEAN_REPS = 3
# "That's better" needs this many clean reps in a row after a spoken fault -
# one clean rep can simply be tracking noise.
FIXED_CLEAN_REPS = 2
# Praise after a streak of this many clean reps (picked at random each time).
PRAISE_EVERY_REPS = (3, 4)
# Hold exercises: praise after this many clean 10 s check-ins (20-30 s).
PRAISE_EVERY_CHECKINS = (2, 3)
# ...and never sooner than this after the previous praise line. At a normal rep
# speed (3-4 s) "every 3-4 reps" is already 10-15 s apart; this only bites on
# fast reps, where praise alone would otherwise run at the budget ceiling
# (~5 lines a minute, measured on the golden recordings) - a metronome again.
PRAISE_MIN_GAP_SECONDS = 12.0
# Every Nth rep of a set, the praise line is a rep-count milestone instead.
MILESTONE_EVERY_REPS = 10
# ...and ordinary praise holds back when a milestone is this few reps away, so
# "That looks solid." is not followed 3 s later by "10 reps this set".
MILESTONE_QUIET_REPS = 2
# No completed rep / hold check-in for this long = the set is over; the next
# rep starts a new set with fresh per-fault caps.
SET_BREAK_SECONDS = 45.0

# Global budget. Soft: a token bucket - one utterance earned every
# BUDGET_SECONDS_PER_UTTERANCE, at most BUDGET_BURST saved up (so a correction
# and the "that's better" that follows are not blocked by each other).
BUDGET_SECONDS_PER_UTTERANCE = 7.0
BUDGET_BURST = 2
# Hard: never more than this many utterances in any 60 s, injury included.
HARD_MAX_PER_MINUTE = 6
# ...of which this many are kept back for injury interrupts, so praise and
# tips can never use up the minute and silence a safety warning.
URGENT_RESERVE = 1

# ---------------------------------------------------------------------------
# Triggers
# ---------------------------------------------------------------------------
# Consecutive (visible) frames of one injury fault that trigger an interrupt.
URGENT_STREAK = 8
# The same fault cannot interrupt again for this long.
URGENT_COOLDOWN_SECONDS = 15.0
# An interrupt never lands within this long of the START of the previous line.
URGENT_MIN_GAP_SECONDS = 2.5
# A technique fault held this long with no rep completing is spoken once.
STUCK_SECONDS = 3.0
# Gaps shorter than this inside the hold do not break it (tracking flicker).
STUCK_GAP_SECONDS = 0.3
# The camera gate must fire for this long before the coach asks to move...
CAMERA_PROMPT_SECONDS = 1.5
# ...gaps shorter than this do not break that run...
CAMERA_FLICKER_SECONDS = 0.5
# ...and only after the body has been in view this long is the problem "over",
# so that a later problem may be prompted again.
CAMERA_CLEAR_SECONDS = 5.0
# Hold exercises have no reps: judge a check-in window of this length instead.
HOLD_CHECKIN_SECONDS = 10.0
# A check-in is clean if the target position filled this share of it...
HOLD_CLEAN_SHARE = 0.60
# ...and is only judged at all if the athlete was in the hold this much of it.
HOLD_MIN_JUDGED_SHARE = 0.50

# ---------------------------------------------------------------------------
# Pacing
# ---------------------------------------------------------------------------
# Pause after a sentence finishes before the next may start.
GAP_AFTER_SPEECH_SECONDS = 1.0
# A waiting line that has not started within this long is dropped.
PENDING_EXPIRY_SECONDS = 3.0
# The server cannot hear the browser, so it estimates how long a sentence
# takes to say (rate 0.95 is ~150 words/min). The browser and the desktop
# speaker enforce the same pacing against real playback.
SPEECH_BASE_SECONDS = 0.35
SPEECH_SECONDS_PER_WORD = 0.40

# Frame timing: evidence is measured in seconds, not frames, so it means the
# same thing at 15 fps and 30 fps. A stalled connection is not evidence.
MAX_FRAME_SECONDS = 0.25
NOMINAL_FRAME_SECONDS = 1 / 30

# ---------------------------------------------------------------------------
# Message classes
# ---------------------------------------------------------------------------
# Posture faults that are NOT injury risks (so not in MISHAP_EXPLANATIONS) but
# still make a rep "not clean". Unlike range cues such as "RAISE ARMS HIGHER" or
# "GO LOWER" - which appear on every good rep on the way to the target - these
# only appear when the athlete is actually doing something wrong.
TECHNIQUE_FAULTS = {
    # Squat depth: coached, not an injury interrupt - one camera cannot see the
    # lower-back rounding the original "TOO DEEP (SPINE RISK)" claimed.
    "TOO DEEP - COME UP A LITTLE",
    "STRAIGHTEN ARMS (TOO BENT)", "STRAIGHTEN KNEES", "SITTING TOO FAR BACK",
    "KNEES BENDING - HINGE, DON'T SQUAT", "MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)",
    "HIPS LIFTING OFF THE SEAT", "KEEP LOWER BACK PRESSED DOWN", "STRAIGHTEN YOUR LEGS",
    "PIN ELBOWS TO YOUR SIDES", "HINGE FORWARD MORE", "FIX FORWARD LEAN",
    # plank hips piked up: coached, not an injury
    "LOWER YOUR HIPS",
    # bench family, chest fly, tricep pushdown, deadlift, T-bar row
    "DON'T BEND ARMS (HOLD THE ARC)", "STACK WRISTS OVER ELBOWS",
    "STOP LEANING ON THE BAR (USE YOUR TRICEPS)",
    "HIPS TOO HIGH (BACK IS DOING THE LIFT)", "TORSO RISING - HOLD YOUR HINGE",
}

# Which joints a fault is actually measured from (see the metrics in
# exercise_specs.py). Unsided names follow the body side the engine is reading.
# A fault not listed here uses the joints its exercise counts reps with.
_BOTH_ARMS = ("l_shoulder", "r_shoulder", "l_elbow", "r_elbow", "l_wrist", "r_wrist")
FAULT_JOINTS = {
    "KNEES CAVING IN! (PUSH OUT)": ("l_knee", "r_knee", "l_hip", "r_hip"),
    "TOO DEEP - COME UP A LITTLE": ("hip", "knee", "ankle"),
    "DANGER: FORWARD LEAN": ("hip", "shoulder"),
    "FIX FORWARD LEAN": ("hip", "shoulder"),
    "STRAIGHTEN HIPS": ("shoulder", "hip", "knee"),
    "LOWER YOUR HIPS": ("shoulder", "hip", "knee"),
    "STRAIGHTEN KNEES": ("hip", "knee", "ankle"),
    "HIPS SAGGING": ("shoulder", "hip", "knee"),
    "TUCK ELBOWS (DON'T FLARE)": ("hip", "shoulder", "elbow"),
    "TUCK ELBOWS IN": ("hip", "shoulder", "elbow"),
    "STRAIGHTEN ARMS (TOO BENT)": ("shoulder", "elbow", "wrist"),
    "TOO HIGH (LOWER ARMS)": ("hip", "shoulder", "elbow"),
    "KEEP TORSO UPRIGHT (DON'T LEAN)": ("l_hip", "r_hip", "l_shoulder", "r_shoulder"),
    "KEEP WRISTS ABOVE ELBOWS": ("l_wrist", "r_wrist", "l_elbow", "r_elbow"),
    "ELBOWS TOO FAR FORWARD (ROTATE BACK)": ("l_shoulder", "r_shoulder", "l_elbow", "r_elbow"),
    "ELBOWS TOO FAR BACK (BRING FORWARD SLIGHTLY)": ("l_shoulder", "r_shoulder", "l_elbow", "r_elbow"),
    "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)": ("l_shoulder", "r_shoulder", "l_elbow", "r_elbow"),
    "UNEVEN PRESS (BALANCE ARMS)": _BOTH_ARMS,
    "TOO LOW (LOWER BACK ROUNDING)": ("shoulder", "hip", "knee"),
    "KNEES BENDING - HINGE, DON'T SQUAT": ("hip", "knee", "ankle"),
    "STAND TALL - DON'T LEAN AT LOCKOUT": ("shoulder", "hip", "knee"),
    "MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)": ("hip", "knee", "ankle"),
    "STOP LEANING BACK (LOWER BACK STRAIN)": ("hip", "shoulder"),
    "EXTEND FULLY": ("hip", "knee", "ankle"),
    "TUCK ELBOWS (SHOULDER RISK)": ("shoulder", "elbow", "wrist", "hip"),
    "TOO WIDE (SHOULDER CAPSULE STRAIN)": ("l_wrist", "r_wrist", "l_shoulder", "r_shoulder"),
    "HIPS LIFTING OFF THE SEAT": ("hip", "shoulder"),
    "KEEP LOWER BACK PRESSED DOWN": ("shoulder", "hip", "knee"),
    "STRAIGHTEN YOUR LEGS": ("hip", "knee", "ankle"),
}

GOOD, INJURY, TECHNIQUE, RANGE, TEMPO, CAMERA, NEUTRAL = (
    "good", "injury", "technique", "range", "tempo", "camera", "neutral")
# What can spoil a rep. Range cues ("GO LOWER") and tempo cues ("LOWER SLOWLY")
# appear on every good rep, so in rep exercises they are not faults...
_REP_FAULT_CLASSES = (INJURY, TECHNIQUE)
# ...but a hold has no phases: any coloured cue there is a real posture fault.
_HOLD_FAULT_CLASSES = (INJURY, TECHNIQUE, RANGE, TEMPO)


def _is_gate(message):
    up = message.upper()
    return "NOT VISIBLE" in up or "NOT FULLY VISIBLE" in up or "CAN'T SEE" in up


def classify(message, color):
    """Sort one engine message into the class the coach reasons about."""
    if _is_gate(message):
        return CAMERA
    if message in MISHAP_EXPLANATIONS:
        return INJURY
    if message in TECHNIQUE_FAULTS:
        return TECHNIQUE
    color = tuple(color)
    if color == GREEN:
        return GOOD
    if color in (RED, ORANGE):
        return RANGE
    if color == YELLOW:
        return TEMPO
    return NEUTRAL


def to_spoken(message):
    """'KNEES CAVING IN! (PUSH OUT)' -> 'Knees caving in, push out.' Only a fallback for a
    message with no entry in coach_phrases.FAULT_PHRASES (a test guards against
    that), so a brand-new fault is spoken plainly rather than never."""
    text = message.replace("(", ", ").replace(")", "").replace(" - ", ", ")
    text = text.replace("!", "").replace(" ,", ",").strip(" ,")
    text = text.lower()
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "?")) else text + "."


def estimate_speech_seconds(text):
    return SPEECH_BASE_SECONDS + SPEECH_SECONDS_PER_WORD * len(text.split())


# --- engine lookups (lazy: the engine reads calibration files at import) -----
_ENGINE_CACHE = {}


def _engine_specs():
    if "specs" not in _ENGINE_CACHE:
        try:
            from engine import ALL_SPECS
            _ENGINE_CACHE["specs"] = ALL_SPECS
        except Exception:
            _ENGINE_CACHE["specs"] = {}
    return _ENGINE_CACHE["specs"]


def _rule_order(mode):
    """message -> position in the exercise's rule list. The engine evaluates
    rules in order and the first match wins, so this IS its priority."""
    key = ("order", mode)
    if key not in _ENGINE_CACHE:
        spec = _engine_specs().get(mode)
        order = {}
        if spec is not None:
            for i, rule in enumerate(spec.rules):
                order.setdefault(rule.message, i)
        _ENGINE_CACHE[key] = order
    return _ENGINE_CACHE[key]


def fault_visibility(message, landmarks, mode=None, side=None):
    """Lowest visibility among the joints this fault is measured from - the
    'could the camera actually see it?' half of the evidence rule."""
    if landmarks is None:
        return 1.0
    spec = _engine_specs().get(mode)
    joints = FAULT_JOINTS.get(message)
    if joints is None and spec is not None:
        joints = spec.critical or spec.reads
    if not joints:
        return 1.0
    if side not in ("l", "r"):
        side = pick_side(landmarks, list(spec.reads)) if spec is not None and spec.reads else "r"
    try:
        L = Landmarks(landmarks, side)
        return min(L.v(j) for j in joints)
    except (IndexError, KeyError):
        return 0.0


# ---------------------------------------------------------------------------
# Pacing: one sentence at a time, one line waiting, nothing played late
# ---------------------------------------------------------------------------
class SpeechQueue:
    """Decides when a line may START. Shared by the coach (which estimates how
    long each sentence lasts) and the desktop speaker in utils.py (which knows,
    because it plays the audio); WorkoutView.jsx implements the same rules
    against the browser's speechSynthesis.

    Rules:
      - nothing starts while a sentence is playing, or within `gap` seconds of
        it finishing - except an urgent (injury) line, which starts at once
      - at most ONE line waits; offering another replaces it
      - a line that has waited longer than `expiry` is dropped, never played late

    Not thread-safe by itself: utils.py wraps it in a lock.
    """

    def __init__(self, clock=time.monotonic, gap=GAP_AFTER_SPEECH_SECONDS,
                 expiry=PENDING_EXPIRY_SECONDS, estimate=None):
        self.clock = clock
        self.gap = gap
        self.expiry = expiry
        # estimate(text) -> seconds. Given: speech "finishes" by itself after
        # that long (the server's case). None: the caller reports finished().
        self.estimate = estimate
        self._pending = None
        self._pending_at = 0.0
        self._speaking = False
        self._ends_at = None
        self._ended_at = -1e9
        self.dropped = 0            # lines that expired unspoken (for tests/metrics)

    def _tick(self, now):
        if self._speaking and self._ends_at is not None and now >= self._ends_at:
            self._speaking = False
            self._ended_at = self._ends_at

    @property
    def speaking(self):
        self._tick(self.clock())
        return self._speaking

    @property
    def pending(self):
        return self._pending

    def offer(self, cue):
        """Queue a line. Replaces whatever was waiting."""
        self._pending = cue
        self._pending_at = self.clock()

    def clear(self):
        self._pending = None

    def poll(self, allow=None):
        """Returns the line to start speaking NOW, or None. `allow(cue)` is a
        last-moment veto (the coach's budget); a vetoed line keeps waiting until
        it expires."""
        now = self.clock()
        self._tick(now)
        cue = self._pending
        if cue is None:
            return None
        if now - self._pending_at > self.expiry:
            self._pending = None
            self.dropped += 1
            return None
        if not cue.get("urgent"):
            if self._speaking or now - self._ended_at < self.gap:
                return None
        if allow is not None and not allow(cue):
            return None
        self._pending = None
        self._speaking = True
        self._ends_at = now + self.estimate(cue["text"]) if self.estimate else None
        return cue

    def age(self):
        """Seconds the waiting line has waited (0 if none)."""
        return self.clock() - self._pending_at if self._pending is not None else 0.0

    def finished(self):
        """Real playback ended (desktop speaker)."""
        self._speaking = False
        self._ended_at = self.clock()


# ---------------------------------------------------------------------------
# Rep evidence
# ---------------------------------------------------------------------------
class _Tally:
    """Seconds per message over one rep (or one hold check-in)."""
    __slots__ = ("total", "visible", "cls", "good", "tempo", "span",
                 "_run_msg", "_run", "_run_visible")

    def __init__(self):
        self.total = {}       # message -> seconds seen at all
        self.visible = {}     # message -> seconds of EVIDENCE: sustained runs,
        #                       with the fault's joints visible
        self.cls = {}
        self.good = 0.0
        self.tempo = 0.0
        self.span = 0.0
        self._run_msg, self._run, self._run_visible = None, 0.0, 0.0

    def add(self, message, cls, dt, vis_ok):
        self.span += dt
        if cls in (GOOD, CAMERA, NEUTRAL):
            self.close()
            if cls == GOOD:
                self.good += dt
            return
        if message != self._run_msg:
            self.close()
            self._run_msg = message
        self._run += dt
        if vis_ok:
            self._run_visible += dt
        if cls == TEMPO:
            self.tempo += dt
        self.cls[message] = cls
        self.total[message] = self.total.get(message, 0.0) + dt

    def close(self):
        """End the current run; it becomes evidence only if it was sustained."""
        if self._run_msg is not None and self._run >= SUSTAINED_RUN_SECONDS - 1e-9:
            self.visible[self._run_msg] = self.visible.get(self._run_msg, 0.0) + self._run_visible
        self._run_msg, self._run, self._run_visible = None, 0.0, 0.0


class _Fault:
    __slots__ = ("mentions", "last_at", "clear_reps")

    def __init__(self):
        self.mentions = 0
        self.last_at = -1e9
        self.clear_reps = 0


CLEAN, FAULT, UNCLEAR, IGNORED = "clean", "fault", "unclear", "ignored"


class VoiceCoach:
    def __init__(self, clock=time.monotonic, seed=None, target_reps=None):
        self.clock = clock
        self.rng = random.Random(seed)
        # Optional rep target for the set; enables "last couple now" lines. The
        # app has no rep targets today, so nothing passes this yet.
        self.target_reps = target_reps
        self.queue = SpeechQueue(clock=clock, estimate=estimate_speech_seconds)
        # --- survives sets and exercise switches (it is about the VOICE) ---
        self._last_text = None
        self._last_pick = {}
        self._last_start_at = -1e9
        self._last_praise_at = -1e9
        self._starts = deque()              # start times within the last 60 s
        self._tokens = float(BUDGET_BURST)
        self._tokens_at = None
        self._cue_id = 0
        self._last_frame_at = None
        self._mode = None
        self.reset()

    # ------------------------------------------------------------------
    def reset(self):
        """Call on exercise switch - evidence must never mix two exercises."""
        self._new_set()
        self._gate_run = 0.0
        self._gate_clear = 0.0
        self._camera_prompted = False
        self._camera_offered_at = -1e9
        self.queue.clear()

    def _new_set(self):
        self._tally = _Tally()
        self._faults = {}                   # message -> _Fault
        self._history = deque(maxlen=SECOND_MENTION_WINDOW)   # confirmed faults per rep
        self._rep_count = 0
        self._await = None                  # spoken fault waiting to be "fixed"
        self._await_clean = 0
        self._praise_run = 0
        self._praise_target = None
        self._last_activity = None
        self._last_urgent = {}
        self._streak_msg, self._streak, self._streak_fired = None, 0, False
        self._stuck_msg, self._stuck_run, self._stuck_gap = None, 0.0, 0.0
        self._stuck_spoken = False
        self._hold_started = None

    # ------------------------------------------------------------------
    def observe(self, feedback, color, rep_completed=False, is_hold=False,
                landmarks=None, mode=None, side=None, visibility=None):
        """Feed one analysed frame. Returns a cue dict when a line should START
        being spoken now, else None.

        Cue: {"text", "kind", "urgent", "source", "id", "ttl"} - kind is one of
        injury / form / fixed / praise / milestone / camera; `urgent` lines may
        interrupt the current sentence; `ttl` is how many seconds the client may
        still hold the line before it is too stale to say.

        landmarks + mode + side let the coach check that the fault's joints were
        really visible. `visibility` overrides that with a ready-made 0..1 value
        (tests). With neither, visibility is assumed good.
        """
        now = self.clock()
        if mode is not None and mode != self._mode:
            if self._mode is not None:
                self.reset()
            self._mode = mode
        if self._last_frame_at is None:
            dt = NOMINAL_FRAME_SECONDS
        else:
            dt = min(max(now - self._last_frame_at, 0.0), MAX_FRAME_SECONDS)
        self._last_frame_at = now

        if self._last_activity is not None and now - self._last_activity > SET_BREAK_SECONDS:
            self._new_set()

        cls = classify(feedback, color)
        vis_ok = True
        if cls in (INJURY, TECHNIQUE, RANGE, TEMPO):
            vis = visibility if visibility is not None else \
                fault_visibility(feedback, landmarks, mode, side)
            vis_ok = vis >= SPEECH_MIN_VISIBILITY

        self._tally.add(feedback, cls, dt, vis_ok)

        # Each source may propose a line; the most important one is offered.
        proposal = self._camera(feedback, cls, now, dt)
        stuck = None if is_hold else self._stuck(feedback, cls, vis_ok, now, dt, mode)
        proposal = stuck or proposal

        if is_hold:
            if self._hold_started is None:
                self._hold_started = now
            if now - self._hold_started >= HOLD_CHECKIN_SECONDS:
                proposal = self._finish_rep(True, mode, now) or proposal
                self._hold_started = now
        elif rep_completed:
            self._rep_count += 1
            proposal = self._finish_rep(False, mode, now) or proposal

        urgent = self._urgent(feedback, cls, vis_ok, now)
        proposal = urgent or proposal

        if proposal is not None:
            self.queue.offer(proposal)
        return self._release(now)

    # ------------------------------------------------------------------
    # Triggers
    # ------------------------------------------------------------------
    def _camera(self, feedback, cls, now, dt):
        """One calm prompt per camera problem; nothing while it continues."""
        if cls == CAMERA:
            self._gate_run += dt
            self._gate_clear = 0.0
        else:
            self._gate_clear += dt
            if self._gate_clear >= CAMERA_FLICKER_SECONDS:
                self._gate_run = 0.0
            if self._gate_clear >= CAMERA_CLEAR_SECONDS:
                self._camera_prompted = False
        if (cls != CAMERA or self._camera_prompted
                or self._gate_run < CAMERA_PROMPT_SECONDS
                or now - self._camera_offered_at <= PENDING_EXPIRY_SECONDS):
            return None
        self._camera_offered_at = now
        text = self._pick(CAMERA_PHRASES[camera_area(feedback)])

        def commit(_t):
            self._camera_prompted = True
        return {"text": text, "kind": "camera", "urgent": False, "source": None,
                "_commit": commit}

    def _urgent(self, feedback, cls, vis_ok, now):
        """An injury fault held for URGENT_STREAK visible frames interrupts at
        once - waiting for the rep to end is the wrong trade-off for "your back
        is rounding". Still bound by the per-fault cap and its own cooldown."""
        if cls != INJURY or not vis_ok:
            self._streak_msg, self._streak, self._streak_fired = None, 0, False
            return None
        if feedback == self._streak_msg:
            self._streak += 1
        else:
            self._streak_msg, self._streak, self._streak_fired = feedback, 1, False
        if (self._streak < URGENT_STREAK or self._streak_fired
                or now - self._last_urgent.get(feedback, -1e9) < URGENT_COOLDOWN_SECONDS
                or now - self._last_start_at < URGENT_MIN_GAP_SECONDS
                or not self._eligible(feedback, now, mid_rep=True)):
            return None
        self._streak_fired = True
        return self._correction(feedback, urgent=True)

    def _stuck(self, feedback, cls, vis_ok, now, dt, mode):
        """A technique fault held ~3 s without the rep completing: the athlete
        is stuck in it, so do not wait for a rep end that may not come. Range
        cues are excluded - the engine shows them at the rest position too, so
        'held for 3 s' would just mean 'standing still'."""
        if cls == TECHNIQUE and vis_ok:
            if feedback == self._stuck_msg:
                self._stuck_run += dt + self._stuck_gap
            else:
                self._stuck_msg, self._stuck_run = feedback, dt
            self._stuck_gap = 0.0
        elif self._stuck_msg is not None:
            self._stuck_gap += dt
            if self._stuck_gap > STUCK_GAP_SECONDS:
                self._stuck_msg, self._stuck_run, self._stuck_gap = None, 0.0, 0.0
        if (self._stuck_msg is None or self._stuck_spoken
                or self._stuck_run < STUCK_SECONDS
                or not self._eligible(self._stuck_msg, now, mid_rep=True)):
            return None
        self._stuck_spoken = True
        return self._correction(self._stuck_msg)

    # ------------------------------------------------------------------
    # Rep judgement
    # ------------------------------------------------------------------
    def _judge(self, tally, is_hold, mode):
        """-> (verdict, confirmed faults by priority, faults merely glimpsed)."""
        tally.close()
        if tally.span < MIN_REP_SECONDS:
            return IGNORED, [], []
        fault_classes = _HOLD_FAULT_CLASSES if is_hold else _REP_FAULT_CLASSES
        faults = {m: s for m, s in tally.total.items() if tally.cls[m] in fault_classes}
        active = tally.good + sum(faults.values()) + (0.0 if is_hold else tally.tempo)
        if is_hold and active < HOLD_MIN_JUDGED_SHARE * tally.span:
            return IGNORED, [], []       # not in the hold (resting / out of view)

        confirmed, held = [], []
        for m, seconds in faults.items():
            if seconds >= HELD_MIN_SECONDS and seconds / active >= HELD_SHARE:
                held.append(m)
            seen = tally.visible.get(m, 0.0)
            if seen >= CONFIRM_MIN_SECONDS and seen / active >= CONFIRM_SHARE:
                confirmed.append(m)
        if confirmed:
            order = _rule_order(mode)
            confirmed.sort(key=lambda m: (m not in MISHAP_EXPLANATIONS,
                                          order.get(m, 999), -tally.visible[m]))
            return FAULT, confirmed, held
        if held:
            return UNCLEAR, [], held
        if is_hold:
            return (CLEAN if tally.good / active >= HOLD_CLEAN_SHARE else UNCLEAR), [], []
        if tally.good > 0:
            return CLEAN, [], []

        # The rep counted but never showed the target position and no fault
        # explains why: it was cut short. The range cue that dominated says how.
        ranges = [m for m in tally.total if tally.cls[m] == RANGE]
        if ranges:
            top = max(ranges, key=lambda m: tally.visible.get(m, 0.0))
            seen = tally.visible.get(top, 0.0)
            if (seen >= CONFIRM_MIN_SECONDS
                    and seen / sum(tally.total[m] for m in ranges) >= CONFIRM_SHARE):
                return FAULT, [top], [top]
        return UNCLEAR, [], []

    def _finish_rep(self, is_hold, mode, now):
        """A rep (or hold check-in) just ended: judge it, update what the coach
        remembers, and return the ONE line worth saying about it, if any."""
        tally, self._tally = self._tally, _Tally()
        self._stuck_msg, self._stuck_run, self._stuck_gap = None, 0.0, 0.0
        self._stuck_spoken = False
        verdict, confirmed, held = self._judge(tally, is_hold, mode)
        if verdict == IGNORED:
            return None
        self._last_activity = now
        self._history.append(set(confirmed))

        for key, fault in self._faults.items():
            if key in confirmed:
                # Came back after staying away long enough: unmute it.
                if (fault.mentions >= MAX_MENTIONS_PER_SET
                        and fault.clear_reps >= MUTE_RESET_CLEAN_REPS):
                    fault.mentions = 0
                fault.clear_reps = 0
            elif key not in held:
                fault.clear_reps += 1

        if verdict != CLEAN:
            self._praise_run = 0
            self._await_clean = 0
            # Several faults at once: only the highest-priority one that the
            # caps still allow is spoken.
            for key in confirmed:
                if self._eligible(key, now):
                    return self._correction(key)
            return None

        self._praise_run += 1
        if self._await is not None:
            self._await_clean += 1
            if self._await_clean >= FIXED_CLEAN_REPS:
                return self._simple(FIXED_PHRASES, "fixed", source=self._await,
                                    on_commit=self._clear_await)

        if self._praise_target is None:
            self._praise_target = self.rng.choice(
                PRAISE_EVERY_CHECKINS if is_hold else PRAISE_EVERY_REPS)

        if not is_hold:
            if (self.target_reps and self._rep_count == self.target_reps - 2
                    and self.target_reps > 4):
                self._praise_run, self._praise_target = 0, None
                return self._simple(LAST_REPS_PHRASES, "praise", on_commit=self._praised)
            if self._rep_count % MILESTONE_EVERY_REPS == 0:
                self._praise_run, self._praise_target = 0, None
                text = self._pick(MILESTONE_PHRASES).format(n=self._rep_count)
                return {"text": text, "kind": "milestone", "urgent": False,
                        "source": None, "_commit": self._praised}

        # A streak that comes due too soon after the last praise is not lost:
        # it is said at the first clean rep once enough time has passed.
        to_milestone = MILESTONE_EVERY_REPS - self._rep_count % MILESTONE_EVERY_REPS
        if (self._praise_run >= self._praise_target
                and now - self._last_praise_at >= PRAISE_MIN_GAP_SECONDS
                and (is_hold or to_milestone > MILESTONE_QUIET_REPS)):
            self._praise_run, self._praise_target = 0, None
            return self._simple(PRAISE_HOLD_PHRASES if is_hold else PRAISE_REP_PHRASES,
                                "praise", on_commit=self._praised)
        return None

    def _praised(self, t):
        self._last_praise_at = t

    def _clear_await(self, _t):
        self._await, self._await_clean = None, 0
        self._praise_run, self._praise_target = 0, None
        self._last_praise_at = _t          # "that's better" is praise too

    # ------------------------------------------------------------------
    # Anti-nagging
    # ------------------------------------------------------------------
    def _eligible(self, key, now, mid_rep=False):
        """May this fault be spoken (again) under the per-fault cap?"""
        fault = self._faults.get(key)
        if fault is None or fault.mentions == 0:
            return True
        if fault.mentions >= MAX_MENTIONS_PER_SET:
            return False
        if now - fault.last_at < SECOND_MENTION_MIN_SECONDS:
            return False
        if mid_rep:
            # The rep in progress counts as one sighting; look at the reps
            # before it for the other(s).
            recent = list(self._history)[-(SECOND_MENTION_WINDOW - 1):]
            seen = 1 + sum(key in rep for rep in recent)
        else:
            seen = sum(key in rep for rep in self._history)
        return seen >= SECOND_MENTION_REPS

    def _pick(self, pool):
        """A sentence from the pool: never the one just spoken (whatever it was
        about), and not the one last used from this pool if there is a choice."""
        choices = [p for p in pool if p != self._last_text and p != self._last_pick.get(id(pool))]
        if not choices:
            choices = [p for p in pool if p != self._last_text] or list(pool)
        text = self.rng.choice(choices)
        self._last_pick[id(pool)] = text
        return text

    def _correction(self, key, urgent=False):
        fault = self._faults.setdefault(key, _Fault())
        entry = FAULT_PHRASES.get(key)
        pool = entry["again" if fault.mentions >= 1 else "first"] if entry else [to_spoken(key)]

        def commit(t):
            fault.mentions += 1
            fault.last_at = t
            fault.clear_reps = 0
            self._await, self._await_clean = key, 0
            self._praise_run = 0
            if urgent:
                self._last_urgent[key] = t
        return {"text": self._pick(pool),
                "kind": "injury" if key in MISHAP_EXPLANATIONS else "form",
                "urgent": urgent, "source": key, "_commit": commit}

    def _simple(self, pool, kind, source=None, on_commit=None):
        return {"text": self._pick(pool), "kind": kind, "urgent": False,
                "source": source, "_commit": on_commit}

    # ------------------------------------------------------------------
    # Budget + release
    # ------------------------------------------------------------------
    def _refill(self, now):
        if self._tokens_at is not None:
            self._tokens = min(float(BUDGET_BURST),
                               self._tokens + (now - self._tokens_at) / BUDGET_SECONDS_PER_UTTERANCE)
        self._tokens_at = now
        while self._starts and now - self._starts[0] >= 60.0:
            self._starts.popleft()

    def _budget_allows(self, cue):
        if cue.get("urgent"):
            return len(self._starts) < HARD_MAX_PER_MINUTE
        if len(self._starts) >= HARD_MAX_PER_MINUTE - URGENT_RESERVE:
            return False
        return self._tokens >= 1.0

    def _release(self, now):
        self._refill(now)
        if self.queue.pending is None:
            return None
        waited = self.queue.age()
        item = self.queue.poll(allow=self._budget_allows)
        if item is None:
            return None
        # An injury interrupt may overdraw the soft budget; it still costs.
        self._tokens = max(self._tokens - 1.0, -1.0)
        self._starts.append(now)
        self._last_start_at = now
        self._last_text = item["text"]
        if item.get("_commit"):
            item["_commit"](now)
        self._cue_id += 1
        return {"text": item["text"], "kind": item["kind"], "urgent": item["urgent"],
                "source": item["source"], "id": self._cue_id,
                "ttl": round(max(PENDING_EXPIRY_SECONDS - waited, 0.5), 2)}
