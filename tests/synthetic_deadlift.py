"""Synthetic conventional deadlifts for testing the DEADLIFT spec, whose own
reference clip (Deadlift.csv) is filmed front-on and shows no hinge.

Built from two real side-view frames of Squats.csv - standing, and a knee bend
of ~120 deg - so the skeleton is real MediaPipe output. The legs are blended
between the two; the upper body is blended too, re-attached at the hips and
tipped forward into a deadlift hinge. Faults are injected on top:
  back_lean  deg the torso leans BACK past vertical at lockout
  hips_first the knees straighten during the first part of the pull while the
             torso stays down (hips shooting up - the back does the lift)
"""
import math
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

from calibration import CsvLandmark, read_frames        # noqa: E402
from pose_math import Landmarks, calculate_angle, facing  # noqa: E402

UPPER = list(range(0, 23))
_CACHE = {}


def _blend(a, b, t):
    return [CsvLandmark(p.x + t * (q.x - p.x), p.y + t * (q.y - p.y), p.z, min(p.visibility, q.visibility))
            for p, q in zip(a, b)]


def _rot(p, c, deg):
    t = math.radians(deg)
    dx, dy = p.x - c[0], p.y - c[1]
    p.x, p.y = c[0] + dx * math.cos(t) - dy * math.sin(t), c[1] + dx * math.sin(t) + dy * math.cos(t)


def _hipmid(f):
    return ((f[23].x + f[24].x) / 2, (f[23].y + f[24].y) / 2)


def _ends():
    if not _CACHE:
        frames = read_frames(os.path.join(REPO, "golden_dataset", "Squats.csv"))

        def knee(f):
            return calculate_angle([f[23].x, f[23].y], [f[25].x, f[25].y], [f[27].x, f[27].y])
        # Only frames where the near leg is really seen and inside the picture.
        frames = [f for f in frames
                  if all(f[i].visibility > 0.5 and f[i].y < 0.97 for i in (23, 25, 27, 29, 31))]
        stand = max(frames, key=knee)
        bottom = min(frames, key=lambda f: abs(knee(f) - 120))
        _CACHE["ends"] = (stand, bottom, facing(Landmarks(stand, "l")))
    return _CACHE["ends"]


def pose(leg_t, torso_t, fwd=45.0, back_lean=0.0):
    """leg_t / torso_t: 0 standing .. 1 bottom. fwd: extra forward hinge at the
    bottom (deg). back_lean: deg leaned back past vertical (applied as given)."""
    stand, bottom, face = _ends()
    legs = _blend(stand, bottom, leg_t)
    upper = _blend(stand, bottom, torso_t)
    hx, hy = _hipmid(legs)
    ux, uy = _hipmid(upper)
    out = [CsvLandmark(p.x, p.y, p.z, p.visibility) for p in legs]
    for i in UPPER:
        out[i] = CsvLandmark(upper[i].x - ux + hx, upper[i].y - uy + hy, upper[i].z, upper[i].visibility)
    # Image y points down, so a positive rotation turns a point clockwise on
    # screen: for an athlete facing +x that tips the shoulders forward.
    tilt = face * (fwd * torso_t - back_lean)
    for i in UPPER:
        _rot(out[i], (hx, hy), tilt)
    return out


def deadlifts(n=5, frames_per_rep=50, back_lean=0.0, hips_first=False):
    out = [pose(0, 0) for _ in range(20)]
    for _ in range(n):
        for k in range(frames_per_rep):
            ph = k / frames_per_rep
            down = math.sin(math.pi * ph)                     # 0 -> 1 -> 0
            leg_t = torso_t = down
            if hips_first and ph > 0.5:
                # Pulling up: the knees lock out early while the torso stays down.
                leg_t = max(0.0, down - 0.8 * (1 - down))
                leg_t = min(leg_t, down) * 0.25
            lean = back_lean * max(0.0, 1 - down * 4) if back_lean else 0.0
            out.append(pose(leg_t, torso_t, back_lean=lean))
        out += [pose(0, 0, back_lean=back_lean) for _ in range(15)]
    out += [pose(0, 0) for _ in range(20)]
    return out


def main():
    from collections import Counter
    from exercise_specs import build_specs
    from test_exercise_audit import mirror, replay
    spec = build_specs()["DEADLIFT"]
    lean, high = "STAND TALL - DON'T LEAN AT LOCKOUT", "HIPS TOO HIGH (BACK IS DOING THE LIFT)"
    cases = [
        ("5 clean deadlifts", deadlifts(), lambda r, c: r["reps"] == 5 and c[lean] == 0 and c[high] == 0),
        ("mirrored (faces other way)", mirror(deadlifts()),
         lambda r, c: r["reps"] == 5 and c[lean] == 0 and c[high] == 0),
        ("15 fps", deadlifts()[::2], lambda r, c: r["reps"] == 5),
        ("lean back 25 deg at lockout", deadlifts(back_lean=25), lambda r, c: c[lean] >= 25 and lean in r["logged"]),
        ("lean back 25, mirrored", mirror(deadlifts(back_lean=25)), lambda r, c: lean in r["logged"]),
        ("normal 5 deg finish", deadlifts(back_lean=5), lambda r, c: c[lean] == 0),
        ("hips shoot up first", deadlifts(hips_first=True), lambda r, c: c[high] >= 10),
        ("standing still", [pose(0, 0) for _ in range(200)], lambda r, c: r["reps"] == 0 and not r["logged"]),
    ]
    fails = 0
    for name, data, ok in cases:
        r = replay(spec, data)
        c = Counter(m for m, _ in r["msgs"])
        good = ok(r, c)
        fails += not good
        print(f"  [{'PASS' if good else 'FAIL'}] {name:<28} reps {r['reps']}  lean-back {c[lean]:>3}  "
              f"hips-high {c[high]:>3}  top {c.most_common(2)}")
    return 1 if fails else 0


if __name__ == "__main__":
    os.chdir(REPO)
    sys.exit(main())
