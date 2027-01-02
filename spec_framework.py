"""The declarative core: an exercise is DATA (metrics, rep phases, ordered fault
rules), and one shared evaluator runs all of them.

Why this exists: the original engine.py hand-wrote one analyzer per exercise.
At ten exercises that was ~450 lines of near-identical structure - read
landmarks, compute a couple of angles, run an if/elif ladder, format telemetry -
and any shared bug (right-side-only landmark reads, missing visibility checks)
had to be fixed in ten places. At twenty-two it would have been ~1000 more.
Here every exercise supplies only what actually differs between exercises, and
cross-cutting concerns - side selection, visibility gating, rep counting, fault
priority - are implemented once and therefore behave identically everywhere.
"""
import math
from dataclasses import dataclass, field
from typing import Callable, Optional

from pose_math import SIDED, Landmarks, calculate_angle, pick_side

# OpenCV BGR tuples - the web layer converts these to CSS in server.py.
WHITE = (255, 255, 255)
GREEN = (0, 255, 0)
RED = (0, 0, 255)
ORANGE = (0, 165, 255)
YELLOW = (0, 255, 255)

# --- Robustness for real webcams (see tests/test_robustness.py) ---------------
# MediaPipe always returns all 33 landmarks and GUESSES the ones it cannot see.
# These checks stop those guesses from becoming phantom reps and
# impossible angles. They are on for the app and off for the parity build
# (spec.robust = False), which must reproduce the original engine exactly.
#
# 1. Every joint an exercise COUNTS REPS WITH (spec.critical) must be seen on
#    its own - not just on average - and must be inside the picture. The old
#    mean-visibility gate let a clearly visible hip and shoulder "carry" an ankle
#    that was off-screen. Other joints (e.g. the hips during a seated press) may
#    be out of view; the existing mean gate still covers them.
JOINT_MIN_VISIBILITY = 0.25
FRAME_MARGIN = 0.03            # landmarks may sit this far outside 0..1
# ...but a joint just past the edge that MediaPipe is still confident about
# (hands above the frame at the top of a press: 0.41-0.69) is extrapolated
# reliably, so being off-frame only counts when confidence is also below this.
# Truly hidden joints (feet below a laptop camera) sit near 0.00.
OFFFRAME_MIN_VISIBILITY = 0.40
# 2. Entering the worked position (the bottom of a squat, the top of a curl)
#    only counts after it is held this many frames in a row, so one glitchy
#    frame can't start a phantom rep. Returning to the start is NOT delayed:
#    real reps often pass through the top in a single frame.
REP_CONFIRM_FRAMES = 2
# 3. Which body side is read only flips after the other side has looked better
#    for this many frames, instead of flickering frame to frame.
SIDE_SWITCH_FRAMES = 6
# 4. A rep must START from the rest position. Several specs began in their
#    worked stage, so simply standing with arms by your sides counted a rep
#    before any lift (curls, lateral raises, pull-ups), and a clip that opens at
#    the top of a hip thrust counted the first lowering as a full rep. In the
#    robust build, the worked stage can only be entered once the rest position
#    has actually been seen - except for exercises whose natural start IS the
#    worked position (spec.starts_in_work: the shoulder press begins with the
#    weights at the shoulders).
# 5. A limb pointing at the camera (see robust_angle). A 2D joint angle is
#    measured between the two segments' directions IN THE PICTURE. When one
#    segment points at the lens its picture shrinks to a few pixels and its
#    direction flips within one frame: a front-view curl read elbow 171 -> 175
#    -> 6 deg in two frames (btc_bc38) and a front-view squat's knee 164 -> 33
#    deg (crawl_sq3), which reads as an instant rep - "too quick" tempo, stages
#    and depth from one frame. Each segment's projected length is compared with
#    the longest it has recently been (its learned length); the ratio r says
#    how far it is turned out of the picture. While r is small the angle is
#    estimated as if the OTHER segment stays in the picture plane:
#    cos(angle) = cos(2D angle) * r, the exact 3D angle in that case, which
#    passes smoothly through 90 deg as the segment swings through the camera
#    axis. (MediaPipe's own z is no help here: on btc_bc38 it puts the hanging
#    forearm 50 deg toward the camera, so a 3D angle from it reads 85-155 deg
#    with the arm straight.)
#    - r < SEG_DEGENERATE: the 2D direction is noise; the estimate is used.
#    - On the way in it is blended with the 2D angle between SEG_DEGENERATE and
#      SEG_BLEND_TO. Both lie under 0.5625, the most a straight segment can
#      shrink from turning WITHIN the picture (x and y are normalised by the two
#      sides of a 16:9 frame), so a limb that only rotates in the picture plane,
#      as in a side view, keeps its plain 2D angle.
#    - A segment that comes OUT of the degenerate zone pointing the opposite way
#      to how it went in (the thigh of a front-view squat: up from the knee
#      before, down after) has passed through the camera axis and points away
#      behind the joint. There even a moderately short segment gives a wrong 2D
#      angle - at the bottom of a deep front squat the hips sit below the knees
#      and the knee reads 7 deg in 2D against ~60 estimated, with the thigh at
#      0.67 of its standing length - so the estimate is kept, fading out between
#      SEG_FLIP_FULL and SEG_FLIP_EXIT, until the segment is back to nearly full
#      length or flips back. (Keeping it after EVERY degenerate passage, flipped
#      or not, lost reps: a 45-degree squat's thigh rarely got back over 0.95,
#      so the knee never read straight again - crawl_sq8 4 -> 1 reps.)
#    The learned length is a running maximum of a 5-frame median (one glitch
#    frame cannot set it) relaxing by SEG_LEN_DECAY a frame, so stepping back
#    from the camera re-baselines it; ratios are also taken relative to the
#    joint's longer segment, so a zoom cut is not foreshortening (see
#    _joint_angle). Only the curl elbow and the squat knee use
#    it (exercise_specs fs_angle): bench presses, push-ups, pulldowns and the
#    press, filmed end-on or at 45 degrees with a segment foreshortened most of
#    the time, have thresholds tuned on the 2D angle and counted worse with it.
#    Off in the parity build and whenever spec.robust is off.
SEG_DEGENERATE = 0.30
SEG_BLEND_TO = 0.50
SEG_FLIP_FULL = 0.70
SEG_FLIP_EXIT = 0.95
SEG_LEN_DECAY = 0.997


def _segment(L, S, joint, end):
    """(r, unit direction) of the segment joint->end (resolved landmark names):
    r is its projected length over its learned length. Learned at most once
    per frame, however many angles use the segment."""
    st = S.setdefault(f"_seg:{joint}:{end}", {"buf": [], "ref": None, "frame": None, "r": 1.0, "dir": None})
    frame = S.get("_frame")
    if frame is None or st["frame"] != frame:
        st["frame"] = frame
        dx, dy = L.x(end) - L.x(joint), L.y(end) - L.y(joint)
        length = math.hypot(dx, dy)
        if length > 1e-9:
            st["dir"] = (dx / length, dy / length)
        buf = st["buf"]
        buf.append(length)
        del buf[:-5]
        if len(buf) == 5:
            med = sorted(buf)[2]
            ref = st["ref"]
            st["ref"] = ref = med if ref is None or med >= ref else ref + (med - ref) * (1 - SEG_LEN_DECAY)
            st["r"] = min(1.0, length / ref) if ref > 1e-9 else 1.0
    return st["r"], st["dir"]


def _foreshortening(S, key, r, direction):
    """Weight of the foreshortening estimate for one segment of one joint
    angle, from its scale-corrected length ratio r (check 5)."""
    st = S.setdefault(key, {"deg": False, "flip": False, "dir": None})
    if r < SEG_DEGENERATE:
        st["deg"] = True
    else:
        if st["deg"]:
            st["deg"] = False
            before = st["dir"]
            if before and direction and before[0] * direction[0] + before[1] * direction[1] < 0:
                st["flip"] = not st["flip"]
        if st["flip"] and r > SEG_FLIP_EXIT:
            st["flip"] = False
        st["dir"] = direction
    if st["deg"]:
        return 1.0
    if st["flip"]:
        w = (SEG_FLIP_EXIT - r) / (SEG_FLIP_EXIT - SEG_FLIP_FULL)
    else:
        w = (SEG_BLEND_TO - r) / (SEG_BLEND_TO - SEG_DEGENERATE)
    return max(0.0, min(1.0, w))


def _joint_angle(L, S, a, b, c):
    """Angle a-b-c (resolved names), corrected for a segment pointing at the
    camera (check 5)."""
    flat = float(calculate_angle(L.p(a), L.p(b), L.p(c)))
    (r1, d1), (r2, d2) = _segment(L, S, b, a), _segment(L, S, b, c)
    # Each ratio is taken relative to the longer segment's (median of 5
    # frames): when BOTH stay short together the camera zoomed out or the
    # lifter stepped back, and nothing is foreshortened (crawl_sq8: a zoom cut
    # left the standing shin at 0.37 of its learned length and the knee read
    # 136 deg standing straight). The median keeps a one-frame glitch that
    # shrinks both (btc_bc34: elbow 12 -> 123 -> 23 deg) from passing as one.
    ks = S.setdefault(f"_fsk:{a}:{b}:{c}", [])
    ks.append(max(r1, r2))
    del ks[:-5]
    k = max(sorted(ks)[len(ks) // 2], 1e-6)
    r1, r2 = min(1.0, r1 / k), min(1.0, r2 / k)
    w1 = _foreshortening(S, f"_fs:{a}:{b}:{c}:1", r1, d1)
    w2 = _foreshortening(S, f"_fs:{a}:{b}:{c}:2", r2, d2)
    w, r = (w1, r1) if w1 >= w2 else (w2, r2)
    if w <= 0.0:
        return flat
    est = math.degrees(math.acos(max(-1.0, min(1.0, math.cos(math.radians(flat)) * r))))
    return flat + w * (est - flat)


def robust_angle(a, b, c):
    """pose_math.angle() for the app build: the joint angle at b on the side
    being read, corrected for foreshortening (check 5). The other side is
    tracked too, so its learned lengths are current if the reading side
    switches."""
    def on(side):
        return tuple(f"{side}_{n}" if n in SIDED else n for n in (a, b, c))

    def fn(L, M, S, P):
        if S.get("_frame") is None:     # spec.robust is off: the plain 2D angle
            return calculate_angle(*(L.p(n) for n in on(L.side)))
        _joint_angle(L, S, *on("l" if L.side == "r" else "r"))
        return _joint_angle(L, S, *on(L.side))
    return fn


def _hidden(L, name):
    """True if MediaPipe is only guessing this joint: low visibility, or outside
    the picture."""
    v = L.v(name)
    if v < JOINT_MIN_VISIBILITY:
        return True
    off_frame = (not (-FRAME_MARGIN <= L.x(name) <= 1 + FRAME_MARGIN)
                 or not (-FRAME_MARGIN <= L.y(name) <= 1 + FRAME_MARGIN))
    return off_frame and v < OFFFRAME_MIN_VISIBILITY


def _adaptive_thresholds(a, M, S, P=None):
    """Update the running range of `a.metric` and return (rest_thr, work_thr),
    or None while the observed range is still below `a.min_range`. The rest
    threshold is bounded by the spec param `a.rest_limit`, if set."""
    thr = _learned_thresholds(a, M, S)
    if thr is None or not a.rest_limit or P is None:
        return thr
    rest, work = thr
    limit = P[a.rest_limit]
    return (min(rest, limit) if a.work_high else max(rest, limit)), work


def _learned_thresholds(a, M, S):
    """The (rest_thr, work_thr) pair learned from the observed range alone."""
    buf = S.setdefault("_ad_buf", [])
    buf.append(float(M[a.metric]))
    del buf[:-5]
    if len(buf) < 5:
        return None     # a median of one or two frames is no glitch filter
    v = sorted(buf)[len(buf) // 2]
    if a.window:
        recent = S.setdefault("_ad_win", [])
        recent.append(v)
        del recent[:-a.window]
        hi, lo = max(recent), min(recent)
        S["_ad_hi"], S["_ad_lo"] = hi, lo
        span = hi - lo
        if span < a.min_range:
            return None
        if a.work_high:
            return lo + a.frac * span, hi - a.frac * span
        return hi - a.frac * span, lo + a.frac * span
    hi, lo = S.get("_ad_hi"), S.get("_ad_lo")
    if hi is None:
        hi, lo = v, v
    if v >= hi:
        hi = v
    else:
        hi += (v - hi) * (1 - a.decay)
    if v <= lo:
        lo = v
    else:
        lo += (v - lo) * (1 - a.decay)
    S["_ad_hi"], S["_ad_lo"] = hi, lo
    span = hi - lo
    if span < a.min_range:
        return None
    if a.work_high:
        return lo + a.frac * span, hi - a.frac * span
    return hi - a.frac * span, lo + a.frac * span


def _joint_names(names):
    out = []
    for n in names:
        base = n[2:] if n[:2] in ("l_", "r_") else n     # "l_wrist" -> "wrist"
        pretty = _PRETTY_JOINT.get(base, base.replace("_", " "))
        if pretty not in out:
            out.append(pretty)
    return out


_PRETTY_JOINT = {"ankle": "feet", "heel": "feet", "foot": "feet", "knee": "knees",
                 "hip": "hips", "shoulder": "shoulders", "elbow": "elbows", "wrist": "hands"}


@dataclass
class Rule:
    """One feedback branch. `when(M, P)` receives the frame's metrics (plus the
    current rep stage as M["_stage"]) and the exercise's calibrated parameters.

    Rules are evaluated in order and the FIRST match wins, which is what encodes
    clinical priority: a fault that risks injury must be listed above a message
    that is merely coaching depth or tempo, or it will be masked by it.
    """
    when: Callable
    message: str
    color: tuple = WHITE


@dataclass
class RepPhase:
    """Two-state rep machine.

    `rest_when` returns the athlete to the un-worked position; `work_when` moves
    them into the worked position. A rep is counted on the worked -> rest
    transition (server.py owns the counting; this only owns the state).

    require_prev=True means the worked transition only fires from the rest
    stage, which stops a rep being counted when the athlete never fully returned
    to the start. A few of the original analyzers omitted that guard; each spec
    below records which, so the migration stays behaviour-identical and the
    guard can be turned on later as a deliberate, measurable change.
    """
    rest_when: Callable
    work_when: Callable
    rest_stage: str = "UP"
    work_stage: str = "DOWN"
    require_prev: bool = True
    initial: str = "UP"
    # Optional: learn the rep thresholds from the range this user actually
    # moves through on this camera (see AdaptiveRange). None = fixed only.
    adaptive: Optional["AdaptiveRange"] = None


@dataclass
class AdaptiveRange:
    """Self-calibrating rep thresholds.

    The fixed thresholds come from ONE golden recording, filmed from one angle.
    A joint angle measured in 2D depends on where the camera stands: on the
    held-out clips the same leg extension spans 37-105 deg from one 45-degree
    view and 104-163 deg from another, and a side-on hammer curl spans
    67-145 deg against fixed thresholds of 40/150 - so those clips counted zero
    reps. Here the rep metric's own running min and max are tracked (over a
    5-frame median, so one glitch frame cannot stretch the range), and once
    the athlete has moved through at least `min_range` degrees the rest/work
    thresholds sit `frac` of that range in from each end. Below `min_range`
    (standing still, the start of the first rep) the fixed thresholds apply, so
    jitter never counts a rep. Only the COUNTING adapts: form rules still use
    their absolute limits.
    """
    metric: str
    work_high: bool          # True when the worked position is the HIGH end
    min_range: float = 35.0
    frac: float = 0.30
    decay: float = 0.997     # how fast an extreme relaxes back toward the signal
    # If > 0: use the extremes of the last `window` frames instead of decaying
    # ones, so a position held before the set (sitting deep while setting up a
    # hip thrust) is forgotten within a few seconds instead of holding the
    # learned range open long enough to miss shallower reps.
    window: int = 0
    # Optional: name of a spec param the learned REST threshold may never be
    # easier than (never below it when the rest end is high, never above it
    # when low). Without it, fidgeting before a set - adjusting a machine seat,
    # levers moving - teaches a small range and counts as reps: a machine press
    # counted 6 phantom reps at elbow 79-103 deg during setup. With it, a
    # counted rep must still return all the way to a real start position.
    rest_limit: str = ""


@dataclass
class ExerciseSpec:
    id: str
    name: str
    # Semantic landmark names (pose_math naming) this exercise's maths depends
    # on. Used both to pick the better-visible body side and to gate feedback.
    reads: tuple = ()
    side: str = "r"                     # "r", "l", or "auto"
    # Below this mean visibility for `reads`, the analyzer refuses to give form
    # feedback and asks the user to fix their camera instead. MediaPipe always
    # emits a full 33-point skeleton, interpolating landmarks it cannot actually
    # see - so without this gate an occluded joint produces a confident,
    # completely invented angle. Several golden recordings sit at 0.1 visibility
    # on the very joint their exercise is about; this is what stops the app
    # inventing feedback in that situation.
    min_visibility: float = 0.0
    gate_message: str = "ADJUST CAMERA - BODY NOT FULLY VISIBLE"
    metrics: dict = field(default_factory=dict)
    params: dict = field(default_factory=dict)
    rep: Optional[RepPhase] = None
    rules: list = field(default_factory=list)
    default: tuple = ("READY", WHITE)
    telemetry: list = field(default_factory=list)
    # Provenance of this exercise's thresholds: "golden" (derived from its
    # golden_dataset recording), "fallback" (recording was unusable, thresholds
    # come from documented ranges), or "mixed".
    calibration_source: str = "golden"
    # Webcam robustness checks (see the constants at the top). Off only for the
    # parity build that must match the original engine frame for frame.
    robust: bool = True
    # Joints the rep angle is built from; hidden ones pause tracking. Empty =
    # every joint in `reads`.
    critical: tuple = ()
    # True when a set naturally begins in the worked stage (see check 4).
    starts_in_work: bool = False
    calibration_notes: str = ""
    # The calibration.Calibration records behind this spec's thresholds (side
    # used, visibility on both sides, range of motion, label, value).
    calibrations: list = field(default_factory=list)
    # Draft specs stay defined but are not offered in the UI or routed by the
    # server until they have been tuned and validated against their recording.
    enabled: bool = True

    def initial_state(self):
        return {"stage": self.rep.initial if self.rep else None, "vars": {}}


def analyze(spec, landmarks, state):
    """Evaluate one frame against one spec.

    Returns (feedback, color, state, telemetry). `state` is mutated in place and
    returned for convenience; callers keep one per connection per exercise.
    """
    if state is None or state.get("stage", "__missing__") == "__missing__":
        state = spec.initial_state()
    S = state.setdefault("vars", {})
    if spec.robust:
        # Frames analysed, including those a hidden joint pauses: robust_angle
        # learns once per frame, and a metric can tell tracking was lost.
        S["_frame"] = S.get("_frame", 0) + 1

    if spec.side == "auto":
        side = pick_side(landmarks, list(spec.reads))
        if spec.robust:
            current = state.get("side") or side
            # A near-tie (sides within 0.05) is no evidence for EITHER side, so
            # it keeps the current one. pick_side's tie answer is its default
            # ("r"); counted as a vote, five near-ties in a row on a plank
            # (frames 1-5 of Plank.csv, left slightly better every time) forced
            # a switch to the far, mis-tracked right side, whose hip read
            # 66-77 deg on a body that was level.
            side = pick_side(landmarks, list(spec.reads), default=current)
            if side != current:
                S["_side_votes"] = S.get("_side_votes", 0) + 1
                if S["_side_votes"] >= SIDE_SWITCH_FRAMES:
                    current, S["_side_votes"] = side, 0
            else:
                S["_side_votes"] = 0
            state["side"] = side = current
    else:
        side = spec.side
    L = Landmarks(landmarks, side)

    # --- visibility gate -------------------------------------------------
    if spec.min_visibility > 0 and spec.reads:
        seen = L.mean_visibility(list(spec.reads))
        if seen < spec.min_visibility:
            missing = sorted(spec.reads, key=lambda n: L.v(n))[:2]
            pretty = " / ".join(n.replace("_", " ") for n in missing)
            return (
                f"{spec.gate_message} ({pretty})",
                YELLOW,
                state,
                [f"Visibility: {seen:.2f} (need {spec.min_visibility:.2f})"],
            )
        if spec.robust:
            unseen = [n for n in (spec.critical or spec.reads) if _hidden(L, n)]
            if unseen:
                S["_stage_votes"] = 0   # a hidden joint never confirms a rep
                names = _joint_names(unseen)
                return (
                    f"STEP BACK - CAN'T SEE YOUR {' / '.join(names[:2]).upper()}",
                    YELLOW,
                    state,
                    [f"Not in view: {', '.join(names)}"],
                )

    # --- metrics ---------------------------------------------------------
    P = spec.params
    M = {}
    for name, fn in spec.metrics.items():
        M[name] = fn(L, M, S, P)

    # --- rep phase -------------------------------------------------------
    if spec.rep:
        stage = state.get("stage") or spec.rep.initial
        r = spec.rep
        wanted = stage
        is_rest, is_work = r.rest_when, r.work_when
        thr = _adaptive_thresholds(r.adaptive, M, S, P) if r.adaptive and spec.robust else None
        if thr:
            rest_thr, work_thr = thr
            v = M[r.adaptive.metric]
            if r.adaptive.work_high:
                is_rest, is_work = (lambda M, P: v < rest_thr), (lambda M, P: v > work_thr)
            else:
                is_rest, is_work = (lambda M, P: v > rest_thr), (lambda M, P: v < work_thr)
        if is_rest(M, P):
            wanted = r.rest_stage
            S["_seen_rest"] = True
        elif (is_work(M, P) and (not r.require_prev or stage == r.rest_stage)
              and (not spec.robust or spec.starts_in_work or S.get("_seen_rest"))):
            wanted = r.work_stage
        if not spec.robust:
            stage = wanted
        elif wanted != stage and wanted == r.work_stage:
            votes = S.get("_stage_votes", 0) + 1 if S.get("_stage_wanted") == wanted else 1
            S["_stage_wanted"], S["_stage_votes"] = wanted, votes
            if votes >= REP_CONFIRM_FRAMES:
                stage, S["_stage_votes"] = wanted, 0
        else:
            stage, S["_stage_votes"] = wanted, 0
        state["stage"] = stage
        M["_stage"] = stage
    else:
        M["_stage"] = None

    M["_side"] = side

    # Expose this frame's numeric metrics so the server can record the actual
    # measured value behind a fault (e.g. "knee angle 63 deg") for the report.
    state["metrics"] = {k: float(v) for k, v in M.items()
                        if not k.startswith("_") and isinstance(v, (int, float))}

    # --- ordered fault / feedback rules ----------------------------------
    feedback, color = spec.default
    for rule in spec.rules:
        if rule.when(M, P):
            feedback, color = rule.message, rule.color
            break

    # A RED fault may come from a secondary joint MediaPipe is only guessing
    # (e.g. the hip behind a desk during curls - which once produced an
    # impossible "elbow 123 deg forward"). Reps still count off the critical
    # joints, but an injury warning is never raised from a guessed joint.
    if spec.robust and spec.critical and color == RED:
        guessed = [n for n in spec.reads if n not in spec.critical and _hidden(L, n)]
        if guessed:
            names = _joint_names(guessed)
            feedback, color = f"STEP BACK - CAN'T SEE YOUR {' / '.join(names[:2]).upper()}", YELLOW

    telemetry = [t(M, P) for t in spec.telemetry]
    return feedback, color, state, telemetry
