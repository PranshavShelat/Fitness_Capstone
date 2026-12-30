# Tests and evaluation

| Script | What it checks |
|---|---|
| `test_parity.py` | Legacy build reproduces the original hand-written analyzers frame for frame |
| `test_rule_order.py` | In every spec, injury rules are evaluated before coaching cues |
| `test_cue_direction.py` | Mid-rep cues point the way the athlete still has to move |
| `test_exercise_audit.py` | Every exercise under mirrored, nearer/farther, 4:3 and different-fps input, plus injected faults (simulated; prints a report) |
| `synthetic_deadlift.py`, `synthetic_rows.py` | Deadlift and T-bar row on synthetic side-on reps, since their recordings do not show the movement |
| `test_all_exercises.py --all` | Each exercise on its own correct-form recording: reps, injury-fault frames |
| `test_robustness.py` | Phantom reps and injury-fault rates under simulated webcam problems |
| `test_voice_coach.py` | Voice-coach rules, pacing, noise, and replay of the recordings |
| `calibration_table.py` | Threshold provenance (side, visibility, range of motion, label) |
| `rep_traces.py --plot` | Ground-truth rep counting from raw rep-angle traces |
| `bench_processing.py` | Per-frame processing cost over all 3,761 golden frames |
| `eval_heldout.py FOLDER` | Held-out evaluation on new recordings (below) |

Run each from the repo root with the project's virtualenv, e.g.
`venv/bin/python tests/test_parity.py`.

## Held-out evaluation

`eval_heldout.py` measures the engine on recordings it was not calibrated
from. Calibration always comes from `golden_dataset/` only.

### Recording clips

```
venv/bin/python record_clip.py --exercise SQUAT --person p01 --camera side --form correct
```

- Click the preview window, press `r` to start and stop recording, `q` to finish.
- The terminal then asks for the number of complete reps and, for
  `--form faulty`, which injury faults each rep showed (picked from that
  exercise's own injury rules).
- The clip goes to `heldout/<exercise>_<person>_<camera>_<form>_<n>.csv` and a
  row is appended to `heldout/labels.csv`.

Guidelines for useful clips:

- Record several people (`--person p01`, `p02`, ...: anonymous IDs only) and
  several camera positions (`--camera side`, `front`, `45deg`).
- Start and end each clip at the rest position, so every rep is complete.
- For correct clips, do the movement as the form guide describes.
- For faulty clips, perform the fault deliberately on some reps and clean form
  on others, and label each rep honestly; a rep with no fault gets no label.
- Keep each clip to one exercise. Never save held-out clips in `golden_dataset/`.

### Labels file

`labels.csv` (written by the recorder, or by hand):

```
clip,exercise,person,camera,form,true_reps,rep_faults
squat_p01_side_correct_1.csv,SQUAT,p01,side,correct,5,
squat_p01_side_faulty_1.csv,SQUAT,p01,side,faulty,5,2=KNEES CAVING IN! (PUSH OUT); 4=DANGER: FORWARD LEAN
```

`rep_faults` is `<rep>=<fault>|<fault>; <rep>=<fault>` with the exact fault
names from `injury_knowledge.MISHAP_EXPLANATIONS`. Hold exercises use rep 1.

### Running

```
venv/bin/python tests/eval_heldout.py heldout
```

Per exercise it reports the false-alarm rate on correct clips (share of frames
with a loggable injury fault), per-rep fault precision and recall on faulty
clips (a prediction is what the server would log: same 5-frame streak and
once-per-rep rule, matched to the labels by rep number), and the rep-count
error, both per clip and as a mean absolute error.
