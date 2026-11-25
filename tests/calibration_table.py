"""Threshold provenance for all 22 exercises.

For every calibrated target: the side it was derived from, the mean visibility
of its joints on the left and on the right, the range of motion on the side
used, its label (golden / clamped / fallback) and the final value. The three
acceptance checks in calibration.calibrate_angle (>= 20 clean frames, enough
range of motion, mean visibility >= 0.40) are all computed on the side used.

Run: python tests/calibration_table.py
"""
import os
import sys
from collections import Counter

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

from exercise_specs import build_specs  # noqa: E402


def rom(c):
    """Degrees for joint angles; metric units (e.g. torso lengths) otherwise."""
    return f"{c.observed_range:>6.2f}" if c.side == "both" else f"{c.observed_range:>6.0f}"


def target_text(c):
    joints = "hand spread (wrists, shoulders, hips)" if c.side == "both" else "-".join(c.joints)
    text = f"{c.mode} {joints} = {c.value:.2f}" if c.side == "both" else f"{c.mode} {joints} = {c.value:.1f}"
    if c.source == "clamped" and c.derived is not None:
        text += f" (derived {c.derived:.1f})"
    return text


def main():
    specs = build_specs()
    labels = Counter()
    print(f"{'EXERCISE':<22}{'SIDE':>5}{'VIS L':>7}{'VIS R':>7}{'ROM':>6}  {'LABEL':<9}TARGETS")
    print("-" * 120)
    for sid, spec in specs.items():
        cals = spec.calibrations
        labels[spec.calibration_source] += 1
        first = cals[0]
        same = all((c.side, c.joints) == (first.side, first.joints) for c in cals)
        targets = "; ".join(target_text(c) for c in (cals if same else cals[:1]))
        if spec.calibration_notes:
            targets += f"  [{spec.calibration_notes}]"
        print(f"{spec.name:<22}{first.side:>5}{first.vis_l:>7.2f}{first.vis_r:>7.2f}"
              f"{rom(first)}  {spec.calibration_source:<9}{targets}")
        if not same:
            for c in cals[1:]:
                print(f"{'':<22}{c.side:>5}{c.vis_l:>7.2f}{c.vis_r:>7.2f}{rom(c)}  "
                      f"{c.source:<9}{target_text(c)}")
        # The acceptance checks must hold on the side used for anything labelled golden.
        for c in cals:
            if c.source == "golden":
                assert c.visibility >= 0.40, f"{sid}: golden target with visibility {c.visibility:.2f}"
                if c.side in ("l", "r"):          # two-sided metrics ("both") use all joints
                    assert c.visibility == (c.vis_l if c.side == "l" else c.vis_r), sid
    print(f"\nSpecs by label: golden {labels['golden']}, clamped {labels['clamped']}, "
          f"fallback {labels['fallback']}" + (f", mixed {labels['mixed']}" if labels["mixed"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
