"""Derives each exercise's angle thresholds from its golden_dataset recording -
and, critically, decides whether that recording is good enough to derive them
from at all.

The original config.py trusted every CSV unconditionally: it averaged the
extreme angles of the recording and used that as the target. That is sound when
the recording actually contains a rep filmed from an angle where the rep is
visible. Measured across all 22 recordings, several do not:

  * Deadlift.csv     - hip angle varies by only 24 degrees over the whole clip and
                       the elbows read 176-180 throughout. Filmed front-on, where
                       a hip hinge is close to invisible in 2D.
  * T bar row.csv    - elbow angle varies by 15 degrees across the entire recording;
                       the pull simply is not in the data.
  * Benchpress.csv   - RIGHT elbow mean visibility 0.13 (the torso hides the far
                       arm); the near, left elbow is at 0.80.
  * Tricep pushdowns - RIGHT elbow 0.11, wrist 0.19; left elbow 0.89.

The visibility check is applied to the side a target is actually derived from
(the more visible side of the recording), and both sides' visibility is kept in
the Calibration record so the choice is inspectable.

Averaging the extremes of those still returns a number. It is just not a number
that means anything, and a form checker built on it gives confident wrong
feedback - which is worse for a user than giving none. So every derived value
passes two checks (did the joint actually MOVE, and was it actually VISIBLE)
before it is trusted; anything that fails falls back to a documented
population range and is labelled as such, so the provenance of every threshold
in the app is inspectable rather than implied.
"""
import csv
import os
from dataclasses import dataclass

import numpy as np

from pose_math import Landmarks, calculate_angle

GOLDEN_DIR = "golden_dataset"

# A joint has to sweep at least this many degrees across the recording for the
# recording to be treated as containing a real repetition of that movement.
MIN_ANGLE_RANGE = 25.0
# ...and MediaPipe has to have actually seen the joints, not interpolated them.
MIN_LANDMARK_VISIBILITY = 0.40


class CsvLandmark:
    """Duck-types a MediaPipe landmark so recorded CSV rows can be fed through
    exactly the same analyzer code as a live webcam frame."""
    __slots__ = ("x", "y", "z", "visibility")

    def __init__(self, x, y, z, v):
        self.x, self.y, self.z, self.visibility = x, y, z, v


def read_frames(csv_path):
    """Returns a list of 33-landmark frames from a golden_dataset CSV."""
    frames = []
    if not os.path.exists(csv_path):
        return frames
    with open(csv_path, "r") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            try:
                vals = [float(v) for v in row]
            except ValueError:
                continue
            if len(vals) < 132:
                continue
            frames.append([
                CsvLandmark(vals[i * 4], vals[i * 4 + 1], vals[i * 4 + 2], vals[i * 4 + 3])
                for i in range(33)
            ])
    return frames


def dominant_side(frames, names):
    """Which side of the body this recording actually shows, by mean visibility."""
    if not frames:
        return "r"
    r = np.mean([Landmarks(f, "r").mean_visibility(names) for f in frames])
    l = np.mean([Landmarks(f, "l").mean_visibility(names) for f in frames])
    return "r" if r >= l else "l"


@dataclass
class Calibration:
    """One threshold plus the evidence behind it."""
    value: float
    source: str            # "golden", "clamped" or "fallback"
    reason: str
    observed_range: float = 0.0   # range of motion on the side used
    visibility: float = 0.0       # mean visibility of the joints on the side used
    frames: int = 0
    side: str = ""                # side the target was derived from ("l" / "r")
    vis_l: float = 0.0            # mean visibility of the same joints, left side
    vis_r: float = 0.0            # ...and right side
    joints: tuple = ()
    mode: str = ""
    derived: float = None         # value before clamping (None if not derived)

    def __float__(self):
        return float(self.value)


def angle_series(frames, a, b, c, side, valid=(20.0, 180.0)):
    out = []
    for f in frames:
        L = Landmarks(f, side)
        ang = calculate_angle(L.p(a), L.p(b), L.p(c))
        if valid[0] < ang < valid[1]:   # drop hard-pinned readings, which are tracking glitches
            out.append(ang)
    return out


def calibrate_angle(csv_name, a, b, c, mode, fallback, side=None,
                    min_range=MIN_ANGLE_RANGE, min_visibility=MIN_LANDMARK_VISIBILITY,
                    valid=(20.0, 180.0), plausible=None):
    """Derive a target joint angle from a golden recording, or fall back.

    mode:
      "flexion"   - the tightest angle reached (bottom of a squat, top of a curl)
      "extension" - the widest angle reached (lockout of a press)
      "static"    - the mean held angle (a plank, a V-hold)

    For flexion/extension the target is the mean of the frames within 10 degrees
    of the extreme rather than the single extreme frame, so one glitched frame
    cannot define the target.

    A percentile estimator (5th/95th) was considered and not adopted: the
    athlete spends few frames at the endpoint, so a percentile under-reports
    the range a good rep reaches. The near-extreme mean has the opposite
    weakness: when only one frame lies within 10 degrees of the extreme, that
    frame IS the target. On Leg extension.csv the 157-degree top is a single
    glitch frame (its neighbours read 103 and 116), so that spec overrides it
    with its documented 160-degree fallback; the hip-thrust bottom (32.7
    degrees) also rests on a single frame.

    `plausible` is an optional (lo, hi) anatomical window. A derived value
    outside it is clamped and labelled, which catches the case where the
    recording is visible and does move but the camera's viewpoint distorts the
    2D projection of the angle - most visibly on the bench-press family, where a
    side-on camera foreshortens the upper arm and makes the bottom of a rep read
    far more acute than the joint actually is.
    """
    path = os.path.join(GOLDEN_DIR, csv_name) if csv_name else None
    frames = read_frames(path) if path else []
    if not frames:
        return Calibration(fallback, "fallback", f"no usable recording at {csv_name}",
                           joints=(a, b, c), mode=mode)

    # side=None means "read whichever side of the body the camera actually saw".
    # The original config.py hardcoded the RIGHT side for every extraction, which
    # is measurably the wrong half of several recordings - Squats.csv's right leg
    # sits at 0.36 mean visibility, so the shipped squat depth threshold was
    # derived from a leg MediaPipe was mostly guessing at.
    # All three checks below (clean frames, range of motion, visibility) are
    # computed on this side - the side the target is derived from.
    vis_by_side = {s: float(np.mean([Landmarks(f, s).mean_visibility([a, b, c]) for f in frames]))
                   for s in ("l", "r")}
    side = side or dominant_side(frames, [a, b, c])
    vis = vis_by_side[side]
    angles = angle_series(frames, a, b, c, side, valid)
    evidence = dict(frames=len(frames), side=side, vis_l=vis_by_side["l"], vis_r=vis_by_side["r"],
                    joints=(a, b, c), mode=mode)

    if len(angles) < 20:
        return Calibration(fallback, "fallback", f"too few clean frames ({len(angles)} < 20)",
                           0.0, vis, **evidence)

    observed_range = float(max(angles) - min(angles))

    if vis < min_visibility:
        return Calibration(
            fallback, "fallback",
            f"joints not visible in recording (mean visibility {vis:.2f} < {min_visibility:.2f})",
            observed_range, vis, **evidence,
        )
    if mode != "static" and observed_range < min_range:
        return Calibration(
            fallback, "fallback",
            f"joint barely moves in recording (range {observed_range:.0f} deg < {min_range:.0f} deg)",
            observed_range, vis, **evidence,
        )

    if mode == "flexion":
        lo = min(angles)
        value = float(np.mean([x for x in angles if x < lo + 10]))
    elif mode == "extension":
        hi = max(angles)
        value = float(np.mean([x for x in angles if x > hi - 10]))
    else:
        value = float(np.mean(angles))

    if plausible:
        lo_p, hi_p = plausible
        if not (lo_p <= value <= hi_p):
            clamped = min(max(value, lo_p), hi_p)
            return Calibration(
                clamped, "clamped",
                f"derived {value:.0f} deg is outside the plausible {lo_p:.0f}-{hi_p:.0f} deg "
                f"window (likely camera-angle foreshortening); clamped to {clamped:.0f}",
                observed_range, vis, derived=value, **evidence,
            )

    return Calibration(value, "golden", "derived from recording", observed_range, vis,
                       derived=value, **evidence)


def calibrate_metric(csv_name, fn, mode, fallback, joints, min_range, scale=None, scale_tol=0.20,
                     min_visibility=MIN_LANDMARK_VISIBILITY, tol_frac=0.10, plausible=None):
    """calibrate_angle for a metric that is not a joint angle (e.g. a distance
    ratio), with the same three acceptance checks and the same labels.

    fn(L) -> float over a frame's Landmarks. joints are EXPLICITLY sided
    landmark names ("l_wrist", "r_wrist", ...) whose mean visibility must reach
    min_visibility. scale(L) -> float is the length the metric is normalised
    by; frames whose scale is more than scale_tol away from the recording's
    median are tracking glitches and are dropped before anything is measured
    (the role the 20-180 deg window plays for angles).
    Flexion/extension use the mean of the values within tol_frac of the
    observed range from the extreme - the ratio equivalent of "within 10 deg".
    """
    frames = read_frames(os.path.join(GOLDEN_DIR, csv_name)) if csv_name else []
    evidence = dict(frames=len(frames), side="both", joints=tuple(joints), mode=mode)
    if not frames:
        return Calibration(fallback, "fallback", f"no usable recording at {csv_name}", **evidence)
    L = [Landmarks(f, "r") for f in frames]
    vis = float(np.mean([l.mean_visibility(list(joints)) for l in L]))
    evidence.update(vis_l=float(np.mean([l.mean_visibility([j for j in joints if j.startswith("l_")])
                                         for l in L])),
                    vis_r=float(np.mean([l.mean_visibility([j for j in joints if j.startswith("r_")])
                                         for l in L])))
    if scale is not None:
        med = float(np.median([scale(l) for l in L]))
        L = [l for l in L if abs(scale(l) - med) <= scale_tol * med]
    values = [fn(l) for l in L]
    if len(values) < 20:
        return Calibration(fallback, "fallback", f"too few clean frames ({len(values)} < 20)",
                           0.0, vis, **evidence)
    observed_range = float(max(values) - min(values))
    if vis < min_visibility:
        return Calibration(fallback, "fallback",
                           f"joints not visible in recording (mean visibility {vis:.2f} < "
                           f"{min_visibility:.2f})", observed_range, vis, **evidence)
    if mode != "static" and observed_range < min_range:
        return Calibration(fallback, "fallback",
                           f"metric barely moves in recording (range {observed_range:.2f} < "
                           f"{min_range:.2f})", observed_range, vis, **evidence)
    tol = tol_frac * observed_range
    if mode == "flexion":
        value = float(np.mean([v for v in values if v < min(values) + tol]))
    elif mode == "extension":
        value = float(np.mean([v for v in values if v > max(values) - tol]))
    else:
        value = float(np.mean(values))
    if plausible and not (plausible[0] <= value <= plausible[1]):
        clamped = min(max(value, plausible[0]), plausible[1])
        return Calibration(clamped, "clamped",
                           f"derived {value:.2f} is outside the plausible {plausible[0]:.2f}-"
                           f"{plausible[1]:.2f} window; clamped to {clamped:.2f}",
                           observed_range, vis, derived=value, **evidence)
    return Calibration(value, "golden", "derived from recording", observed_range, vis,
                       derived=value, **evidence)


def measure_visibility(csv_name, names):
    """Mean visibility of a set of landmarks across a recording - used to set a
    realistic per-exercise visibility gate rather than one global guess."""
    frames = read_frames(os.path.join(GOLDEN_DIR, csv_name)) if csv_name else []
    if not frames:
        return 0.0
    side = dominant_side(frames, names)
    return float(np.mean([Landmarks(f, side).mean_visibility(names) for f in frames]))


def build_phase_reference(csv_name, phase, value, bin_size=15, min_samples=2, names=()):
    """Builds a phase-indexed (lo, hi, mean, stdev) table of what `value` looks
    like at each point in a correct rep, where `phase` locates you within the rep.

    This generalises the shoulder-press elbow-rise reference. Most "is this joint
    in the right place" questions have a different correct answer at the bottom
    of a rep than at the top, so a single flat threshold either fires constantly
    at one end of the range or never fires at all - which is exactly how the
    earlier flat elbow-depth check failed.

    phase and value are (L -> float) callables over a frame's Landmarks.

    names: the UNSIDED landmarks phase/value read (e.g. "elbow"). They are
    resolved against the recording's more visible side, the same side the
    engine reads live. Callers that only use explicitly sided names ("r_elbow",
    "l_elbow") pass nothing. (Previously this always called
    dominant_side(frames, []), which scores both sides 1.0 and so always chose
    the RIGHT side - for Benchpress.csv the far arm, elbow visibility 0.13.)
    """
    frames = read_frames(os.path.join(GOLDEN_DIR, csv_name)) if csv_name else []
    if not frames:
        return []
    side = dominant_side(frames, list(names)) if names else "r"
    phases, values = [], []
    for f in frames:
        L = Landmarks(f, side)
        p = phase(L)
        if not (0 < p < 180):
            continue
        phases.append(p)
        values.append(value(L))

    table = []
    for lo in range(0, 180, bin_size):
        hi = lo + bin_size
        vals = [values[i] for i in range(len(phases)) if lo <= phases[i] < hi]
        if len(vals) >= min_samples:
            table.append((lo, hi, float(np.mean(vals)), float(np.std(vals))))
    return table


def calibration_report(specs):
    """Human-readable provenance table for every threshold in the app."""
    lines = []
    for spec in specs:
        lines.append(f"{spec.id:<12} {spec.name:<22} {spec.calibration_source:<9} {spec.calibration_notes}")
    return "\n".join(lines)
