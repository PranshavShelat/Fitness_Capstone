"""Synthetic T-bar rows for testing the TBAR spec, whose own reference clip
(T bar row.csv) contains no pull. Built from a real hinged frame of
Romanian deadlifts.csv: the torso/legs are real MediaPipe output, only the arms
are animated (forearm rotated about the elbow, upper arm about the shoulder).
"""
import math
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

from calibration import CsvLandmark, read_frames   # noqa: E402
from pose_math import calculate_angle, segment_lean  # noqa: E402

UPPER = list(range(0, 23))
ARM = {"l": (11, 13, [15, 17, 19, 21]), "r": (12, 14, [16, 18, 20, 22])}


def _copy(f):
    return [CsvLandmark(p.x, p.y, p.z, p.visibility) for p in f]


def _rot(p, c, deg):
    t = math.radians(deg)
    dx, dy = p.x - c[0], p.y - c[1]
    p.x, p.y = c[0] + dx * math.cos(t) - dy * math.sin(t), c[1] + dx * math.sin(t) + dy * math.cos(t)


def _mid(f, a, b):
    return ((f[a].x + f[b].x) / 2, (f[a].y + f[b].y) / 2)


def torso_lean(f):
    return segment_lean(_mid(f, 23, 24), _mid(f, 11, 12))


def hinged_frame(target=45):
    """The RDL frame whose torso lean is closest to `target` deg, arms hanging."""
    frames = read_frames(os.path.join(REPO, "golden_dataset", "Romanian deadlifts.csv"))
    return min(frames, key=lambda f: abs(torso_lean(f) - target))


def set_torso(f, lean):
    """Rotates the whole upper body about the hips to the given lean."""
    g = _copy(f)
    for sgn in (1, -1):
        h = _copy(f)
        for i in UPPER:
            _rot(h[i], _mid(f, 23, 24), sgn * (lean - torso_lean(f)))
        if abs(torso_lean(h) - lean) < 1:
            return h
    return g


def set_elbow(f, elbow):
    """Bends both arms so shoulder-elbow-wrist reads `elbow` deg."""
    g = _copy(f)
    for s, (sh, el, fore) in ARM.items():
        for _ in range(200):
            cur = calculate_angle([g[sh].x, g[sh].y], [g[el].x, g[el].y], [g[fore[0]].x, g[fore[0]].y])
            if abs(cur - elbow) < 1.5:
                break
            for sgn in (1, -1):
                h = _copy(g)
                for i in fore:
                    _rot(h[i], (h[el].x, h[el].y), sgn * 1.0)
                new = calculate_angle([h[sh].x, h[sh].y], [h[el].x, h[el].y], [h[fore[0]].x, h[fore[0]].y])
                if abs(new - elbow) < abs(cur - elbow):
                    g = h
                    break
            else:
                break
    return g


def rows(n=5, base_lean=45, rise=0.0, frames_per_rep=40, pull_to=75):
    """n rows. `rise` = deg the torso comes up at the top of each pull (a cheat)."""
    base = set_elbow(hinged_frame(base_lean), 170)
    out = [_copy(base) for _ in range(20)]
    for _ in range(n):
        for k in range(frames_per_rep):
            ph = math.sin(math.pi * k / frames_per_rep)      # 0 -> 1 -> 0
            f = set_torso(base, base_lean - rise * ph)
            out.append(set_elbow(f, 170 - (170 - pull_to) * ph))
    out += [_copy(base) for _ in range(20)]
    return out


def stand_up(frames, hold=150):
    """After the set: torso returns to upright and stays there."""
    last = frames[-1]
    return frames + [set_torso(last, 45 - 40 * min(1, k / 20)) for k in range(hold)]


def main():
    """Checks the TBAR spec on synthetic rows: counts, catches a torso-rise
    cheat, stays quiet when the athlete stands up after the set, and coaches
    a short pull with 'row higher'."""
    from collections import Counter
    from exercise_specs import build_specs
    from test_exercise_audit import replay
    spec = build_specs()["TBAR"]
    rise = "TORSO RISING - HOLD YOUR HINGE"
    cases = [
        ("5 clean rows", rows(), lambda r, c: r["reps"] == 5 and c[rise] == 0),
        ("torso rises 20 deg", rows(rise=20), lambda r, c: c[rise] >= 25),
        ("clean set, then stand up", stand_up(rows()), lambda r, c: r["reps"] == 5 and c[rise] == 0),
        ("short pulls (to 110 deg)", rows(pull_to=110),
         lambda r, c: r["reps"] == 0 and c["ROW HIGHER, ELBOWS BACK"] > c["LOWER UNDER CONTROL"]),
        ("15 fps", rows()[::2], lambda r, c: r["reps"] == 5),
    ]
    fails = 0
    for name, data, ok in cases:
        r = replay(spec, data)
        c = Counter(m for m, _ in r["msgs"])
        good = ok(r, c)
        fails += not good
        print(f"  [{'PASS' if good else 'FAIL'}] {name:<26} reps {r['reps']}  rising {c[rise]:>3}  "
              f"top {c.most_common(2)}")
    return 1 if fails else 0


if __name__ == "__main__":
    os.chdir(REPO)
    sys.exit(main())
