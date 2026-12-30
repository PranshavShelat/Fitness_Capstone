"""Processing cost of the server-side analysis, per frame.

Replays every frame of all 22 golden recordings (3,761 frames) through
engine.analyze_frame and VoiceCoach.observe - exactly what server.py does per
WebSocket frame, minus JSON parsing and the network - and reports mean, p95 and
p99 in milliseconds. One untimed warm-up pass runs first; then PASSES timed
passes, reported both for the first timed pass alone and pooled.

Run: python tests/bench_processing.py
"""
import os
import platform
import subprocess
import sys
import time

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

from calibration import read_frames                                   # noqa: E402
from engine import HOLD_MODES, REP_TRANSITIONS, SPECS, analyze_frame, new_state  # noqa: E402
from exercise_specs import GOLDEN_CSV                                 # noqa: E402
from voice_coach import VoiceCoach                                    # noqa: E402

PASSES = 5


def machine():
    cpu = platform.processor() or platform.machine()
    try:
        cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                             capture_output=True, text=True, check=True).stdout.strip() or cpu
    except (OSError, subprocess.CalledProcessError):
        pass
    return f"{cpu}, {platform.system()} {platform.release()}, Python {platform.python_version()}"


def one_pass(recordings):
    engine_ms, coach_ms = [], []
    for mode, frames in recordings.items():
        state, coach = new_state(mode), VoiceCoach()
        for lms in frames:
            prev = state.get("stage") if state else None
            t0 = time.perf_counter_ns()
            fb, clr, state, _tel = analyze_frame(mode, lms, state)
            t1 = time.perf_counter_ns()
            done = mode in REP_TRANSITIONS and prev == REP_TRANSITIONS[mode][0] \
                and state.get("stage") == REP_TRANSITIONS[mode][1]
            t2 = time.perf_counter_ns()
            coach.observe(fb, clr, done, is_hold=mode in HOLD_MODES, landmarks=lms,
                          mode=mode, side=(state or {}).get("side"))
            t3 = time.perf_counter_ns()
            engine_ms.append((t1 - t0) / 1e6)
            coach_ms.append((t3 - t2) / 1e6)
    return np.array(engine_ms), np.array(coach_ms)


def stats(a):
    return f"mean {a.mean():.4f}  p95 {np.percentile(a, 95):.4f}  p99 {np.percentile(a, 99):.4f} ms"


def main():
    recordings = {m: read_frames(os.path.join("golden_dataset", GOLDEN_CSV[m])) for m in SPECS}
    n = sum(len(f) for f in recordings.values())
    print(f"{len(recordings)} exercises, {n} frames per pass; machine: {machine()}")
    one_pass(recordings)                                  # warm-up, untimed
    runs = [one_pass(recordings) for _ in range(PASSES)]
    e1, c1 = runs[0]
    print(f"first timed pass ({n} frames):")
    print(f"  engine      {stats(e1)}")
    print(f"  voice coach {stats(c1)}")
    e = np.concatenate([r[0] for r in runs])
    c = np.concatenate([r[1] for r in runs])
    print(f"pooled over {PASSES} passes ({len(e)} frame timings):")
    print(f"  engine      {stats(e)}")
    print(f"  voice coach {stats(c)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
