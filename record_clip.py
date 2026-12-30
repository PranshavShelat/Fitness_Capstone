"""Records and labels a held-out clip for ANY exercise, for tests/eval_heldout.py.

    python record_clip.py --exercise SQUAT --person p01 --camera side --form faulty \
                          [--out heldout]

Saves <out>/<exercise>_<person>_<camera>_<form>_<n>.csv in the golden_dataset
format (header + 33 landmarks x x,y,z,visibility per frame) and appends one row
to <out>/labels.csv. After recording it asks, in the terminal, for the number
of complete reps and (for a faulty clip) which injury faults each rep showed,
picked from that exercise's own injury rules.

Controls (click the preview window first so it receives key presses):
    r        start / stop recording
    q / ESC  finish: save the clip and enter its labels

See tests/README.md, "Held-out evaluation", for how to record useful clips.
"""
import argparse
import csv
import os
import sys

LABEL_FIELDS = ("clip", "exercise", "person", "camera", "form", "true_reps", "rep_faults")
HEADER = [f"{k}{i}" for i in range(1, 34) for k in ("x", "y", "z", "v")]


def write_clip(path, rows):
    """rows: list of 132-value lists (one per frame)."""
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)


def append_label(labels_path, row):
    new = not os.path.exists(labels_path)
    with open(labels_path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LABEL_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in LABEL_FIELDS})


def format_rep_faults(rep_faults):
    """{2: ["A", "B"], 4: ["A"]} -> '2=A|B; 4=A'"""
    return "; ".join(f"{rep}={'|'.join(faults)}" for rep, faults in sorted(rep_faults.items()) if faults)


def injury_faults_for(exercise):
    """The injury messages this exercise's rules can produce."""
    from engine import ALL_SPECS
    from injury_knowledge import MISHAP_EXPLANATIONS
    spec = ALL_SPECS[exercise]
    msgs = [r.message for r in spec.rules] + [spec.default[0]]
    return [m for m in dict.fromkeys(msgs) if m in MISHAP_EXPLANATIONS]


def ask_labels(exercise, form, hold, ask=input):
    true_reps = 1 if hold else int(ask("How many COMPLETE reps (rest -> worked -> rest)? "))
    rep_faults = {}
    if form == "faulty":
        faults = injury_faults_for(exercise)
        print("Injury faults for this exercise:")
        for i, f in enumerate(faults, 1):
            print(f"  {i}. {f}")
        for rep in range(1, true_reps + 1):
            prompt = ("Whole hold" if hold else f"Rep {rep}") + ": fault numbers, comma-separated (blank = none) "
            picks = [p.strip() for p in ask(prompt).split(",") if p.strip()]
            chosen = [faults[int(p) - 1] for p in picks]
            if chosen:
                rep_faults[rep] = chosen
    return true_reps, format_rep_faults(rep_faults)


def record(width=1280, height=720):
    """Webcam capture; returns a list of 132-value frame rows."""
    import cv2
    import mediapipe as mp
    rows, recording = [], False
    cap = cv2.VideoCapture(0)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    with mp.solutions.pose.Pose(min_detection_confidence=0.5, min_tracking_confidence=0.5) as pose:
        while cap.isOpened():
            ok, frame = cap.read()
            if not ok:
                break
            res = pose.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            if res.pose_landmarks:
                mp.solutions.drawing_utils.draw_landmarks(frame, res.pose_landmarks,
                                                          mp.solutions.pose.POSE_CONNECTIONS)
                if recording:
                    rows.append([v for lm in res.pose_landmarks.landmark
                                 for v in (lm.x, lm.y, lm.z, lm.visibility)])
            status = f"RECORDING  {len(rows)} frames" if recording else f"paused  {len(rows)} frames"
            cv2.putText(frame, f"{status}   r = start/stop   q = finish", (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255) if recording else (200, 200, 200), 2)
            cv2.imshow("Held-out clip recorder", frame)
            key = cv2.waitKey(1) & 0xFF
            if key == ord("r"):
                recording = not recording
            elif key in (ord("q"), 27):
                break
    cap.release()
    cv2.destroyAllWindows()
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exercise", required=True, help="engine id, e.g. SQUAT")
    ap.add_argument("--person", required=True, help="anonymous person id, e.g. p01")
    ap.add_argument("--camera", required=True, help="camera position, e.g. side, front, 45deg")
    ap.add_argument("--form", required=True, choices=("correct", "faulty"))
    ap.add_argument("--out", default="heldout")
    a = ap.parse_args()
    exercise = a.exercise.upper()
    from engine import ALL_SPECS
    if exercise not in ALL_SPECS:
        sys.exit(f"unknown exercise {exercise}; choose from {', '.join(ALL_SPECS)}")
    if os.path.abspath(a.out) == os.path.abspath("golden_dataset"):
        sys.exit("held-out clips must not go into golden_dataset/ (that is the calibration data)")
    os.makedirs(a.out, exist_ok=True)

    rows = record()
    if not rows:
        sys.exit("nothing recorded")
    n = 1
    while os.path.exists(os.path.join(a.out, f"{exercise.lower()}_{a.person}_{a.camera}_{a.form}_{n}.csv")):
        n += 1
    clip = f"{exercise.lower()}_{a.person}_{a.camera}_{a.form}_{n}.csv"
    write_clip(os.path.join(a.out, clip), rows)
    print(f"saved {clip} ({len(rows)} frames)")
    true_reps, rep_faults = ask_labels(exercise, a.form, ALL_SPECS[exercise].rep is None)
    append_label(os.path.join(a.out, "labels.csv"), {
        "clip": clip, "exercise": exercise, "person": a.person, "camera": a.camera,
        "form": a.form, "true_reps": true_reps, "rep_faults": rep_faults})
    print(f"labelled in {os.path.join(a.out, 'labels.csv')}")


if __name__ == "__main__":
    main()
