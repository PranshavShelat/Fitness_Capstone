"""Mid-rep cues must point the way the athlete is actually going.

Every rep has two mid-range cues: one for the way INTO the worked position
("GO LOWER", "CURL HIGHER") and one for the way back ("STAND UP", "LOWER
SLOWLY"). Which applies depends on whether the worked position has been
reached yet, i.e. on the rep stage. Seven exercises had the two the wrong way
round - squatting down said "STAND UP", standing back up said "GO LOWER".

This replays every reference recording (and synthetic T-bar rows / deadlifts)
and checks the approach cue only ever appears in the REST stage (worked
position not yet reached) and the return cue only in the WORK stage.
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
os.chdir(REPO)

from calibration import read_frames                  # noqa: E402
from exercise_specs import GOLDEN_CSV, build_specs   # noqa: E402
from spec_framework import analyze                   # noqa: E402

# exercise -> (approach cue, return cue)
CUES = {
    "SQUAT": ("GO LOWER", "STAND UP"),
    "PUSHUP": ("GO LOWER", "PUSH BACK UP"),
    "BICEP": ("CURL HIGHER", "LOWER WEIGHT SLOWLY"),
    "HAMMER": ("CURL HIGHER", "LOWER DOWN"),
    "LATERAL": ("RAISE ARMS HIGHER", "LOWER ARMS"),
    "BENCH": ("LOWER TO CHEST", "PRESS UP"),
    "INCLINE": ("LOWER TO CHEST", "PRESS UP"),
    "DECLINE": ("LOWER TO CHEST", "PRESS UP"),
    "FLY": ("SQUEEZE CHEST TOGETHER", "OPEN SLOWLY, CONTROL THE STRETCH"),
    "DEADLIFT": ("HINGE LOWER TO THE BAR", "DRIVE HIPS THROUGH"),
    "RDL": ("PUSH HIPS BACK FURTHER", "SQUEEZE GLUTES, STAND UP"),
    "PULLDOWN": ("PULL TO YOUR CHEST", "CONTROL THE RETURN"),
    "TBAR": ("ROW HIGHER, ELBOWS BACK", "LOWER UNDER CONTROL"),
    "PULLUP": ("PULL HIGHER", "LOWER SLOWLY"),
}


def synthetic(sid):
    if sid == "TBAR":
        from synthetic_rows import rows
        return rows()
    if sid == "DEADLIFT":
        from synthetic_deadlift import deadlifts
        return deadlifts()
    return None


def main():
    specs = build_specs()
    fails = 0
    for sid, (toward, back) in CUES.items():
        spec = specs[sid]
        frames = synthetic(sid) or read_frames(os.path.join("golden_dataset", GOLDEN_CSV[sid]))
        state = spec.initial_state()
        wrong = {toward: 0, back: 0}
        seen = {toward: 0, back: 0}
        for f in frames:
            fb, _c, state, _t = analyze(spec, f, state)
            if fb in seen:
                seen[fb] += 1
                stage = state.get("stage")
                if (fb == toward and stage != spec.rep.rest_stage) or \
                        (fb == back and stage != spec.rep.work_stage):
                    wrong[fb] += 1
        ok = not any(wrong.values())
        fails += not ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {sid:<9} '{toward}' {seen[toward]} frames ({wrong[toward]} wrong)"
              f" | '{back}' {seen[back]} frames ({wrong[back]} wrong)")
    print("All mid-rep cues point the right way" if not fails else f"{fails} exercise(s) with backwards cues")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
