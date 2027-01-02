"""All 22 exercises, as data.

Each spec declares only what is specific to that movement: which joints to
measure, what counts as a rep, and an ORDERED list of fault rules. Everything
else - side selection, visibility gating, rep state, fault priority, telemetry
formatting - lives once in spec_framework.analyze().

Rule ordering is the safety-critical part of a spec. The first matching rule
wins, so anything that carries genuine injury risk is listed above anything that
is merely coaching depth or tempo; otherwise a dangerous position gets masked by
a benign "go lower" message on the same frame.
"""
import math
from dataclasses import replace as dc_replace

from calibration import build_phase_reference, calibrate_angle, calibrate_metric, measure_visibility
from injury_knowledge import MISHAP_EXPLANATIONS
from pose_math import (
    angle, asymmetry, bilateral_angle, bilateral_y_diff, binned_deviation,
    calculate_angle, gap, hand_spread, hand_spread_value, hip_sag, lean, midpoint_lean, running_extreme,
    side_angle, signed_back_lean,
    min_visibility, smoothed, torso_length, visibility, width_ratio, x_gap, y_diff, z_diff,
)
from spec_framework import (GREEN, ORANGE, RED, WHITE, YELLOW, AdaptiveRange, ExerciseSpec,
                            RepPhase, Rule, robust_angle)

# Which golden_dataset recording each exercise is calibrated from and validated
# against. Kept as one map so the test suite, the calibration report and the
# specs themselves cannot drift apart.
GOLDEN_CSV = {
    "SQUAT": "Squats.csv", "PLANK": "Plank.csv", "DIP": "Tricep dips.csv",
    "PUSHUP": "Pushups.csv", "PULLUP": "Pullups.csv", "TWIST": "Russian twists.csv",
    "BICEP": "Barbell bicep curl.csv", "HAMMER": "Hammer curl.csv",
    "LATERAL": "Lateral raise.csv", "PRESS": "Shoulder press.csv",
    "BENCH": "Benchpress.csv", "INCLINE": "Inclined bench press.csv",
    "DECLINE": "Decline bench press.csv", "FLY": "Chest fly machine.csv",
    "DEADLIFT": "Deadlift.csv", "RDL": "Romanian deadlifts.csv",
    "HIPTHRUST": "Hip Thrust.csv", "PULLDOWN": "Lat pulldown.csv",
    "TBAR": "T bar row.csv", "LEGEXT": "Leg extension.csv",
    "LEGRAISE": "Leg raises.csv", "PUSHDOWN": "Tricep pushdowns.csv",
}

ARM = ("shoulder", "elbow", "wrist")

# Exercises whose set naturally begins in the WORKED stage of their rep counter.
# A conventional deadlift starts on the floor - its worked stage - so the
# first pull to lockout is a rep even though the athlete was never seen standing.
STARTS_IN_WORK = {"PRESS", "DEADLIFT"}

# The joints each exercise's REP ANGLE is built from. If any of these is hidden
# or out of the picture, tracking pauses ("step back") instead of counting reps
# from MediaPipe's guesses. Joints used only by secondary checks are left out on
# purpose - e.g. the hips during a seated shoulder press are often off-screen.
CRITICAL_JOINTS = {
    "SQUAT": ("hip", "knee", "ankle"), "LEGEXT": ("hip", "knee", "ankle"),
    "PLANK": ("shoulder", "hip", "knee"), "TWIST": ("shoulder", "hip", "knee"),
    "RDL": ("shoulder", "hip", "knee"), "HIPTHRUST": ("shoulder", "hip", "knee"),
    "LEGRAISE": ("shoulder", "hip", "knee"), "LATERAL": ("hip", "shoulder", "elbow"),
    "DIP": ("shoulder", "elbow", "wrist"), "PUSHUP": ("shoulder", "elbow", "wrist"),
    "PULLUP": ("shoulder", "elbow", "wrist"), "BICEP": ("shoulder", "elbow", "wrist"),
    "HAMMER": ("shoulder", "elbow", "wrist"), "PRESS": ("shoulder", "elbow", "wrist"),
    "PULLDOWN": ("shoulder", "elbow", "wrist"),
    # The fly counts reps on hand spread, which needs BOTH hands and the torso.
    "FLY": ("l_wrist", "r_wrist", "l_shoulder", "r_shoulder", "l_hip", "r_hip"),
}
FLY_SPREAD_JOINTS = CRITICAL_JOINTS["FLY"]
LEG = ("hip", "knee", "ankle")


def rom_thresholds(low, high, frac=0.30):
    """Turns a calibrated range of motion into a hysteresis pair of rep
    thresholds: cross REST_THR to be counted back at the start, cross WORK_THR
    to be counted in the worked position.

    The original ten exercises used `target +/- fixed BUFFER` instead. That works
    when the buffer happens to suit the movement's range, and silently stops
    counting reps when it does not - a 20-degree buffer is generous on a 40-degree
    chest fly and meaningless on a 150-degree hinge. Expressing the thresholds as
    a FRACTION of each movement's own measured range makes one number correct for
    all of them, and guarantees the two thresholds never cross (which would make
    a rep uncountable).
    """
    span = abs(high - low)
    return low + frac * span, high - frac * span


# State messages that describe WHERE the athlete is (at the start position, not
# yet in the movement) rather than how well they are moving. They may stay above
# injury rules when they lead a rule list. Every other non-injury message must
# come after every injury rule - see injury_first() and tests/test_rule_order.py.
#   STAND READY                - squat rest position (leg > 160 deg); exclusive
#                                with every squat injury rule (all need leg < 140
#                                or a bent-knee lean) in practice
#   RAISE WEIGHTS TO SHOULDERS - press not started yet (wrists below shoulders);
#                                the press faults describe a press in progress
#   GET INTO PLANK POSITION    - plank: body not yet horizontal (standing,
#                                kneeling, setting up); the hold timer stops
STATE_MESSAGES = ("STAND READY", "RAISE WEIGHTS TO SHOULDERS", "GET INTO PLANK POSITION")
PLANK_SETUP = "GET INTO PLANK POSITION"
PLANK_PIKE_CUE = "LOWER YOUR HIPS"


def is_injury(message):
    """A loggable injury fault (injury_knowledge.MISHAP_EXPLANATIONS)."""
    return message in MISHAP_EXPLANATIONS


def injury_first(rules):
    """Reorders a rule list so every injury rule is evaluated before every
    non-injury cue. The engine stops at the first matching rule, so an injury
    rule listed below a coaching cue whose condition is true on the same frame
    (e.g. squat GO LOWER above DANGER: FORWARD LEAN) was silently hidden by it.

    Stable: leading STATE_MESSAGES keep their place, injury rules keep their
    relative order, and so do the remaining cues.
    """
    n = 0
    while n < len(rules) and rules[n].message in STATE_MESSAGES:
        n += 1
    lead, rest = rules[:n], rules[n:]
    return (lead + [r for r in rest if is_injury(r.message)]
            + [r for r in rest if not is_injury(r.message)])


# Squat depth past BUF_MIN. The original engine logged it as an injury,
# "TOO DEEP (SPINE RISK)". The spinal flexion that claim is about - the pelvis
# tucking under at the bottom ("butt wink") - is NOT visible to one 2D camera:
# the knee angle says how deep the athlete went, not whether the lower back
# rounded. The rule fired on 41% of frames of the correct-form squat reference.
# It was then kept as a technique cue, but a deep squat with a neutral spine
# is not a fault, and no knee angle separates one from a tuck: clean
# full-depth reps bottom out at 21-29 deg (Perfect_form__Squats, btc_sq6,
# btc_sq13, btc_sq16) and 48-65 deg (crawl_sq2, crawl_sq3), so the cue showed
# on every full-depth rep of every clean squat clip. Outside the legacy build
# the squat no longer has a "too deep" rule; losing position at the bottom
# shows as forward lean, which FIX FORWARD LEAN / DANGER: FORWARD LEAN judge.
# The message stays defined (voice coach, phrases) for old session logs.
SQUAT_TOO_DEEP_CUE = "TOO DEEP - COME UP A LITTLE"
# Logged when a squat comes back up without reaching depth (see _squat_half_rep).
SQUAT_HALF_REP = "HALF REP - GO DEEPER"


def _squat_rules(original_order):
    if original_order:
        ready = Rule(lambda M, P: M["leg"] > P["STAND"], "STAND READY", WHITE)
    else:
        # Standing again right after a half rep shows the half-rep cue instead.
        ready = Rule(lambda M, P: M["leg"] > P["STAND"] and not M["half_rep"], "STAND READY", WHITE)
    cave = Rule(lambda M, P: M["hip_width"] > P["HIP_WIDTH_MIN"]
                and M["knee_ratio"] < P["KNEE_WIDTH_RATIO"] and M["leg"] < P["CAVE_BELOW"],
                "KNEES CAVING IN! (PUSH OUT)", RED)
    # "GO LOWER" while still descending (rest stage UP, depth not yet reached);
    # the original showed it in the DOWN stage, i.e. on the way back UP, and
    # "STAND UP" on the way down. Legacy keeps the original.
    approach = "DOWN" if original_order else "UP"
    if original_order:
        lower = Rule(lambda M, P: M["leg"] > P["BUF_MAX"] and M["_stage"] == approach, "GO LOWER", ORANGE)
        up = Rule(lambda M, P: M["leg"] > P["BUF_MAX"], "STAND UP", WHITE)
    else:
        # Depth by either signal (_squat_depth), the same test the rep counter uses.
        lower = Rule(lambda M, P: not _squat_depth(M, P) and M["_stage"] == approach, "GO LOWER", ORANGE)
        up = Rule(lambda M, P: not _squat_depth(M, P), "STAND UP", WHITE)
    danger = Rule(lambda M, P: M["back"] > P["BACK_WARNING_MAX"], "DANGER: FORWARD LEAN", RED)
    fix = Rule(lambda M, P: M["back"] > P["BACK_PERFECT_MAX"], "FIX FORWARD LEAN", YELLOW)
    if original_order:
        deep = Rule(lambda M, P: M["leg"] < P["BUF_MIN"], "TOO DEEP (SPINE RISK)", RED)
        return [ready, cave, lower, up, deep, danger, fix]
    # Only ever true while standing back up (see _squat_half_rep), where no
    # other squat fault applies. No depth-past-BUF_MIN rule: see SQUAT_TOO_DEEP_CUE.
    half = Rule(lambda M, P: M["half_rep"] > 0, SQUAT_HALF_REP, ORANGE)
    return [ready, half, cave, danger, lower, up, fix]


def _src(*calibrations):
    """Collapses several Calibration objects into one provenance label + note."""
    sources = {c.source for c in calibrations}
    if sources == {"golden"}:
        label = "golden"
    elif sources == {"fallback"}:
        label = "fallback"
    elif sources <= {"golden", "clamped"}:
        label = "clamped"
    else:
        label = "mixed"
    notes = "; ".join(c.reason for c in calibrations if c.source != "golden")
    return label, notes


def _dl_since_bottom(key):
    """Deadlift: change in metric `key` since the deepest point (lowest hip
    angle) of the current rep. Re-arms once the athlete is back near lockout."""
    def fn(L, M, S, P):
        hip = M["hip"]
        if hip > P["HIP_TOP"] - P["BUFFER"] or "dl_bot_hip" not in S:
            S["dl_bot_hip"], S["dl_bot_knee"], S["dl_bot_torso"] = hip, M["knee"], M["torso_raw"]
        elif hip < S["dl_bot_hip"]:
            S["dl_bot_hip"], S["dl_bot_knee"], S["dl_bot_torso"] = hip, M["knee"], M["torso_raw"]
        if key == "knee":
            return M["knee"] - S["dl_bot_knee"]
        return S["dl_bot_torso"] - M["torso_raw"]   # torso lean shrinking = rising
    return fn


def _press_rep_elbow(L, M, S, P):
    if bilateral_y_diff("wrist", "shoulder")(L, M, S, P) <= 0:
        S["pr_rep_elbow"] = M["elbow"]
    return S.get("pr_rep_elbow", P["TARGET_START"])


def _squat_hip_height(L, M, S, P):
    """Squat: hip height above the knees, in standing thigh lengths - 1 standing
    tall, 0 hips level with the knees, below 0 under them.

    The knee angle, the original depth signal, depends on where the camera
    stands: 2D foreshortening makes the same full-depth squat read 88-117 deg
    from 45 degrees (crawl_sq5), so most of its reps never got under BUF_MAX and
    were silently not counted - and raising BUF_MAX instead counted half squats
    filmed side-on (110-124 deg). Hip and knee HEIGHT barely change as the
    camera swings round the lifter, so this reads the same from the front, the
    side and anywhere between. Both sides are averaged (only y is used, which
    MediaPipe estimates well even for the far leg). The standing thigh drop is a
    slow running average taken while the legs are straight, so walking toward
    or away from the camera re-scales it; until then this reports 1 (no depth)."""
    drop = ((L.y("l_knee") - L.y("l_hip")) + (L.y("r_knee") - L.y("r_hip"))) / 2
    thigh = S.get("sq_thigh")
    if M["leg"] > P["STRAIGHT_LEG"]:
        thigh = drop if thigh is None else thigh + 0.05 * (drop - thigh)
        S["sq_thigh"] = thigh
    return drop / thigh if thigh and thigh > 1e-6 else 1.0


def _squat_depth(M, P):
    """At squat depth by either signal: knee angle or hip height."""
    return M["leg"] < P["BUF_MAX"] or M["hip_height"] < P["DEPTH_HIP_HEIGHT"]


def _squat_half_rep(L, M, S, P):
    """Squat: frames left to show the half-rep cue.

    A descent that comes back to standing without reaching depth is not
    counted - correctly - but used to pass silently: the only cue was the
    ordinary "GO LOWER" shown on every descent, so a set of half squats looked
    like a camera fault. When the lifter stands back up (leg past STAND) the
    descent is judged a half rep if the hips were clearly lowered (under
    HALF_REP_HIP_HEIGHT for at least HALF_REP_MIN_FRAMES frames, so a tracking
    glitch is not a squat) but depth was never touched, not even for one frame,
    by either signal, and the lowest point was not within a hair of depth
    (HALF_REP_NEAR_DEPTH): a rep that only just missed, or that the tracker
    lost at the bottom, is too close to call and stays silent, and so is one
    during which a hidden joint paused tracking (frames skipped). The cue then
    shows for HALF_REP_FRAMES frames, long enough for the server's 5-frame rule
    to log it once."""
    left = max(0, S.get("sq_half_left", 0) - 1)
    frame = S.get("_frame")
    if M["leg"] <= P["STAND"]:
        d = S.setdefault("sq_descent", {"low": M["hip_height"], "lowered": 0, "depth": False,
                                        "frame": frame, "lost": False})
        d["low"] = min(d["low"], M["hip_height"])
        d["lowered"] += M["hip_height"] < P["HALF_REP_HIP_HEIGHT"]
        d["depth"] = d["depth"] or _squat_depth(M, P)
        # Frames skipped since the last one = a hidden joint paused tracking
        # mid-descent (squat__video19: plates hid the knees for 2 s of a rep).
        d["lost"] = d["lost"] or (frame is not None and d["frame"] is not None and frame - d["frame"] > 1)
        d["frame"] = frame
    elif "sq_descent" in S:
        d = S.pop("sq_descent")
        lost = d["lost"] or (frame is not None and d["frame"] is not None and frame - d["frame"] > 1)
        if (not d["depth"] and not lost and d["lowered"] >= P["HALF_REP_MIN_FRAMES"]
                and d["low"] >= P["HALF_REP_NEAR_DEPTH"]):
            left = P["HALF_REP_FRAMES"]
    S["sq_half_left"] = left
    return left


def _press_both_arms(L, M, S, P):
    """Press: 1 while the camera shows BOTH arms well enough to compare them or
    average them, else 0. The checks that need both arms (uneven press, the
    elbow-rise "flare" check) only judge while this is 1.

    Two conditions:
    - Not side-on, with hysteresis. Below SIDE_ON_WIDTH_MAX shoulder widths
      the far arm is hidden behind the head and torso and MediaPipe invents it
      (still at 0.8-0.95 visibility on a side-view press, video18). The
      smoothed width of a side-view press wanders 0.13-0.27, so a single line
      at 0.25 let it through for a few frames at a time; and the HUD drew
      "Press both arms evenly: gap 112%" in red on a clean rep. Once side-on
      the view must widen past FRONT_ON_WIDTH_MIN before both arms are
      trusted again. The width's EMA starts at 0, so every set starts side-on
      until the width has been seen.
    - Both elbows and both wrists at FAR_ARM_VIS_MIN visibility or better.
    (Parity build: SIDE_ON_WIDTH_MAX -1 and FAR_ARM_VIS_MIN 0, always 1.)"""
    w = M["shoulder_width"]
    on = S.get("pr_both_arms", False)
    if on and w < P["SIDE_ON_WIDTH_MAX"]:
        on = False
    elif not on and w > P["FRONT_ON_WIDTH_MIN"]:
        on = True
    S["pr_both_arms"] = on
    seen = min(L.v("l_elbow"), L.v("r_elbow"), L.v("l_wrist"), L.v("r_wrist")) >= P["FAR_ARM_VIS_MIN"]
    return 1.0 if on and seen else 0.0


def _press_wrist_asym(L, M, S, P):
    """Press: height difference between the two hands, in upper-arm lengths.
    None (not sent, not judged) while the camera does not show both arms
    (_press_both_arms), so neither the engine's UNEVEN PRESS nor the HUD's
    "both arms move together" check reads an invented far arm.

    The elbow-angle difference (`asym`) is no evidence of an uneven press from
    a 45-degree view: the far arm is hidden behind the head or the machine and
    MediaPipe invents it at ~0.9 visibility, so the two angles differ by 55+
    deg at the bottom of correct reps (crawl_sp0, crawl_sp8). Hand height is
    what "one arm lagging" actually looks like, and a 2D height barely changes
    with the camera's yaw. Scaled by the upper arm so it reads the same at any
    distance from the camera."""
    if not M["both_arms"]:
        return None
    upper = (math.hypot(L.x("l_shoulder") - L.x("l_elbow"), L.y("l_shoulder") - L.y("l_elbow"))
             + math.hypot(L.x("r_shoulder") - L.x("r_elbow"), L.y("r_shoulder") - L.y("r_elbow"))) / 2
    return abs(L.y("l_wrist") - L.y("r_wrist")) / max(upper, 1e-6)


def _press_elbow_rise(L):
    """Press: elbow height above the shoulders (both sides averaged), in torso
    lengths. The original measured it in image heights, so the same correct
    press read differently with the camera's distance: from far away (crawl_sp9,
    the lifter ~half the golden recording's size) the elbows at the bottom sat
    "too high" against the reference, and close up (btc_sp1) the locked-out
    elbows did - both red "DON'T FLARE ELBOWS" on clean reps."""
    rise = (L.y("l_shoulder") + L.y("r_shoulder")) / 2 - (L.y("l_elbow") + L.y("r_elbow")) / 2
    return rise / max(torso_length(L), 1e-6)


def _curl_flare_base(L, M, S, P):
    """Curl: this lifter's own elbow flare with the arms hanging (elbow past
    EXTENDED), as a slow running average.

    How far the upper arm sits out from the torso at rest depends on the grip
    and the build, not on form: a wide EZ or straight-bar grip reads 22-27 deg
    of flare with the elbows by the sides (crawl_bc11, crawl_bc18), against a
    fixed limit of 25 - so "TUCK ELBOWS IN" was red for the whole set, standing
    still included. The fault is the elbow travelling out or forward DURING the
    curl, i.e. flare rising above this. Until the arms have been seen hanging
    there is nothing to compare with, so flare is not judged (the base is the
    current flare); a fixed fallback brought back the false alarms on a clip
    that opens mid-curl (crawl_bc11: red through its first 5 s)."""
    base = S.get("cu_flare_base")
    if M["elbow"] > P["EXTENDED"]:
        base = M["flare"] if base is None else base + 0.1 * (M["flare"] - base)
        S["cu_flare_base"] = base
    return M["flare"] if base is None else base


def _dl_hip_thrust(L):
    """Deadlift, side-on: signed horizontal offset of the hip from the
    ankle-shoulder line at hip height, in torso lengths (+ = hips forward of it,
    the way the athlete faces)."""
    from pose_math import facing
    sx, sy, hx, hy = L.x("shoulder"), L.y("shoulder"), L.x("hip"), L.y("hip")
    ax, ay = L.x("ankle"), L.y("ankle")
    torso = max(math.hypot(sx - hx, sy - hy), 1e-6)
    # Feet apart in the picture = mid-stride (walking up to the bar), where the
    # ankle says nothing about the hips; standing side-on the feet overlap.
    if abs(sy - ay) < 1e-6 or abs(L.x("l_ankle") - L.x("r_ankle")) > 0.3 * torso:
        return 0.0
    line_x = ax + (hy - ay) / (sy - ay) * (sx - ax)
    return facing(L) * (hx - line_x) / torso


def _dl_incline(L, M, S, P):
    """Deadlift: degrees the torso is tipped forward from vertical, measured so
    it reads the same from the side, the front or anywhere between.

    The 2D hip angle and 2D lean only see a hinge seen in profile. Filmed
    front-on the torso tips TOWARD the camera, so the hip angle stays at
    157-174 and the lean at 6-15 deg through a full rep. What every view does
    show is the torso's VERTICAL extent shrinking: hip-to-shoulder height is
    L*cos(incline) whether the torso swings sideways in the picture or is
    foreshortened toward the lens. So incline = acos(height / upright height).
    Only vertical image distances are compared, so the frame's aspect ratio
    cannot skew it.

    The upright height is the tallest torso seen so far (5-frame median, so a
    glitch cannot set it; relaxing very slowly, so stepping back from the camera
    re-baselines). A conventional pull starts at the floor, before the athlete
    has ever stood up, so the near shin - close to vertical through a deadlift -
    sets a floor on it: upright torso height measured at least 1.0-1.3 shin
    heights in every standing clip, so P["INCL_SHIN_FLOOR"] (0.9) shins can
    only under-state the incline, never invent one."""
    sy = (L.y("l_shoulder") + L.y("r_shoulder")) / 2
    hy = (L.y("l_hip") + L.y("r_hip")) / 2
    buf = S.setdefault("dl_incl_buf", [])
    buf.append(hy - sy)
    del buf[:-5]
    height = sorted(buf)[len(buf) // 2]
    ref = S.get("dl_incl_ref")
    ref = height if ref is None or height > ref else ref + (height - ref) * (1 - P["INCL_REF_DECAY"])
    S["dl_incl_ref"] = ref
    if min(L.v("knee"), L.v("ankle")) >= 0.5:
        ref = max(ref, P["INCL_SHIN_FLOOR"] * (L.y("ankle") - L.y("knee")))
    if ref <= 1e-6:
        return 0.0
    return math.degrees(math.acos(max(-1.0, min(1.0, (hy - sy) / ref))))


def build_specs(side="auto", calib_side=None, gates=True, validate=True, original_order=None):
    """Builds every exercise spec.

    side / calib_side / gates / original_order exist so the migration from the
    original hand-written analyzers can be PROVEN equivalent: building with
    side="r", calib_side="r", gates=False reproduces the original
    right-side-only, ungated behaviour exactly - including the original rule
    order, messages and colours - and the test suite asserts frame-by-frame
    equality against the frozen original engine before the improved defaults
    are switched on.

    original_order: True keeps every rule list in its original order (legacy);
    False applies injury_first(). Defaults to the legacy order exactly when the
    robustness gates are off, i.e. in the parity build.
    """
    if original_order is None:
        original_order = not gates
    # Joint angle corrected for a limb pointing at the camera (spec_framework
    # check 5: a front-view curl's elbow read 171 -> 6 deg in one frame); the
    # parity build keeps the original 2D angle. Used for the curl elbow and the
    # squat knee only, where it was checked on the replayed clips. Elsewhere the
    # thresholds were tuned on the 2D angle from views where a segment is
    # foreshortened much of the time: with it, end-on bench presses, push-ups
    # and pulldowns counted fewer reps, and the press's flare reference (indexed
    # by the 2D elbow angle) fired on its own correct-form reference clip.
    fs_angle = robust_angle if gates else angle

    def vis(threshold):
        return threshold if gates else 0.0

    # Every Calibration made, by recording - each spec calibrates only from its
    # own GOLDEN_CSV recording, so this maps straight onto spec.calibrations.
    cal_log = {}

    def cal(*args, **kwargs):
        """calibrate_angle with this build's side and validation policy applied."""
        kwargs.setdefault("side", calib_side)
        if not validate:
            kwargs["min_visibility"] = 0.0
            kwargs["min_range"] = 0.0
        result = calibrate_angle(*args, **kwargs)
        cal_log.setdefault(args[0], []).append(result)
        return result

    def cal_metric(*args, **kwargs):
        """calibrate_metric (non-angle metrics) under the same policy."""
        if not validate:
            kwargs["min_visibility"] = 0.0
            kwargs["min_range"] = 0.0
        result = calibrate_metric(*args, **kwargs)
        cal_log.setdefault(args[0], []).append(result)
        return result

    specs = {}

    # ==================================================================
    # 1. SQUAT
    # ==================================================================
    depth = cal("Squats.csv", *LEG, "flexion", 95)
    # max(depth, 90): a squat target tighter than 90 degrees of knee bend is below
    # the depth at which the pelvis typically starts to tuck, so the app never asks
    # a user to go deeper than parallel-ish no matter what the recording showed.
    squat_target = max(float(depth), 90)
    src, note = _src(depth)
    specs["SQUAT"] = ExerciseSpec(
        id="SQUAT", name="Squats", reads=("hip", "knee", "ankle", "shoulder"),
        side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note or f"depth {squat_target:.0f} deg",
        params={
            "STAND": 160, "TARGET": squat_target,
            "BUF_MAX": squat_target + 15, "BUF_MIN": squat_target - 20,
            "BACK_PERFECT_MAX": 45, "BACK_WARNING_MAX": 60,
            "HIP_WIDTH_MIN": 0.1, "KNEE_WIDTH_RATIO": 0.7, "CAVE_BELOW": 140,
            # Depth also counts when the hips drop to within this many standing
            # thigh lengths of knee height (_squat_hip_height), whatever the knee
            # angle reads from this camera. Full-depth reps bottom out at
            # <= 0.25 on every clip measured, half squats at >= 0.27 - a thin
            # margin; see CALIBRATION.md. (Parity build: knee angle only, no half-rep cue.)
            "DEPTH_HIP_HEIGHT": 0.25,
            "STRAIGHT_LEG": 165,          # legs this straight = standing thigh length
            # Half-rep cue (_squat_half_rep): hips under HALF_REP_HIP_HEIGHT for
            # HALF_REP_MIN_FRAMES frames, back to standing without depth, lowest
            # point not within a hair of depth; shown for HALF_REP_FRAMES frames.
            "HALF_REP_HIP_HEIGHT": 0.6, "HALF_REP_MIN_FRAMES": 5, "HALF_REP_NEAR_DEPTH": 0.27,
            "HALF_REP_FRAMES": 20,
        },
        metrics={
            "leg": fs_angle("hip", "knee", "ankle"),
            "back": smoothed("squat_back", lean("hip", "shoulder"), alpha=0.8),
            "hip_width": x_gap("l_hip", "r_hip"),
            "knee_ratio": width_ratio("l_knee", "r_knee", "l_hip", "r_hip"),
            "hip_height": _squat_hip_height,
            "half_rep": _squat_half_rep,
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["leg"] > P["STAND"],
            work_when=(lambda M, P: M["leg"] < P["BUF_MAX"]) if original_order else _squat_depth,
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=_squat_rules(original_order),
        default=("PERFECT SQUAT!", GREEN),
        telemetry=[
            lambda M, P: f"Leg: {int(M['leg'])} (Must drop below: {int(P['BUF_MAX'])})",
            lambda M, P: f"Back: {int(M['back'])}",
        ],
    )

    # ==================================================================
    # 2. PLANK  (hold, no reps)
    # ==================================================================
    p_hip = cal("Plank.csv", "shoulder", "hip", "knee", "static", 172)
    p_knee = cal("Plank.csv", *LEG, "static", 175)
    src, note = _src(p_hip, p_knee)
    if not original_order:
        # The hip check is SIGNED. The old one compared the unsigned
        # shoulder-hip-knee angle with HIP_MIN, which (a) could not tell hips
        # sagging (an injury) from hips piked up (only coaching) and (b) took
        # HIP_MIN from Plank.csv - whose held plank is itself piked ~35 deg
        # (hip 142-149) and includes getting into position (down to 67 deg) - so
        # it sat at 124 deg: a sag had to reach ~50% of torso length to log.
        # Limits are now the documented straight-line standard instead:
        # sag > 15 deg below the shoulder-knee line, pike > 20 deg above it.
        # The plank timer only runs while the body is roughly horizontal.
        # Round 3 (14 real clips, CALIBRATION.md "Planks on 14 real clips"):
        # the hips are also read against the shoulder -> ANKLE line (a sag
        # with the knees dropped kept shoulder-hip-knee straight) and the
        # higher reading counts, smoothed. Correct planks read 8-27 deg
        # "piked" on it (MediaPipe puts the shoulder point high, and 16:9
        # stretches the bend), so pike is PIKE_MAX 30; sag stays SAG_MAX 15.
        # Hips and knees are judged only from the side (shoulder yaw, line
        # within LINE_TILT_MAX of horizontal, legs visible). Once the hold has
        # started the timer keeps running down to BODY_FLAT_EXIT (a head-on
        # plank reads 48-53), but not on the knees (judged knee < KNEEL_MAX).
        def _pl_ema(key, raw, S, alpha=0.8):
            S[key] = raw if key not in S else alpha * S[key] + (1 - alpha) * raw
            return S[key]

        def _pl_judged(L, M, S, P):
            dx = abs(L.x("l_shoulder") - L.x("r_shoulder"))
            dz = abs(L.z("l_shoulder") - L.z("r_shoulder"))
            yaw = _pl_ema("pl_yaw", math.degrees(math.atan2(dz, dx)), S)
            seen = min(L.v("hip"), L.v("knee"), L.v("ankle")) >= P["JUDGE_VIS_MIN"]
            return float(yaw >= P["SIDE_YAW_MIN"] and abs(M["body"] - 90) <= P["LINE_TILT_MAX"] and seen)

        def _pl_settled(L, M, S, P):
            n = S.get("pl_flat", 0)
            kneeling = M["judged"] and M["knee"] < P["KNEEL_MAX"]
            flat_min = P["BODY_FLAT_EXIT"] if n >= P["SETTLE_FRAMES"] else P["BODY_FLAT_MIN"]
            S["pl_flat"] = n + 1 if not kneeling and M["body"] >= flat_min else 0
            return S["pl_flat"]

        _pl_ankle_line = hip_sag("shoulder", "hip", "ankle")
        _pl_knee_line = hip_sag("shoulder", "hip", "knee")
        specs["PLANK"] = ExerciseSpec(
            id="PLANK", name="Planks", reads=("shoulder", "hip", "knee", "ankle"),
            side=side, min_visibility=vis(0.35),
            calibration_source="mixed",
            calibration_notes=("hip line: documented standard (reference plank is piked ~35 deg); "
                               "knee: " + (note or "derived from recording")),
            params={"SAG_MAX": 15, "PIKE_MAX": 30, "KNEE_MIN": float(p_knee) - 10,
                    "BODY_FLAT_MIN": 50, "BODY_FLAT_EXIT": 35, "KNEEL_MAX": 120,
                    "SIDE_YAW_MIN": 45, "LINE_TILT_MAX": 30, "JUDGE_VIS_MIN": 0.5,
                    "SAG_FRAMES": 30,
                    # Counted in frames (the engine has no clock): ~1.3 s at
                    # 30 fps, 0.7 s at 60 - long enough to cover settling in.
                    "SETTLE_FRAMES": 40},
            metrics={
                "hip": angle("shoulder", "hip", "knee"),
                "knee": angle("hip", "knee", "ankle"),
                # Hips vs the straight line: the higher of the shoulder-knee and
                # shoulder-ankle readings (+ = below), EMA 0.8, seeded.
                "sag": lambda L, M, S, P: _pl_ema(
                    "pl_sag", max(_pl_knee_line(L, M, S, P), _pl_ankle_line(L, M, S, P)), S),
                # Shoulder->ankle line from vertical: 90 = flat; standing ~0.
                "body": lean("ankle", "shoulder"),
                # 1 when the hips and knees can be judged (side-on), else 0.
                "judged": _pl_judged,
                # Frames the body has been flat in a row. Getting down into a
                # plank passes through a sag (Plank.csv frames 11-17: hips 44 deg
                # below the line, then up into the hold), so form is judged - and
                # the timer runs - only once the hold has settled.
                "settled": _pl_settled,
                # Frames in a row the judged hips sat over SAG_MAX (counted
                # from before the hold settles): a sag must last SAG_FRAMES
                # (~1 s at 30 fps) - settling in dips 13-31 deg below the line
                # for up to 26 frames.
                "sag_run": lambda L, M, S, P: S.__setitem__(
                    "pl_sag_run", S.get("pl_sag_run", 0) + 1 if M["judged"] and M["sag"] > P["SAG_MAX"] else 0
                ) or S["pl_sag_run"],
            },
            rules=[
                Rule(lambda M, P: M["settled"] < P["SETTLE_FRAMES"], PLANK_SETUP, WHITE),
                Rule(lambda M, P: M["sag_run"] >= P["SAG_FRAMES"], "STRAIGHTEN HIPS", RED),
                Rule(lambda M, P: M["judged"] and M["sag"] < -P["PIKE_MAX"], PLANK_PIKE_CUE, ORANGE),
                Rule(lambda M, P: M["judged"] and M["knee"] < P["KNEE_MIN"], "STRAIGHTEN KNEES", ORANGE),
            ],
            default=("PERFECT PLANK", GREEN),
            telemetry=[
                lambda M, P: (f"Hips: {abs(M['sag']):.0f} deg {'below' if M['sag'] > 0 else 'above'} "
                              f"the line (sag max {P['SAG_MAX']}, pike max {P['PIKE_MAX']})"),
                lambda M, P: f"Knee: {int(M['knee'])}",
            ],
        )
    else:
        # Legacy (parity) build: the original unsigned hip check.
        specs["PLANK"] = ExerciseSpec(
            id="PLANK", name="Planks", reads=("shoulder", "hip", "knee", "ankle"),
            side=side, min_visibility=vis(0.35),
            calibration_source=src, calibration_notes=note,
            params={"HIP_MIN": float(p_hip) - 10, "KNEE_MIN": float(p_knee) - 10},
            metrics={
                "hip": angle("shoulder", "hip", "knee"),
                "knee": angle("hip", "knee", "ankle"),
            },
            rules=[
                Rule(lambda M, P: M["hip"] < P["HIP_MIN"], "STRAIGHTEN HIPS", RED),
                Rule(lambda M, P: M["knee"] < P["KNEE_MIN"], "STRAIGHTEN KNEES", ORANGE),
            ],
            default=("PERFECT PLANK", GREEN),
            telemetry=[
                lambda M, P: f"Hip: {int(M['hip'])}",
                lambda M, P: f"Knee: {int(M['knee'])}",
            ],
        )

    # ==================================================================
    # 3. TRICEP DIPS
    # ==================================================================
    dip = cal("Tricep dips.csv", *ARM, "flexion", 90)
    src, note = _src(dip)

    def _shoulder_yaw(L, M, S, P):
        """How far the shoulder line is turned away from the camera, in degrees:
        ~0 filmed from the front or behind, ~90 side-on. Uses MediaPipe's depth
        (z, on the same scale as x), so - unlike shoulder width over torso
        length - it does not depend on the camera's aspect ratio. Smoothed
        (EMA 0.8, seeded with the first frame) because z jitters frame to frame."""
        dx = abs(L.x("l_shoulder") - L.x("r_shoulder"))
        dz = abs(L.z("l_shoulder") - L.z("r_shoulder"))
        raw = math.degrees(math.atan2(dz, dx))
        prev = S.get("dip_yaw", raw)
        S["dip_yaw"] = 0.8 * prev + 0.2 * raw
        return S["dip_yaw"]

    def _dip_height(L, M, S, P):
        """Shoulder height above the elbow, in upper-arm lengths: the sine of
        the upper arm's angle to the floor. 1 with the upper arm hanging
        straight down (arms locked out), 0 with it parallel to the floor (the
        usual dip depth), negative once the shoulder sinks below the elbow.
        The length is the upper arm's picture length with the arms straight
        (EMA 0.9), when it hangs near vertical and so shows its full length
        from any camera angle; before that, this frame's length. Image heights
        do not change when the camera swings round the body, so this reads
        the same side-on, at 45 deg or head-on, while the 2D elbow angle at
        the same depth reads 51-77 deg side-on, 82-112 from the front
        (crawl_dp0) and 115-120 from behind (btc_dp13)."""
        d = math.hypot(L.x("shoulder") - L.x("elbow"), L.y("shoulder") - L.y("elbow"))
        if M["elbow"] > P["UP_STATE"] and d > 0:
            top = S.get("dip_arm")
            S["dip_arm"] = d if top is None else 0.9 * top + 0.1 * d
        arm = max(S.get("dip_arm") or 0.0, d)
        if arm < 1e-6:
            return None
        return (L.y("elbow") - L.y("shoulder")) / arm

    def _dip_deep(M, P):
        """At depth: the elbow under TARGET + BUFFER, or the upper arm down to
        within DEPTH_HEIGHT_MAX of parallel (any camera angle)."""
        h = M["shoulder_height"]
        return M["elbow"] < P["TARGET"] + P["BUFFER"] or (h is not None and h <= P["DEPTH_HEIGHT_MAX"])

    specs["DIP"] = ExerciseSpec(
        id="DIP", name="Tricep Dips", reads=ARM, side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note,
        # SIDE_YAW_MIN: the over-depth check needs the body side-on. Filmed
        # from in front or behind (yaw below 45 deg - halfway between facing
        # the camera and side-on) the upper arm swings toward/away from the
        # lens, and landmark heights there put correct reps 20-50 deg "below
        # parallel" (btc_dp17, btc_dp18, tricep_dips video21), so the
        # shoulder-risk fault is not raised.
        # DEEP_HEIGHT_MIN: over-depth is the shoulder sinking below the elbow
        # (_dip_height), not the elbow angle, which also changes with how far
        # the hands sit in front of the elbows. Side-on, correct full-depth
        # dips bottomed at -0.04 to -0.47 upper-arm lengths (upper arm 2-28
        # deg below parallel: btc_dp1, btc_dp6, crawl_dp7, tricep_dips_1, the
        # reference clip) while the elbow read 50-77 deg; a trainer's very
        # deep chest dips (btc_dp9) at -0.48 to -0.65. -0.55 = the upper arm
        # about 33 deg below parallel.
        # DEPTH_HEIGHT_MAX: depth reached from any camera angle: the upper arm
        # within about 15 deg of parallel (0.25). Full-depth bottoms read
        # -0.29 to 0.17 from the side and front, 0.17-0.29 from behind.
        params={"UP_STATE": 150, "TARGET": float(dip), "BUFFER": 15, "SIDE_YAW_MIN": 45,
                "DEEP_HEIGHT_MIN": -0.55, "DEPTH_HEIGHT_MAX": 0.25},
        metrics={"elbow": angle("shoulder", "elbow", "wrist"), "yaw": _shoulder_yaw,
                 "shoulder_height": _dip_height},
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] > P["UP_STATE"],
            work_when=lambda M, P: M["elbow"] < P["TARGET"] + P["BUFFER"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
            # The fixed 150/82 deg pair comes from one side-on recording; from
            # other angles the measured elbow range shifts (rear view: 82-167),
            # and fast reps only just dip under 82. Learn the thresholds from
            # this user's own elbow range once it spans 35 deg. Also counts a
            # first rep already under way when tracking starts, if it was
            # seen moving down from the straight-arm end.
            adaptive=AdaptiveRange("elbow", work_high=False),
        ),
        # The original analyzer reached its injury fault as the DEFAULT branch
        # (elbow < TARGET - 10, the only case the three rules above it leave).
        # The non-legacy spec states it as an explicit first rule with that same
        # condition and makes PERFECT DEPTH the default - the identical outcome
        # on every frame, but the injury check is now visibly first.
        rules=[
            Rule(lambda M, P: M["elbow"] > P["UP_STATE"], "READY", WHITE),
            Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"], "GO LOWER", RED),
            Rule(lambda M, P: M["elbow"] >= P["TARGET"] - 10, "PERFECT DEPTH", GREEN),
        ] if original_order else [
            # Over-depth is judged only (a) inside a rep - before the first
            # rep, under a title overlay, tricep_dips_1 read elbow 15-30 deg
            # from a lost skeleton - and (b) when the camera sees the body
            # side-on (see SIDE_YAW_MIN), by the shoulder's height against the
            # elbow (DEEP_HEIGHT_MIN). The old test, elbow under TARGET - 10,
            # fired on normal-depth reps with the hands forward (btc_dp1,
            # tricep_dips_1) and missed deeper ones (btc_dp9, 58-59 deg).
            Rule(lambda M, P: M["_stage"] == "DOWN" and M["yaw"] >= P["SIDE_YAW_MIN"]
                 and M["shoulder_height"] is not None and M["shoulder_height"] < P["DEEP_HEIGHT_MIN"],
                 "TOO DEEP (SHOULDER RISK)", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["UP_STATE"], "READY", WHITE),
            # Mid-range cues follow the rep stage: on the way down "GO LOWER"
            # (orange, a range cue as in the squat and push-up; it was red on
            # 14-50% of every clean clip's frames), on the way back up "PRESS
            # UP" (it said "GO LOWER" while pressing up).
            Rule(lambda M, P: not _dip_deep(M, P) and M["_stage"] != "DOWN", "GO LOWER", ORANGE),
            Rule(lambda M, P: not _dip_deep(M, P), "PRESS UP", YELLOW),
        ],
        default=("TOO DEEP (SHOULDER RISK)", ORANGE) if original_order else ("PERFECT DEPTH", GREEN),
        telemetry=[lambda M, P: f"Elbow: {int(M['elbow'])}"],
    )

    # ==================================================================
    # 4. PUSHUPS
    # ==================================================================
    pu = cal("Pushups.csv", *ARM, "flexion", 90)
    src, note = _src(pu)

    def _pushup_drop(L, M, S, P):
        """Shoulder height above the hands as a share of that height at the
        top (arms straight, EMA 0.9): 1 at the top, ~0.2-0.55 with the chest
        down. Image heights do not change when the camera swings round the
        body, so this reads the same from the side, at 45 deg or head-on,
        while the 2D elbow angle at the same depth reads 35-123 deg. None
        until a top has been seen, or while the hands are not below the hips
        (not in a push-up position: standing, reaching for the phone)."""
        h = L.y("wrist") - L.y("shoulder")
        if L.y("wrist") <= L.y("hip"):
            return None
        if M["elbow"] > P["UP_STATE"] and h > 0:
            top = S.get("pu_top")
            S["pu_top"] = h if top is None else 0.9 * top + 0.1 * h
        top = S.get("pu_top")
        if top is None or top < 0.02:
            return None
        return h / top

    def _pushup_deep(M, P):
        """At depth: the elbow under TARGET + BUFFER, or the shoulders down to
        DROP_DEPTH_MAX of their top height with the elbows bent past
        DROP_ELBOW_MAX (so a shrug or a shift of the hands never counts)."""
        return (M["elbow"] < P["TARGET"] + P["BUFFER"]
                or (M["drop"] is not None and M["drop"] <= P["DROP_DEPTH_MAX"]
                    and M["elbow"] < P["DROP_ELBOW_MAX"]))

    def _pushup_top(M, P):
        """Back at the top: the elbow past UP_STATE, or within LOCKOUT_SOFT
        of it with the shoulders back to DROP_TOP_MIN of their top height."""
        return (M["elbow"] > P["UP_STATE"]
                or (M["drop"] is not None and M["drop"] >= P["DROP_TOP_MIN"]
                    and M["elbow"] > P["UP_STATE"] - P["LOCKOUT_SOFT"]))

    specs["PUSHUP"] = ExerciseSpec(
        id="PUSHUP", name="Pushups", reads=("shoulder", "elbow", "wrist", "hip", "knee"),
        side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note,
        # KNEEL_MAX: a knee bent past this (hip-knee-ankle) means the athlete
        # is kneeling - setting up or getting up off the floor - not holding a
        # push-up line, so the hip-line check is off (push-up video15 frames
        # 23.7-23.9 s: dropping to the knees read as a 60-80 deg "sag").
        # Straight-legged reps read 110-180 here even when foreshortened.
        # BODY_YAW_MIN (shoulder line turned from the camera, see
        # _shoulder_yaw): the hip line and the elbow flare are measured in the
        # picture plane, so they need the body seen from the side or at an
        # angle. Head-on (yaw 3-6 deg on btc_pu2 / crawl_pu6; 35 on the
        # near head-on btc_pu43) the torso points at the lens and both read
        # 90-180 deg on straight, tucked reps. Side and 45-deg clips: 53-89.
        # FLARE_JUDGE_BELOW: hip-shoulder-elbow is the flare only with the
        # elbows bent; at the top it is the arm's angle to the body, 60-96
        # deg on every clean side-on rep (hands under or ahead of the
        # shoulders), so the old rule was red at the top of most reps.
        # DROP_*: depth / lockout by shoulder height (_pushup_drop): full-depth
        # reps bottomed at 0.07-0.57 on 15 clips, tops read 0.98-1.26.
        params={"UP_STATE": 150, "TARGET": float(pu), "BUFFER": 25,
                "HIP_MIN": 150, "FLARE_MAX": 75, "KNEEL_MAX": 100,
                "BODY_YAW_MIN": 45, "FLARE_JUDGE_BELOW": 100,
                "DROP_DEPTH_MAX": 0.6, "DROP_ELBOW_MAX": 140,
                "DROP_TOP_MIN": 0.9, "LOCKOUT_SOFT": 15},
        metrics={
            "elbow": angle("shoulder", "elbow", "wrist"),
            "hip": angle("shoulder", "hip", "knee"),
            "flare": angle("hip", "shoulder", "elbow"),
            # Signed: + = hips BELOW the shoulder-knee line (sag), - = piked.
            "sag": hip_sag("shoulder", "hip", "knee"),
            # Only trusted when the ankle is actually seen; a guessed ankle
            # never switches the hip check off.
            "kneeling": lambda L, M, S, P: (
                L.v("ankle") >= 0.5
                and calculate_angle(L.p("hip"), L.p("knee"), L.p("ankle")) < P["KNEEL_MAX"]),
            "yaw": _shoulder_yaw,
            "drop": _pushup_drop,
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] > P["UP_STATE"],
            work_when=lambda M, P: M["elbow"] < P["TARGET"] + P["BUFFER"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ) if original_order else RepPhase(
            # The fixed elbow lines missed full-depth reps the 2D angle reads
            # shallow (45-deg camera: 108-141 deg with the chest down; knee
            # push-ups 87-92) and fast reps that stop at 140-149 deg at the
            # top (a 1-minute max set counted 35-41 of 75). Either signal
            # now counts (see _pushup_deep / _pushup_top).
            rest_when=_pushup_top, work_when=_pushup_deep,
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=[
            # The legacy check compared the UNSIGNED shoulder-hip-knee angle with
            # HIP_MIN, so hips piked UP also read as "sagging". From a raised
            # front-45 camera a straight body already projects ~15-20 deg piked
            # (Perfect_form Pushups: every "HIPS SAGGING" frame had the hips
            # above the line, and push-up video15 opened with a 50-60 deg
            # setup pike). Now only hips BELOW the line, by the same
            # 180 - HIP_MIN = 30 deg, raise the lower-back fault.
            Rule(lambda M, P: M["hip"] < P["HIP_MIN"], "HIPS SAGGING", RED) if original_order else
            Rule(lambda M, P: M["sag"] > 180 - P["HIP_MIN"] and not M["kneeling"]
                 and M["yaw"] >= P["BODY_YAW_MIN"], "HIPS SAGGING", RED),
            Rule(lambda M, P: M["flare"] > P["FLARE_MAX"], "TUCK ELBOWS (DON'T FLARE)", RED) if original_order else
            Rule(lambda M, P: M["flare"] > P["FLARE_MAX"] and M["elbow"] < P["FLARE_JUDGE_BELOW"]
                 and M["yaw"] >= P["BODY_YAW_MIN"], "TUCK ELBOWS (DON'T FLARE)", RED),
            Rule(lambda M, P: M["elbow"] > P["UP_STATE"] - 10, "ARMS EXTENDED (LOWER DOWN)", WHITE),
        ] + ([
            Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"] and M["_stage"] == "DOWN",
                 "GO LOWER", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"], "PUSH BACK UP", YELLOW),
        ] if original_order else [
            # Depth by either signal, like the counter: a chest-down rep the
            # 2D elbow reads at 108 deg is praised, not told to go lower.
            Rule(lambda M, P: not _pushup_deep(M, P) and M["_stage"] == "UP", "GO LOWER", ORANGE),
            Rule(lambda M, P: not _pushup_deep(M, P), "PUSH BACK UP", YELLOW),
        ]),
        default=("PERFECT PUSHUP DEPTH", GREEN),
        telemetry=[
            lambda M, P: f"Elbow: {int(M['elbow'])}",
            lambda M, P: f"Flare: {int(M['flare'])} (Target: <{int(P['FLARE_MAX'])})",
        ],
    )

    # ==================================================================
    # 5. PULLUPS
    # ==================================================================
    # The original counted and coached on the 2D elbow angle alone, which
    # depends on where the camera stands: a chin-over-bar rep read 50-65 deg
    # side-on (missed against TARGET_TOP + BUFFER), top-range partials with
    # bent arms read 165-177 deg on a wide frame (counted as full reps), and
    # dropping off the bar swung the arms through a "top" (a phantom rep). And
    # "PULL HIGHER" was RED on every frame between hang and top, both ways -
    # 40-85% of the frames of correct reps. The app build counts on hand and
    # shoulder HEIGHT too (_pull_height, the same from any side), only while
    # the hands are on the bar, and coaches the two halves like the curl:
    # PULL HIGHER (orange) on the way up, LOWER SLOWLY (yellow) on the way down.
    pull = cal("Pullups.csv", *ARM, "flexion", 60)
    src, note = _src(pull)
    if original_order:
        # Legacy (parity) build: the original pull-up exactly.
        specs["PULLUP"] = ExerciseSpec(
            id="PULLUP", name="Pullups", reads=ARM, side=side, min_visibility=vis(0.35),
            calibration_source=src, calibration_notes=note,
            params={"HANG": 150, "TARGET_TOP": float(pull), "BUFFER": 20},
            metrics={"elbow": angle("shoulder", "elbow", "wrist")},
            rep=RepPhase(
                rest_when=lambda M, P: M["elbow"] > P["HANG"],
                work_when=lambda M, P: M["elbow"] < P["TARGET_TOP"] + P["BUFFER"],
                rest_stage="DOWN", work_stage="UP", require_prev=True, initial="UP",
            ),
            rules=[
                Rule(lambda M, P: M["elbow"] > P["HANG"], "DEAD HANG", WHITE),
                Rule(lambda M, P: M["elbow"] > P["TARGET_TOP"] + P["BUFFER"], "PULL HIGHER", RED),
            ],
            default=("PERFECT REP", GREEN),
            telemetry=[lambda M, P: f"Elbow: {int(M['elbow'])}"],
        )
    else:
        def _pull_on_bar(L, M, S, P):
            """1 once the hands have been above the elbows (holding the bar) for
            P["BAR_FRAMES"] frames in a row, else 0. Walking in, reaching up for
            the bar or dropping off it swings the arms past the head, where the
            elbow reads anything: btc_pu11 and btc_pu19 counted the dismount as
            a rep, pull_Up__video14 the jump onto the bar."""
            held = S.get("pu_bar_frames", 0) + 1 if L.y("wrist") < L.y("elbow") else 0
            S["pu_bar_frames"] = held
            return 1.0 if held >= P["BAR_FRAMES"] else 0.0

        def _pull_height(L, M, S, P):
            """How far the shoulders hang below the hands, in dead-hang heights:
            1 at a full hang, 0 with the shoulders level with the hands (chin
            about at the bar), below 0 above them. Only y is used, so it reads
            the same from the front, the back and the side. The hang height is
            a running maximum of the 5-frame median (one glitch frame cannot
            set it), learned only on the bar and relaxing by
            P["HANG_REF_DECAY"] a frame, so a zoom or camera move re-scales it;
            until it is learned this reports 1."""
            drop = L.y("shoulder") - L.y("wrist")
            buf = S.setdefault("pu_drop_buf", [])
            buf.append(drop)
            del buf[:-5]
            med = sorted(buf)[len(buf) // 2]
            ref = S.get("pu_hang_ref")
            if M["on_bar"] and med > 0:
                ref = med if ref is None or med > ref else ref + (med - ref) * (1 - P["HANG_REF_DECAY"])
                S["pu_hang_ref"] = ref
            return drop / ref if ref and ref > 1e-6 else 1.0

        def _pull_top(M, P):
            """At the top: on the bar, and the elbow bent past the target OR the
            shoulders within TOP_HEIGHT hang heights of the hands. Chin-over-bar
            tops read -0.55 to 0.20 on 16 clips (front, back, side, 45 deg,
            kipping); pulls that stop short of the bar 0.43 or more."""
            return M["on_bar"] and (M["elbow"] < P["TARGET_TOP"] + P["BUFFER"]
                                    or M["pull_height"] < P["TOP_HEIGHT"])

        def _pull_hang(M, P):
            """Back at a full hang: arms near straight (HANG_ELBOW, 10 deg of
            slack under HANG for kipping reps whose bottom reads 147-161) AND the
            shoulders back down to HANG_HEIGHT of the hang height. Strict reps
            hang at 0.98 or more; top-range partials, whose bent arms read up to
            177 deg on a wide frame, turned at 0.75-0.90."""
            return M["elbow"] > P["HANG_ELBOW"] and M["pull_height"] > P["HANG_HEIGHT"]

        def _pull_half_rep(L, M, S, P):
            """Frames left to show "HALF REP - CHIN OVER THE BAR" (as SQUAT_HALF_REP).

            A pull that turns back before the top was not counted - correctly -
            but passed silently. After HALF_REP_HANG_FRAMES frames at a full hang
            on the bar, leaving the hang starts a pull and coming back to it ends
            it. A pull that was under HALF_REP_HEIGHT for fewer than
            HALF_REP_MIN_FRAMES frames is a wobble (ignored; the hang stays
            armed). Otherwise it is a half rep if it never reached the top
            (_pull_top) and its lowest point stayed at or above HALF_REP_NEAR_TOP:
            one that only just missed is too close to call. Letting go of the
            bar, a hidden joint pausing tracking (frames skipped), or a jump of
            over HALF_REP_JUMP hang heights in one frame (a camera cut or glitch;
            real pulls move 0.10 a frame at most at 30 fps) drops the pull.
            Bottom-range partials read 0.43-0.66 on crawl_pu2 / crawl_pu0,
            full reps 0.27 or less; zoom and tracking blips in montages stayed
            under 0.70 for 1-7 frames. The cue shows for HALF_REP_FRAMES frames."""
            left = max(0, S.get("pu_half_left", 0) - 1)
            frame, last = S.get("_frame"), S.get("pu_half_frame")
            S["pu_half_frame"] = frame
            prev_h, S["pu_half_h"] = S.get("pu_half_h"), M["pull_height"]
            pull = S.get("pu_pull")
            if (not M["on_bar"] or (frame is not None and last is not None and frame - last > 1)
                    or (prev_h is not None and abs(M["pull_height"] - prev_h) > P["HALF_REP_JUMP"])):
                S["pu_hang_n"], S["pu_armed"], pull = 0, False, None
            elif _pull_hang(M, P):
                n = S.get("pu_hang_n", 0) + 1
                if pull is not None:
                    if pull["top"] or pull["lowered"] >= P["HALF_REP_MIN_FRAMES"]:
                        if not pull["top"] and pull["low"] >= P["HALF_REP_NEAR_TOP"]:
                            left = P["HALF_REP_FRAMES"]
                        S["pu_armed"], n = False, 1
                    pull = None
                S["pu_hang_n"] = n
                S["pu_armed"] = S.get("pu_armed", False) or n >= P["HALF_REP_HANG_FRAMES"]
            else:
                S["pu_hang_n"] = 0
                if pull is None and S.get("pu_armed"):
                    pull = {"low": M["pull_height"], "lowered": 0, "top": False}
                if pull is not None:
                    pull["low"] = min(pull["low"], M["pull_height"])
                    pull["lowered"] += M["pull_height"] < P["HALF_REP_HEIGHT"]
                    pull["top"] = pull["top"] or bool(_pull_top(M, P))
            S["pu_pull"] = pull
            S["pu_half_left"] = left
            return left

        specs["PULLUP"] = ExerciseSpec(
            id="PULLUP", name="Pullups", reads=ARM, side=side, min_visibility=vis(0.35),
            calibration_source=src, calibration_notes=note,
            params={"HANG": 150, "TARGET_TOP": float(pull), "BUFFER": 20,
                    "TOP_HEIGHT": 0.30, "HANG_HEIGHT": 0.90, "HANG_ELBOW": 140,
                    "HANG_REF_DECAY": 0.998, "BAR_FRAMES": 8,
                    # Half-rep cue (_pull_half_rep).
                    "HALF_REP_HEIGHT": 0.70, "HALF_REP_MIN_FRAMES": 8, "HALF_REP_NEAR_TOP": 0.40,
                    "HALF_REP_HANG_FRAMES": 5, "HALF_REP_JUMP": 0.25, "HALF_REP_FRAMES": 20},
            metrics={"elbow": angle("shoulder", "elbow", "wrist"),
                     "on_bar": _pull_on_bar, "pull_height": _pull_height,
                     # The same height the other way up, for the HUD's chart:
                     # 0 at a full hang, 1 with the shoulders up at the hands.
                     "shoulder_rise": lambda L, M, S, P: 1 - M["pull_height"],
                     "half_rep": _pull_half_rep},
            rep=RepPhase(
                rest_when=_pull_hang, work_when=_pull_top,
                rest_stage="DOWN", work_stage="UP", require_prev=True, initial="UP",
            ),
            rules=[
                # Back at the hang after a pull that stopped short (see _pull_half_rep).
                Rule(lambda M, P: M["half_rep"] > 0, "HALF REP - CHIN OVER THE BAR", ORANGE),
                Rule(lambda M, P: not M["on_bar"], "GRAB THE BAR", WHITE),
                Rule(_pull_hang, "DEAD HANG", WHITE),
                Rule(lambda M, P: not _pull_top(M, P) and M["_stage"] == "DOWN", "PULL HIGHER", ORANGE),
                Rule(lambda M, P: not _pull_top(M, P), "LOWER SLOWLY", YELLOW),
            ],
            default=("PERFECT REP", GREEN),
            telemetry=[lambda M, P: f"Elbow: {int(M['elbow'])}",
                       lambda M, P: f"Hang height: {M['pull_height']:.2f} (Top: <{P['TOP_HEIGHT']:.2f})"],
        )

    # ==================================================================
    # 6. RUSSIAN TWISTS  (hold posture, no reps)
    # ==================================================================
    tw = cal("Russian twists.csv", "shoulder", "hip", "knee", "static", 80)
    src, note = _src(tw)
    if original_order:
        # Legacy (parity) build: the original posture-only hold, including its
        # inverted messages, so the parity test still reproduces it exactly.
        specs["TWIST"] = ExerciseSpec(
            id="TWIST", name="Russian Twists", reads=("shoulder", "hip", "knee"),
            side=side, min_visibility=vis(0.35),
            calibration_source=src, calibration_notes=note,
            params={"TARGET_POSTURE": float(tw), "BUFFER": 15},
            metrics={"core": angle("shoulder", "hip", "knee")},
            rules=[
                Rule(lambda M, P: M["core"] > P["TARGET_POSTURE"] + P["BUFFER"], "LEAN BACK MORE", RED),
                Rule(lambda M, P: M["core"] < P["TARGET_POSTURE"] - P["BUFFER"],
                     "SITTING TOO FAR BACK", ORANGE),
            ],
            default=("PERFECT V-HOLD POSTURE", GREEN),
            telemetry=[lambda M, P: f"Core Angle: {int(M['core'])}"],
        )
    else:
        # Posture: the torso-thigh (shoulder-hip-knee) angle WIDENS as the
        # athlete leans further back, so above the band they are too far back
        # and below it too upright. The original analyzer had the two messages
        # the wrong way round (tests/test_exercise_audit.py injects both leans).
        #
        # Reps: one rep = one full side-to-side twist. The signal is the signed
        # shoulder width (l_shoulder.x - r_shoulder.x, in torso lengths): from
        # the side-on view the posture check needs, turning one way opens the
        # shoulders toward the camera and turning back closes them past neutral,
        # so it swings in BOTH directions (-0.2 .. +0.45 on the reference) - the
        # hands' offset only shows the twist toward the camera. Mirroring the
        # user (facing the other way) leaves its sign unchanged.
        # Thresholds adapt to the user's own swing (running high/low), because
        # the neutral value depends on exactly how side-on the camera is; a
        # swing below TWIST_MIN_SWING is holding still, not twisting.
        # Round 3 (17 real clips, both pose models):
        # - From the front the shoulder width narrows on BOTH sides (two dips
        #   per twist), so front-on the hands' sideways offset from the
        #   shoulders is counted instead: it swings once per twist there.
        #   Side-on it also moves when the hands pass behind the body, so it
        #   is not used side-on. Front-on = hips spread wider than
        #   FRONT_HIP_WIDTH torso lengths, averaged over ~1 s (hips stay
        #   stacked side-on: they do not turn in a twist).
        # - TWIST_MIN_SWING 0.25 -> 0.18: quick short twists swing 0.2-0.3
        #   and the decaying extremes read about a third less, so whole sets
        #   went uncounted. Holding still stays under it (audit "idle": 0).
        # - Posture: the torso-thigh angle also narrows when the knees are
        #   lifted, so clean twists with the feet up read 45-65 deg and got
        #   LEAN BACK MORE on 40-100% of frames while the torso leaned back
        #   as far as the reference (15-22 deg from vertical in the picture).
        #   Each cue now also needs the torso itself too upright (lean under
        #   LEAN_MIN) or too far back (over LEAN_MAX), and is judged only
        #   side-on with a readable torso-thigh angle (from the front the
        #   angle collapses to 1-20 deg: under CORE_SEEN_MIN).
        def _tw_pos(hi, lo, key):
            return lambda L, M, S, P: ((M[key] - M[lo]) / (M[hi] - M[lo])
                                       if M[hi] - M[lo] >= P["TWIST_MIN_SWING"] else 0.5)

        specs["TWIST"] = ExerciseSpec(
            id="TWIST", name="Russian Twists", reads=("shoulder", "hip", "knee"),
            side=side, min_visibility=vis(0.35),
            calibration_source=src, calibration_notes=note,
            params={"TARGET_POSTURE": float(tw), "BUFFER": 15, "TWIST_MIN_SWING": 0.18,
                    "TWIST_HIGH": 0.70, "TWIST_LOW": 0.30, "FRONT_HIP_WIDTH": 0.22,
                    "LEAN_MIN": 6, "LEAN_MAX": 45, "CORE_SEEN_MIN": 35},
            metrics={
                "core": angle("shoulder", "hip", "knee"),
                "lean": midpoint_lean("hip", "shoulder"),
                "hip_width": smoothed("tw_hipw", lambda L, M, S, P: (   # ~1 s average, from 0
                    abs(L.x("l_hip") - L.x("r_hip")) / max(torso_length(L), 1e-6)), alpha=0.97),
                "front": lambda L, M, S, P: float(M["hip_width"] > P["FRONT_HIP_WIDTH"]),
                "shoulder_turn": smoothed("tw_turn", lambda L, M, S, P: (
                    (L.x("l_shoulder") - L.x("r_shoulder")) / max(torso_length(L), 1e-6)), alpha=0.5),
                "sh_hi": running_extreme("tw_hi", "shoulder_turn", kind="max", decay=0.99),
                "sh_lo": running_extreme("tw_lo", "shoulder_turn", kind="min", decay=0.99),
                "hand_turn": smoothed("tw_hand", lambda L, M, S, P: (
                    ((L.x("l_wrist") + L.x("r_wrist")) - (L.x("l_shoulder") + L.x("r_shoulder")))
                    / 2 / max(torso_length(L), 1e-6)), alpha=0.5),
                "hand_hi": running_extreme("tw_hhi", "hand_turn", kind="max", decay=0.99),
                "hand_lo": running_extreme("tw_hlo", "hand_turn", kind="min", decay=0.99),
                "turn": lambda L, M, S, P: M["hand_turn"] if M["front"] else M["shoulder_turn"],
                "turn_hi": lambda L, M, S, P: M["hand_hi"] if M["front"] else M["sh_hi"],
                "turn_lo": lambda L, M, S, P: M["hand_lo"] if M["front"] else M["sh_lo"],
                "turn_pos": _tw_pos("turn_hi", "turn_lo", "turn"),
                "posture_seen": lambda L, M, S, P: float(not M["front"] and M["core"] >= P["CORE_SEEN_MIN"]),
            },
            rep=RepPhase(
                rest_when=lambda M, P: M["turn_pos"] > P["TWIST_HIGH"],
                work_when=lambda M, P: M["turn_pos"] < P["TWIST_LOW"],
                rest_stage="SIDE_A", work_stage="SIDE_B", require_prev=True, initial="SIDE_A",
            ),
            rules=[
                Rule(lambda M, P: (M["posture_seen"] and M["core"] > P["TARGET_POSTURE"] + P["BUFFER"]
                                   and M["lean"] > P["LEAN_MAX"]), "SITTING TOO FAR BACK", ORANGE),
                Rule(lambda M, P: (M["posture_seen"] and M["core"] < P["TARGET_POSTURE"] - P["BUFFER"]
                                   and M["lean"] < P["LEAN_MIN"]), "LEAN BACK MORE", ORANGE),
            ],
            default=("PERFECT V-HOLD POSTURE", GREEN),
            telemetry=[
                lambda M, P: f"Core Angle: {int(M['core'])} (Target: {int(P['TARGET_POSTURE'])})",
                lambda M, P: f"Twist: {M['turn_pos']:.2f}",
            ],
        )

    # ==================================================================
    # 7 & 8. BICEP / HAMMER CURLS
    # The two differ only in calibrated target and how much elbow drift is
    # tolerated (a neutral-grip hammer curl naturally sits slightly wider), so
    # they are built from one shared factory rather than duplicated.
    # ==================================================================
    def _curl(spec_id, name, csv, flare_max, peak_msg, lower_msg, require_prev):
        target = cal(csv, *ARM, "flexion", 45)
        s, n = _src(target)
        if gates:
            # Elbows judged against the lifter's own resting flare, and only
            # once the curl is under way (see _curl_flare_base).
            tuck = Rule(lambda M, P: M["elbow"] < P["FLARE_JUDGE_BELOW"]
                        and (M["flare_rise"] > P["FLARE_RISE_MAX"]
                             or M["drift"] > P["LATERAL_MAX"]),
                        "TUCK ELBOWS IN", RED)
        else:
            tuck = Rule(lambda M, P: M["flare"] > P["FLARE_MAX"] or M["drift"] > P["LATERAL_MAX"],
                        "TUCK ELBOWS IN", RED)
        return ExerciseSpec(
            id=spec_id, name=name, reads=("shoulder", "elbow", "wrist", "hip"),
            side=side, min_visibility=vis(0.35),
            calibration_source=s, calibration_notes=n,
            params={"EXTENDED": 150, "TARGET": float(target), "BUFFER": 15,
                    "FLARE_MAX": flare_max, "LATERAL_MAX": 0.15,
                    "FLARE_RISE_MAX": 20, "FLARE_JUDGE_BELOW": 120},
            metrics={
                "elbow": fs_angle("shoulder", "elbow", "wrist"),
                "flare": angle("hip", "shoulder", "elbow"),
                "drift": x_gap("elbow", "shoulder"),
                "flare_base": _curl_flare_base,
                # How far the elbow has moved out/forward from its resting
                # position: what the tuck rule judges, and what the report quotes.
                "flare_rise": lambda L, M, S, P: M["flare"] - M["flare_base"],
            },
            rep=RepPhase(
                rest_when=lambda M, P: M["elbow"] > P["EXTENDED"],
                work_when=lambda M, P: M["elbow"] < P["TARGET"] + P["BUFFER"],
                rest_stage="DOWN", work_stage="UP", require_prev=require_prev, initial="UP",
                # The fixed pair (curl to within 15 deg of the reference peak)
                # missed real reps by 2 deg from a 45-degree view and every rep
                # from side-on, where the elbow reads 67-145 deg; see AdaptiveRange.
                adaptive=AdaptiveRange("elbow", work_high=False, min_range=35),
            ),
            rules=[
                tuck,
                Rule(lambda M, P: M["elbow"] > P["EXTENDED"] - 10, "ARMS EXTENDED", WHITE),
                Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"] and M["_stage"] == "DOWN",
                     "CURL HIGHER", ORANGE),
                Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"], lower_msg, YELLOW),
            ],
            default=(peak_msg, GREEN),
            telemetry=[lambda M, P: f"Elbow: {int(M['elbow'])}"],
        )

    specs["BICEP"] = _curl("BICEP", "Bicep Curls", "Barbell bicep curl.csv", 25,
                           "PERFECT PEAK!", "LOWER WEIGHT SLOWLY", require_prev=True)
    # require_prev=False preserves the original hammer-curl behaviour exactly.
    specs["HAMMER"] = _curl("HAMMER", "Hammer Curls", "Hammer curl.csv", 35,
                            "PERFECT HAMMER", "LOWER DOWN", require_prev=False)
    if gates:
        # Round 3, HAMMER only (15 clips, legacy Pose and Tasks "full"):
        # - Elbow drift (x gap elbow-shoulder, image widths) reads up to 0.165
        #   on correct close-up curls (vidtest hammer_curl_1 / _2, Tasks), just
        #   over LATERAL_MAX 0.15: "TUCK ELBOWS IN" was logged on both. Judged
        #   per torso length or against the resting drift it does not separate
        #   either (those clips read 0.3-0.57 torso lengths, btc_hammer15 rises
        #   0.125 over rest). LATERAL_MAX is 0.19 for the hammer curl.
        # - A camera that cuts the lifter off at the chest (vidtest video6)
        #   makes Tasks fit a body lying across the picture (torso 46-180 deg
        #   off vertical): its frames passed every visibility gate and counted
        #   2 reps. A standing curl reads 0.7-10 deg (single glitch frames up
        #   to 59). Past FRAMED_LEAN_MAX the frame asks for the camera to be
        #   adjusted, no rule is judged, and the elbow and resting flare hold
        #   their last framed values, so the rep counter cannot move.
        ham = specs["HAMMER"]
        ham.params.update({"LATERAL_MAX": 0.19, "FRAMED_LEAN_MAX": 60})
        ham_elbow, ham_base = ham.metrics["elbow"], ham.metrics["flare_base"]

        def _ham_elbow(L, M, S, P):
            v = ham_elbow(L, M, S, P)
            if M["framed"]:
                S["ham_elbow"] = v
                return v
            return S.get("ham_elbow", P["EXTENDED"])

        def _ham_base(L, M, S, P):
            if M["framed"]:
                return ham_base(L, M, S, P)
            base = S.get("cu_flare_base")
            return M["flare"] if base is None else base
        ham.metrics = {"framed": lambda L, M, S, P: float(
                           midpoint_lean("hip", "shoulder")(L, M, S, P) <= P["FRAMED_LEAN_MAX"]),
                       **ham.metrics, "elbow": _ham_elbow, "flare_base": _ham_base}
        # WHITE, as the framework's gate is worded: the coach treats it as a
        # camera prompt ("NOT FULLY VISIBLE"), not a coloured cue.
        ham.rules = [Rule(lambda M, P: not M["framed"],
                          "ADJUST CAMERA - BODY NOT FULLY VISIBLE (shoulders)", WHITE)] + [
            dc_replace(r, when=lambda M, P, w=r.when: M["framed"] and w(M, P)) for r in ham.rules]

    # ==================================================================
    # 9. LATERAL RAISES
    # ==================================================================
    lat = cal("Lateral raise.csv", "hip", "shoulder", "elbow", "extension", 90)
    # Capped at 85 degrees: above shoulder height the subacromial space narrows,
    # so the app never coaches a user past that even if the recording went higher.
    lat_target = min(float(lat) - 10, 85)
    # "Too high" limit. Measured from the front, this angle is taken against the
    # shoulder-to-hip line, which slopes inward (hips are narrower than
    # shoulders), so arms at true shoulder height read ~100-110 deg, not 90. The
    # old limit (TARGET_UP + BUFFER = 100) therefore fired on every correct rep of
    # the reference recording (peaks 103-120 deg, 15% of frames). The limit sits
    # just above the highest correct peak instead; genuinely high raises
    # (e.g. 150+ deg) are still caught. Parity build keeps the original 100.
    lat_high = 125 if gates else lat_target + 15
    # Arms-down line. With the dumbbells held a little out from the thighs
    # (crawl_lr8, filmed on a vertical phone) the arms never read under 31 deg,
    # so at 30 the rest position was never seen and the whole set counted 0.
    # Correct clips bottom out at 0-21 deg; 40 is still well under the 70 deg
    # needed to count as raised. Parity build keeps the original 30.
    lat_down = 40 if gates else 30
    # Elbow bend is judged only with the arm raised past ELBOW_JUDGE_ABOVE: with
    # the arm hanging, a bent elbow carries no load and ~half the red frames on
    # soft-elbow raises came from there. And 140 sat just above what a correct
    # soft elbow reads from a 45-degree view (flagged frames: median 135-139,
    # the far forearm foreshortened), so the limit is 130 - correct soft-elbow
    # raises went from 4-10% red to 0-1% while the genuinely bent-arm clips
    # still flag. Parity build: the original unconditional 140.
    lat_elbow_min, lat_elbow_from = (130, 45) if gates else (140, -1)
    src, note = _src(lat)
    specs["LATERAL"] = ExerciseSpec(
        id="LATERAL", name="Lateral Raises", reads=("hip", "shoulder", "elbow", "wrist"),
        side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note or f"capped at {lat_target:.0f} deg",
        params={"DOWN": lat_down, "TARGET_UP": lat_target, "BUFFER": 15, "ELBOW_MIN": lat_elbow_min,
                "ELBOW_JUDGE_ABOVE": lat_elbow_from, "HIGH_MAX": lat_high},
        metrics={
            "raise": angle("hip", "shoulder", "elbow"),
            "elbow": angle("shoulder", "elbow", "wrist"),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["raise"] < P["DOWN"],
            work_when=lambda M, P: M["raise"] > P["TARGET_UP"] - P["BUFFER"],
            rest_stage="DOWN", work_stage="UP", require_prev=False, initial="UP",
        ),
        rules=[
            Rule(lambda M, P: M["elbow"] < P["ELBOW_MIN"] and M["raise"] > P["ELBOW_JUDGE_ABOVE"],
                 "STRAIGHTEN ARMS (TOO BENT)", RED),
            Rule(lambda M, P: M["raise"] > P["HIGH_MAX"], "TOO HIGH (LOWER ARMS)", RED),
            Rule(lambda M, P: M["raise"] < P["TARGET_UP"] - P["BUFFER"] and M["_stage"] == "DOWN",
                 "RAISE ARMS HIGHER", ORANGE),
            Rule(lambda M, P: M["raise"] < P["TARGET_UP"] - P["BUFFER"], "LOWER ARMS", YELLOW),
        ],
        default=("PERFECT HEIGHT", GREEN),
        telemetry=[
            lambda M, P: f"Shoulder Raise: {int(M['raise'])} (Target: {int(P['TARGET_UP'])})",
            lambda M, P: f"Elbow Bend: {int(M['elbow'])}",
        ],
    )

    # ==================================================================
    # 10. SHOULDER PRESS
    # The most heavily validated spec in the app. See the long-form notes in
    # tests/legacy/config_legacy.py for the three elbow-depth designs that were
    # tried and rejected before settling on a phase-indexed reference in x/y
    # rather than anything built on MediaPipe's landmark.z.
    # ==================================================================
    press = cal("Shoulder press.csv", *ARM, "extension", 160)
    rise_ref = build_phase_reference(
        "Shoulder press.csv",
        phase=lambda L: (
            calculate_angle(L.p("r_shoulder"), L.p("r_elbow"), L.p("r_wrist"))
            + calculate_angle(L.p("l_shoulder"), L.p("l_elbow"), L.p("l_wrist"))
        ) / 2,
        # In torso lengths (_press_elbow_rise); the parity build keeps the
        # original's image heights.
        value=_press_elbow_rise if gates else (
            lambda L: (L.y("r_shoulder") + L.y("l_shoulder")) / 2 - (L.y("r_elbow") + L.y("l_elbow")) / 2),
    )
    # A rep sweeps through the mid-range angles in a few frames, so in ONE
    # recording those bins hold 4-7 frames of one continuous motion and their
    # stdev (0.0016 at 90-105 deg, 10x tighter than its neighbours) is not a
    # population spread. The original's floor, 0.02 image heights (0.04 torso
    # lengths at the golden recording's distance), was still too tight once the
    # metric was scaled by the body: across 15 press clips (both landmark
    # models) the sustained elbow height at the bottom of a correct rep sat up
    # to 0.12 torso lengths above the golden mean from the front and at 45 deg,
    # because a wide machine or Smith-bar grip and the 2D elbow angle the table
    # is indexed by both change with the setup, not the form. 0.10 torso
    # lengths x ELBOW_RISE_STDEV_MAX (3) = elbows 0.3 torso lengths higher than
    # the golden press at the same bend. The goal-post fault - elbows at or
    # above shoulder height with the arms bent 15-30 deg - is 0.4+ above.
    # (Parity build: the original's table and its 0.02-free stdevs.)
    if gates:
        rise_ref = [(lo, hi, mean, max(sd, 0.10)) for lo, hi, mean, sd in rise_ref]
    src, note = _src(press)
    if gates:
        # wrist_asym is None while _press_both_arms says the far arm is not seen.
        uneven = Rule(lambda M, P: (M["wrist_asym"] is not None
                                    and M["elbow"] > P["UNEVEN_JUDGE_ABOVE"]
                                    and M["wrist_asym"] > P["WRIST_ASYM_MAX"]),
                      "UNEVEN PRESS (BALANCE ARMS)", RED)
        flare = Rule(lambda M, P: (M["both_arms"] and M["elbow"] < P["FLARE_JUDGE_BELOW"]
                                   and M["rise_dev"] > P["ELBOW_RISE_STDEV_MAX"]),
                     "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)", RED)
    else:
        uneven = Rule(lambda M, P: (M["asym"] > P["ASYM_MAX"]
                                    and M["shoulder_width"] > P["SIDE_ON_WIDTH_MAX"]),
                      "UNEVEN PRESS (BALANCE ARMS)", RED)
        flare = Rule(lambda M, P: (M["rise_dev"] > P["ELBOW_RISE_STDEV_MAX"]
                                   and M["shoulder_width"] > P["SIDE_ON_WIDTH_MAX"]),
                     "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)", RED)
    specs["PRESS"] = ExerciseSpec(
        id="PRESS", name="Shoulder Press", reads=("shoulder", "elbow", "wrist", "hip"),
        side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note,
        params={
            "TARGET_EXTENSION": float(press), "BUFFER": 15, "TARGET_START": 70,
            "BACK_LEAN_MAX": 20, "ASYM_MAX": 55, "WRIST_ELBOW_MAX": -0.03,
            "ELBOW_RISE_STDEV_MAX": 3.0, "ELBOW_RISE_REFERENCE": rise_ref,
            # Parity build: never treated as side-on (the original judged every view).
            "SIDE_ON_WIDTH_MAX": 0.25 if gates else -1.0,
            # Both arms are trusted again only past this width once side-on,
            # and only with both elbows and wrists this visible
            # (_press_both_arms). Parity build: never gated.
            "FRONT_ON_WIDTH_MIN": 0.30 if gates else -1.0,
            "FAR_ARM_VIS_MIN": 0.5 if gates else 0.0,
            # The elbow-rise ("flare") check judges the bottom half of the press
            # only, where the goal-post fault lives. At the top the golden
            # recording's single oblique view does not transfer: front-on
            # lockouts read 0.2 torso lengths higher than it, on clean reps.
            "FLARE_JUDGE_BELOW": 90,
            "ELBOW_FORWARD_MARGIN": 0.5, "ELBOW_BACK_MARGIN": 0.5,
            "ELBOW_FORWARD_REFERENCE": None, "ELBOW_BACK_REFERENCE": None,
            # Uneven press: hands more than this many upper-arm lengths apart in
            # height, judged only in the top half of the press (avg elbow above
            # UNEVEN_JUDGE_ABOVE) - at the bottom, from a 45-degree view, the
            # hidden far arm is MediaPipe's guess. See _press_wrist_asym.
            # (ASYM_MAX, the elbow-angle difference, is the parity build's rule.)
            "WRIST_ASYM_MAX": 0.6, "UNEVEN_JUDGE_ABOVE": 100,
            # A counted rep must reach at least this elbow extension, whatever
            # range the adaptive counter learned (AdaptiveRange.rest_limit):
            # fidgeting during machine setup taught it a 79-103 deg "rep".
            "REP_EXTENSION_MIN": 120,
        },
        metrics={
            "r_elbow": side_angle("r", *ARM),
            "l_elbow": side_angle("l", *ARM),
            "elbow": bilateral_angle(*ARM),
            "asym": asymmetry(*ARM),
            # The rep-count signal: the elbow angle, but only while the
            # weights are at or above the shoulders. Straightening the arms
            # with the dumbbells below the shoulders is lifting them off the
            # knees or putting them down, not a lockout - the held value keeps
            # those from counting as reps (a set starts racked at the shoulders,
            # STARTS_IN_WORK, hence TARGET_START before the first valid frame).
            "press_elbow": _press_rep_elbow,
            # Mean elbow depth relative to the shoulder. Only consumed by the two
            # z-based drift checks, which ship DISABLED (their references are None)
            # after measurement showed MediaPipe's monocular z is too noisy to
            # separate this fault from normal rep-to-rep variation.
            "elbow_z": lambda L, M, S, P: ((L.z("l_elbow") - L.z("l_shoulder"))
                                           + (L.z("r_elbow") - L.z("r_shoulder"))) / 2,
            "wrist_vs_shoulder": bilateral_y_diff("wrist", "shoulder"),
            "wrist_vs_elbow": bilateral_y_diff("wrist", "elbow"),
            "elbow_rise": (lambda L, M, S, P: _press_elbow_rise(L)) if gates
                          else bilateral_y_diff("shoulder", "elbow"),
            "back": midpoint_lean("hip", "shoulder"),
            # Shoulder width in torso lengths (EMA so one jittery frame cannot
            # flip it): ~0.85-1.4 facing the camera, ~0.35 in the golden recording's
            # oblique view; under SIDE_ON_WIDTH_MAX (~17 deg or less from
            # side-on) the far arm is hidden behind the head and torso and
            # MediaPipe invents it (the far elbow reads 0-5 deg all set long),
            # while the near arm's elbow bend is foreshortened (15-30 deg at the
            # bottom of a real press). The checks that need BOTH arms or a true
            # elbow bend refuse to judge from there.
            "shoulder_width": smoothed("pr_shoulder_w", lambda L, M, S, P: (
                (L.x("l_shoulder") - L.x("r_shoulder")) ** 2
                + (L.y("l_shoulder") - L.y("r_shoulder")) ** 2) ** 0.5
                / max(torso_length(L), 1e-6)),
            # Both arms in view (1/0); needs shoulder_width. wrist_asym needs it.
            "both_arms": _press_both_arms,
            "wrist_asym": _press_wrist_asym,
            "rise_dev": binned_deviation("elbow_rise", "elbow", "ELBOW_RISE_REFERENCE"),
            "fwd_dev": lambda L, M, S, P: -binned_deviation(
                "elbow_z", "elbow", "ELBOW_FORWARD_REFERENCE")(L, M, S, P),
            "back_dev": binned_deviation("elbow_z", "elbow", "ELBOW_BACK_REFERENCE"),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] > P["TARGET_EXTENSION"] - P["BUFFER"],
            work_when=lambda M, P: M["elbow"] <= P["TARGET_START"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
            # A dumbbell press filmed from the front and below often tops out at
            # 135-150 deg in 2D (arms tilt toward the camera and many lifters
            # stop just short of lockout), under the fixed 155 deg rest line, so
            # a whole set counted as 1 rep. Count on the user's own range; the
            # "PRESS HIGHER (LOCKOUT)" cue still uses the absolute target.
            adaptive=AdaptiveRange("press_elbow", work_high=False, rest_limit="REP_EXTENSION_MIN"),
        ),
        rules=[
            Rule(lambda M, P: M["wrist_vs_shoulder"] > 0, "RAISE WEIGHTS TO SHOULDERS", WHITE),
            Rule(lambda M, P: M["back"] > P["BACK_LEAN_MAX"],
                 "KEEP TORSO UPRIGHT (DON'T LEAN)", RED),
            Rule(lambda M, P: M["wrist_vs_elbow"] > P["WRIST_ELBOW_MAX"],
                 "KEEP WRISTS ABOVE ELBOWS", RED),
            Rule(lambda M, P: M["fwd_dev"] > P["ELBOW_FORWARD_MARGIN"],
                 "ELBOWS TOO FAR FORWARD (ROTATE BACK)", RED),
            Rule(lambda M, P: M["back_dev"] > P["ELBOW_BACK_MARGIN"],
                 "ELBOWS TOO FAR BACK (BRING FORWARD SLIGHTLY)", RED),
            flare,
            uneven,
            Rule(lambda M, P: M["elbow"] > P["TARGET_EXTENSION"] - P["BUFFER"],
                 "PERFECT PRESS!", GREEN),
            Rule(lambda M, P: M["elbow"] <= P["TARGET_START"], "GOOD DEPTH, PRESS UP!", GREEN),
            Rule(lambda M, P: M["_stage"] == "UP", "LOWER ALL THE WAY DOWN", ORANGE),
        ],
        default=("PRESS HIGHER (LOCKOUT)", YELLOW),
        telemetry=[
            lambda M, P: f"Avg Elbow: {int(M['elbow'])} (Must drop below: {int(P['TARGET_START'])})",
            lambda M, P: f"L: {int(M['l_elbow'])} | R: {int(M['r_elbow'])}",
            lambda M, P: f"Back Lean: {int(M['back'])} (Max: {int(P['BACK_LEAN_MAX'])})",
        ],
    )

    # ==================================================================
    # 11-13. BARBELL BENCH PRESS FAMILY (flat / incline / decline)
    # One factory: the three differ only in calibrated depth, lockout, and the
    # torso angle the bench itself puts you at. The injury-relevant fault is the
    # same for all three - elbows flaring wide, which drives the humeral head
    # into the acromion under load.
    # ==================================================================
    import math
    import os

    import numpy as np

    from calibration import GOLDEN_DIR, read_frames
    from pose_math import Landmarks

    def _bench_view_cue(L):
        # Cosine between ear-midpoint->nose (anterior) and shoulder->hip
        # midpoints. Both vectors are mirror-symmetric, so a user facing the
        # other way reads the same.
        ex = (L.x("l_ear") + L.x("r_ear")) / 2
        ey = (L.y("l_ear") + L.y("r_ear")) / 2
        vx, vy = L.x("nose") - ex, L.y("nose") - ey
        ux = (L.x("l_hip") + L.x("r_hip") - L.x("l_shoulder") - L.x("r_shoulder")) / 2
        uy = (L.y("l_hip") + L.y("r_hip") - L.y("l_shoulder") - L.y("r_shoulder")) / 2
        nv, nu = math.hypot(vx, vy), math.hypot(ux, uy)
        if nv < 1e-4 or nu < 1e-3:
            return None
        return (vx * ux + vy * uy) / (nv * nu)

    def _bench_view_cue_median(csv):
        frames = read_frames(os.path.join(GOLDEN_DIR, csv)) if csv else []
        cues = [c for c in (_bench_view_cue(Landmarks(f, "r")) for f in frames) if c is not None]
        return float(np.median(cues)) if cues else None

    def _bench_view_ema(L, M, S, P):
        c = _bench_view_cue(L)
        prev = S.get("bench_view")
        if c is not None:
            S["bench_view"] = c if prev is None else prev + 0.05 * (c - prev)
            S["bench_view_n"] = S.get("bench_view_n", 0) + 1
        return S.get("bench_view", 0.0)

    # Robust build only (see `steady` in _bench): the median of the last
    # REP_MEDIAN_FRAMES elbow angles, and how many frames in a row a fault
    # condition has held.
    def _bench_elbow_median(L, M, S, P):
        buf = S.setdefault("bench_el", [])
        buf.append(M["elbow"])
        del buf[:-P["REP_MEDIAN_FRAMES"]]
        return sorted(buf)[len(buf) // 2]

    def _bench_run(key, cond):
        def fn(L, M, S, P):
            S[key] = S.get(key, 0) + 1 if cond(M, P) else 0
            return S[key]
        return fn

    # INCLINE / DECLINE only (see `angled` in _bench): the shorter of the two
    # projected upper arms (shoulder->elbow) over the longer.
    def _bench_arm_ratio(L, M, S, P):
        a = math.hypot(L.x("l_shoulder") - L.x("l_elbow"), L.y("l_shoulder") - L.y("l_elbow"))
        b = math.hypot(L.x("r_shoulder") - L.x("r_elbow"), L.y("r_shoulder") - L.y("r_elbow"))
        return min(a, b) / max(a, b, 1e-6)

    def _bench(spec_id, name, csv, flare_margin, torso_label):
        # A benched elbow bottoms out somewhere between roughly 45 and 110
        # degrees; a lockout is 150+. Anything outside those is the camera, not
        # the athlete.
        lock = cal(csv, *ARM, "extension", 165, min_range=80, plausible=(150, 180))
        depth = cal(csv, *ARM, "flexion", 70, min_range=80, plausible=(45, 110))
        s, n = _src(lock, depth)
        work_thr, rest_thr = rom_thresholds(float(depth), float(lock))

        # Elbow flare on a BENCH cannot use a fixed angle the way a pushup can.
        # Lying down, the hip->shoulder->elbow angle is measured against a
        # horizontal torso and is heavily foreshortened by wherever the camera
        # happens to sit; measured across the three bench recordings it sits
        # around 150 degrees at mid-rep, nowhere near the ~75 that means "flared"
        # on a standing movement. A fixed threshold flagged 54-71% of frames of
        # correct form.
        #
        # So flare is judged the same way the shoulder press judges elbow rise:
        # against a phase-indexed reference of what this movement's own reference
        # recording shows at each point in the rep, firing only on a deviation
        # several standard deviations beyond it.
        flare_ref = build_phase_reference(
            csv,
            phase=lambda L: calculate_angle(L.p("shoulder"), L.p("elbow"), L.p("wrist")),
            value=lambda L: calculate_angle(L.p("hip"), L.p("shoulder"), L.p("elbow")),
            names=("shoulder", "elbow", "wrist", "hip"),
        )
        # Each reference is two or three reps, so some phase bins report a
        # spread under 1 deg (Decline bench press.csv: 0.87) - far below the
        # few degrees a 2D shoulder angle moves with landmark jitter and
        # camera aspect alone, which made the same recording seen through a
        # 4:3 camera log a flare. Floor the spread at 8 deg: at a 2.5-3 sd
        # margin that still fires on a +30 deg flare (tucked ~45 -> flared ~80).
        flare_ref = [(lo, hi, mean, max(sd, 8.0)) for lo, hi, mean, sd in flare_ref]
        # ...but that reference only holds from the side of the body it was
        # filmed from. Lowering the bar drives the elbow POSTERIOR (towards the
        # bench), and from an oblique camera that motion projects onto the
        # torso line: filmed from the head end it reads as the elbow moving
        # towards the hips, from the foot end as it moving past the shoulder.
        # incline bench press_1 (filmed from the foot end) shows 125-150 deg at
        # the bottom of correct reps where the head-end reference has 64-77, a
        # gap larger than any flare - no margin separates the two.
        # Which end the camera sits at is read from the head: ear->nose points
        # anterior, so its cosine with the shoulder->hip line is ~0 from the
        # side, negative from the head end and positive from the foot end
        # (Benchpress.csv -0.62, Inclined -0.47, Decline +0.32; incline bench
        # press_1 +0.64). Flare is only judged while the live view matches
        # the reference recording's.
        ref_view = _bench_view_cue_median(csv)
        tuck = lambda M, P: (M["flare_view_ok"] and M["elbow"] < P["WORK_THR"]
                             and M["flare_dev"] > P["FLARE_MARGIN"])
        uneven = lambda M, P: M["both_run"] >= P["BOTH_ARMS_FRAMES"] and M["asym"] > P["ASYM_MAX"]
        # Robust build only (the parity build keeps the per-frame rules
        # below; INCLINE / DECLINE: see `angled`). On 15 bench videos filmed from
        # the side, both ends and 45 deg, a foreshortened arm makes the 2D
        # elbow angle jump 60-150 deg for one to three frames, and a counted
        # rep needs only one frame over REST_THR: a front-45 clip counted 5
        # reps for 2, a head-end clip 7-8 for 4. The counter reads the median
        # of the last 5 frames instead (counts in tolerance 10 -> 13 of 15,
        # legacy landmarks; 10 -> 11, Tasks). The same jumps fired the two RED
        # cues on correct form for 1-7 frames at a time (UNEVEN PRESS logged
        # on a side view whose far arm is invented, TUCK ELBOWS logged on a
        # demo that keeps the elbows in), so each must now hold for
        # TUCK_FRAMES / UNEVEN_FRAMES frames in a row (logged on correct form:
        # 3 -> 0 legacy, 7 -> 2 Tasks); a real flare or a lagging arm lasts
        # the whole bottom or press (the audit's +30 deg flare is still logged).
        steady = gates and spec_id in ("BENCH", "INCLINE", "DECLINE")
        # INCLINE and DECLINE take the same two fixes in the robust build,
        # plus the two below (all four together, on 28 incline/decline clips,
        # 20 raw + 8 vidtest: counts in tolerance 22 -> 24 of 26 legacy,
        # 17 -> 21 Tasks; faults logged on correct form 22 -> 4 legacy,
        # 27 -> 4 Tasks):
        # - UNEVEN PRESS compares the two 2D elbow angles, which only means
        #   something when both arms are seen from the same angle. From 45
        #   degrees off the head or foot end, one arm points at the camera:
        #   on a symmetric decline press (crawl_dbp2) the near elbow read
        #   7-17 deg and the far one 78-86, and UNEVEN PRESS was logged on
        #   every rep. The same foreshortening shortens that upper arm, so
        #   the rule now also needs the shorter projected upper arm to be at
        #   least UNEVEN_ARM_RATIO of the longer one.
        # - DECLINE: its reference recording bottoms at 24 deg in 2D (depth
        #   clamped to 45, WORK_THR 84). On a side view of 7 correct reps
        #   (vidtest decline_bench_press_2) the median elbow bottoms at
        #   90-105 deg on Tasks and 73-110 on legacy, so 6 of 7 reps never
        #   reached the threshold (Tasks counted 1, legacy 2). DECLINE_WORK_THR
        #   (115) counts them (7 on Tasks, 6 legacy); on the 12 other decline
        #   clips no count moves by more than one, except crawl_d5 (28 reps:
        #   28 -> 30 legacy, 27 -> 30 Tasks, inside its tolerance).
        angled = steady and spec_id != "BENCH"
        if angled:
            _uneven_any_view = uneven
            uneven = lambda M, P: _uneven_any_view(M, P) and M["arm_ratio"] >= P["UNEVEN_ARM_RATIO"]
        if angled and spec_id == "DECLINE":
            work_thr = 115.0  # DECLINE_WORK_THR
        rep_elbow = "elbow_rep" if steady else "elbow"
        return ExerciseSpec(
            id=spec_id, name=name, reads=("shoulder", "elbow", "wrist", "hip"),
            side=side, min_visibility=vis(0.40),
            gate_message="MOVE CAMERA TO YOUR SIDE - ARMS NOT VISIBLE",
            calibration_source=s, calibration_notes=n or f"{torso_label}, depth {float(depth):.0f} deg",
            params={"LOCKOUT": float(lock), "DEPTH": float(depth),
                    "WORK_THR": work_thr, "REST_THR": rest_thr,
                    "FLARE_REFERENCE": flare_ref, "FLARE_MARGIN": flare_margin,
                    "FLARE_VIEW_REF": ref_view, "FLARE_VIEW_TOL": 0.5, "FLARE_VIEW_FRAMES": 15,
                    "WRIST_STACK_MAX": 0.09, "ASYM_MAX": 45, "BOTH_ARMS_FRAMES": 10,
                    **({"REP_MEDIAN_FRAMES": 5, "TUCK_FRAMES": 8, "UNEVEN_FRAMES": 10} if steady else {}),
                    **({"UNEVEN_ARM_RATIO": 0.7} if angled else {})},
            metrics={
                "elbow": angle("shoulder", "elbow", "wrist"),
                "flare": angle("hip", "shoulder", "elbow"),
                "flare_dev": binned_deviation("flare", "elbow", "FLARE_REFERENCE"),
                # Smoothed over ~1 s: the nose/ear landmarks jitter frame to
                # frame, and the camera end does not change mid-set.
                "view": _bench_view_ema,
                "flare_view_ok": lambda L, M, S, P: (
                    P["FLARE_VIEW_REF"] is not None and S.get("bench_view_n", 0) >= P["FLARE_VIEW_FRAMES"]
                    and abs(M["view"] - P["FLARE_VIEW_REF"]) <= P["FLARE_VIEW_TOL"]),
                # Wrist should stay stacked vertically over the elbow; a wrist
                # drifting horizontally away from it means a bent-back wrist
                # taking load through the joint instead of the forearm.
                "wrist_stack": x_gap("wrist", "elbow"),
                "asym": asymmetry(*ARM),
                # EVERY arm joint must be seen, not their average: on
                # Decline bench press.csv the far elbow sits at 0.18 but the
                # mean of the four still reached 0.64, so a real arm was
                # compared with a guessed one on 35% of correct-form frames.
                "both_arms": min_visibility("r_elbow", "l_elbow", "r_wrist", "l_wrist"),
                # ...and for several frames in a row. While the tracker locks on
                # it briefly reports a hidden far arm as visible (Decline bench
                # press.csv frames 0-4: 0.91 falling to 0.64), which logged a
                # false UNEVEN PRESS on correct form.
                "both_run": lambda L, M, S, P: S.__setitem__(
                    "bench_both", S.get("bench_both", 0) + 1 if M["both_arms"] > 0.6 else 0
                ) or S["bench_both"],
                **({"arm_ratio": _bench_arm_ratio} if angled else {}),
                **({"elbow_rep": _bench_elbow_median,
                    "tuck_run": _bench_run("bench_tuck", tuck),
                    "uneven_run": _bench_run("bench_uneven", uneven)} if steady else {}),
            },
            rep=RepPhase(
                rest_when=lambda M, P: M[rep_elbow] > P["REST_THR"],
                work_when=lambda M, P: M[rep_elbow] < P["WORK_THR"],
                rest_stage="UP", work_stage="DOWN", require_prev=True,
            ),
            rules=[
                # Judged only in the bottom of the rep (below the depth
                # threshold). That is where a flared humerus is loaded into
                # the acromion; near lockout the upper arm points at the
                # ceiling, its direction against the torso says nothing about
                # flare, and the reference there is camera geometry - on
                # decline bench press_2 all 291 TUCK frames had the elbow at 137-180.
                Rule((lambda M, P: M["tuck_run"] >= P["TUCK_FRAMES"]) if steady else tuck,
                     "TUCK ELBOWS (SHOULDER RISK)", RED),
                Rule(lambda M, P: M["wrist_stack"] > P["WRIST_STACK_MAX"],
                     "STACK WRISTS OVER ELBOWS", ORANGE),
                # Only judged when the camera can actually see both arms - on a
                # pure side view the far arm is interpolated, and comparing a
                # real arm against an invented one flags every single rep.
                Rule((lambda M, P: M["uneven_run"] >= P["UNEVEN_FRAMES"]) if steady else uneven,
                     "UNEVEN PRESS (BALANCE ARMS)", RED),
                Rule(lambda M, P: M["elbow"] > P["LOCKOUT"] - 10, "ARMS LOCKED (LOWER SLOWLY)", WHITE),
                Rule(lambda M, P: M["elbow"] > P["WORK_THR"] and M["_stage"] == "UP",
                     "LOWER TO CHEST", ORANGE),
                Rule(lambda M, P: M["elbow"] > P["WORK_THR"], "PRESS UP", YELLOW),
            ],
            default=("PERFECT DEPTH", GREEN),
            telemetry=[
                lambda M, P: f"Elbow: {int(M['elbow'])} (Depth target: {int(P['DEPTH'])})",
                lambda M, P: f"Elbow path: {M['flare_dev']:+.1f} sd (Max: {P['FLARE_MARGIN']:.1f})",
            ],
        )

    specs["BENCH"] = _bench("BENCH", "Bench Press", "Benchpress.csv", 3.0, "flat bench")
    # Incline shifts load onto the front delt, where a flared elbow is even less
    # well tolerated, so the deviation allowance tightens as the bench gets more upright.
    specs["INCLINE"] = _bench("INCLINE", "Incline Bench Press", "Inclined bench press.csv", 2.5, "incline")
    specs["DECLINE"] = _bench("DECLINE", "Decline Bench Press", "Decline bench press.csv", 3.0, "decline")

    # ==================================================================
    # 14. CHEST FLY MACHINE
    # A fly is an ARC, not a press: the elbow angle should stay roughly fixed
    # while the shoulder opens and closes. Both failure modes are measurable -
    # opening too far (anterior capsule stretched under load) and letting the
    # elbow bend and straighten (the movement has silently become a press).
    #
    # Reps are counted on HAND SPREAD (wrist-to-wrist distance in torso
    # lengths), not on the hip-shoulder-elbow angle. A fly is horizontal
    # adduction; seen from the front or at an angle (as in Chest fly
    # machine.csv) it is the hands coming together, while the
    # hip-shoulder-elbow angle - the arm's elevation in the image plane -
    # barely changes and its extremes are tracking noise. Counted on that
    # angle, the reference recording's one clean open -> closed -> open cycle
    # (spread 0.80 -> 0.10 -> 0.85) produced 0 reps: its "open" target (95 deg)
    # came from frame 0 alone and was never reached again.
    # ==================================================================
    fly_open = cal("Chest fly machine.csv", "hip", "shoulder", "elbow", "extension", 80, min_range=50,
                   plausible=(55, 100))
    spread_open = cal_metric("Chest fly machine.csv", hand_spread_value, "extension", 0.9,
                             FLY_SPREAD_JOINTS, min_range=0.4, scale=torso_length)
    spread_closed = cal_metric("Chest fly machine.csv", hand_spread_value, "flexion", 0.15,
                               FLY_SPREAD_JOINTS, min_range=0.4, scale=torso_length)
    fly_work, fly_rest = rom_thresholds(float(spread_closed), float(spread_open))

    # Round 3 (15 real clips, front, 45-degree and oblique views): hand spread in
    # torso lengths depends on the camera and the machine. Correct open
    # positions read 0.8 (the oblique golden clip) to 3.1 (front-on, straight
    # arms, short torso); pec decks whose handles stop apart close at 0.4-0.5,
    # above WORK_THR (0.32), so btc_fly24, crawl_fly3 and the chest_fly_machine_2
    # tutorial counted 0-1 of 1, 7 and 2 reps. The counter and the squeeze /
    # open cues now use this lifter's own range once it spans FLY_MIN_RANGE:
    # squeezed under 30% of it, open over 70% (never under REST_THR), as
    # AdaptiveRange does (5-frame median, extremes relaxing at 0.997/frame).
    # Before that (and in the legacy build) the fixed thresholds apply.
    def _fly_range(L, M, S, P):
        v = float(M["spread"])
        S["_fly_thr"] = (P["WORK_THR"], P["REST_THR"], P["REST_THR"])
        if not gates or S.get("_frame") is None:
            return 0.0
        buf = S.setdefault("_fly_buf", [])
        buf.append(v)
        del buf[:-5]
        if len(buf) < 5:
            return 0.0     # a median of one or two frames is no glitch filter
        med = sorted(buf)[len(buf) // 2]
        hi, lo = S.get("_fly_hi", med), S.get("_fly_lo", med)
        hi = med if med >= hi else hi + (med - hi) * 0.003
        lo = med if med <= lo else lo + (med - lo) * 0.003
        S["_fly_hi"], S["_fly_lo"] = hi, lo
        span = hi - lo
        if span < P["FLY_MIN_RANGE"]:
            return 0.0
        # (squeeze, open, arms-out): the elbow's bend is only judged with the
        # arms out near the widest point, where a front camera sees the arm
        # side-on. Towards the squeeze the forearms point at the camera: every
        # front-view clip read 9-60 deg there (DON'T BEND ARMS on correct reps).
        S["_fly_thr"] = (lo + 0.3 * span, max(hi - 0.3 * span, P["REST_THR"]), hi - 0.15 * span)
        return span

    src, note = _src(spread_open, spread_closed)
    specs["FLY"] = ExerciseSpec(
        id="FLY", name="Chest Fly Machine", reads=("shoulder", "elbow", "wrist", "hip"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src,
        calibration_notes=note or (f"hand spread {float(spread_closed):.2f}-{float(spread_open):.2f} "
                                   "torso lengths"),
        params={"SPREAD_OPEN": float(spread_open), "SPREAD_CLOSED": float(spread_closed),
                "WORK_THR": fly_work, "REST_THR": fly_rest,
                # Opening too wide, judged on HAND SPREAD. It used to be the
                # hip-shoulder-elbow angle (> 95 deg), which is the arm's HEIGHT
                # in a front view, not how far it opens: the reference sits at
                # 28-57 deg, and +60 deg of injected opening fired on only 16% of
                # frames. 1.5x the calibrated open position is above anything the
                # correct reference does (max 1.17, one glitched frame) and well
                # short of arms in line with the body (~2.5 torso lengths).
                "OVER_SPREAD": 1.5 * float(spread_open),
                # Seen from the front, a fly's soft elbow bend is foreshortened
                # (reference median 125-128 deg), so 120 nagged correct reps. The
                # fault is bending enough that the fly becomes a press.
                "ELBOW_MIN": 100, "ELBOW_MAX": 178,
                # Smallest open-to-squeeze range (torso lengths) the counter
                # learns from: the golden clip spans 0.72, front views 1.0-2.6.
                "FLY_MIN_RANGE": 0.5,
                # A squeeze only counts with the torso within ~60 deg of
                # vertical (shoulders above the hips by half a torso length):
                # bending over to set the seat (chest_fly_machine_2, 9-14 s)
                # brought the hands together and counted a rep. A reclined
                # seat seen side-on reads 0.59 at the lowest.
                "UPRIGHT_MIN": 0.5 if gates else -9.0,
                # ...and with the hands up in front of the chest (wrists this many
                # torso lengths above the hips): every squeeze on the clips is at
                # 0.57 or more; standing up from the seat with the hands low
                # (chest_fly_machine_2, 14 s) or a camera panning over the legs
                # (crawl_fly6) brought the wrists together at -2.5 to 0.3.
                "HANDS_MIN": 0.4 if gates else -99.0},
        metrics={
            "open": angle("hip", "shoulder", "elbow"),
            "elbow": angle("shoulder", "elbow", "wrist"),
            "spread": hand_spread(),
            "fly_range": _fly_range,
            "squeeze_thr": lambda L, M, S, P: S["_fly_thr"][0],
            "open_thr": lambda L, M, S, P: S["_fly_thr"][1],
            # How far the hands are from the squeeze / open lines the counter
            # uses (torso lengths; <= 0 squeezed, >= 0 open), for the HUD checks.
            "squeeze_gap": lambda L, M, S, P: M["spread"] - S["_fly_thr"][0],
            "open_gap": lambda L, M, S, P: M["spread"] - S["_fly_thr"][1],
            "upright": lambda L, M, S, P: ((L.y("l_hip") + L.y("r_hip") - L.y("l_shoulder") - L.y("r_shoulder"))
                                           / 2 / max(torso_length(L), 1e-6)),
            "hands_up": lambda L, M, S, P: ((L.y("l_hip") + L.y("r_hip") - L.y("l_wrist") - L.y("r_wrist"))
                                            / 2 / max(torso_length(L), 1e-6)),
            "arc_judged": lambda L, M, S, P: (1.0 if not gates or M["fly_range"] <= 0
                                              or M["spread"] >= S["_fly_thr"][2] else 0.0),
            # The LESS bent arm. Turning a fly into a press bends both arms; one
            # arm reading bent is foreshortening (an angled camera looking down
            # the forearm: Chest fly machine.csv's left elbow reads ~90 deg at
            # the open position on correct reps) or a one-frame glitch.
            "elbow_both": lambda L, M, S, P: max(
                calculate_angle(L.p("l_shoulder"), L.p("l_elbow"), L.p("l_wrist")),
                calculate_angle(L.p("r_shoulder"), L.p("r_elbow"), L.p("r_wrist"))),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["spread"] > M["open_thr"],
            work_when=lambda M, P: (M["spread"] < M["squeeze_thr"] and M["upright"] >= P["UPRIGHT_MIN"]
                                    and M["hands_up"] >= P["HANDS_MIN"]),
            rest_stage="OPEN", work_stage="CLOSED", require_prev=True, initial="OPEN",
        ),
        rules=[
            # TOO WIDE is legacy-build only. Opening too far is the arms
            # swinging BEHIND the body, a movement in depth: from the front a
            # correct open already has the arms in line with the shoulders
            # (spread / 2D arm span 0.80-0.99 on the 12 front and 45-degree
            # clips, 0.86-3.1 torso lengths), so no 2D spread separates it from
            # the fault. Against OVER_SPREAD (1.23) it was red on 4-72% of the
            # frames of 11 of the 15 clips, all with normal form by eye.
            *([] if gates else [Rule(lambda M, P: M["spread"] > P["OVER_SPREAD"],
                                     "TOO WIDE (SHOULDER CAPSULE STRAIN)", RED)]),
            Rule(lambda M, P: M["elbow_both"] < P["ELBOW_MIN"] and M["arc_judged"] > 0,
                 "DON'T BEND ARMS (HOLD THE ARC)", ORANGE),
            Rule(lambda M, P: M["spread"] > M["squeeze_thr"] and M["_stage"] == "CLOSED",
                 "OPEN SLOWLY, CONTROL THE STRETCH", YELLOW),
            Rule(lambda M, P: M["spread"] > M["squeeze_thr"], "SQUEEZE CHEST TOGETHER", ORANGE),
        ],
        default=("PERFECT SQUEEZE", GREEN),
        telemetry=[
            lambda M, P: f"Hand spread: {M['spread']:.2f} (Squeeze below {M['squeeze_thr']:.2f})",
            lambda M, P: f"Elbow Bend: {int(M['elbow'])} (hold ~{int(P['ELBOW_MIN'])}+)",
        ],
    )

    # ==================================================================
    # 15. DEADLIFT
    # Its golden recording is unusable (hip angle moves 24 degrees across the
    # whole clip, elbows read 176-180 throughout - filmed front-on, where a hip
    # hinge is close to invisible in 2D), so every threshold here is a
    # documented fallback rather than a derived one, and the app labels it so.
    # The checks are deliberately limited to faults with an unambiguous 2D
    # signature from a side view; nothing here tries to infer spinal rounding,
    # which a single monocular camera genuinely cannot see.
    # ==================================================================
    dl_bottom = cal("Deadlift.csv", "shoulder", "hip", "knee", "flexion", 95, min_range=60)
    dl_top = cal("Deadlift.csv", "shoulder", "hip", "knee", "extension", 172, min_range=60)
    src, note = _src(dl_bottom, dl_top)
    from spec_framework import AdaptiveRange as _AdaptiveRange
    from pose_math import SIDE_ON_MAX_SPREAD as _DL_SIDE_ON
    specs["DEADLIFT"] = ExerciseSpec(
        id="DEADLIFT", name="Deadlift", reads=("shoulder", "hip", "knee", "ankle"),
        side=side, min_visibility=vis(0.45),
        gate_message="STAND SIDE-ON TO THE CAMERA - HIPS AND KNEES NOT VISIBLE",
        calibration_source=src,
        calibration_notes=note or "documented ROM fallback",
        params={"HIP_BOTTOM": float(dl_bottom), "HIP_TOP": float(dl_top), "BUFFER": 20,
                # Below this the hips have shot up ahead of the bar, leaving the
                # back to do the lifting - the classic stiff-legged failure.
                "STIFF_KNEE_MIN": 155, "STIFF_HIP_MAX": 110,
                "LEAN_BACK_MAX": 20,
                # Lockout = knees (near) straight. Past it, shoulders more than
                # BACK_LEAN_MAX behind the hips, or the hips pushed HIP_THRUST_MAX
                # torso lengths in front of the ankle-shoulder line, is leaning
                # back to "finish" the lift - lumbar hyperextension under load.
                # A clean side-on lockout reads up to 17 deg of back lean (the
                # shoulder landmark sits behind the hip one when standing tall)
                # and hip_thrust 0.16; a demonstrated lean-back 15-20 deg and
                # 0.24-0.29, with the knees at 151-155 in 2D.
                "LOCK_KNEE_MIN": 150, "BACK_LEAN_MAX": 20, "HIP_THRUST_MAX": 0.2,
                # Hips shooting up is judged on the way up only (hip angle opened
                # HIPS_FIRST_RISE since the bottom), side-on, once the knees are
                # nearly straight while the torso is still at least
                # HIPS_HIGH_INCL_MIN forward: a correct first pull also
                # straightens the knees 30-50 deg with the torso angle unchanged.
                "HIPS_FIRST_KNEE": 30, "HIPS_FIRST_RATIO": 0.25, "HIPS_FIRST_RISE": 10,
                "HIPS_HIGH_INCL_MIN": 45,
                # Reps are counted on torso incline (see _dl_incline). Lockout is
                # a vertical torso; the floor position of a conventional pull
                # puts it 45-65 deg forward (63 on the front-on reference clip).
                "INCL_TOP": 25, "INCL_BOTTOM": 45,
                "INCL_SHIN_FLOOR": 0.9, "INCL_REF_DECAY": 0.999,
                # Incline and 2D lean further apart than this = the picture is
                # not a profile, so the 2D hip angle and lean are not the real
                # ones: front-on the hinge goes toward the lens (lean 6-15 while
                # incline is 63); from a raised camera at 45 deg the shoulders
                # even drop BELOW the hips in the image (lean 180, hip angle 8,
                # incline 90). Side-on the two agree within ~17 deg even though
                # a non-square frame squashes or stretches the lean's x axis.
                "HIDDEN_HINGE_GAP": 25},
        metrics={
            "hip": angle("shoulder", "hip", "knee"),
            "knee": angle("hip", "knee", "ankle"),
            "torso": smoothed("dl_torso", lean("hip", "shoulder"), alpha=0.8),
            "back_lean": smoothed("dl_back", signed_back_lean(), alpha=0.6),
            "shoulder_below_hip": y_diff("shoulder", "hip"),
            # Since the bottom of this rep: how far the knees have straightened,
            # and how far the torso has risen toward vertical.
            # Unsmoothed torso lean: the EMA above lags by a frame-rate
            # dependent amount, which at 15 fps made the knees look ahead of the
            # torso on clean lifts.
            "torso_raw": lean("hip", "shoulder"),
            "knee_gain": _dl_since_bottom("knee"),
            "torso_rise": _dl_since_bottom("torso"),
            # Hip angle opened since the bottom: > 0 only on the way UP (on
            # the way down the bottom follows the hip, so it stays ~0).
            "hip_rise": lambda L, M, S, P: M["hip"] - S.get("dl_bot_hip", M["hip"]),
            "incline": _dl_incline,
            # True when the hip angle / lean do not show the real hinge (not side-on).
            "hinge_hidden": lambda L, M, S, P: abs(M["incline"] - M["torso_raw"]) > P["HIDDEN_HINGE_GAP"],
            # 1 when the shoulders overlap in the picture (profile view, as
            # signed_back_lean's test), else 0: the 2D knee angle only shows a
            # real bend side-on (front-on a bent knee reads 155-160).
            "side_on": lambda L, M, S, P: float(abs(L.x("l_shoulder") - L.x("r_shoulder"))
                                                <= _DL_SIDE_ON * max(torso_length(L), 1e-6)),
            # Side-on: how far the hips sit IN FRONT of the ankle-shoulder line
            # (torso lengths, + = toward the way the athlete faces). Pushing the
            # hips through and the shoulders back at lockout reads 0.24-0.29;
            # standing tall reads 0.03-0.16. 0 when not side-on.
            "hip_thrust": lambda L, M, S, P: _dl_hip_thrust(L) if M["side_on"] else 0.0,
        },
        # Counted on torso incline, not the 2D hip angle: from the front the hip
        # angle never left 157-174 through a full rep (counted 0), and from 45
        # deg it read 175 on one side at the bottom. Incline reads the hinge from
        # any side or front view. The adaptive range covers lifters whose floor
        # position is more upright (sumo, long arms) than INCL_BOTTOM.
        rep=RepPhase(
            rest_when=lambda M, P: M["incline"] < P["INCL_TOP"],
            work_when=lambda M, P: M["incline"] > P["INCL_BOTTOM"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
            adaptive=_AdaptiveRange("incline", work_high=True, min_range=35),
        ) if not original_order else RepPhase(
            rest_when=lambda M, P: M["hip"] > P["HIP_TOP"] - P["BUFFER"],
            work_when=lambda M, P: M["hip"] < P["HIP_BOTTOM"] + P["BUFFER"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=[
            # Hips shooting up: on the way up the knees straighten while the
            # torso stays down, so the back ends up lifting a straight-legged
            # load. The static test alone (straight knee + hip < 110) only
            # matched a torso near horizontal; a real hips-first pull keeps the
            # torso at 45-60 deg (tests/synthetic_deadlift.py), so the movement
            # itself is judged too: knees +30 deg from the bottom while the torso
            # has risen less than a quarter of that.
            # Both tests read the 2D hip angle and lean, which are not the real
            # ones unless the camera sees the hinge in profile (front-on the
            # torso never appears to rise; from above the hip angle reads 8 deg
            # at a normal bottom position), so off-profile it refuses to judge.
            # On 15 real clips both tests fired on correct lifts: lowering with
            # the hips back and the knees straight (the right way to lower),
            # a correct first pull (knees +30-50 deg, torso angle held) and
            # front-on setups (a bent knee reads 155-160 there). So the default
            # build judges it only on the way up, side-on, once the knees are
            # nearly straight while the torso is still at the floor angle.
            Rule(lambda M, P: (original_order or not M["hinge_hidden"]) and (
                 (M["knee"] > P["STIFF_KNEE_MIN"] and M["hip"] < P["STIFF_HIP_MAX"])
                 or (not original_order and M["knee_gain"] > P["HIPS_FIRST_KNEE"]
                     and M["torso_rise"] < P["HIPS_FIRST_RATIO"] * M["knee_gain"]))
                 and (original_order or (M["side_on"] and M["hip_rise"] > P["HIPS_FIRST_RISE"]
                                         and M["knee"] > P["STIFF_KNEE_MIN"]
                                         and M["incline"] > P["HIPS_HIGH_INCL_MIN"])),
                 "HIPS TOO HIGH (BACK IS DOING THE LIFT)", RED),
            # At the top the torso should be vertical, not leaning back past it -
            # a "lean back to prove lockout" habit that hyperextends the lumbar spine.
            # The original check (hip > HIP_TOP-8 AND unsigned lean > 20) could
            # never fire: a 20 deg lean in either direction itself pulls the hip
            # angle below HIP_TOP-8. Judged instead on straight knees plus a
            # SIGNED lean, so leaning forward never counts as leaning back, or
            # the hips pushed through in front of the ankle-shoulder line.
            Rule(lambda M, P: M["knee"] > P["LOCK_KNEE_MIN"]
                 and (M["back_lean"] > P["BACK_LEAN_MAX"] or M["hip_thrust"] > P["HIP_THRUST_MAX"]),
                 "STAND TALL - DON'T LEAN AT LOCKOUT", RED) if not original_order else
            Rule(lambda M, P: M["hip"] > P["HIP_TOP"] - 8 and M["torso"] > P["LEAN_BACK_MAX"],
                 "STAND TALL - DON'T LEAN AT LOCKOUT", RED),
            # Position cues also need the torso incline: front-on the hip angle
            # reads ~160 at the floor too, which said "LOCKED OUT" at the bottom.
            Rule(lambda M, P: M["hip"] > P["HIP_TOP"] - P["BUFFER"]
                 and (original_order or M["incline"] < P["INCL_TOP"]), "LOCKED OUT - RESET", WHITE),
            Rule(lambda M, P: M["hip"] > P["HIP_BOTTOM"] + P["BUFFER"] and M["_stage"] == "UP"
                 and (original_order or M["incline"] < P["INCL_BOTTOM"]),
                 "HINGE LOWER TO THE BAR", ORANGE),
            Rule(lambda M, P: M["hip"] > P["HIP_BOTTOM"] + P["BUFFER"]
                 and (original_order or M["incline"] < P["INCL_BOTTOM"]), "DRIVE HIPS THROUGH", YELLOW),
        ],
        default=("GOOD HINGE POSITION", GREEN),
        telemetry=[
            lambda M, P: f"Hip: {int(M['hip'])} | Knee: {int(M['knee'])}",
            lambda M, P: f"Torso lean: {int(M['torso'])} | Incline: {int(M['incline'])}",
            lambda M, P: ("Not side-on: reps counted, hip checks need a side view"
                          if M["hinge_hidden"] else "Side view: hip checks on"),
        ],
    )

    # ==================================================================
    # 16. ROMANIAN DEADLIFT
    # Best-behaved of the twelve new recordings: hip sweeps 102 degrees while the
    # knees stay pinned between 159 and 176 - exactly the signature that
    # separates a hinge from a squat, and what both fault checks below key on.
    # ==================================================================
    rdl_bottom = cal("Romanian deadlifts.csv", "shoulder", "hip", "knee", "flexion", 75, min_range=60,
                     plausible=(55, 110))
    rdl_top = cal("Romanian deadlifts.csv", "shoulder", "hip", "knee", "extension", 172, min_range=60,
                  plausible=(160, 180))
    src, note = _src(rdl_bottom, rdl_top)

    def _rdl_knee_run(L, M, S, P):
        """Frames in a row with the knee bent past KNEE_SQUAT_MAX, in profile."""
        bent = M["profile"] and M["knee"] < P["KNEE_SQUAT_MAX"]
        S["rdl_knee_run"] = S.get("rdl_knee_run", 0) + 1 if bent else 0
        return S["rdl_knee_run"]
    specs["RDL"] = ExerciseSpec(
        id="RDL", name="Romanian Deadlift", reads=("shoulder", "hip", "knee", "ankle"),
        side=side, min_visibility=vis(0.45),
        calibration_source=src, calibration_notes=note or f"hinge to {float(rdl_bottom):.0f} deg",
        params={"HIP_BOTTOM": float(rdl_bottom), "HIP_TOP": float(rdl_top),
                "WORK_THR": rom_thresholds(float(rdl_bottom), float(rdl_top))[0],
                "REST_THR": rom_thresholds(float(rdl_bottom), float(rdl_top))[1],
                "KNEE_MIN": 145,
                # Straight knees + shoulders more than this far BEHIND the hips
                # = leaning back to "finish" the rep (DEADLIFT's limit). A signed
                # lean, so it can be tighter than the old unsigned 20.
                "LOCK_KNEE_MIN": 160, "LEAN_BACK_MAX": 15,
                # Past the hinge the pelvis tucks and the lumbar spine flexes
                # under load; stop the athlete a little short of the depth the
                # reference lift reached rather than at it.
                "HIP_FLOOR": max(float(rdl_bottom) - 12, 55),
                # Shoulder width over torso length above which the camera is
                # not side-on (same cut as pose_math.SIDE_ON_MAX_SPREAD). Side-on
                # the shoulders nearly overlap (<= 0.25 through the reference
                # rep); from the front or behind they read 0.4-3.
                "SIDE_ON_MAX_SPREAD": 0.4,
                # Reps are counted on torso incline (DEADLIFT's _dl_incline):
                # it reads the hinge from the side, front, back or 45 deg, where
                # the 2D hip angle of a full rep stays at 140-170 (0 reps counted
                # on front-45 and rear clips). Standing reads 0-15 deg, the
                # bottom of a correct rep 56-106 on 18 real clips.
                "INCL_TOP": 25, "INCL_BOTTOM": 45,
                "INCL_SHIN_FLOOR": 0.9, "INCL_REF_DECAY": 0.999, "REST_HYST": 10,
                # Depth and knee bend are judged only when the camera sees the
                # hinge in profile: shoulders within PROFILE_MAX_SPREAD torso
                # lengths (side-on bottoms read 0.03-0.23; a correct deep rep
                # filmed from a raised front-45 camera read 0.29-0.38 with a 2D
                # hip angle of 48-64), incline and 2D lean within
                # HIDDEN_HINGE_GAP, and knee and ankle seen (LEGS_MIN_VIS, inside
                # the picture): close-ups that crop the legs, or plates that
                # hide them, gave invented hip angles of 0-60 deg and knee
                # angles of 30-90 deg.
                # A torso more than PROFILE_TORSO_MAX from vertical (50 deg past
                # horizontal) is mis-tracked, not a hinge: the shoulders drawn
                # under the hips at camera cuts read 141-180 deg (real bottoms
                # 56-115).
                "PROFILE_MAX_SPREAD": 0.25, "HIDDEN_HINGE_GAP": 25, "LEGS_MIN_VIS": 0.8,
                "PROFILE_TORSO_MAX": 140,
                # Knee bend that turns the hinge into a squat. Correct side-on
                # bottoms read 136-159 deg (soft knees), so KNEE_MIN 145 fired
                # on them. It must hold KNEE_FRAMES frames in a row: a knee
                # hidden behind a plate was drawn at 30-90 deg for up to 10.
                "KNEE_SQUAT_MAX": 130, "KNEE_FRAMES": 12},
        metrics={
            "hip": angle("shoulder", "hip", "knee"),
            "knee": angle("hip", "knee", "ankle"),
            "torso": smoothed("rdl_torso", lean("hip", "shoulder"), alpha=0.8),
            "torso_raw": lean("hip", "shoulder"),
            "incline": _dl_incline,
            # 1 when the 2D hip angle, knee angle and lean show the real hinge
            # (see PROFILE_MAX_SPREAD), else 0.
            "profile": lambda L, M, S, P: float(
                abs(L.x("l_shoulder") - L.x("r_shoulder")) <= P["PROFILE_MAX_SPREAD"] * max(torso_length(L), 1e-6)
                and M["torso_raw"] <= P["PROFILE_TORSO_MAX"]
                and abs(M["incline"] - M["torso_raw"]) <= P["HIDDEN_HINGE_GAP"]
                and min(L.v("knee"), L.v("ankle")) >= P["LEGS_MIN_VIS"]
                and max(L.y("knee"), L.y("ankle")) <= 1.0),
            "knee_bent_frames": _rdl_knee_run,
            # Shoulders BEHIND the hips (signed by the way the athlete faces);
            # 0 when not side-on, where the sign cannot be read.
            "back_lean": smoothed("rdl_back", signed_back_lean(), alpha=0.6),
            "shoulder_spread": lambda L, M, S, P: (
                abs(L.x("l_shoulder") - L.x("r_shoulder")) / max(torso_length(L), 1e-6)),
        },
        rep=RepPhase(
            # Side-on the 2D hip angle is trustworthy too: the reference clip
            # ends on the way up with the hip past REST_THR but the incline
            # still at 45. REST_HYST keeps the two tests apart side-on (by the
            # shoulder overlap alone, which does not flicker with visibility),
            # so a hip angle wobbling around REST_THR cannot count reps.
            rest_when=lambda M, P: M["incline"] < P["INCL_TOP"] or (M["profile"] and M["hip"] > P["REST_THR"]),
            work_when=lambda M, P: M["incline"] > P["INCL_BOTTOM"]
            and not (M["shoulder_spread"] < P["PROFILE_MAX_SPREAD"] and M["hip"] > P["REST_THR"] - P["REST_HYST"]),
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ) if not original_order else RepPhase(
            rest_when=lambda M, P: M["hip"] > P["REST_THR"],
            work_when=lambda M, P: M["hip"] < P["WORK_THR"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=[
            # Depth is only judged side-on. Filmed from behind or in front the
            # torso points along the camera axis and the 2D shoulder-hip-knee
            # angle collapses: a correct rear-45 rep that stops at a normal
            # depth read 35-45 deg at the bottom, far below HIP_FLOOR.
            # The default build needs the full profile test (see
            # PROFILE_MAX_SPREAD): on 18 real clips this cue was red on 4-21% of
            # the frames of 4 correct ones (a raised front-45 camera, close-ups
            # with the legs cropped, camera cuts).
            Rule(lambda M, P: M["shoulder_spread"] < P["SIDE_ON_MAX_SPREAD"] and M["hip"] < P["HIP_FLOOR"]
                 and (original_order or M["profile"]),
                 "TOO LOW (LOWER BACK ROUNDING)", RED),
            Rule(lambda M, P: M["knee"] < P["KNEE_MIN"], "KNEES BENDING - HINGE, DON'T SQUAT", ORANGE)
            if original_order else
            Rule(lambda M, P: M["knee_bent_frames"] >= P["KNEE_FRAMES"],
                 "KNEES BENDING - HINGE, DON'T SQUAT", ORANGE),
            # Leaning BACK past vertical at the top (lumbar hyperextension), as
            # in DEADLIFT: lockout = straight knees, lean = SIGNED back lean, so
            # still being hinged forward never counts. The earlier unsigned test
            # (hip near HIP_TOP and torso lean > 20) could not see a real lean
            # back - leaning either way pulls the 2D hip angle below HIP_TOP-8 -
            # yet fired on correct front-view reps on the way up, where the hip
            # angle reads near-straight while the torso is still pitched forward
            # (and the smoothed lean lags the ascent).
            # The default build also needs the torso up (incline under
            # INCL_BOTTOM): at camera cuts the shoulders were drawn under the
            # hips, which signed_back_lean reads as 35-85 deg "back".
            Rule(lambda M, P: M["knee"] > P["LOCK_KNEE_MIN"] and M["back_lean"] > P["LEAN_BACK_MAX"]
                 and (original_order or M["incline"] < P["INCL_BOTTOM"]),
                 "STAND TALL - DON'T LEAN AT LOCKOUT", RED),
            # Position cues also need the torso incline: front-on the hip
            # angle reads 140-170 at the bottom too ("STANDING TALL" mid-rep).
            Rule(lambda M, P: M["hip"] > P["REST_THR"] and (original_order or M["incline"] < P["INCL_TOP"]),
                 "STANDING TALL - RESET", WHITE),
            Rule(lambda M, P: M["hip"] > P["WORK_THR"] and M["_stage"] == "UP"
                 and (original_order or M["incline"] < P["INCL_BOTTOM"]),
                 "PUSH HIPS BACK FURTHER", ORANGE),
            Rule(lambda M, P: M["hip"] > P["WORK_THR"] and (original_order or M["incline"] < P["INCL_BOTTOM"]),
                 "SQUEEZE GLUTES, STAND UP", YELLOW),
        ],
        default=("PERFECT HINGE", GREEN),
        telemetry=[
            lambda M, P: f"Hip: {int(M['hip'])} (Target: {int(P['HIP_BOTTOM'])})",
            lambda M, P: f"Knee: {int(M['knee'])} (Keep above {int(P['KNEE_MIN'])})",
        ],
    )

    # ==================================================================
    # 17. HIP THRUST
    # ==================================================================
    def ht_hip_spread(L, M, S, P):
        """Hip thrust: distance between the hips over torso length, smoothed
        (alpha 0.8) from the first frame's own value - pose_math.smoothed()
        starts at 0, which would read side-on for the first ~10 frames."""
        raw = math.dist(L.p("l_hip"), L.p("r_hip")) / max(torso_length(L), 1e-6)
        prev = S.get("ht_spread")
        S["ht_spread"] = value = raw if prev is None else 0.8 * prev + 0.2 * raw
        return value

    # Range learned over the last ~5 s (150 frames at 30 fps): sitting deep
    # while setting up must not hold the learned bottom open, or the shallower
    # working reps after it are missed. 0.2 torso lengths of movement before it
    # takes over: less than the shallowest real set (~0.3), more than the slow
    # drift of lying down to start.
    ht_adapt = AdaptiveRange("hip_drop_rep", work_high=False, min_range=0.2, window=150)

    def ht_half_rep(L, M, S, P):
        """Hip thrust: frames left to show "HALF REP - HIPS ALL THE WAY UP" (as
        SQUAT_HALF_REP). A drive that sinks back before lockout is not counted -
        correctly - but passed silently. Judged on the counter's own learned
        lines (ht_adapt's range of the previous frame, as the counter draws
        them; nothing is judged until it is learned). After
        HALF_REP_REST_FRAMES frames past the rest line, crossing it starts a
        lift and crossing back ends it. A lift inside the lines for fewer than
        HALF_REP_MIN_FRAMES frames is a wobble (ignored). Otherwise it is a half
        rep if: a rep reached the work line earlier in the set (set-up shuffles
        before the first rep stay silent), this lift never did, its top stayed
        HALF_REP_NEAR_WORK above the work line (a near miss is too close to
        call), and the knees stayed bent as in a thrust (at most KNEE_TOP_TARGET
        + KNEE_TOP_TOLERANCE): sitting on the floor with the legs out after the
        set reads 0.5 "below the line" with the knees at 155-180 deg. A hidden
        joint pausing tracking (frames skipped) drops the lift."""
        left = max(0, S.get("ht_half_left", 0) - 1)
        frame, last = S.get("_frame"), S.get("ht_half_frame")
        S["ht_half_frame"] = frame
        hi, lo = S.get("_ad_hi"), S.get("_ad_lo")
        lift = S.get("ht_lift")
        if (hi is None or hi - lo < ht_adapt.min_range
                or (frame is not None and last is not None and frame - last > 1)):
            S["ht_rest_n"], S["ht_armed"], lift = 0, False, None
        else:
            rest, work = hi - ht_adapt.frac * (hi - lo), lo + ht_adapt.frac * (hi - lo)
            v = M["hip_drop_rep"]
            S["ht_worked"] = S.get("ht_worked", False) or v < work
            if v > rest:
                n = S.get("ht_rest_n", 0) + 1
                if lift is not None:
                    if lift["reached"] or lift["n"] >= P["HALF_REP_MIN_FRAMES"]:
                        if (not lift["reached"] and lift["worked"]
                                and lift["top"] >= lift["work"] + P["HALF_REP_NEAR_WORK"]
                                and lift["knee"] <= P["KNEE_TOP_TARGET"] + P["KNEE_TOP_TOLERANCE"]):
                            left = P["HALF_REP_FRAMES"]
                        S["ht_armed"], n = False, 1
                    lift = None
                S["ht_rest_n"] = n
                S["ht_armed"] = S.get("ht_armed", False) or n >= P["HALF_REP_REST_FRAMES"]
            else:
                S["ht_rest_n"] = 0
                if lift is None and S.get("ht_armed"):
                    lift = {"top": v, "n": 0, "reached": False, "worked": S["ht_worked"], "knee": 0.0}
                if lift is not None:
                    lift["top"], lift["work"] = min(lift["top"], v), work
                    lift["n"] += 1
                    lift["reached"] = lift["reached"] or v < work
                    lift["knee"] = max(lift["knee"], M["knee"])
        S["ht_lift"] = lift
        S["ht_half_left"] = left
        return left

    ht_top = cal("Hip Thrust.csv", "shoulder", "hip", "knee", "extension", 175, min_range=60,
                 plausible=(150, 180))
    ht_bottom = cal("Hip Thrust.csv", "shoulder", "hip", "knee", "flexion", 70, min_range=60,
                    plausible=(30, 110))
    src, note = _src(ht_top, ht_bottom)
    specs["HIPTHRUST"] = ExerciseSpec(
        id="HIPTHRUST", name="Hip Thrust", reads=("shoulder", "hip", "knee", "ankle"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"lockout {float(ht_top):.0f} deg",
        params={"HIP_TOP": min(float(ht_top), 178), "HIP_BOTTOM": float(ht_bottom),
                "WORK_THR": rom_thresholds(float(ht_bottom), min(float(ht_top), 178))[1],
                "REST_THR": rom_thresholds(float(ht_bottom), min(float(ht_top), 178))[0],
                # A locked-out hip thrust puts the shin vertical, i.e. roughly a
                # right angle at the knee. Far off that and the feet are placed
                # wrong, which turns the lift into a quad or hamstring movement.
                "KNEE_TOP_TARGET": 90, "KNEE_TOP_TOLERANCE": 35,
                # Fixed rep thresholds on "hip_drop" (torso lengths), used until
                # the adaptive range below has been learned.
                "DROP_REST": 0.35, "DROP_WORK": 0.12,
                # The counter's signal is hip_drop with everything above this
                # (torso lengths) squashed to a quarter, so a counted rep must
                # lift the hips well toward the line. Sitting on the floor and
                # lying back onto the bench read 0.6-1.0, and those shuffles
                # counted as 2-3 phantom reps (tops 0.62-0.75); real tops read
                # 0.4 or less even with a plate hiding the hips.
                "DROP_CAP": 0.6 if gates else 99.0,
                # "Move your feet" is a side-on check: only from the side does
                # the 2D knee angle show the shin. Hip width (both hips, in
                # torso lengths) under SIDE_ON_HIP_MAX = side-on; 45-degree and
                # foot-end views read 0.38-0.64, and their correct lockouts read
                # the knee at 140-175 deg. Knee and ankle must also be clearly
                # seen: behind a plate or past the frame edge MediaPipe invents
                # a straight leg (0.28-0.55 visibility on those clips).
                "SIDE_ON_HIP_MAX": 0.35 if gates else 99.0,
                "FEET_MIN_VIS": 0.7 if gates else 0.0,
                # Half-rep cue (ht_half_rep; app build only). The near-miss margin
                # is in torso lengths above the counter's learned work line.
                "HALF_REP_MIN_FRAMES": 8, "HALF_REP_NEAR_WORK": 0.03, "HALF_REP_REST_FRAMES": 5,
                "HALF_REP_FRAMES": 20},
        metrics={
            "hip": angle("shoulder", "hip", "knee"),
            # What counts the rep: how far the hips hang below the straight
            # shoulder-knee line, in torso lengths (0 = flat bridge at lockout).
            # The hip ANGLE was used before, but the golden recording put its
            # bottom at 33 deg while real bench-supported reps bottom out at
            # 100-155 deg depending on depth and camera angle, so every held-out
            # clip counted zero. A vertical distance barely changes as the
            # camera swings from side-on toward 45 degrees, and the adaptive
            # range absorbs differences in how deep each person goes.
            "hip_drop": smoothed("ht_drop", lambda L, M, S, P:
                                 (L.y("hip") - (L.y("shoulder") + L.y("knee")) / 2)
                                 / max(torso_length(L), 1e-6), alpha=0.5),
            "hip_drop_rep": lambda L, M, S, P: (M["hip_drop"] if M["hip_drop"] < P["DROP_CAP"]
                                                else P["DROP_CAP"] + 0.25 * (M["hip_drop"] - P["DROP_CAP"])),
            "knee": angle("hip", "knee", "ankle"),
            "hip_spread": ht_hip_spread,
            "feet_seen": lambda L, M, S, P: min(L.v("knee"), L.v("ankle")),
            **({} if original_order else {"half_rep": ht_half_rep}),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["hip_drop"] > P["DROP_REST"],
            work_when=lambda M, P: M["hip_drop"] < P["DROP_WORK"],
            rest_stage="DOWN", work_stage="UP", require_prev=True, initial="DOWN",
            adaptive=ht_adapt,   # see ht_adapt above
        ),
        # NOTE - deliberately NOT checked: hip hyperextension at lockout ("ribs
        # down"). The shoulder-hip-knee angle saturates at 180 degrees, so a
        # neutral lockout and an over-arched one are the SAME number to this
        # measurement; the difference lives in pelvic tilt, which a single
        # monocular camera cannot see. Shipping it would mean flagging correct
        # lockouts at random, so it is left out rather than faked.
        # The lockout cues also need the counter at the top (stage UP): sitting
        # upright to set up, and a foot-end view at the bottom of a rep, read
        # the hip angle past WORK_THR too. The parity build keeps the angle alone.
        rules=[
            # Back at the bottom after a drive that sank before lockout (ht_half_rep).
            *([] if original_order else [
                Rule(lambda M, P: M["half_rep"] > 0, "HALF REP - HIPS ALL THE WAY UP", ORANGE)]),
            Rule(lambda M, P: M["hip"] > P["WORK_THR"] and (not gates or M["_stage"] == "UP")
                 and M["hip_spread"] < P["SIDE_ON_HIP_MAX"] and M["feet_seen"] >= P["FEET_MIN_VIS"]
                 and abs(M["knee"] - P["KNEE_TOP_TARGET"]) > P["KNEE_TOP_TOLERANCE"],
                 "MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)", ORANGE),
            Rule(lambda M, P: M["hip"] > P["WORK_THR"] and (not gates or M["_stage"] == "UP"),
                 "FULL LOCKOUT - SQUEEZE", GREEN),
            Rule(lambda M, P: M["_stage"] == "UP", "LOWER UNDER CONTROL", YELLOW),
        ],
        default=("DRIVE HIPS HIGHER", ORANGE),
        telemetry=[
            lambda M, P: f"Hip: {int(M['hip'])} (Lockout: {int(P['HIP_TOP'])})",
            lambda M, P: f"Knee: {int(M['knee'])} (Target ~{int(P['KNEE_TOP_TARGET'])} at top)",
        ],
    )

    # ==================================================================
    # 18. LAT PULLDOWN
    # ==================================================================
    pd_pull = cal("Lat pulldown.csv", *ARM, "flexion", 60, min_range=70, plausible=(30, 110))
    pd_start = cal("Lat pulldown.csv", *ARM, "extension", 165, min_range=70, plausible=(150, 180))
    src, note = _src(pd_pull, pd_start)

    def pd_hand_height(L, M, S, P):
        """Pulldown: hand height above the shoulder, in torso lengths (0 = hands
        at shoulder height, ~1 = arms straight overhead). A 2D height does not
        change with the camera's yaw, unlike the elbow angle: a wide-grip pull
        to the chin filmed from behind reads 90-105 deg at the bottom
        (crawl_pd13), never under WORK_THR, so a whole set counted 0."""
        return (L.y("shoulder") - L.y("wrist")) / max(torso_length(L), 1e-6)

    # Hand-height rep counting and its guards (CALIBRATION.md, lat pulldown
    # entry); the parity build (gates=False) counts on the elbow angle alone.
    pd_hands = gates

    def pd_pulled(M, P):
        """Bar down: elbow closed, OR the hands down at chin / chest height
        with the elbows bent (any grip, any view). Hands lower than HAND_LAP
        are resting in the lap, not pulling."""
        return M["elbow"] < P["WORK_THR"] or (
            pd_hands and M["elbow"] < P["REST_THR"]
            and P["HAND_LAP"] < M["hand_height"] < P["HAND_PULLED"])

    specs["PULLDOWN"] = ExerciseSpec(
        id="PULLDOWN", name="Lat Pulldown", reads=("shoulder", "elbow", "wrist", "hip"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"pull to {float(pd_pull):.0f} deg",
        params={"PULL": float(pd_pull), "START": float(pd_start), "LEAN_MAX": 32,
                "WORK_THR": rom_thresholds(float(pd_pull), float(pd_start))[0],
                "REST_THR": rom_thresholds(float(pd_pull), float(pd_start))[1],
                # Hand height (torso lengths above the shoulder, pd_hand_height).
                # Clean pulls bottomed at -0.3..0.05 on every clip, tops at
                # 0.5..1.0; hands in the lap sit near -1.
                "HAND_PULLED": 0.15, "HAND_LAP": -0.6, "HAND_TOP_MIN": 0.0},
        metrics={
            "elbow": angle("shoulder", "elbow", "wrist"),
            # Torso should stay near-upright. Leaning back progressively turns a
            # lat pulldown into a seated row driven by the lower back.
            "torso": smoothed("pd_torso", lean("hip", "shoulder"), alpha=0.8),
            "hand_height": pd_hand_height,
        },
        rep=RepPhase(
            # Arms up = elbow open AND hands above the shoulders: a one-frame
            # elbow glitch with the bar still at the chest (Perfect_form clip,
            # elbow 20 -> 160 deg with the hands 0.5 below the shoulders) must
            # not count a rep.
            rest_when=lambda M, P: M["elbow"] > P["REST_THR"]
            and (not pd_hands or M["hand_height"] > P["HAND_TOP_MIN"]),
            work_when=pd_pulled,
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=[
            Rule(lambda M, P: M["torso"] > P["LEAN_MAX"],
                 "STOP LEANING BACK (LOWER BACK STRAIN)", RED),
            Rule(lambda M, P: M["elbow"] > P["START"] - 10, "ARMS EXTENDED - BEGIN PULL", WHITE),
            Rule(lambda M, P: not pd_pulled(M, P) and M["_stage"] == "UP",
                 "PULL TO YOUR CHEST", ORANGE),
            Rule(lambda M, P: not pd_pulled(M, P), "CONTROL THE RETURN", YELLOW),
        ],
        default=("PERFECT PULL", GREEN),
        telemetry=[
            lambda M, P: f"Elbow: {int(M['elbow'])} (Pull to: {int(P['PULL'])})",
            lambda M, P: f"Torso lean: {int(M['torso'])} (Max: {int(P['LEAN_MAX'])})",
        ],
    )

    # ==================================================================
    # 19. T-BAR ROW
    # Second unusable recording: the elbow sweeps only 38 degrees across the
    # whole clip and the torso only 4, so no pull and no hinge are actually
    # present to derive from. Thresholds are documented fallbacks.
    #
    # The signature fault of a row is not an angle at all - it is the torso
    # RISING through the pull to cheat the weight up with the lower back. That
    # is a drift, not a position, so it is measured against a decaying running
    # baseline of the most-hinged torso angle seen this session.
    # ==================================================================
    tb_pull = cal("T bar row.csv", *ARM, "flexion", 75, min_range=70, plausible=(50, 110))
    src, note = _src(tb_pull)

    # The robust build (gates=True) counts on the hands' height, judges the
    # torso rise per rep and the hinge side-on only (CALIBRATION.md, T-bar row
    # entry). The parity build keeps the elbow-only counter and cues.
    tb_hands = gates

    def tb_hand_drop(L, M, S, P):
        """Height of the hands below the shoulders, in torso lengths (both
        hands hold the one handle, so both wrists are averaged). The 2D elbow
        angle only shows the pull side-on: filmed front-on the elbows travel
        back, away from the lens, and a full row read 163-180 deg (the golden
        clip: 5 reps counted 0); side-on with a plate against the chest it
        bottomed at 100-140, above the fixed PULL + BUFFER line. The hands rise
        toward the torso from any view: 0.45-0.9 torso lengths per rep.
        Above HAND_CAP (bending down to the bar on the floor, 2.5-3) it is
        squashed to a quarter, so picking the bar up does not stretch the
        learned range past the rows that follow."""
        sy = (L.y("l_shoulder") + L.y("r_shoulder")) / 2
        wy = (L.y("l_wrist") + L.y("r_wrist")) / 2
        drop = (wy - sy) / max(torso_length(L), 1e-6)
        return drop if drop <= P["HAND_CAP"] else P["HAND_CAP"] + (drop - P["HAND_CAP"]) * 0.25

    def tb_row_pos(L, M, S, P):
        """Where the hands are between this lifter's hang (0) and pulled (1)
        heights: the same 5-frame medians over the last HAND_WINDOW frames
        that the counter's AdaptiveRange keeps, so the cues follow the count.
        -1 until the hands have moved HAND_MIN_RANGE torso lengths."""
        hd = M["hand_drop"]
        buf = S.setdefault("tb_hd_buf", [])
        buf.append(hd)
        del buf[:-5]
        if len(buf) < 5:
            return -1.0
        win = S.setdefault("tb_hd_win", [])
        win.append(sorted(buf)[len(buf) // 2])
        del win[:-P["HAND_WINDOW"]]
        hi, lo = max(win), min(win)
        if hi - lo < P["HAND_MIN_RANGE"]:
            return -1.0
        return (hi - hd) / (hi - lo)

    def tb_hands_long(M, P):
        """Arms hanging: the counter's rest test (hands within HAND_FRAC of
        their hang height), or the fixed elbow line until a range is learned."""
        if tb_hands and M["row_pos"] >= 0:
            return M["row_pos"] < P["HAND_FRAC"]
        return M["elbow"] > P["START"] - P["BUFFER"]

    def tb_pulled(M, P):
        """Handle rowed in: the counter's work test, as tb_hands_long."""
        if tb_hands and M["row_pos"] >= 0:
            return M["row_pos"] > 1 - P["HAND_FRAC"]
        return not M["elbow"] > P["PULL"] + P["BUFFER"]

    def tb_not_pulling(M, P):
        """No pull under way: hands at the hang or the elbow straight."""
        return tb_hands_long(M, P) or M["elbow"] > P["START"] - 10

    def tb_hang_torso(L, M, S, P):
        """Torso angle at the start of this rep's pull: the most hinged of the
        last HANG_FRAMES frames with no pull under way (the torso can start to
        rise while the hands are still near the hang). A cheat is the torso
        rising DURING the pull. Against a session-long maximum, bending down
        to pick the bar up (lean 55-64 deg) read as rising for the first 3-5 s
        of rows (btc_tb3, crawl_tb8), and so did standing up holding the bar
        for 4 s (video20). A "pull" longer than PULL_MAX_FRAMES is no rep (a
        tracking glitch or a set-down), so the start point follows the torso
        again."""
        n = S.get("tb_pull_frames", 0) + 1
        hang = S.setdefault("tb_hang", [])
        if n > P["PULL_MAX_FRAMES"]:
            hang.clear()
        if not hang or tb_not_pulling(M, P) or n > P["PULL_MAX_FRAMES"]:
            hang.append(M["torso"])
            del hang[:-P["HANG_FRAMES"]]
            n = 0
        S["tb_pull_frames"] = n
        return max(hang)

    def tb_spread(L, M, S, P):
        """Shoulder spread in torso lengths, EMA 0.8 started from the first
        frame's own value: side-on the shoulders overlap (0.03-0.3 on side
        clips), front-on or at 45 deg they read 0.3-0.6."""
        v = abs(L.x("l_shoulder") - L.x("r_shoulder")) / max(torso_length(L), 1e-6)
        prev = S.get("tb_spread")
        S["tb_spread"] = v if prev is None else 0.8 * prev + 0.2 * v
        return S["tb_spread"]

    tb_metrics = {
        "elbow": angle("shoulder", "elbow", "wrist"),
        "torso": smoothed("tb_torso", lean("hip", "shoulder"), alpha=0.7),
    }
    if tb_hands:
        tb_metrics.update({
            "hand_drop": tb_hand_drop,
            "row_pos": tb_row_pos,
            "spread": tb_spread,
            "torso_baseline": tb_hang_torso,
        })
    else:
        tb_metrics["torso_baseline"] = running_extreme("tb_base", "torso", kind="max", decay=0.995)
    tb_metrics["torso_rise"] = gap("torso", "torso_baseline")

    specs["TBAR"] = ExerciseSpec(
        id="TBAR", name="T-Bar Row", reads=("shoulder", "elbow", "wrist", "hip", "knee"),
        side=side, min_visibility=vis(0.45),
        gate_message="STAND SIDE-ON TO THE CAMERA - TORSO AND ARMS NOT VISIBLE",
        calibration_source=src, calibration_notes=note or "documented ROM fallback",
        params={"PULL": float(tb_pull), "START": 165, "BUFFER": 20,
                # A T-bar row is performed hinged over; upright means the hinge
                # has been abandoned entirely.
                "HINGE_MIN": 25, "TORSO_RISE_MAX": 15,
                # Hand-height counter (tb_hand_drop): the range learned over the
                # last HAND_WINDOW frames must span HAND_MIN_RANGE torso lengths
                # (rows spanned 0.45-0.9); rest / work sit HAND_FRAC of it in
                # from each end. The 2D lean only reads the hinge side-on
                # (spread under HINGE_SIDE_MAX): front-on a hinge toward the
                # lens read 3-11 deg, so HINGE FORWARD MORE was orange on every
                # frame of the golden clip.
                **({"HAND_MIN_RANGE": 0.3, "HAND_FRAC": 0.3, "HAND_WINDOW": 120, "HAND_CAP": 1.8,
                    "HANG_FRAMES": 3, "PULL_MAX_FRAMES": 90, "HANG_MAX": 85, "HINGE_SIDE_MAX": 0.3} if tb_hands else {})},
        metrics=tb_metrics,
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] > P["START"] - P["BUFFER"],
            work_when=lambda M, P: M["elbow"] < P["PULL"] + P["BUFFER"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
            adaptive=AdaptiveRange("hand_drop", work_high=False, min_range=0.3, frac=0.3, window=120)
            if tb_hands else None,
        ),
        # Torso rise is only judged while the arms are actually pulling. With the
        # arms hanging, a rising torso is the athlete standing up between sets,
        # not cheating a rep - judged on every frame, standing up after a clean
        # set read as 140 frames of "TORSO RISING" (tests/synthetic_rows.py),
        # because the hinge baseline only decays back slowly.
        # Mid-rep cues: "row higher" while still on the way up to the pull (rest
        # stage), "lower under control" once the pull was reached (work stage).
        # They were the wrong way round.
        rules=[
            # A pull that started past HANG_MAX (torso beyond horizontal: a
            # close-up of the hands read 150 deg) started from no real hinge.
            Rule(lambda M, P: M["torso_rise"] > P["TORSO_RISE_MAX"] and (
                not tb_not_pulling(M, P) and M["torso_baseline"] <= P["HANG_MAX"] if tb_hands
                else M["elbow"] < P["START"] - 10),
                 "TORSO RISING - HOLD YOUR HINGE", RED),
            Rule(lambda M, P: M["torso"] < P["HINGE_MIN"] and (not tb_hands or M["spread"] < P["HINGE_SIDE_MAX"]),
                 "HINGE FORWARD MORE", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["START"] - 10 and (not tb_hands or tb_hands_long(M, P)),
                 "ARMS EXTENDED - BEGIN ROW", WHITE),
            Rule(lambda M, P: not tb_pulled(M, P) and M["_stage"] == "UP",
                 "ROW HIGHER, ELBOWS BACK", ORANGE),
            Rule(lambda M, P: not tb_pulled(M, P), "LOWER UNDER CONTROL", YELLOW),
        ],
        default=("PERFECT ROW", GREEN),
        telemetry=[
            lambda M, P: f"Elbow: {int(M['elbow'])} (Row to: {int(P['PULL'])})",
            lambda M, P: f"Hinge: {int(M['torso'])} (Risen {int(M['torso_rise'])} of {int(P['TORSO_RISE_MAX'])})",
        ],
    )

    # ==================================================================
    # 20. LEG EXTENSION
    # ==================================================================
    le_top = cal("Leg extension.csv", *LEG, "extension", 160, min_range=60, plausible=(135, 178))
    if validate and le_top.source == "golden":
        # The derived top (157 deg) rests on a single glitch frame: the frames
        # on either side of it read 103 and 116 deg. Recalculating without it
        # gives about 130 deg, which would praise users for stopping well short
        # of a straight knee, so the documented 160 deg fallback is used.
        derived_top = float(le_top)
        le_top = dc_replace(
            le_top, value=160.0, source="fallback", derived=derived_top,
            reason=f"derived top {derived_top:.0f} deg rests on one glitch frame; documented 160 deg used")
        cal_log["Leg extension.csv"][-1] = le_top
    le_bottom = cal("Leg extension.csv", *LEG, "flexion", 60, min_range=60, plausible=(30, 100))
    src, note = _src(le_top, le_bottom)

    def _le_ema(key, inner, alpha):
        # EMA seeded with the first frame. pose_math.smoothed starts from 0, so
        # the first ~10 frames read low: the torso lean ramped up from ~3 deg,
        # the running-min seat baseline kept it, and "HIPS LIFTING OFF THE
        # SEAT" fired for the first 1-2 s on 4 of 14 real clips of a lifter
        # sitting still (and the shin read "extended" on frame 1).
        def fn(L, M, S, P):
            raw = inner(L, M, S, P)
            S[key] = raw if key not in S else alpha * S[key] + (1 - alpha) * raw
            return S[key]
        return fn

    def _le_thigh(L, M, S, P):
        # Thigh (hip -> knee) length in the image over the torso length, with
        # the shin hanging (EMA 0.95, seeded; 0 until then). From the side
        # (side-on or 45 deg) the seated thigh lies across the picture
        # (medians 0.46-0.55 on 8 clips); from the front it points at the
        # camera (0.29-0.39 on 5 clips). Learned at rest only: the knee moves
        # as the leg extends.
        if M["shin_drop"] > P["SHIN_REST"]:
            raw = math.hypot(L.x("hip") - L.x("knee"), L.y("hip") - L.y("knee")) / max(torso_length(L), 1e-6)
            S["le_thigh"] = raw if "le_thigh" not in S else 0.95 * S["le_thigh"] + 0.05 * raw
        return S.get("le_thigh", 0.0)

    def _le_knee_rest(L, M, S, P):
        # The knee angle with the shin hanging (EMA 0.95, seeded; 180 until
        # then): 90-130 deg from the side. From the front, looking down the
        # thigh, the hanging knee reads 165-179 (btc_le11).
        if M["shin_drop"] > P["SHIN_REST"]:
            S["le_krest"] = M["knee"] if "le_krest" not in S else 0.95 * S["le_krest"] + 0.05 * M["knee"]
        return S.get("le_krest", 180.0)

    def _le_shin_full_seen(L, M, S, P):
        # 1 once the ankle has been under SHIN_FULL for 2 frames in a row.
        S["le_sf_run"] = S.get("le_sf_run", 0) + 1 if M["shin_drop"] < P["SHIN_FULL"] else 0
        if S["le_sf_run"] >= 2:
            S["le_sf"] = 1.0
        return S.get("le_sf", 0.0)

    specs["LEGEXT"] = ExerciseSpec(
        id="LEGEXT", name="Leg Extension", reads=("hip", "knee", "ankle", "shoulder"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"extend to {float(le_top):.0f} deg",
        params={"TOP": float(le_top), "BOTTOM": float(le_bottom),
                "REST_THR": rom_thresholds(float(le_bottom), float(le_top))[0],
                "WORK_THR": rom_thresholds(float(le_bottom), float(le_top))[1],
                # "Full extension" praise only near the real top. It used to be
                # given from WORK_THR (123 deg) - 34 deg short of the reference top.
                "FULL_EXT": float(le_top) - 15,
                "SEAT_DRIFT_MAX": 12,
                # Rep phase on how far the ankle hangs below the knee, in torso
                # lengths (see "shin_drop"): ~0.9 with the shin hanging, ~0.1 at
                # full extension on every held-out clip, side-on or 45 degrees.
                "SHIN_REST": 0.75, "SHIN_WORK": 0.40, "SHIN_FULL": 0.30,
                # ...but how far the extended shin rises depends on the camera:
                # looking down from head height (front, side or 45 degrees)
                # the straight leg still reads 0.31-0.72 (btc_le0, btc_le10,
                # btc_le11, crawl_le9), so those clips counted 0-2 of 1-6 reps.
                # The counter learns the lifter's own range once it spans
                # SHIN_MIN_RANGE (AdaptiveRange below; a rep still has to
                # return past SHIN_REST).
                "SHIN_MIN_RANGE": 0.30,
                # Full extension by the knee angle too (knee >= FULL_EXT) where
                # the 2D knee angle is real: filmed from the side, the seated
                # thigh lies across the picture (thigh over torso length at
                # least THIGH_SIDE_MIN) and the hanging knee reads a real bend
                # (under KNEE_REST_MAX). From the front the thigh points at the
                # camera: the knee angle collapses as the leg straightens (45
                # deg), or reads 165-179 throughout (face-on from above).
                "THIGH_SIDE_MIN": 0.40, "KNEE_REST_MAX": 140,
                # "Extend fully" once the ankle has dropped SHORT_BACK (torso
                # lengths) from the rep's highest point without a full
                # extension: the rep stopped short and is on its way down (it
                # used to fire on the way UP of every rep, before the top).
                # Judged by the knee angle side-on; from the front only by the
                # ankle, and only for a rep whose ankle stayed over SHIN_SHORT
                # below the knee on a camera that has shown one under SHIN_FULL.
                "SHORT_BACK": 0.08, "SHIN_SHORT": 0.45,
                # Seat drift is not judged past this torso lean: a seated lifter
                # never leans 45 deg back; such readings are a camera close-up
                # of the legs with the upper body guessed (crawl_le9).
                "SEAT_LEAN_MAX": 45},
        metrics={
            # Lightly smoothed (about one frame of lag): the reference's partial
            # extensions peak at 115-127 deg, right at WORK_THR, so raw
            # webcam jitter turned them into phantom reps (test_voice_coach,
            # jitter: ~2x the true count).
            "knee": _le_ema("le_knee", angle("hip", "knee", "ankle"), alpha=0.5),
            # What actually counts the rep. The 2D knee angle only tracks the
            # extension when the camera is side-on: from the usual 45-degree
            # front view the extended shin points AT the camera, foreshortens,
            # and the projected angle COLLAPSES to ~30 deg at full extension
            # (the reference recording reads 105 deg bent and 30 deg straight),
            # so every 45-degree clip counted zero reps. The ankle's height
            # relative to the knee does not have that problem: the hanging shin
            # puts the ankle a shin-length below the knee in any view, the
            # extended one brings it up to knee height. Normalised by torso
            # length, so distance from the camera does not matter.
            "shin_drop": _le_ema("le_shin", lambda L, M, S, P:
                                 (L.y("ankle") - L.y("knee")) / max(torso_length(L), 1e-6),
                                 alpha=0.5),
            # Hips peeling off the seat to swing the weight up. The obvious
            # measure - the shoulder-hip-knee angle - is unusable here: on the
            # reference recording it spans 37-128 deg (5th-95th percentile
            # 45-90) yet is uncorrelated with the knee extension (r = 0.09). The
            # seated thigh is foreshortened to a short hip->knee segment in the
            # image, so ordinary knee-landmark jitter (sd 0.014-0.022) swings the
            # angle widely, and a drift check on it fired on almost every frame.
            # Torso lean is stable (8-15 deg across the whole reference
            # recording), so the drift is measured there.
            "torso": _le_ema("le_torso", lean("hip", "shoulder"), alpha=0.8),
            "torso_baseline": running_extreme("le_base", "torso", kind="min", decay=0.995),
            "seat_drift": lambda L, M, S, P: M["torso"] - M["torso_baseline"],
            "thigh": _le_thigh,
            "knee_rest": _le_knee_rest,
            # 1 when the knee angle can judge the extension: filmed from the
            # side (thigh across the picture, a real bend at rest).
            "knee_judged": lambda L, M, S, P: 1.0 if (M["thigh"] >= P["THIGH_SIDE_MIN"]
                                                      and M["knee_rest"] < P["KNEE_REST_MAX"]) else 0.0,
            # Degrees the knee is short of FULL_EXT where the knee angle is
            # judged (<= 0: straight); 180 where it is not.
            "knee_short": lambda L, M, S, P: P["FULL_EXT"] - M["knee"] if M["knee_judged"] else 180.0,
            # Full extension this frame: ankle up near knee height, or a
            # straight knee where the knee angle is judged.
            "full_now": lambda L, M, S, P: 1.0 if (M["shin_drop"] < P["SHIN_FULL"] or M["knee_short"] <= 0) else 0.0,
            # Frames in a row at full extension: one jittery frame is not a
            # full extension (the same 2-frame rule the rep counter uses).
            "full_run": lambda L, M, S, P: S.__setitem__(
                "le_full", S.get("le_full", 0) + 1 if M["full_now"] else 0) or S["le_full"],
            # Whether this rep has reached a confirmed full extension yet
            # (resets at the bottom of each rep).
            "rep_full": lambda L, M, S, P: S.__setitem__(
                "le_rep_full", 0.0 if M["shin_drop"] > P["SHIN_REST"]
                else max(S.get("le_rep_full", 0.0), 1.0 if M["full_run"] >= 2 else 0.0)) or S["le_rep_full"],
            # The ankle has reached SHIN_FULL (2 frames) at least once this
            # session: this camera can show a full extension by ankle height.
            "shin_full_seen": _le_shin_full_seen,
            # Whether full extension can be judged from this camera at all.
            # Face-on from above (btc_le11) neither measure can show it, so a
            # rep is never called short there.
            "ext_judged": lambda L, M, S, P: 1.0 if (M["knee_judged"] or M["shin_full_seen"]) else 0.0,
            # The rep's highest ankle (lowest shin_drop) so far; resets with
            # the shin hanging.
            "rep_low": lambda L, M, S, P: S.__setitem__(
                "le_low", M["shin_drop"] if (M["shin_drop"] > P["SHIN_REST"] or "le_low" not in S)
                else min(S["le_low"], M["shin_drop"])) or S["le_low"],
            # 1 when this rep is clearly short of full extension (see
            # SHIN_SHORT): the knee never straightened side-on, or from the
            # front the ankle stayed low.
            "rep_short": lambda L, M, S, P: 1.0 if (not M["rep_full"] and (
                M["knee_judged"] or (M["shin_full_seen"] and M["rep_low"] > P["SHIN_SHORT"]))) else 0.0,
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["shin_drop"] > P["SHIN_REST"],
            work_when=lambda M, P: M["shin_drop"] < P["SHIN_WORK"],
            rest_stage="DOWN", work_stage="UP", require_prev=True, initial="DOWN",
            adaptive=AdaptiveRange("shin_drop", work_high=False, min_range=0.30, rest_limit="SHIN_REST"),
        ),
        rules=[
            # No angle-based "snapping" injury: snapping is about SPEED, and a
            # fully straight knee is correct form - the old rule (knee > 172)
            # logged 10 false injuries on one set of full extensions.
            Rule(lambda M, P: M["seat_drift"] > P["SEAT_DRIFT_MAX"] and M["torso"] < P["SEAT_LEAN_MAX"],
                 "HIPS LIFTING OFF THE SEAT", ORANGE),
            Rule(lambda M, P: M["full_run"] >= 2, "FULL EXTENSION - SQUEEZE", GREEN),
            # Counted as a rep, but stopped short of the top: said once the
            # ankle is on its way down, where the camera can judge it.
            Rule(lambda M, P: (M["_stage"] == "UP" and M["rep_short"]
                               and M["shin_drop"] - M["rep_low"] > P["SHORT_BACK"]), "EXTEND FULLY", ORANGE),
            Rule(lambda M, P: M["_stage"] == "UP", "LOWER SLOWLY", YELLOW),
        ],
        default=("EXTEND HIGHER", ORANGE),
        telemetry=[
            lambda M, P: f"Ankle below knee: {M['shin_drop']:.2f} torso (Full: < {P['SHIN_FULL']:.2f})",
            lambda M, P: f"Seat drift: {int(M['seat_drift'])} (Max: {int(P['SEAT_DRIFT_MAX'])})",
        ],
    )

    # ==================================================================
    # 21. LEG RAISES
    # ==================================================================
    lr_top = cal("Leg raises.csv", "shoulder", "hip", "knee", "flexion", 60, min_range=60,
                    plausible=(35, 95))
    lr_bottom = cal("Leg raises.csv", "shoulder", "hip", "knee", "extension", 172, min_range=60,
                       plausible=(155, 180))
    src, note = _src(lr_top, lr_bottom)

    def _lr_run(key, test):
        """Frames in a row for which test(M, P) holds (persisted in S[key])."""
        def fn(L, M, S, P):
            S[key] = S.get(key, 0) + 1 if test(M, P) else 0
            return S[key]
        return fn
    lr_params = {"TOP": float(lr_top), "BOTTOM": float(lr_bottom),
                 "WORK_THR": rom_thresholds(float(lr_top), float(lr_bottom))[0],
                 "REST_THR": rom_thresholds(float(lr_top), float(lr_bottom))[1],
                 "KNEE_MIN": 150,
                 # Letting the legs settle fully flat lets the pelvis tip forward
                 # and the lumbar spine arch off the floor under the legs' weight.
                 "LUMBAR_RISK": min(float(lr_bottom) - 4, 174)}
    lr_metrics = {
        "hip": angle("shoulder", "hip", "knee"),
        "knee": angle("hip", "knee", "ankle"),
    }
    if not original_order:
        # Round 3, 15 real clips (all hanging or captain's chair, as is the
        # golden recording; front, 45-degree and side views):
        # - Legs raised level with the hips (a full hanging / captain's chair
        #   raise) read 63-106 deg from 45-degree views, so WORK_THR 85 (30% in
        #   from the golden's 47 deg top) missed whole sets (10 raises counted 6).
        # - The hip angle jumps to 140-180 for 1-3 frames at the top of a tuck
        #   (toes to bar, knees to chest): each jump counted a rep. Rest must
        #   hold REST_FRAMES frames and the raise WORK_FRAMES.
        # - "Lower back" is a lying leg raise cue (legs settling flat on the
        #   floor). Hanging, the straight body at the bottom IS the start
        #   position: it fired on 20-63% of the frames of every clip. It is
        #   judged only when the torso is not upright (`upright`: hip->shoulder
        #   within UPRIGHT_MAX of vertical and not foreshortened - at least
        #   UPRIGHT_MIN_LEN shoulder widths long, as when lying filmed from
        #   the feet. Hanging reads 2.1-10 in landscape, 0.7-1.3 in portrait).
        # - Straight legs read 124-176 deg at the top (golden 134-151), so the
        #   knee cue at KNEE_MIN 150 ran on 10-50% of frames of straight-leg
        #   clips. It now needs the knee under KNEE_BENT for KNEE_FRAMES frames
        #   in a row, with the legs raised (hip under REST_THR) and the knee and
        #   ankle seen (LEGS_MIN_VIS, inside the picture): at the hang, legs
        #   crossing or feet cropped out read 3-100 deg.
        # - Tucked knee raises are a valid variation, not a fault. At the top a
        #   tuck folds the knee to 21-66 deg (crawl_lr6 side-45: 71-112); a
        #   straight-leg raise stays at 103-176 (one single-frame 61). A raise
        #   whose knee stays under TUCK_KNEE for TUCK_FRAMES frames is a tuck,
        #   and after TUCK_REPS tucked reps in a row the set is a tuck set
        #   (`legs_tuck`; 1 rep: a tuck's way up reads 90-120 for 8+ frames
        #   before the knees fold, so with 2 the 2nd tuck of crawl_lr0 was
        #   cued); a rep without a fold resets it. The knee cue is off
        #   while legs_tuck is set, and a folded frame (knee under TUCK_KNEE)
        #   ends the bent run: only a partial bend (TUCK_KNEE-KNEE_BENT) of a
        #   straight-leg raise is told to straighten the legs.
        lr_params.update({"WORK_THR": 100.0, "REST_FRAMES": 4, "WORK_FRAMES": 2,
                          "UPRIGHT_MAX": 45, "UPRIGHT_MIN_LEN": 0.5,
                          "KNEE_BENT": 120, "KNEE_FRAMES": 8, "LEGS_MIN_VIS": 0.5,
                          "TUCK_KNEE": 90, "TUCK_FRAMES": 3, "TUCK_REPS": 1})

        def _lr_tuck(L, M, S, P):
            """1 while this raise has folded the knees (a tuck) or the last
            TUCK_REPS raises did; updated when the legs are back down."""
            if M["knee_fold_frames"] >= P["TUCK_FRAMES"]:
                S["lr_rep_fold"] = True
            if M["hip"] < P["WORK_THR"]:
                S["lr_raised"] = True
            if M["rest_frames"] == P["REST_FRAMES"]:
                if S.get("lr_raised"):
                    S["lr_tuck_reps"] = S.get("lr_tuck_reps", 0) + 1 if S.get("lr_rep_fold") else 0
                S["lr_rep_fold"] = S["lr_raised"] = False
            return float(bool(S.get("lr_rep_fold")) or S.get("lr_tuck_reps", 0) >= P["TUCK_REPS"])
        lr_metrics.update({
            "upright": lambda L, M, S, P: float(
                lean("hip", "shoulder")(L, M, S, P) <= P["UPRIGHT_MAX"]
                and torso_length(L) >= P["UPRIGHT_MIN_LEN"] * math.hypot(
                    L.x("l_shoulder") - L.x("r_shoulder"), L.y("l_shoulder") - L.y("r_shoulder"))),
            "legs_seen": lambda L, M, S, P: float(
                min(L.v("knee"), L.v("ankle")) >= P["LEGS_MIN_VIS"]
                and max(L.y("knee"), L.y("ankle")) <= 1.0),
            "rest_frames": _lr_run("lr_rest_run", lambda M, P: M["hip"] > P["REST_THR"]),
            "work_frames": _lr_run("lr_work_run", lambda M, P: M["hip"] < P["WORK_THR"]),
            "knee_fold_frames": _lr_run("lr_fold_run", lambda M, P: M["legs_seen"] > 0
                                        and M["hip"] < P["REST_THR"] and M["knee"] < P["TUCK_KNEE"]),
            "legs_tuck": _lr_tuck,
            "knee_bent_frames": _lr_run("lr_knee_run", lambda M, P: M["legs_seen"] > 0
                                        and M["hip"] < P["REST_THR"] and not M["legs_tuck"]
                                        and P["TUCK_KNEE"] <= M["knee"] < P["KNEE_BENT"]),
        })
    specs["LEGRAISE"] = ExerciseSpec(
        id="LEGRAISE", name="Leg Raises", reads=("shoulder", "hip", "knee", "ankle"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"raise to {float(lr_top):.0f} deg",
        params=lr_params,
        metrics=lr_metrics,
        rep=RepPhase(
            rest_when=lambda M, P: M["hip"] > P["REST_THR"],
            work_when=lambda M, P: M["hip"] < P["WORK_THR"],
            rest_stage="DOWN", work_stage="UP", require_prev=True, initial="DOWN",
        ) if original_order else RepPhase(
            rest_when=lambda M, P: M["rest_frames"] >= P["REST_FRAMES"],
            work_when=lambda M, P: M["work_frames"] >= P["WORK_FRAMES"],
            rest_stage="DOWN", work_stage="UP", require_prev=True, initial="DOWN",
        ),
        # "Legs too low" is COACHING here, not a logged injury fault. Letting the
        # legs approach flat is where the pelvis can tip and the lumbar spine
        # arch off the floor - but whether it actually does depends on whether
        # the athlete is bracing, which the hip angle cannot distinguish. Rather
        # than log an injury the app cannot actually see, it cues the brace.
        rules=[
            Rule(lambda M, P: M["hip"] > P["LUMBAR_RISK"] and M["knee"] > P["KNEE_MIN"]
                 and (original_order or not M["upright"]),
                 "KEEP LOWER BACK PRESSED DOWN", ORANGE),
            Rule(lambda M, P: M["knee"] < P["KNEE_MIN"], "STRAIGHTEN YOUR LEGS", ORANGE)
            if original_order else
            Rule(lambda M, P: M["knee_bent_frames"] >= P["KNEE_FRAMES"], "STRAIGHTEN YOUR LEGS", ORANGE),
            Rule(lambda M, P: M["hip"] < P["WORK_THR"], "FULL RAISE - HOLD", GREEN),
            Rule(lambda M, P: M["_stage"] == "UP", "LOWER SLOWLY, KEEP BACK FLAT", YELLOW),
        ],
        default=("RAISE LEGS HIGHER", ORANGE),
        telemetry=[
            lambda M, P: f"Hip: {int(M['hip'])} (Raise to: {int(P['TOP'])})",
            lambda M, P: f"Knee: {int(M['knee'])} (Keep above {int(P['KNEE_MIN'])})",
        ],
    )

    # ==================================================================
    # 22. TRICEP PUSHDOWN
    # ==================================================================
    tp_ext = cal("Tricep pushdowns.csv", *ARM, "extension", 168, min_range=60, plausible=(150, 180))
    tp_flex = cal("Tricep pushdowns.csv", *ARM, "flexion", 80, min_range=60, plausible=(55, 115))
    # Round 3 (14 real clips, side, 45-degree and front views): the 2D elbow
    # angle at lockout depends on the camera. Filmed from behind and to the
    # side (tricep pushdown_1), straight arms read 125-145 deg, under the fixed
    # work line (EXT - BUFFER, ~149): 0 reps of 7. Leaning over the bar
    # (crawl_pd11) the arms only bend to 100-115, above the fixed rest line
    # (~103): 4 of 7. The counter now learns the lifter's own elbow range
    # (AdaptiveRange, as the dips and curls do) once it spans TP_MIN_RANGE:
    # extended past 70% of it, bent under 30% of it and under REST_MAX. The
    # lockout cue uses the same learned line. Before that (and in the legacy
    # build) the fixed thresholds apply.
    tp_frac, tp_min_range = 0.30, 50

    def _tp_lines(S, P):
        """(bent, extended) lines the counter uses: the learned range's (as of
        the previous frame; spec_framework updates it after the metrics) or
        the fixed ones."""
        hi, lo = S.get("_ad_hi"), S.get("_ad_lo")
        if gates and hi is not None and hi - lo >= P["TP_MIN_RANGE"]:
            return min(lo + tp_frac * (hi - lo), P["REST_MAX"]), hi - tp_frac * (hi - lo)
        return P["FLEX"] + P["BUFFER"], P["EXT"] - P["BUFFER"]

    src, note = _src(tp_ext, tp_flex)
    specs["PUSHDOWN"] = ExerciseSpec(
        id="PUSHDOWN", name="Tricep Pushdown", reads=("shoulder", "elbow", "wrist", "hip"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"extend to {float(tp_ext):.0f} deg",
        params={"EXT": float(tp_ext), "FLEX": float(tp_flex), "BUFFER": 18,
                # The elbow is the pivot and must not travel. Drifting forward or
                # out recruits the shoulder and front delt instead of the tricep.
                "FLARE_MAX": 30, "LEAN_MAX": 25,
                # Smallest elbow range (deg) the counter learns from: correct
                # sets on the clips span 75-150.
                "TP_MIN_RANGE": tp_min_range,
                # A counted rep must still bend the elbow under this (deg),
                # however small the learned range. Leaning over the bar, the
                # clips bend to 100-115. Without it the golden clip's first
                # return already counted at 123 deg, and the audit's two_sets
                # replay (rest frames at 113 deg) lost a rep.
                "REST_MAX": 115},
        metrics={
            "elbow": angle("shoulder", "elbow", "wrist"),
            "flare": angle("hip", "shoulder", "elbow"),
            "torso": smoothed("tp_torso", lean("hip", "shoulder"), alpha=0.8),
            # The bent / extended lines the counter uses (deg), and the elbow
            # minus each (ext_gap >= 0: extended, bend_gap <= 0: bent), for
            # the lockout cue and the HUD checks.
            "rest_thr": lambda L, M, S, P: _tp_lines(S, P)[0],
            "ext_thr": lambda L, M, S, P: _tp_lines(S, P)[1],
            "ext_gap": lambda L, M, S, P: M["elbow"] - M["ext_thr"],
            "bend_gap": lambda L, M, S, P: M["elbow"] - M["rest_thr"],
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] < P["FLEX"] + P["BUFFER"],
            work_when=lambda M, P: M["elbow"] > P["EXT"] - P["BUFFER"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
            adaptive=AdaptiveRange("elbow", work_high=True, min_range=tp_min_range, frac=tp_frac,
                                   rest_limit="REST_MAX"),
        ),
        rules=[
            Rule(lambda M, P: M["torso"] > P["LEAN_MAX"],
                 "STOP LEANING ON THE BAR (USE YOUR TRICEPS)", ORANGE),
            Rule(lambda M, P: M["flare"] > P["FLARE_MAX"], "PIN ELBOWS TO YOUR SIDES", ORANGE),
            Rule(lambda M, P: M["elbow"] > M["ext_thr"], "FULL EXTENSION - SQUEEZE", GREEN),
            Rule(lambda M, P: M["_stage"] == "DOWN", "RETURN SLOWLY", YELLOW),
        ],
        default=("PUSH ALL THE WAY DOWN", ORANGE),
        telemetry=[
            lambda M, P: f"Elbow: {int(M['elbow'])} (Extend to: {int(P['EXT'])})",
            lambda M, P: f"Elbow drift: {int(M['flare'])} (Max: {int(P['FLARE_MAX'])})",
        ],
    )

    # All 22 specs are offered (spec.enabled defaults to True). The deadlift and
    # T-bar row run on documented fallback thresholds because their recordings
    # do not show the movement (see their notes above and CALIBRATION.md).

    # The parity build (gates=False) reproduces the original engine exactly, so
    # it also switches off the webcam-robustness checks in spec_framework.
    for spec_id, spec in specs.items():
        spec.calibrations = cal_log.get(GOLDEN_CSV[spec_id], [])
        if not original_order:
            spec.rules = injury_first(spec.rules)
        spec.robust = gates
        spec.critical = CRITICAL_JOINTS.get(spec_id, ())
        # Start every rep counter in its REST stage (see spec_framework, check
        # 4). The parity build keeps the original starting stages.
        if gates and spec.rep:
            spec.rep.initial = spec.rep.rest_stage
            # The press starts with the weights at the shoulders - its worked
            # stage - so its first press must count without a "rest" first.
            spec.starts_in_work = spec_id in STARTS_IN_WORK
    return specs


def enabled_specs(**kwargs):
    """The specs the app actually offers."""
    return {k: v for k, v in build_specs(**kwargs).items() if v.enabled}
