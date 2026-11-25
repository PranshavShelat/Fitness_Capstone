"""Held-out evaluation: how the engine does on recordings it was NOT calibrated
from.

Calibration uses ONLY golden_dataset/ (exercise_specs.build_specs reads it);
the held-out folder is never read by calibration, and this script refuses to
evaluate golden_dataset/ itself.

Input
  folder/            NEW recordings, CSV, the golden_dataset format: a header row,
                     then 132 columns per frame (33 landmarks x x,y,z,visibility)
  folder/labels.csv  one row per clip (or pass --labels PATH):

    clip,exercise,person,camera,form,true_reps,rep_faults
    squat_p01_side_1.csv,SQUAT,p01,side,correct,5,
    squat_p01_side_2.csv,SQUAT,p01,side,faulty,5,2=KNEES CAVING IN! (PUSH OUT); 4=KNEES CAVING IN! (PUSH OUT)|DANGER: FORWARD LEAN

  exercise   engine id (SQUAT, PUSHUP, ... - see GET /exercises)
  form       correct | faulty
  true_reps  complete rest -> worked -> rest cycles in the clip
  rep_faults per rep (1-based), the injury faults present, using the exact
             message names in injury_knowledge.MISHAP_EXPLANATIONS:
             "<rep>=<fault>|<fault>; <rep>=<fault>". Empty for correct clips.
             Hold exercises (plank, Russian twist) use rep 1 for the whole clip.

Output, per exercise
  false-alarm rate   correct clips: share of frames whose message is a loggable
                     injury fault (the definition used by test_all_exercises.py)
  precision / recall faulty clips, per rep: a predicted (rep, fault) pair is
                     what the server would LOG - the same 5-frame streak and
                     once-per-rep rule as server.py - matched to the labelled
                     (rep, fault) pairs by rep number
  rep-count error    |counted - true| per clip, and its mean per exercise

Run: python tests/eval_heldout.py FOLDER [--labels PATH]
"""
import csv
import os
import sys
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

LABEL_FIELDS = ("clip", "exercise", "person", "camera", "form", "true_reps", "rep_faults")
# Same value as server.FAULT_MIN_STREAK (not imported: server.py pulls in the
# web server, Gemini and PDF stacks). Keep the two in sync.
FAULT_MIN_STREAK = 5


def parse_rep_faults(text, valid):
    """'2=A|B; 4=A' -> {2: {"A", "B"}, 4: {"A"}}. Unknown fault names raise."""
    out = {}
    for part in (text or "").split(";"):
        part = part.strip()
        if not part:
            continue
        rep, _, faults = part.partition("=")
        names = {f.strip() for f in faults.split("|") if f.strip()}
        unknown = names - set(valid)
        if unknown:
            raise ValueError(f"unknown fault label(s) {sorted(unknown)} - use the exact names "
                             "in injury_knowledge.MISHAP_EXPLANATIONS")
        out.setdefault(int(rep), set()).update(names)
    return out


def read_labels(path, valid):
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    missing = set(LABEL_FIELDS) - set(rows[0].keys() if rows else [])
    if missing:
        raise ValueError(f"{path}: missing column(s) {sorted(missing)}")
    labels = []
    for row in rows:
        form = row["form"].strip().lower()
        if form not in ("correct", "faulty"):
            raise ValueError(f"{row['clip']}: form must be 'correct' or 'faulty', got {row['form']!r}")
        labels.append({
            "clip": row["clip"].strip(), "exercise": row["exercise"].strip().upper(),
            "person": row["person"].strip(), "camera": row["camera"].strip(), "form": form,
            "true_reps": int(row["true_reps"]),
            "rep_faults": parse_rep_faults(row.get("rep_faults", ""), valid),
        })
    return labels


def replay_clip(spec, frames, injury, hold):
    """Runs one clip through the engine the way server.py does. Returns
    (reps counted, injury frames, frames, set of logged (rep, fault))."""
    from spec_framework import analyze
    state = spec.initial_state()
    reps = injury_frames = 0
    logged = set()
    candidate, streak, is_logged, logged_rep = None, 0, False, None
    for lms in frames:
        prev = state.get("stage")
        fb, _c, state, _t = analyze(spec, lms, state)
        if spec.rep and prev == spec.rep.work_stage and state.get("stage") == spec.rep.rest_stage:
            reps += 1
        if fb in injury:
            injury_frames += 1
            rep_index = 1 if hold else reps + 1          # the rep in progress (server.py)
            if fb == candidate:
                streak += 1
            else:
                candidate, streak, is_logged, logged_rep = fb, 1, False, None
            if is_logged and rep_index != logged_rep:    # same fault, next rep: log again
                is_logged = False
            if streak >= FAULT_MIN_STREAK and not is_logged:
                logged.add((rep_index, fb))
                is_logged, logged_rep = True, rep_index
        else:
            candidate, streak, is_logged, logged_rep = None, 0, False, None
    return reps, injury_frames, len(frames), logged


def evaluate(folder, labels_path=None, out=print):
    from calibration import GOLDEN_DIR, read_frames
    from exercise_specs import build_specs
    from injury_knowledge import MISHAP_EXPLANATIONS

    folder = os.path.abspath(folder)
    if os.path.samefile(folder, os.path.join(REPO, GOLDEN_DIR)):
        raise SystemExit("refusing to evaluate golden_dataset/: it is the calibration data")
    labels = read_labels(labels_path or os.path.join(folder, "labels.csv"), MISHAP_EXPLANATIONS)

    cwd = os.getcwd()
    os.chdir(REPO)                       # calibration reads golden_dataset/ relative to the repo
    try:
        specs = build_specs()
    finally:
        os.chdir(cwd)

    per_ex = defaultdict(lambda: {"fa_frames": 0, "frames": 0, "tp": 0, "fp": 0, "fn": 0,
                                  "abs_err": [], "clips": 0})
    out(f"{'CLIP':<34}{'EXERCISE':<10}{'PERSON':<8}{'CAMERA':<8}{'FORM':<8}"
        f"{'TRUE':>5}{'COUNTED':>8}{'ERR':>5}{'INJ%':>7}  LOGGED (rep, fault)")
    for lab in labels:
        spec = specs.get(lab["exercise"])
        if spec is None:
            raise ValueError(f"{lab['clip']}: unknown exercise {lab['exercise']}")
        frames = read_frames(os.path.join(folder, lab["clip"]))
        if not frames:
            raise ValueError(f"{lab['clip']}: no frames read (missing file or wrong format)")
        hold = spec.rep is None
        reps, inj, n, logged = replay_clip(spec, frames, MISHAP_EXPLANATIONS, hold)
        e = per_ex[lab["exercise"]]
        e["clips"] += 1
        if not hold:
            e["abs_err"].append(abs(reps - lab["true_reps"]))
        if lab["form"] == "correct":
            e["fa_frames"] += inj
            e["frames"] += n
        else:
            truth = {(r, f) for r, fs in lab["rep_faults"].items() for f in fs}
            e["tp"] += len(logged & truth)
            e["fp"] += len(logged - truth)
            e["fn"] += len(truth - logged)
        err = f"{reps - lab['true_reps']:+d}" if not hold else "-"
        out(f"{lab['clip'][:33]:<34}{lab['exercise']:<10}{lab['person']:<8}{lab['camera']:<8}"
            f"{lab['form']:<8}{lab['true_reps']:>5}{(reps if not hold else '-'):>8}{err:>5}"
            f"{100 * inj / n:>6.1f}%  {sorted(logged) or '-'}")

    out(f"\n{'EXERCISE':<10}{'CLIPS':>6}{'FALSE-ALARM %':>15}{'PRECISION':>11}{'RECALL':>8}"
        f"{'MEAN |REP ERR|':>16}")
    summary = {}
    for ex, e in per_ex.items():
        fa = 100 * e["fa_frames"] / e["frames"] if e["frames"] else None
        pred, true = e["tp"] + e["fp"], e["tp"] + e["fn"]
        prec = e["tp"] / pred if pred else None
        rec = e["tp"] / true if true else None
        mae = sum(e["abs_err"]) / len(e["abs_err"]) if e["abs_err"] else None
        summary[ex] = {"false_alarm_pct": fa, "precision": prec, "recall": rec, "rep_mae": mae,
                       "clips": e["clips"], "tp": e["tp"], "fp": e["fp"], "fn": e["fn"]}
        fmt = lambda v, s: "-" if v is None else s.format(v)  # noqa: E731
        out(f"{ex:<10}{e['clips']:>6}{fmt(fa, '{:.1f}'):>15}{fmt(prec, '{:.2f}'):>11}"
            f"{fmt(rec, '{:.2f}'):>8}{fmt(mae, '{:.2f}'):>16}")
    out("\nprecision/recall: '-' = no faulty clips, or no predicted/labelled faults to divide by.")
    return summary


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return 2
    labels = sys.argv[sys.argv.index("--labels") + 1] if "--labels" in sys.argv else None
    if labels and labels in args:
        args.remove(labels)
    evaluate(args[0], labels)
    return 0


if __name__ == "__main__":
    sys.exit(main())
