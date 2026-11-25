"""Injury rules must be evaluated before coaching cues, in every spec.

The engine stops at the FIRST matching rule. An injury rule listed below a
coaching cue whose condition is true on the same frame is never reached on that
frame - e.g. the squat's DANGER: FORWARD LEAN used to sit below GO LOWER, so a
dangerous lean on the way down was reported as "go lower".

Checks, for every non-legacy spec (all 22):
  1. every injury rule (injury_knowledge.MISHAP_EXPLANATIONS) comes before every
     non-injury rule, apart from the leading state messages in
     exercise_specs.STATE_MESSAGES;
  2. the default message (reached when no rule matches) is not an injury fault,
     so no injury check hides at the end of the ladder.
And that the legacy (parity) build still keeps the original order.

Run: python tests/test_rule_order.py
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

from exercise_specs import STATE_MESSAGES, build_specs, is_injury  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{'  -> ' + str(detail) if not ok else ''}")
    if not ok:
        FAILS.append(name)


def order_problems(spec):
    """Injury rules that come after a non-state, non-injury rule."""
    bad, cues_seen = [], []
    for rule in spec.rules:
        if is_injury(rule.message):
            if cues_seen:
                bad.append((rule.message, list(cues_seen)))
        elif rule.message not in STATE_MESSAGES or cues_seen:
            cues_seen.append(rule.message)
    return bad


def main():
    specs = build_specs()
    print(f"Rule order in the {len(specs)} non-legacy specs")
    for sid, spec in specs.items():
        check(f"{sid}: every injury rule before every coaching cue",
              not order_problems(spec), order_problems(spec))
        check(f"{sid}: default message is not an injury fault",
              not is_injury(spec.default[0]), spec.default[0])

    print("\nLegacy build keeps the original order")
    legacy = build_specs(side="r", calib_side="r", gates=False, validate=False, original_order=True)
    check("legacy squat still lists GO LOWER above DANGER: FORWARD LEAN",
          [r.message for r in legacy["SQUAT"].rules].index("GO LOWER")
          < [r.message for r in legacy["SQUAT"].rules].index("DANGER: FORWARD LEAN"))
    check("legacy dip still reaches its injury fault as the default",
          legacy["DIP"].default[0] == "TOO DEEP (SHOULDER RISK)")

    print(f"\n{len(FAILS)} check(s) failed" if FAILS else "\nAll rule-order checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
