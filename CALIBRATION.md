# Threshold Provenance & Validation

Every angle threshold in the form engine is derived from a golden recording,
clamped to an anatomically plausible window, or replaced by a documented
fallback. The acceptance checks (at least 20 clean frames, enough range of
motion, mean joint visibility >= 0.40) are computed on the side of the body the
target is derived from - the more visible side of the recording.

Regenerate the numbers with `tests/calibration_table.py` (provenance),
`tests/test_all_exercises.py --all` (behaviour on correct form) and
`tests/test_robustness.py` (ground truth). Injury-fault % = share of frames whose
message is a loggable injury fault (`injury_knowledge.MISHAP_EXPLANATIONS`).

| Exercise | Side | Threshold source | Reps counted | Ground truth | Injury-fault frames | Notes |
|---|---|---|---|---|---|---|
| Squats | left | `golden` | 2 | 2 | 0.0% | depth target 90 deg (derived 31.4, capped) |
| Planks | right | `mixed` | hold | - | 0.0% | hip line uses a documented straight-body standard (the reference is piked about 35 deg); knee derived from the recording |
| Tricep Dips | right | `golden` | 3 | 3 | 0.0% | |
| Pushups | left | `golden` | 9 | 9 | 0.0% | hip sag is signed (a pike no longer reads as a sag) |
| Pullups | left | `golden` | 1 | 1 | 0.0% | |
| Russian Twists | right | `golden` | 6 | 6 | 0.0% | reps counted on signed shoulder width, thresholds adapt to the user's own swing |
| Bicep Curls | right | `golden` | 3 | 3 | 0.0% | |
| Hammer Curls | left | `golden` | 3 | 3 | 0.7% | |
| Lateral Raises | right | `golden` | 4 | 4 | 0.0% | target capped at 85 deg |
| Shoulder Press | left | `golden` | 5 | 5 | 0.0% | flare reference stdev floored at 0.02; flare not judged side-on |
| Bench Press | left | `clamped` | 2 | 2 | 0.0% | derived depth 25.7 deg clamped to 45 |
| Incline Bench Press | right | `clamped` | 2 | - | 0.0% | derived depth 31.3 deg clamped to 45 |
| Decline Bench Press | right | `clamped` | 2 | 2 | 0.0% | derived depth 24.5 deg clamped to 45 |
| Chest Fly Machine | both | `golden` | 1 | 1 | 0.0% | reps counted on hand spread, 0.10-0.82 torso lengths |
| Deadlift | right | `fallback` | 1 | - | 0.0% | hip moves only 24 deg in the recording (filmed front-on); reps counted on torso incline, which works from any view |
| Romanian Deadlift | right | `golden` | 1 | 1 | 0.0% | hinge to 76 deg |
| Hip Thrust | right | `golden` | 2 | 2 | 0.0% | lockout 175 deg; reps counted on how far the hips hang below the shoulder-knee line, range learned per user |
| Lat Pulldown | right | `clamped` | 1 | 1 | 0.0% | derived 28.8 deg clamped to 30 |
| T-Bar Row | left | `fallback` | 0 | - | 0.0% | elbow moves only 38 deg in the recording |
| Leg Extension | left | `mixed` | 4 | 4 | 0.0% | reps counted on ankle height below the knee (see 13); knee targets (top: documented 160 deg) kept for coaching text |
| Leg Raises | left | `golden` | 4 | 4 | 0.0% | raise to 47 deg |
| Tricep Pushdown | left | `golden` | 1 | 1 | 0.0% | extend to 167.5 deg |

Specs by label: golden 14, clamped 4, fallback 2, mixed 2. Ground truth: 18 exercises,
all counted exactly. Incline bench has no ground truth (ambiguous cycle count
in its rep-angle trace); the T-bar row recording does not show the movement, and
the deadlift one is filmed front-on.

## What the labels mean

- **`golden`** - derived from that exercise's own recording, which passed all three
  checks on the side used.
- **`clamped`** - derived successfully but outside an anatomically plausible window,
  so pulled back to its edge. Almost always camera foreshortening, most visibly on
  the bench-press family.
- **`fallback`** - the recording cannot support a threshold, so a documented range
  of motion is used.
- **`mixed`** - some thresholds come from the recording and some from a documented
  standard.

## Bugs this validation surfaced

1. The original engine read only the RIGHT side of the body (Squats.csv right leg:
   0.36 mean visibility, left 0.80).
2. A direction-agnostic lean check reported hinged-forward RDL frames as leaning back.
3. Injury rules listed below coaching cues could be hidden by them (squat
   DANGER: FORWARD LEAN below GO LOWER); every spec now evaluates injury rules first.
4. Phase-indexed references were always built from the right side; the flat-bench
   flare reference came from the far arm (elbow visibility 0.13).
5. Decline bench UNEVEN PRESS gated on the MEAN visibility of both arms, so a guessed
   far elbow (0.18) was carried by the others: 35.4% -> 2.4% of correct-form frames. Requiring 10
   consecutive uneven frames removed the rest (0.0%).
6. A visibility near-tie counted as a vote to switch sides, forcing the plank onto its
   mis-tracked far side: 10.4% -> 0.0%.
7. The chest fly counted reps on the hip-shoulder-elbow angle, which does not show a
   fly from the recording's viewpoint; it now uses hand spread (0 -> 1 rep).
8. Mid-rep cues pointed the wrong way in seven specs (e.g. "GO LOWER" while standing
   up); `tests/test_cue_direction.py` now checks the direction.
9. The Russian-twist lean messages were swapped, and twists were not counted.
10. The deadlift lockout-lean check could never fire; it now uses a signed lean, judged
    only side-on (`tests/synthetic_deadlift.py`).
11. The leg-extension "snap into lockout" fault flagged a fully straight knee, which is
    correct form; it was removed.
12. The leg-extension top target (157 deg) came from one glitch frame (neighbours 103 and
    116 deg). It now uses the documented 160 deg fallback; recalculating without the frame
    gives about 130 deg, which would praise reps that stop well short of straight. The
    hip-thrust bottom (32.7 deg) also rests on a single frame.
13. Replaying 83 real videos (22 reference clips plus 61 held-out clips, through the live
    server) showed that a joint angle measured in 2D depends on where the camera
    stands. From the usual 45-degree view the extended leg-extension shin points at the
    camera and the knee angle collapses to ~30 deg at full extension, so every such
    clip counted 0 reps. Hip thrusts, curls, presses and dips filmed from other angles
    moved through ranges the single-recording thresholds never reached. Rep counting
    now uses view-independent signals where they exist (ankle height, hip drop, torso
    incline) and `AdaptiveRange`, which learns each user's own range of motion once
    they have moved through enough of it. Checks whose measurement is meaningless from
    the current view (RDL depth from behind, dip depth or flare from the front, bench
    flare from the foot end) now stay silent instead of firing. Held-out result: 21 of
    22 exercises count within tolerance with a false-alarm rate of at most 0.3 logged
    faults per rep; hammer curls still warn "TUCK ELBOWS IN" on a front-view clip
    whose bulky weights hold the arms 30-50 deg out.

## Design decisions

- **Squat depth** is a technique cue ("TOO DEEP - COME UP A LITTLE"), not a logged
  injury: the lower-back rounding the old "TOO DEEP (SPINE RISK)" claimed cannot be
  seen by one 2D camera. It fired on 41.1% of the correct-form reference.
- **Hip thrust** does not check lockout hyperextension: the shoulder-hip-knee angle
  saturates at 180 deg.
- **Leg raises** cue the brace rather than logging a lumbar injury.
