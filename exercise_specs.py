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
                            RepPhase, Rule)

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
# So, outside the legacy build, it is a technique cue: it still coaches depth,
# but is never logged as an injury or used for an injury interrupt.
SQUAT_TOO_DEEP_CUE = "TOO DEEP - COME UP A LITTLE"


def _squat_rules(original_order):
    ready = Rule(lambda M, P: M["leg"] > P["STAND"], "STAND READY", WHITE)
    cave = Rule(lambda M, P: M["hip_width"] > P["HIP_WIDTH_MIN"]
                and M["knee_ratio"] < P["KNEE_WIDTH_RATIO"] and M["leg"] < P["CAVE_BELOW"],
                "KNEES CAVING IN! (PUSH OUT)", RED)
    # "GO LOWER" while still descending (rest stage UP, depth not yet reached);
    # the original showed it in the DOWN stage, i.e. on the way back UP, and
    # "STAND UP" on the way down. Legacy keeps the original.
    approach = "DOWN" if original_order else "UP"
    lower = Rule(lambda M, P: M["leg"] > P["BUF_MAX"] and M["_stage"] == approach, "GO LOWER", ORANGE)
    up = Rule(lambda M, P: M["leg"] > P["BUF_MAX"], "STAND UP", WHITE)
    danger = Rule(lambda M, P: M["back"] > P["BACK_WARNING_MAX"], "DANGER: FORWARD LEAN", RED)
    fix = Rule(lambda M, P: M["back"] > P["BACK_PERFECT_MAX"], "FIX FORWARD LEAN", YELLOW)
    if original_order:
        deep = Rule(lambda M, P: M["leg"] < P["BUF_MIN"], "TOO DEEP (SPINE RISK)", RED)
        return [ready, cave, lower, up, deep, danger, fix]
    deep = Rule(lambda M, P: M["leg"] < P["BUF_MIN"], SQUAT_TOO_DEEP_CUE, YELLOW)
    return [ready, cave, danger, deep, lower, up, fix]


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
        },
        metrics={
            "leg": angle("hip", "knee", "ankle"),
            "back": smoothed("squat_back", lean("hip", "shoulder"), alpha=0.8),
            "hip_width": x_gap("l_hip", "r_hip"),
            "knee_ratio": width_ratio("l_knee", "r_knee", "l_hip", "r_hip"),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["leg"] > P["STAND"],
            work_when=lambda M, P: M["leg"] < P["BUF_MAX"],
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
        specs["PLANK"] = ExerciseSpec(
            id="PLANK", name="Planks", reads=("shoulder", "hip", "knee", "ankle"),
            side=side, min_visibility=vis(0.35),
            calibration_source="mixed",
            calibration_notes=("hip line: documented standard (reference plank is piked ~35 deg); "
                               "knee: " + (note or "derived from recording")),
            params={"SAG_MAX": 15, "PIKE_MAX": 20, "KNEE_MIN": float(p_knee) - 10,
                    "BODY_FLAT_MIN": 50,
                    # Counted in frames (the engine has no clock): ~1.3 s at
                    # 30 fps, 0.7 s at 60 - long enough to cover settling in.
                    "SETTLE_FRAMES": 40},
            metrics={
                "hip": angle("shoulder", "hip", "knee"),
                "knee": angle("hip", "knee", "ankle"),
                "sag": hip_sag("shoulder", "hip", "knee"),
                # Shoulder->ankle line from vertical: 90 = flat; standing ~0.
                "body": lean("ankle", "shoulder"),
                # Frames the body has been flat in a row. Getting down into a
                # plank passes through a sag (Plank.csv frames 11-17: hips 44 deg
                # below the line, then up into the hold), so form is judged - and
                # the timer runs - only once the hold has settled.
                "settled": lambda L, M, S, P: S.__setitem__(
                    "pl_flat", S.get("pl_flat", 0) + 1 if M["body"] >= P["BODY_FLAT_MIN"] else 0
                ) or S["pl_flat"],
            },
            rules=[
                Rule(lambda M, P: M["settled"] < P["SETTLE_FRAMES"], PLANK_SETUP, WHITE),
                Rule(lambda M, P: M["sag"] > P["SAG_MAX"], "STRAIGHTEN HIPS", RED),
                Rule(lambda M, P: M["sag"] < -P["PIKE_MAX"], PLANK_PIKE_CUE, ORANGE),
                Rule(lambda M, P: M["knee"] < P["KNEE_MIN"], "STRAIGHTEN KNEES", ORANGE),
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

    specs["DIP"] = ExerciseSpec(
        id="DIP", name="Tricep Dips", reads=ARM, side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note,
        # SIDE_YAW_MIN: the over-depth check needs the elbow to bend across the
        # picture. Filmed from in front or behind (yaw below 45 deg - halfway
        # between facing the camera and side-on) the forearm and upper arm
        # swing toward/away from the lens, the 2D elbow angle is a
        # foreshortened projection (tricep_dips video21, front-on: correct reps
        # read 50-58 deg), and the shoulder-risk fault is not raised.
        params={"UP_STATE": 150, "TARGET": float(dip), "BUFFER": 15, "SIDE_YAW_MIN": 45},
        metrics={"elbow": angle("shoulder", "elbow", "wrist"), "yaw": _shoulder_yaw},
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
            # from a lost skeleton - and (b) when the camera sees the elbow
            # bend side-on (see SIDE_YAW_MIN).
            Rule(lambda M, P: M["_stage"] == "DOWN" and M["yaw"] >= P["SIDE_YAW_MIN"]
                 and M["elbow"] < P["TARGET"] - 10, "TOO DEEP (SHOULDER RISK)", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["UP_STATE"], "READY", WHITE),
            Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"], "GO LOWER", RED),
        ],
        default=("TOO DEEP (SHOULDER RISK)", ORANGE) if original_order else ("PERFECT DEPTH", GREEN),
        telemetry=[lambda M, P: f"Elbow: {int(M['elbow'])}"],
    )

    # ==================================================================
    # 4. PUSHUPS
    # ==================================================================
    pu = cal("Pushups.csv", *ARM, "flexion", 90)
    src, note = _src(pu)
    specs["PUSHUP"] = ExerciseSpec(
        id="PUSHUP", name="Pushups", reads=("shoulder", "elbow", "wrist", "hip", "knee"),
        side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note,
        # KNEEL_MAX: a knee bent past this (hip-knee-ankle) means the athlete
        # is kneeling - setting up or getting up off the floor - not holding a
        # push-up line, so the hip-line check is off (push-up video15 frames
        # 23.7-23.9 s: dropping to the knees read as a 60-80 deg "sag").
        # Straight-legged reps read 110-180 here even when foreshortened.
        params={"UP_STATE": 150, "TARGET": float(pu), "BUFFER": 25,
                "HIP_MIN": 150, "FLARE_MAX": 75, "KNEEL_MAX": 100},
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
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] > P["UP_STATE"],
            work_when=lambda M, P: M["elbow"] < P["TARGET"] + P["BUFFER"],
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
            Rule(lambda M, P: M["sag"] > 180 - P["HIP_MIN"] and not M["kneeling"], "HIPS SAGGING", RED),
            Rule(lambda M, P: M["flare"] > P["FLARE_MAX"], "TUCK ELBOWS (DON'T FLARE)", RED),
            Rule(lambda M, P: M["elbow"] > P["UP_STATE"] - 10, "ARMS EXTENDED (LOWER DOWN)", WHITE),
            Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"]
                 and M["_stage"] == ("DOWN" if original_order else "UP"),
                 "GO LOWER", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["TARGET"] + P["BUFFER"], "PUSH BACK UP", YELLOW),
        ],
        default=("PERFECT PUSHUP DEPTH", GREEN),
        telemetry=[
            lambda M, P: f"Elbow: {int(M['elbow'])}",
            lambda M, P: f"Flare: {int(M['flare'])} (Target: <{int(P['FLARE_MAX'])})",
        ],
    )

    # ==================================================================
    # 5. PULLUPS
    # ==================================================================
    pull = cal("Pullups.csv", *ARM, "flexion", 60)
    src, note = _src(pull)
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
        specs["TWIST"] = ExerciseSpec(
            id="TWIST", name="Russian Twists", reads=("shoulder", "hip", "knee"),
            side=side, min_visibility=vis(0.35),
            calibration_source=src, calibration_notes=note,
            params={"TARGET_POSTURE": float(tw), "BUFFER": 15, "TWIST_MIN_SWING": 0.25,
                    "TWIST_HIGH": 0.70, "TWIST_LOW": 0.30},
            metrics={
                "core": angle("shoulder", "hip", "knee"),
                "turn": smoothed("tw_turn", lambda L, M, S, P: (
                    (L.x("l_shoulder") - L.x("r_shoulder")) / max(torso_length(L), 1e-6)), alpha=0.5),
                "turn_hi": running_extreme("tw_hi", "turn", kind="max", decay=0.99),
                "turn_lo": running_extreme("tw_lo", "turn", kind="min", decay=0.99),
                "turn_pos": lambda L, M, S, P: (
                    (M["turn"] - M["turn_lo"]) / (M["turn_hi"] - M["turn_lo"])
                    if M["turn_hi"] - M["turn_lo"] >= P["TWIST_MIN_SWING"] else 0.5),
            },
            rep=RepPhase(
                rest_when=lambda M, P: M["turn_pos"] > P["TWIST_HIGH"],
                work_when=lambda M, P: M["turn_pos"] < P["TWIST_LOW"],
                rest_stage="SIDE_A", work_stage="SIDE_B", require_prev=True, initial="SIDE_A",
            ),
            rules=[
                Rule(lambda M, P: M["core"] > P["TARGET_POSTURE"] + P["BUFFER"],
                     "SITTING TOO FAR BACK", ORANGE),
                Rule(lambda M, P: M["core"] < P["TARGET_POSTURE"] - P["BUFFER"], "LEAN BACK MORE", ORANGE),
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
        return ExerciseSpec(
            id=spec_id, name=name, reads=("shoulder", "elbow", "wrist", "hip"),
            side=side, min_visibility=vis(0.35),
            calibration_source=s, calibration_notes=n,
            params={"EXTENDED": 150, "TARGET": float(target), "BUFFER": 15,
                    "FLARE_MAX": flare_max, "LATERAL_MAX": 0.15},
            metrics={
                "elbow": angle("shoulder", "elbow", "wrist"),
                "flare": angle("hip", "shoulder", "elbow"),
                "drift": x_gap("elbow", "shoulder"),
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
                Rule(lambda M, P: M["flare"] > P["FLARE_MAX"] or M["drift"] > P["LATERAL_MAX"],
                     "TUCK ELBOWS IN", RED),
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
    src, note = _src(lat)
    specs["LATERAL"] = ExerciseSpec(
        id="LATERAL", name="Lateral Raises", reads=("hip", "shoulder", "elbow", "wrist"),
        side=side, min_visibility=vis(0.35),
        calibration_source=src, calibration_notes=note or f"capped at {lat_target:.0f} deg",
        params={"DOWN": 30, "TARGET_UP": lat_target, "BUFFER": 15, "ELBOW_MIN": 140, "HIGH_MAX": lat_high},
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
            Rule(lambda M, P: M["elbow"] < P["ELBOW_MIN"], "STRAIGHTEN ARMS (TOO BENT)", RED),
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
        value=lambda L: (L.y("r_shoulder") + L.y("l_shoulder")) / 2
                        - (L.y("r_elbow") + L.y("l_elbow")) / 2,
    )
    # A rep sweeps through the mid-range angles in a few frames, so in ONE
    # recording those bins hold 4-7 frames of one continuous motion and their
    # stdev (0.0016 at 90-105 deg, 10x tighter than its neighbours) is not a
    # population spread: ordinary person-to-person variation of 0.02 (2% of the
    # frame) scored 10+ "stdevs" and fired the flare cue on every rep of correct
    # presses. Same floor as config.extract_elbow_rise_reference (STDEV_FLOOR).
    # The goal-post fault (elbow at shoulder height, bend 15-45 deg) still sits
    # >4 floored stdevs above these bins. (Parity build: the original's table.)
    if gates:
        rise_ref = [(lo, hi, mean, max(sd, 0.02)) for lo, hi, mean, sd in rise_ref]
    src, note = _src(press)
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
            "ELBOW_FORWARD_MARGIN": 0.5, "ELBOW_BACK_MARGIN": 0.5,
            "ELBOW_FORWARD_REFERENCE": None, "ELBOW_BACK_REFERENCE": None,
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
            "elbow_rise": bilateral_y_diff("shoulder", "elbow"),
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
            adaptive=AdaptiveRange("press_elbow", work_high=False),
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
            Rule(lambda M, P: (M["rise_dev"] > P["ELBOW_RISE_STDEV_MAX"]
                               and M["shoulder_width"] > P["SIDE_ON_WIDTH_MAX"]),
                 "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)", RED),
            Rule(lambda M, P: (M["asym"] > P["ASYM_MAX"]
                               and M["shoulder_width"] > P["SIDE_ON_WIDTH_MAX"]),
                 "UNEVEN PRESS (BALANCE ARMS)", RED),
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
        return ExerciseSpec(
            id=spec_id, name=name, reads=("shoulder", "elbow", "wrist", "hip"),
            side=side, min_visibility=vis(0.40),
            gate_message="MOVE CAMERA TO YOUR SIDE - ARMS NOT VISIBLE",
            calibration_source=s, calibration_notes=n or f"{torso_label}, depth {float(depth):.0f} deg",
            params={"LOCKOUT": float(lock), "DEPTH": float(depth),
                    "WORK_THR": work_thr, "REST_THR": rest_thr,
                    "FLARE_REFERENCE": flare_ref, "FLARE_MARGIN": flare_margin,
                    "FLARE_VIEW_REF": ref_view, "FLARE_VIEW_TOL": 0.5, "FLARE_VIEW_FRAMES": 15,
                    "WRIST_STACK_MAX": 0.09, "ASYM_MAX": 45, "BOTH_ARMS_FRAMES": 10},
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
            },
            rep=RepPhase(
                rest_when=lambda M, P: M["elbow"] > P["REST_THR"],
                work_when=lambda M, P: M["elbow"] < P["WORK_THR"],
                rest_stage="UP", work_stage="DOWN", require_prev=True,
            ),
            rules=[
                # Judged only in the bottom of the rep (below the depth
                # threshold). That is where a flared humerus is loaded into
                # the acromion; near lockout the upper arm points at the
                # ceiling, its direction against the torso says nothing about
                # flare, and the reference there is camera geometry - on
                # decline bench press_2 all 291 TUCK frames had the elbow at 137-180.
                Rule(lambda M, P: M["flare_view_ok"] and M["elbow"] < P["WORK_THR"]
                     and M["flare_dev"] > P["FLARE_MARGIN"],
                     "TUCK ELBOWS (SHOULDER RISK)", RED),
                Rule(lambda M, P: M["wrist_stack"] > P["WRIST_STACK_MAX"],
                     "STACK WRISTS OVER ELBOWS", ORANGE),
                # Only judged when the camera can actually see both arms - on a
                # pure side view the far arm is interpolated, and comparing a
                # real arm against an invented one flags every single rep.
                Rule(lambda M, P: M["both_run"] >= P["BOTH_ARMS_FRAMES"] and M["asym"] > P["ASYM_MAX"],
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
                "ELBOW_MIN": 100, "ELBOW_MAX": 178},
        metrics={
            "open": angle("hip", "shoulder", "elbow"),
            "elbow": angle("shoulder", "elbow", "wrist"),
            "spread": hand_spread(),
            # The LESS bent arm. Turning a fly into a press bends both arms; one
            # arm reading bent is foreshortening (an angled camera looking down
            # the forearm: Chest fly machine.csv's left elbow reads ~90 deg at
            # the open position on correct reps) or a one-frame glitch.
            "elbow_both": lambda L, M, S, P: max(
                calculate_angle(L.p("l_shoulder"), L.p("l_elbow"), L.p("l_wrist")),
                calculate_angle(L.p("r_shoulder"), L.p("r_elbow"), L.p("r_wrist"))),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["spread"] > P["REST_THR"],
            work_when=lambda M, P: M["spread"] < P["WORK_THR"],
            rest_stage="OPEN", work_stage="CLOSED", require_prev=True, initial="OPEN",
        ),
        rules=[
            Rule(lambda M, P: M["spread"] > P["OVER_SPREAD"],
                 "TOO WIDE (SHOULDER CAPSULE STRAIN)", RED),
            Rule(lambda M, P: M["elbow_both"] < P["ELBOW_MIN"], "DON'T BEND ARMS (HOLD THE ARC)", ORANGE),
            Rule(lambda M, P: M["spread"] > P["WORK_THR"] and M["_stage"] == "CLOSED",
                 "OPEN SLOWLY, CONTROL THE STRETCH", YELLOW),
            Rule(lambda M, P: M["spread"] > P["WORK_THR"], "SQUEEZE CHEST TOGETHER", ORANGE),
        ],
        default=("PERFECT SQUEEZE", GREEN),
        telemetry=[
            lambda M, P: f"Hand spread: {M['spread']:.2f} (Squeeze below {P['WORK_THR']:.2f})",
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
                # Lockout = knees straight. Past it, shoulders more than this far
                # BEHIND the hips is leaning back to "finish" the lift - lumbar
                # hyperextension under load.
                "LOCK_KNEE_MIN": 160, "BACK_LEAN_MAX": 15,
                "HIPS_FIRST_KNEE": 30, "HIPS_FIRST_RATIO": 0.25,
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
            "incline": _dl_incline,
            # True when the hip angle / lean do not show the real hinge (not side-on).
            "hinge_hidden": lambda L, M, S, P: abs(M["incline"] - M["torso_raw"]) > P["HIDDEN_HINGE_GAP"],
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
            Rule(lambda M, P: (original_order or not M["hinge_hidden"]) and (
                 (M["knee"] > P["STIFF_KNEE_MIN"] and M["hip"] < P["STIFF_HIP_MAX"])
                 or (not original_order and M["knee_gain"] > P["HIPS_FIRST_KNEE"]
                     and M["torso_rise"] < P["HIPS_FIRST_RATIO"] * M["knee_gain"])),
                 "HIPS TOO HIGH (BACK IS DOING THE LIFT)", RED),
            # At the top the torso should be vertical, not leaning back past it -
            # a "lean back to prove lockout" habit that hyperextends the lumbar spine.
            # The original check (hip > HIP_TOP-8 AND unsigned lean > 20) could
            # never fire: a 20 deg lean in either direction itself pulls the hip
            # angle below HIP_TOP-8. Judged instead on straight knees plus a
            # SIGNED lean, so leaning forward never counts as leaning back.
            Rule(lambda M, P: M["knee"] > P["LOCK_KNEE_MIN"] and M["back_lean"] > P["BACK_LEAN_MAX"],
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
                "SIDE_ON_MAX_SPREAD": 0.4},
        metrics={
            "hip": angle("shoulder", "hip", "knee"),
            "knee": angle("hip", "knee", "ankle"),
            "torso": smoothed("rdl_torso", lean("hip", "shoulder"), alpha=0.8),
            # Shoulders BEHIND the hips (signed by the way the athlete faces);
            # 0 when not side-on, where the sign cannot be read.
            "back_lean": smoothed("rdl_back", signed_back_lean(), alpha=0.6),
            "shoulder_spread": lambda L, M, S, P: (
                abs(L.x("l_shoulder") - L.x("r_shoulder")) / max(torso_length(L), 1e-6)),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["hip"] > P["REST_THR"],
            work_when=lambda M, P: M["hip"] < P["WORK_THR"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=[
            # Depth is only judged side-on. Filmed from behind or in front the
            # torso points along the camera axis and the 2D shoulder-hip-knee
            # angle collapses: a correct rear-45 rep that stops at a normal
            # depth read 35-45 deg at the bottom, far below HIP_FLOOR.
            Rule(lambda M, P: M["shoulder_spread"] < P["SIDE_ON_MAX_SPREAD"] and M["hip"] < P["HIP_FLOOR"],
                 "TOO LOW (LOWER BACK ROUNDING)", RED),
            Rule(lambda M, P: M["knee"] < P["KNEE_MIN"], "KNEES BENDING - HINGE, DON'T SQUAT", ORANGE),
            # Leaning BACK past vertical at the top (lumbar hyperextension), as
            # in DEADLIFT: lockout = straight knees, lean = SIGNED back lean, so
            # still being hinged forward never counts. The earlier unsigned test
            # (hip near HIP_TOP and torso lean > 20) could not see a real lean
            # back - leaning either way pulls the 2D hip angle below HIP_TOP-8 -
            # yet fired on correct front-view reps on the way up, where the hip
            # angle reads near-straight while the torso is still pitched forward
            # (and the smoothed lean lags the ascent).
            Rule(lambda M, P: M["knee"] > P["LOCK_KNEE_MIN"] and M["back_lean"] > P["LEAN_BACK_MAX"],
                 "STAND TALL - DON'T LEAN AT LOCKOUT", RED),
            Rule(lambda M, P: M["hip"] > P["REST_THR"], "STANDING TALL - RESET", WHITE),
            Rule(lambda M, P: M["hip"] > P["WORK_THR"] and M["_stage"] == "UP",
                 "PUSH HIPS BACK FURTHER", ORANGE),
            Rule(lambda M, P: M["hip"] > P["WORK_THR"], "SQUEEZE GLUTES, STAND UP", YELLOW),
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
                "DROP_REST": 0.35, "DROP_WORK": 0.12},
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
            "knee": angle("hip", "knee", "ankle"),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["hip_drop"] > P["DROP_REST"],
            work_when=lambda M, P: M["hip_drop"] < P["DROP_WORK"],
            rest_stage="DOWN", work_stage="UP", require_prev=True, initial="DOWN",
            # Range learned over the last ~5 s (150 frames at 30 fps): sitting
            # deep while setting up must not hold the learned bottom open, or
            # the shallower working reps after it are missed. 0.2 torso lengths
            # of movement before it takes over: less than the shallowest real
            # set (~0.3), more than the slow drift of lying down to start.
            adaptive=AdaptiveRange("hip_drop", work_high=False, min_range=0.2, window=150),
        ),
        # NOTE - deliberately NOT checked: hip hyperextension at lockout ("ribs
        # down"). The shoulder-hip-knee angle saturates at 180 degrees, so a
        # neutral lockout and an over-arched one are the SAME number to this
        # measurement; the difference lives in pelvic tilt, which a single
        # monocular camera cannot see. Shipping it would mean flagging correct
        # lockouts at random, so it is left out rather than faked.
        rules=[
            Rule(lambda M, P: M["hip"] > P["WORK_THR"]
                 and abs(M["knee"] - P["KNEE_TOP_TARGET"]) > P["KNEE_TOP_TOLERANCE"],
                 "MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)", ORANGE),
            Rule(lambda M, P: M["hip"] > P["WORK_THR"], "FULL LOCKOUT - SQUEEZE", GREEN),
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
    specs["PULLDOWN"] = ExerciseSpec(
        id="PULLDOWN", name="Lat Pulldown", reads=("shoulder", "elbow", "wrist", "hip"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"pull to {float(pd_pull):.0f} deg",
        params={"PULL": float(pd_pull), "START": float(pd_start), "LEAN_MAX": 32,
                "WORK_THR": rom_thresholds(float(pd_pull), float(pd_start))[0],
                "REST_THR": rom_thresholds(float(pd_pull), float(pd_start))[1]},
        metrics={
            "elbow": angle("shoulder", "elbow", "wrist"),
            # Torso should stay near-upright. Leaning back progressively turns a
            # lat pulldown into a seated row driven by the lower back.
            "torso": smoothed("pd_torso", lean("hip", "shoulder"), alpha=0.8),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] > P["REST_THR"],
            work_when=lambda M, P: M["elbow"] < P["WORK_THR"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=[
            Rule(lambda M, P: M["torso"] > P["LEAN_MAX"],
                 "STOP LEANING BACK (LOWER BACK STRAIN)", RED),
            Rule(lambda M, P: M["elbow"] > P["START"] - 10, "ARMS EXTENDED - BEGIN PULL", WHITE),
            Rule(lambda M, P: M["elbow"] > P["WORK_THR"] and M["_stage"] == "UP",
                 "PULL TO YOUR CHEST", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["WORK_THR"], "CONTROL THE RETURN", YELLOW),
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
    specs["TBAR"] = ExerciseSpec(
        id="TBAR", name="T-Bar Row", reads=("shoulder", "elbow", "wrist", "hip", "knee"),
        side=side, min_visibility=vis(0.45),
        gate_message="STAND SIDE-ON TO THE CAMERA - TORSO AND ARMS NOT VISIBLE",
        calibration_source=src, calibration_notes=note or "documented ROM fallback",
        params={"PULL": float(tb_pull), "START": 165, "BUFFER": 20,
                # A T-bar row is performed hinged over; upright means the hinge
                # has been abandoned entirely.
                "HINGE_MIN": 25, "TORSO_RISE_MAX": 15},
        metrics={
            "elbow": angle("shoulder", "elbow", "wrist"),
            "torso": smoothed("tb_torso", lean("hip", "shoulder"), alpha=0.7),
            "torso_baseline": running_extreme("tb_base", "torso", kind="max", decay=0.995),
            "torso_rise": gap("torso", "torso_baseline"),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] > P["START"] - P["BUFFER"],
            work_when=lambda M, P: M["elbow"] < P["PULL"] + P["BUFFER"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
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
            Rule(lambda M, P: M["torso_rise"] > P["TORSO_RISE_MAX"] and M["elbow"] < P["START"] - 10,
                 "TORSO RISING - HOLD YOUR HINGE", RED),
            Rule(lambda M, P: M["torso"] < P["HINGE_MIN"], "HINGE FORWARD MORE", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["START"] - 10, "ARMS EXTENDED - BEGIN ROW", WHITE),
            Rule(lambda M, P: M["elbow"] > P["PULL"] + P["BUFFER"] and M["_stage"] == "UP",
                 "ROW HIGHER, ELBOWS BACK", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["PULL"] + P["BUFFER"], "LOWER UNDER CONTROL", YELLOW),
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
                "SHIN_REST": 0.75, "SHIN_WORK": 0.40, "SHIN_FULL": 0.30},
        metrics={
            # Lightly smoothed (about one frame of lag): the reference's partial
            # extensions peak at 115-127 deg, right at WORK_THR, so raw
            # webcam jitter turned them into phantom reps (test_voice_coach,
            # jitter: ~2x the true count).
            "knee": smoothed("le_knee", angle("hip", "knee", "ankle"), alpha=0.5),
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
            "shin_drop": smoothed("le_shin", lambda L, M, S, P:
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
            "torso": smoothed("le_torso", lean("hip", "shoulder"), alpha=0.8),
            "torso_baseline": running_extreme("le_base", "torso", kind="min", decay=0.995),
            "seat_drift": lambda L, M, S, P: M["torso"] - M["torso_baseline"],
            # Frames in a row above FULL_EXT: one jittery frame is not a full
            # extension (the same 2-frame rule the rep counter uses).
            "full_run": lambda L, M, S, P: S.__setitem__(
                "le_full", S.get("le_full", 0) + 1 if M["shin_drop"] < P["SHIN_FULL"] else 0) or S["le_full"],
            # Whether this rep has reached a confirmed full extension yet
            # (resets at the bottom of each rep).
            "rep_full": lambda L, M, S, P: S.__setitem__(
                "le_rep_full", 0.0 if M["shin_drop"] > P["SHIN_REST"]
                else max(S.get("le_rep_full", 0.0), 1.0 if M["full_run"] >= 2 else 0.0)) or S["le_rep_full"],
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["shin_drop"] > P["SHIN_REST"],
            work_when=lambda M, P: M["shin_drop"] < P["SHIN_WORK"],
            rest_stage="DOWN", work_stage="UP", require_prev=True, initial="DOWN",
        ),
        rules=[
            # No angle-based "snapping" injury: snapping is about SPEED, and a
            # fully straight knee is correct form - the old rule (knee > 172)
            # logged 10 false injuries on one set of full extensions.
            Rule(lambda M, P: M["seat_drift"] > P["SEAT_DRIFT_MAX"],
                 "HIPS LIFTING OFF THE SEAT", ORANGE),
            Rule(lambda M, P: M["full_run"] >= 2, "FULL EXTENSION - SQUEEZE", GREEN),
            # Counted as a rep, but stopped short of the top this rep.
            Rule(lambda M, P: M["shin_drop"] < P["SHIN_WORK"] and not M["rep_full"], "EXTEND FULLY", ORANGE),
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
    specs["LEGRAISE"] = ExerciseSpec(
        id="LEGRAISE", name="Leg Raises", reads=("shoulder", "hip", "knee", "ankle"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"raise to {float(lr_top):.0f} deg",
        params={"TOP": float(lr_top), "BOTTOM": float(lr_bottom),
                "WORK_THR": rom_thresholds(float(lr_top), float(lr_bottom))[0],
                "REST_THR": rom_thresholds(float(lr_top), float(lr_bottom))[1],
                "KNEE_MIN": 150,
                # Letting the legs settle fully flat lets the pelvis tip forward
                # and the lumbar spine arch off the floor under the legs' weight.
                "LUMBAR_RISK": min(float(lr_bottom) - 4, 174)},
        metrics={
            "hip": angle("shoulder", "hip", "knee"),
            "knee": angle("hip", "knee", "ankle"),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["hip"] > P["REST_THR"],
            work_when=lambda M, P: M["hip"] < P["WORK_THR"],
            rest_stage="DOWN", work_stage="UP", require_prev=True, initial="DOWN",
        ),
        # "Legs too low" is COACHING here, not a logged injury fault. Letting the
        # legs approach flat is where the pelvis can tip and the lumbar spine
        # arch off the floor - but whether it actually does depends on whether
        # the athlete is bracing, which the hip angle cannot distinguish. Rather
        # than log an injury the app cannot actually see, it cues the brace.
        rules=[
            Rule(lambda M, P: M["hip"] > P["LUMBAR_RISK"] and M["knee"] > P["KNEE_MIN"],
                 "KEEP LOWER BACK PRESSED DOWN", ORANGE),
            Rule(lambda M, P: M["knee"] < P["KNEE_MIN"], "STRAIGHTEN YOUR LEGS", ORANGE),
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
    src, note = _src(tp_ext, tp_flex)
    specs["PUSHDOWN"] = ExerciseSpec(
        id="PUSHDOWN", name="Tricep Pushdown", reads=("shoulder", "elbow", "wrist", "hip"),
        side=side, min_visibility=vis(0.40),
        calibration_source=src, calibration_notes=note or f"extend to {float(tp_ext):.0f} deg",
        params={"EXT": float(tp_ext), "FLEX": float(tp_flex), "BUFFER": 18,
                # The elbow is the pivot and must not travel. Drifting forward or
                # out recruits the shoulder and front delt instead of the tricep.
                "FLARE_MAX": 30, "LEAN_MAX": 25},
        metrics={
            "elbow": angle("shoulder", "elbow", "wrist"),
            "flare": angle("hip", "shoulder", "elbow"),
            "torso": smoothed("tp_torso", lean("hip", "shoulder"), alpha=0.8),
        },
        rep=RepPhase(
            rest_when=lambda M, P: M["elbow"] < P["FLEX"] + P["BUFFER"],
            work_when=lambda M, P: M["elbow"] > P["EXT"] - P["BUFFER"],
            rest_stage="UP", work_stage="DOWN", require_prev=True,
        ),
        rules=[
            Rule(lambda M, P: M["torso"] > P["LEAN_MAX"],
                 "STOP LEANING ON THE BAR (USE YOUR TRICEPS)", ORANGE),
            Rule(lambda M, P: M["flare"] > P["FLARE_MAX"], "PIN ELBOWS TO YOUR SIDES", ORANGE),
            Rule(lambda M, P: M["elbow"] > P["EXT"] - P["BUFFER"], "FULL EXTENSION - SQUEEZE", GREEN),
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
