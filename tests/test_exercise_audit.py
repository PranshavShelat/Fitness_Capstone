"""Per-exercise audit: goes beyond replaying the correct-form recording.

For every exercise, the golden recording is replayed under transformations
that a real user produces WITHOUT doing anything wrong (the result should not
change), plus deliberately injected faults (the right injury warning should
appear, and long enough to be logged).

Invariance (rep count / injury-frame rate should match the clean replay):
  mirror     user faces the other way (x -> 1-x, left/right labels swapped)
  far / near user stands further from / closer to the camera (scale 0.6 / 1.25)
  aspect43   same scene seen through a 4:3 camera instead of the recording's
  fps_half   15 fps instead of 30 (every 2nd frame)
  fps_double 60 fps (linearly interpolated frames)
Behaviour:
  two_sets   clip, 90 frames of rest, clip again -> reps should double
  idle       rest pose held 300 frames with small jitter -> 0 reps, 0 faults
Fault injection: see INJECT.

Run: venv/bin/python tests/test_exercise_audit.py [EXERCISE ...]
"""
import math
import os
import random
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
os.chdir(REPO)

from calibration import CsvLandmark, read_frames                     # noqa: E402
from exercise_specs import GOLDEN_CSV, build_specs                   # noqa: E402
from injury_knowledge import MISHAP_EXPLANATIONS                      # noqa: E402
from pose_math import Landmarks, calculate_angle, segment_lean       # noqa: E402
from spec_framework import GREEN, analyze                             # noqa: E402
from test_robustness import TRUE_REPS                                 # noqa: E402

LOG_STREAK = 5          # server.FAULT_MIN_STREAK
SWAP = {i: i for i in range(33)}
for a, b in [(1, 4), (2, 5), (3, 6), (7, 8), (9, 10)] + [(i, i + 1) for i in range(11, 33, 2)]:
    SWAP[a], SWAP[b] = b, a
UPPER = list(range(0, 23))
ARM_IDX = {"l": [13, 15, 17, 19, 21], "r": [14, 16, 18, 20, 22]}
FOREARM = {"l": [15, 17, 19, 21], "r": [16, 18, 20, 22]}
SH, EL, HP, KN, AN = {"l": 11, "r": 12}, {"l": 13, "r": 14}, {"l": 23, "r": 24}, {"l": 25, "r": 26}, {"l": 27, "r": 28}


# ---------------------------------------------------------------- helpers
def copy(f):
    return [CsvLandmark(p.x, p.y, p.z, p.visibility) for p in f]


def xform(frames, fn):
    out = []
    for f in frames:
        g = copy(f)
        for p in g:
            p.x, p.y = fn(p.x, p.y)
        out.append(g)
    return out


def mirror(frames):
    out = []
    for f in frames:
        g = [None] * 33
        for i, p in enumerate(f):
            g[SWAP[i]] = CsvLandmark(1 - p.x, p.y, p.z, p.visibility)
        out.append(g)
    return out


def interp(frames):
    out = []
    for a, b in zip(frames, frames[1:]):
        out.append(copy(a))
        out.append([CsvLandmark((p.x + q.x) / 2, (p.y + q.y) / 2, (p.z + q.z) / 2,
                                (p.visibility + q.visibility) / 2) for p, q in zip(a, b)])
    out.append(copy(frames[-1]))
    return out


def rot(p, c, deg):
    t = math.radians(deg)
    dx, dy = p.x - c[0], p.y - c[1]
    p.x, p.y = c[0] + dx * math.cos(t) - dy * math.sin(t), c[1] + dx * math.sin(t) + dy * math.cos(t)


def rotate_group(f, idxs, pivot, deg, score):
    """Rotates idxs about pivot by +deg or -deg, whichever INCREASES score(frame)."""
    best = None
    for s in (1, -1):
        g = copy(f)
        for i in idxs:
            rot(g[i], pivot, s * deg)
        v = score(g)
        if best is None or v > best[0]:
            best = (v, g)
    return best[1]


def mid(f, a, b):
    return ((f[a].x + f[b].x) / 2, (f[a].y + f[b].y) / 2)


def torso_lean(f):
    return segment_lean(mid(f, 23, 24), mid(f, 11, 12))


def ang(f, a, b, c):
    return calculate_angle([f[a].x, f[a].y], [f[b].x, f[b].y], [f[c].x, f[c].y])


# ---------------------------------------------------------------- injections
def lean_more(deg):
    """Torso tipped further from vertical, about the hips."""
    def fn(f, spec):
        return rotate_group(f, UPPER, mid(f, 23, 24), deg, torso_lean)
    return fn


def lean_less(deg):
    def fn(f, spec):
        return rotate_group(f, UPPER, mid(f, 23, 24), deg, lambda g: -torso_lean(g))
    return fn


def arm_away_from_hip(deg):
    """Both upper arms rotated about the shoulder so hip-shoulder-elbow opens."""
    def fn(f, spec):
        for s in "lr":
            f = rotate_group(f, ARM_IDX[s], (f[SH[s]].x, f[SH[s]].y), deg,
                             lambda g, s=s: ang(g, HP[s], SH[s], EL[s]))
        return f
    return fn


def bend_elbows(deg):
    def fn(f, spec):
        for s in "lr":
            f = rotate_group(f, FOREARM[s], (f[EL[s]].x, f[EL[s]].y), deg,
                             lambda g, s=s: -ang(g, SH[s], EL[s], 15 if s == "l" else 16))
        return f
    return fn


def one_arm_bent(deg):
    def fn(f, spec):
        s = "l"
        return rotate_group(f, FOREARM[s], (f[EL[s]].x, f[EL[s]].y), deg,
                            lambda g: -ang(g, SH[s], EL[s], 15))
    return fn


def hips_shift(frac):
    """Hips moved vertically by frac of torso length (+ = down = sag)."""
    def fn(f, spec):
        g = copy(f)
        t = math.dist(mid(f, 23, 24), mid(f, 11, 12))
        for i in (23, 24):
            g[i].y += frac * t
        return g
    return fn


def straighten_knees(f, spec):
    """Shin rotated so the knee reads ~179 deg (a normal full extension)."""
    g = copy(f)
    for s in "lr":
        for _ in range(60):
            if ang(g, HP[s], KN[s], AN[s]) > 178:
                break
            idx = [AN[s], AN[s] + 2, AN[s] + 4]
            g = rotate_group(g, idx, (g[KN[s]].x, g[KN[s]].y), 2, lambda h, s=s: ang(h, HP[s], KN[s], AN[s]))
    return g


def knees_in(frac):
    def fn(f, spec):
        g = copy(f)
        cx = (f[23].x + f[24].x) / 2
        for i in (25, 26):
            g[i].x = cx + (g[i].x - cx) * (1 - frac)
        return g
    return fn


def spread_hands(k):
    """Arms (elbows, wrists, hands) pushed out sideways from the body centre so
    the hand spread grows by factor k - the fly opened too wide."""
    def fn(f, spec):
        g = copy(f)
        cx = (f[11].x + f[12].x) / 2
        for i in list(range(13, 23)):
            g[i].x = cx + (g[i].x - cx) * k
        return g
    return fn


def hips_to_line(f, spec=None):
    """Moves both hips onto the shoulder-knee line: a perfectly straight plank
    built from a real frame (the reference plank itself is piked ~35 deg)."""
    g = copy(f)
    for s in "lr":
        sh, hp, kn = SH[s], HP[s], KN[s]
        if abs(g[kn].x - g[sh].x) > 1e-6:
            t = (g[hp].x - g[sh].x) / (g[kn].x - g[sh].x)
            g[hp].y = g[sh].y + t * (g[kn].y - g[sh].y)
    return g


# exercise -> list of (label, injector, expected message(s), phase)
# phase: "all" = every frame; "work" = frames in the worked half of the rep
INJECT = {
    "SQUAT": [("torso leans +30 deg", lean_more(30), {"DANGER: FORWARD LEAN"}, "work"),
              ("knees cave 50%", knees_in(0.5), {"KNEES CAVING IN! (PUSH OUT)"}, "work")],
    # On a straightened copy of the reference: the reference plank is itself piked.
    "PLANK": [("hips sag 20% torso", lambda f, s: hips_shift(0.20)(hips_to_line(f), s), {"STRAIGHTEN HIPS"}, "all"),
              ("hips pike 25% torso", lambda f, s: hips_shift(-0.25)(hips_to_line(f), s), {"LOWER YOUR HIPS"}, "all")],
    "DIP": [],
    "PUSHUP": [("hips sag 25% torso", hips_shift(0.25), {"HIPS SAGGING"}, "all"),
               ("elbows flare +30 deg", arm_away_from_hip(30), {"TUCK ELBOWS (DON'T FLARE)"}, "work")],
    "PULLUP": [],
    "TWIST": [("leans back +25 deg", lean_more(25), {"SITTING TOO FAR BACK"}, "all"),
              ("sits up -25 deg", lean_less(25), {"LEAN BACK MORE"}, "all")],
    "BICEP": [("elbows drift +30 deg", arm_away_from_hip(30), {"TUCK ELBOWS IN"}, "all")],
    "HAMMER": [("elbows drift +30 deg", arm_away_from_hip(30), {"TUCK ELBOWS IN"}, "all")],
    "LATERAL": [("arms bent 60 deg", bend_elbows(60), {"STRAIGHTEN ARMS (TOO BENT)"}, "work"),
                ("raise +40 deg too high", arm_away_from_hip(40), {"TOO HIGH (LOWER ARMS)"}, "work")],
    "PRESS": [("torso leans +30 deg", lean_more(30), {"KEEP TORSO UPRIGHT (DON'T LEAN)"}, "all"),
              ("one arm lags 70 deg", one_arm_bent(70), {"UNEVEN PRESS (BALANCE ARMS)"}, "all")],
    "BENCH": [("elbows flare +30 deg", arm_away_from_hip(30), {"TUCK ELBOWS (SHOULDER RISK)"}, "work")],
    "INCLINE": [("elbows flare +30 deg", arm_away_from_hip(30), {"TUCK ELBOWS (SHOULDER RISK)"}, "work")],
    "DECLINE": [("elbows flare +30 deg", arm_away_from_hip(30), {"TUCK ELBOWS (SHOULDER RISK)"}, "work")],
    "FLY": [("hands open 1.8x wider", spread_hands(1.8), {"TOO WIDE (SHOULDER CAPSULE STRAIN)"}, "rest"),
            ("elbows bent to ~80 deg", bend_elbows(45), {"DON'T BEND ARMS (HOLD THE ARC)"}, "all")],
    "DEADLIFT": [("lean +30 deg at top", lean_more(30), {"STAND TALL - DON'T LEAN AT LOCKOUT"}, "rest")],
    "RDL": [("hinges 30 deg too deep", lean_more(30), {"TOO LOW (LOWER BACK ROUNDING)"}, "work"),
            ("lean +30 deg at top", lean_more(30), {"STAND TALL - DON'T LEAN AT LOCKOUT"}, "rest")],
    "HIPTHRUST": [],
    "PULLDOWN": [("leans back +35 deg", lean_more(35), {"STOP LEANING BACK (LOWER BACK STRAIN)"}, "all")],
    "TBAR": [("torso rises 25 deg", lean_less(25), {"TORSO RISING - HOLD YOUR HINGE"}, "work")],
    "LEGEXT": [],
    "LEGRAISE": [],
    "PUSHDOWN": [],
}

# Correct-but-different form: an injury warning here is a FALSE alarm.
FP_PROBES = {
    "LEGEXT": ("full knee extension (179 deg)", straighten_knees),
    "SQUAT": ("deep squat torso +10 deg", lean_more(10)),
    "FLY": ("arms 5 deg higher (seat lower)", arm_away_from_hip(5)),
    "PULLDOWN": ("normal 15 deg lean back", lean_more(15)),
    "PRESS": ("normal 10 deg lean", lean_more(10)),
    "BICEP": ("arms 10 deg forward", arm_away_from_hip(10)),
    "HAMMER": ("arms 10 deg forward", arm_away_from_hip(10)),
    "PUSHUP": ("elbows 10 deg wider", arm_away_from_hip(10)),
}


# ---------------------------------------------------------------- replay
def replay(spec, frames, stage_log=None):
    state = spec.initial_state()
    prev = state.get("stage")
    reps = 0
    msgs = []
    for lm in frames:
        fb, color, state, _ = analyze(spec, lm, state)
        msgs.append((fb, color))
        stage = state.get("stage")
        if spec.rep and prev == spec.rep.work_stage and stage == spec.rep.rest_stage:
            reps += 1
        prev = stage
        if stage_log is not None:
            stage_log.append(stage)
    inj = sum(1 for m, _ in msgs if m in MISHAP_EXPLANATIONS)
    logged = logged_faults(msgs)
    green = sum(1 for _, c in msgs if c == GREEN)
    gated = sum(1 for m, _ in msgs if "CAN'T SEE" in m or "VISIBLE" in m or "CAMERA" in m)
    n = max(len(frames), 1)
    return dict(reps=reps, inj=inj / n, logged=logged, green=green / n, gated=gated / n, msgs=msgs)


def logged_faults(msgs):
    """Faults the server would actually write (>= LOG_STREAK identical frames)."""
    out, run, prev = [], 0, None
    for m, _ in msgs:
        run = run + 1 if m == prev else 1
        prev = m
        if m in MISHAP_EXPLANATIONS and run == LOG_STREAK:
            out.append(m)
    return out


def rest_frame(spec, frames):
    stages = []
    replay(spec, frames, stages)
    # The MIDDLE rest-stage frame, not the first: the first is often a
    # one-off tracking glitch, and holding it for 300 frames turns a 1-frame
    # glitch into a fake sustained fault.
    if spec.rep:
        rest = [f for f, s in zip(frames, stages) if s == spec.rep.rest_stage]
        if rest:
            return rest[len(rest) // 2]
    return frames[len(frames) // 2]


def jitter(frames, sd=0.006, seed=3):
    r = random.Random(seed)
    return xform(frames, lambda x, y: (x + r.gauss(0, sd), y + r.gauss(0, sd)))


def phase_mask(spec, frames, phase):
    if phase == "all" or not spec.rep:
        return [True] * len(frames)
    stages = []
    replay(spec, frames, stages)
    want = spec.rep.work_stage if phase == "work" else spec.rep.rest_stage
    return [s == want for s in stages]


def main():
    only = set(a.upper() for a in sys.argv[1:])
    specs = {k: v for k, v in build_specs().items() if v.enabled and (not only or k in only)}
    for sid, spec in specs.items():
        frames = read_frames(os.path.join("golden_dataset", GOLDEN_CSV[sid]))
        base = replay(spec, frames)
        true = TRUE_REPS.get(sid, "?")
        print(f"\n=== {sid} ({spec.name})  frames {len(frames)}  calib {spec.calibration_source}")
        print(f"  golden        reps {base['reps']} (true {true})  injury {base['inj']:.0%}  "
              f"logged {len(base['logged'])}  green {base['green']:.0%}  gated {base['gated']:.0%}")
        rest = rest_frame(spec, frames)
        padded = replay(spec, [copy(rest) for _ in range(20)] + frames + [copy(rest) for _ in range(60)])
        variants = {
            "mirror": mirror(frames),
            "far x0.6": xform(frames, lambda x, y: (0.5 + (x - 0.5) * 0.6, 0.5 + (y - 0.5) * 0.6)),
            "near x1.25": xform(frames, lambda x, y: (0.5 + (x - 0.5) * 1.25, 0.5 + (y - 0.5) * 1.25)),
            "aspect 4:3": xform(frames, lambda x, y: (0.5 + (x - 0.5) * (16 / 9) / (4 / 3), y)),
            "fps_half": frames[::2],
            "fps_double": interp(frames),
            # Both runs padded with rest so half reps at the clip edges count
            # the same in each; compared with the padded single run below.
            "two_sets": [copy(rest) for _ in range(20)] + frames + [copy(rest) for _ in range(60)]
                        + frames + [copy(rest) for _ in range(60)],
            "idle": jitter([copy(rest) for _ in range(300)]),
        }
        for name, data in variants.items():
            r = replay(spec, data)
            exp = {"two_sets": padded["reps"] * 2, "idle": 0}.get(name, base["reps"])
            flag = ""
            if spec.rep and r["reps"] != exp:
                flag = "  <-- REPS"
            if r["inj"] > base["inj"] + 0.05:
                flag += "  <-- FALSE INJURY"
            top = {}
            for m, _ in r["msgs"]:
                if m in MISHAP_EXPLANATIONS:
                    top[m] = top.get(m, 0) + 1
            topm = max(top, key=top.get) if top else ""
            print(f"  {name:<13} reps {r['reps']:>2} (exp {exp})  injury {r['inj']:>4.0%}  "
                  f"logged {len(r['logged']):>2}  gated {r['gated']:>4.0%}  {topm[:38]}{flag}")
        for label, fn, expect, phase in INJECT.get(sid, []):
            mask = phase_mask(spec, frames, phase)
            data = [fn(copy(f), spec) if m else copy(f) for f, m in zip(frames, mask)]
            r = replay(spec, data)
            hit = sum(1 for (m, _), k in zip(r["msgs"], mask) if k and m in expect)
            tot = max(sum(mask), 1)
            other = {}
            for (m, _), k in zip(r["msgs"], mask):
                if k and m not in expect:
                    other[m] = other.get(m, 0) + 1
            shown = max(other, key=other.get) if other else "-"
            logged = any(m in expect for m in r["logged"])
            print(f"  INJECT {label:<26} detected {hit / tot:>4.0%} of {tot:>3} frames  "
                  f"logged {'YES' if logged else 'NO '}  instead: {shown[:40]}")
        if sid in FP_PROBES:
            label, fn = FP_PROBES[sid]
            r = replay(spec, [fn(copy(f), spec) for f in frames])
            top = {}
            for m, _ in r["msgs"]:
                if m in MISHAP_EXPLANATIONS:
                    top[m] = top.get(m, 0) + 1
            print(f"  FP-PROBE {label:<30} injury {r['inj']:>4.0%}  logged {len(r['logged'])}  "
                  f"{(max(top, key=top.get) if top else '')[:40]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

