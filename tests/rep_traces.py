"""Ground-truth rep counting that does NOT use the engine's thresholds or its
rep counter.

For each exercise, the raw rep signal of its golden recording (the joint angle
the movement is about, read on the recording's more visible side; hand spread
for the chest fly) is

  (a) plotted to reports/rep_traces/<exercise>.png with no engine thresholds
      drawn, for counting complete rest -> worked -> rest cycles by eye; and
  (b) counted by a peak/valley detector: scipy.signal.find_peaks on a 5-frame
      moving average, keeping only worked-position extremes with a
      prominence of at least 50% of the trace's range. Prominence needs the
      trace to rise (or fall) back by that much on BOTH sides, so a partial
      rep at the start or end of a clip is not counted.

The detector is also run on the 13 exercises that already have hand counts
(tests/test_robustness.TRUE_REPS) as a check on the detector itself.

Run: python tests/rep_traces.py [--plot]
"""
import os
import sys

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
os.chdir(REPO)

from calibration import dominant_side, read_frames               # noqa: E402
from exercise_specs import GOLDEN_CSV                             # noqa: E402
from pose_math import Landmarks, calculate_angle, hand_spread_value  # noqa: E402

ARM, LEG, HINGE = ("shoulder", "elbow", "wrist"), ("hip", "knee", "ankle"), ("shoulder", "hip", "knee")

# exercise -> (signal joints or "spread", which extreme is the WORKED position)
SIGNALS = {
    "SQUAT": (LEG, "low"), "DIP": (ARM, "low"), "PUSHUP": (ARM, "low"), "PULLUP": (ARM, "low"),
    "BICEP": (ARM, "low"), "HAMMER": (ARM, "low"), "LATERAL": (("hip", "shoulder", "elbow"), "high"),
    "PRESS": ("press", "low"), "RDL": (HINGE, "low"), "HIPTHRUST": (HINGE, "high"),
    "PULLDOWN": (ARM, "low"), "LEGEXT": (LEG, "high"), "LEGRAISE": (HINGE, "low"),
    "BENCH": (ARM, "low"), "INCLINE": (ARM, "low"), "DECLINE": (ARM, "low"),
    "FLY": ("spread", "low"), "PUSHDOWN": (ARM, "high"), "TWIST": ("turn", "low"),
}
NEW = ("BENCH", "INCLINE", "DECLINE", "FLY", "PUSHDOWN")
SMOOTH = 5
PROMINENCE = 0.50


def trace(sid):
    frames = read_frames(os.path.join("golden_dataset", GOLDEN_CSV[sid]))
    joints, worked = SIGNALS[sid]
    if joints == "spread":
        return np.array([hand_spread_value(Landmarks(f, "r")) for f in frames]), worked, "hand spread"
    if joints == "turn":     # signed shoulder width in torso lengths (see the TWIST spec)
        from pose_math import torso_length
        vals = [(Landmarks(f, "r").x("l_shoulder") - Landmarks(f, "r").x("r_shoulder"))
                / torso_length(Landmarks(f, "r")) for f in frames]
        return np.array(vals), worked, "signed shoulder width"
    if joints == "press":   # the press is two-armed: mean of both elbows (as the engine reads it)
        vals = [(calculate_angle(Landmarks(f, "r").p("r_shoulder"), Landmarks(f, "r").p("r_elbow"),
                                 Landmarks(f, "r").p("r_wrist"))
                 + calculate_angle(Landmarks(f, "r").p("l_shoulder"), Landmarks(f, "r").p("l_elbow"),
                                   Landmarks(f, "r").p("l_wrist"))) / 2 for f in frames]
        return np.array(vals), worked, "mean elbow angle"
    side = dominant_side(frames, list(joints))
    vals = [calculate_angle(*(Landmarks(f, side).p(j) for j in joints)) for f in frames]
    return np.array(vals), worked, f"{'-'.join(joints)} angle ({side})"


def detector_count(x, worked):
    from scipy.signal import find_peaks
    k = np.ones(SMOOTH) / SMOOTH
    pad = np.pad(x, SMOOTH // 2, mode="edge")
    smooth = np.convolve(pad, k, mode="valid")
    signal = -smooth if worked == "low" else smooth
    peaks, props = find_peaks(signal, prominence=PROMINENCE * (smooth.max() - smooth.min()))
    return len(peaks), peaks


def plot(sid, x, label):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    os.makedirs(os.path.join("reports", "rep_traces"), exist_ok=True)
    fig, ax = plt.subplots(figsize=(10, 3.2), dpi=110)
    ax.plot(np.arange(len(x)), x, lw=1.4, color="#3b5bdb")
    ax.set_xlabel("frame")
    ax.set_ylabel(label)
    ax.set_title(f"{sid} - raw rep signal, {GOLDEN_CSV[sid]} (no engine thresholds)")
    ax.set_xticks(np.arange(0, len(x) + 1, 10))
    ax.grid(alpha=0.3)
    fig.tight_layout()
    path = os.path.join("reports", "rep_traces", f"{sid.lower()}.png")
    fig.savefig(path)
    plt.close(fig)
    return path


def main():
    from test_robustness import TRUE_REPS
    print("Detector check on exercises with existing hand counts:")
    agree = 0
    for sid in TRUE_REPS:
        x, worked, _ = trace(sid)
        n, _ = detector_count(x, worked)
        agree += n == TRUE_REPS[sid]
        print(f"  {sid:<10} hand {TRUE_REPS[sid]}  detector {n}  {'agree' if n == TRUE_REPS[sid] else 'DIFFER'}")
    print(f"  {agree}/{len(TRUE_REPS)} agree\n")

    print("New exercises:")
    for sid in NEW:
        x, worked, label = trace(sid)
        n, peaks = detector_count(x, worked)
        path = plot(sid, x, label) if "--plot" in sys.argv else "-"
        print(f"  {sid:<10} frames {len(x):>3}  range {x.min():.2f}-{x.max():.2f}  "
              f"detector {n} (worked extremes at frames {list(peaks)})  plot {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
