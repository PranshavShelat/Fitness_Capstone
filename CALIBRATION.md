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
14. A further 46 raw clips (curls, lateral raises, presses, squats; legacy Pose and
    Tasks "full" landmarks) and 12 more squat clips, judged by eye, showed six
    view- and setup-dependent faults:
    - Lateral raise: arms resting a little out from the thighs never read under the
      30-deg rest line, so the set counted 0 (now 40). "STRAIGHTEN ARMS" was red on
      correct soft-elbow raises from 45 deg (bend reads 135-139 deg there): it now
      needs < 130 deg and is judged only with the arm raised past 45 deg.
    - Curls: "TUCK ELBOWS IN" compared flare with a fixed 25 deg, but a wide grip
      reads 22-27 deg with the arms hanging, so it was red for whole sets. It now
      judges the rise above the lifter's own resting flare (> 20 deg), only once the
      elbow is under 120 deg. This also fixed the hammer-curl alarms in item 13
      (held-out HAMMER now passes with both landmark models). Trade-off: a flare
      that is constant at rest, too, is no longer flagged (the audit's +30 deg
      constant injection: BICEP 82% -> 38% of frames, still logged; HAMMER no
      longer detected).
    - Press: "UNEVEN PRESS" fired at the bottom of 45-deg machine presses, where the
      far arm is invented. It now uses hand height (> 0.6 upper-arm lengths) in the
      top half only (elbow > 100 deg). Fidgeting during machine setup taught the
      adaptive counter a 79-103 deg range and counted 6 phantom reps; a counted rep
      must now reach 120 deg (`AdaptiveRange.rest_limit`).
    - Squat: the knee angle at full depth reads 88-117 deg from 45 deg, so most
      such reps were not counted. Depth now also counts when the hips drop to 0.25
      standing thigh lengths above the knees (a height ratio, so the same from any
      side). Full-depth reps bottomed at 0.25 or lower (0.23 or lower where tracking
      held) and half squats at 0.27 or higher on every clip, so the margin is thin. No clip counted worse; full-depth counts went
      from 21/24 to 23/24 (legacy) and 21/24 to 22/24 (Tasks) clips within tolerance.
      A descent that stands back up without depth now shows and logs "HALF REP - GO
      DEEPER" instead of passing silently. It caught 15 of 16 visible half squats with
      each model. It made one false call (Tasks only), on a clip whose tracking broke
      during a deep rep that was not counted either. A clip edited with zoom cuts got
      1-2 calls that could not be judged by eye.
15. Front-view curls and squats: a limb pointing at the camera made the 2D joint
    angle jump in one frame. The forearm of a front-view curl shrinks to a few
    pixels as it swings toward the lens and its picture direction flips, so the
    elbow read 171 -> 175 -> 6 deg in two frames (btc_bc38); a front-view squat's
    knee read 164 -> 33 deg, and 0-7 deg at the bottom, where the hips sit
    behind and below the knees (crawl_sq3). Every rep then rose or fell in one
    frame (0.03 s between the 15 % and 85 % levels), which reads as "too quick"
    and as an instant stage change. The curl elbow and the squat knee now use
    `spec_framework.robust_angle`: each segment's projected length is compared
    with its learned (recent longest) length, and while one is much shorter the
    angle is estimated as if the other segment stayed in the picture plane
    (cos angle = cos 2D angle x length ratio), which passes smoothly through
    90 deg. The same rep now takes 0.1-0.4 s on those clips, and the squat
    bottom reads 48-67 deg instead of 0-7. One-frame jumps over 100 deg fell from
    36 to 2 (curls) and 24 to 5 (squats) across the replayed clips; counts
    improved on 4 clips and got worse on none. MediaPipe's z was not usable for
    this: on btc_bc38 it puts the hanging forearm 50 deg toward the camera.
    Limits: the estimate only engages below 0.5 of the learned length (a
    segment turning within a 16:9 picture can shrink to 0.56 without leaving
    the plane), and lengths are compared relative to the joint's longer segment
    so a zoom cut is not taken for foreshortening. It is not used for presses,
    bench presses, push-ups or pulldowns: their thresholds were tuned on the 2D
    angle from views where a segment is foreshortened much of the time, and with
    it they counted fewer reps and the press flagged its own reference clip.
    The squat half-rep cue also stays silent when a hidden joint paused tracking
    mid-descent (squat__video19: plates hid the knees for 2 s of a rep).
16. The live app run (11 demo clips) showed three engine cues on clean reps,
    checked by eye on contact sheets of every frame that fired:
    - Press, side view (shoulder_press__video18): "UNEVEN PRESS" and the HUD's
      "Press both arms evenly: gap 112%" in red. The far arm is hidden behind the
      head, but MediaPipe still reports it at 0.8-0.95 visibility, and the
      smoothed shoulder width wanders from 0.13 to 0.27 torso lengths, so the
      single side-on line at 0.25 let it through for a few frames at a time. A
      new `both_arms` metric (`_press_both_arms`) now gates both two-arm checks.
      It has hysteresis: once the width drops under 0.25 it must climb past 0.30
      before both arms count again, and every set starts side-on. It also needs
      both elbows and wrists at 0.5 visibility or more. While it is 0,
      `wrist_asym` is None, so the HUD's "both arms move together" check reads
      "needs front view" instead of an invented gap. On video18 it is 0 for the
      whole clip. The visibility test also dropped the one UNEVEN PRESS logged on
      shoulder_press__shoulder_press_2 (legacy model). By eye, that lifter's right
      arm leaves the top of the frame (visibility 0.34-0.50) while the other arm
      locks out.
    - Press "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)" ("Elbows in, press
      straight up"): it fired on btc_sp1, btc_sp6, crawl_sp0, crawl_sp8 and
      crawl_sp9. P had flagged the first four and left them unjudged. By eye,
      every case is a false alarm: normal elbow positions for a dumbbell, Smith-bar
      or machine press, or locked-out arms (btc_sp1). There was no true case in
      the 15 press clips (30 runs with the two landmark models). The cause was scale: elbow height above the
      shoulders was compared with the golden recording's table in IMAGE
      heights. A lifter about half the golden size in the frame (crawl_sp9)
      read "elbows too high" at the bottom, and one close to the camera
      (btc_sp1) read it at lockout. Elbow height and the table are now in
      torso lengths. The 0.02 stdev floor became 0.10 torso lengths, because
      clean reps from the front and at 45 deg sat up to 0.12 above the golden
      mean (sustained): grip width and the 2D elbow angle the table is indexed
      by change with the equipment, not the form. The check now judges only the
      bottom half of the press (elbow under 90 deg), because front-on lockouts
      read 0.2 higher than the oblique golden view. It also needs `both_arms`.
      Firing now takes elbows 0.3 torso lengths higher than the golden press at
      the same bend, about 4 stdevs for a goal-post (elbows at shoulder height,
      bend 15-30 deg). Worst clean frame: 2.9 stdevs (crawl_sp8, a machine whose
      lever hides the far arm), so the margin there is thin. Flare + uneven frames
      across the 46 J clips: 148 -> 10 (legacy), 166 -> 8 (Tasks); all of the
      rest are UNEVEN on 45-deg machine presses (crawl_sp0, crawl_sp8), none
      logged. The audit's "one arm lags 70 deg" injection went from 0% detected
      (hidden by the flare cue) to 18%, logged. Its far x0.6 / near x1.25 false
      injuries are gone.
    - Squat "TOO DEEP - COME UP A LITTLE" showed on every full-depth rep of all
      four clean squat clips. A deep squat with a neutral spine is not a fault,
      and no knee angle separates one from a pelvic tuck. Clean full-depth reps
      bottom out at 21-29 deg (Perfect_form__Squats, btc_sq6, btc_sq13,
      btc_sq16) and 48-65 deg (crawl_sq2, crawl_sq3) against BUF_MIN 70, and a
      camera cannot see the lower back round. The rule is gone from the default
      build; the legacy build keeps "TOO DEEP (SPINE RISK)". Losing position at
      the bottom shows as forward lean, which FIX FORWARD LEAN and DANGER:
      FORWARD LEAN still judge. The squat reference now shows PERFECT SQUAT! on
      54% of its frames (was 13%), and the voice coach no longer says "too
      deep" on it.
    Counts and logged faults did not get worse on any of the 6 result sets
    (83 vidtest clips x 2 models, 46 raw clips x 2, 27 squat clips x 2): no
    rep count changed. vidtest verdicts are unchanged (legacy 22/22; Tasks 20/22,
    DECLINE and FLY as before).

## Design decisions

- **Squat depth** is not judged past the target: the lower-back rounding the old
  "TOO DEEP (SPINE RISK)" claimed cannot be seen by one 2D camera, and it fired on
  41.1% of the correct-form reference. The technique cue that replaced it ("TOO DEEP -
  COME UP A LITTLE") fired on every clean full-depth rep, so it was removed too
  (item 16); only the legacy build keeps the original rule.
- **Hip thrust** does not check lockout hyperextension: the shoulder-hip-knee angle
  saturates at 180 deg.
- **Leg raises** cue the brace rather than logging a lumbar injury.

## Hip thrust on 16 real clips (round 3)

12 raw clips (bench and floor, barbell and machine; side, 45-degree and
foot-end views) plus the 4 vidtest clips, legacy Pose and Tasks "full", reps and
form judged by eye on contact sheets. No clip showed a clear feet-placement
fault. Counts within tolerance on usable clip x model pairs: 27/30 -> 29/30.
- "MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)" was orange on 4-87% of frames of
  8 clips (legacy; 7 with Tasks), none with a visible feet fault. The 2D knee
  angle only shows the shin side-on: from the foot end or 45 degrees a correct
  lockout read 140-175 deg; with the ankles off the
  frame (visibility 0.28) or the legs behind a plate (0.55) MediaPipe drew a
  straight leg; and sitting upright to set up read the hip angle past WORK_THR.
  It is now judged only at the top of a rep (counter stage UP), side-on (hip
  width under 0.35 torso lengths: 0.09-0.34 on side clips, 0.38-0.64 on angled
  ones) and with knee and ankle at 0.7 visibility or more. The hip width is an
  EMA (0.8) started from the first frame's own value, not from 0 as
  pose_math.smoothed() starts, which read every clip side-on for its first ~10
  frames. Clips over 3%: 8 -> 0
  (legacy), 7 -> 1 (Tasks: a floor bridge with the heels at the glutes, knee
  48 deg, arguably a true cue). Ankles moved out on a side-on clip until the knee
  read 132-140 deg still fire it on 80-93% of top frames, as before.
- "FULL LOCKOUT - SQUEEZE" (green) needs stage UP too, so it no longer praises
  a set-up sit or the bottom of a foot-end rep.
- Sitting down and lying back onto the bench read hip_drop 0.6-1.0 and counted
  2-3 phantom reps (crawl_1: 7 for 5; video7 Tasks 3 for 2). The counter's signal
  (hip_drop_rep) now squashes everything above 0.6 torso lengths to a quarter:
  crawl_1 5/4 (legacy/Tasks), video7 2. A hard cap lost a real rep whose top read
  0.33 behind a plate. The audit's two_sets flag (5 for 6) is gone (4 for 4).
- Not fixed: a floor bridge with the hips hidden by the plate counts 3 of 5
  (legacy); a half-height rep (crawl_5, top 0.46) is not counted and not called
  out. The 6 regression sets changed only on hip thrust clips.

## Lat pulldown on 16 real clips (round 3)

12 raw clips (wide bar, close-grip handle and machine; side, 45-degree, front
and back views) plus the 4 vidtest clips, legacy Pose and Tasks "full", with reps
and form judged by eye on contact sheets. Counts within tolerance: 13/16 -> 15/16
(legacy), 14/16 -> 15/16 (Tasks).
- The rep counter used only the 2D elbow angle (pulled under WORK_THR 71 deg). A
  wide-grip pull to the chin filmed from behind read 90-105 deg at the bottom
  (crawl_pd13), so a set of 7 counted 0 and "PULL TO YOUR CHEST" stayed on for
  the whole clip. A rep now also counts as pulled when the hands come down to
  within HAND_PULLED (0.15) torso lengths above the shoulders with the elbow
  bent under REST_THR (`hand_height`, a 2D height, which does not change with
  the camera's yaw). Clean pulls bottomed at -0.3 to 0.05 on every clip and topped
  at 0.5-1.0. Hands lower than HAND_LAP (-0.6) are resting in the lap, not pulling.
  "Arms up" also needs the hands above the shoulders: an elbow glitch at a camera
  cut (20 -> 160 deg with the bar still at the chest) had counted extra reps on
  the reference clip (3 / 2 for 1, now 1 / 1). The pull and return cues use the
  same pulled test. crawl_pd13: 0 -> 7 on both models. The parity build keeps
  the elbow angle alone.
- Not fixed: lat_pulldown_1 (handheld phone, camera leaves the lifter for 3 s)
  counts 8 / 9 for 5 (was 12 / 10). Its "STOP LEANING BACK" is red on 70% of
  frames; the lifter does rock back about 30-40 deg, so it was left as is.
  lat_pulldown_2 (from behind at 45 deg) logs it once at the bottom of a rep,
  where the torso reads 32-34 deg against LEAN_MAX 32. That call is borderline.
  From the front or back the lean cannot be seen and reads near 0.
- The 6 regression sets changed only on lat pulldown clips. The standalone tests
  are unchanged (only the known TBAR issue).

## Deadlift on 15 real clips (round 3)

12 raw clips (conventional and sumo; side, 45-degree, front and rear views; one
edited "fix your deadlift" clip that demonstrates four faults) plus the 3 vidtest
clips, legacy Pose and Tasks "full", with reps and form judged by eye on contact
sheets. Counts are unchanged (13/15 within tolerance on both models).
- "HIPS TOO HIGH (BACK IS DOING THE LIFT)" was red on 549 frames (legacy) and
  320 (Tasks) of clean clips, on 7 and 6 of them for 3% of frames or more. By
  eye none was a hips-first pull. It fired while lowering with the hips back
  and the knees straight, which is the right way to lower the bar. It fired on
  correct first pulls, where the knees open 30-50 deg while the torso angle holds.
  It also fired on front-on setups, where a bent knee reads 155-160 deg. It is
  now judged only on the way up (hip angle 10 deg or more above the rep's
  bottom), side-on (shoulders overlap, as in `signed_back_lean`), and once the
  knees are nearly straight (over 155 deg) while the torso is still 45 deg or
  more forward (`incline`). The synthetic hips-first pull still fires on 50
  frames. Clean-clip red frames: 549 -> 2 (legacy), 320 -> 0 (Tasks). The only
  remaining calls are on the demo clip's stiff-legged "rounding" and "bar too
  far" reps (1-6 frames).
- "STAND TALL - DON'T LEAN AT LOCKOUT" was logged 3 times (legacy) on a clean
  side-on lockout (deadlift__deadlift_1). Standing tall reads up to 17 deg of
  back lean there, because the shoulder landmark sits behind the hip landmark.
  The demo's real lean-back read only 15-20 deg with the knees at 151-155 deg,
  so the lean alone cannot separate the two. What does separate them is the hips
  pushed through: hip offset in front of the ankle-shoulder line (`hip_thrust`,
  side-on, feet together) reads 0.24-0.29 torso lengths on the demo and 0.03-0.16
  on every clean lockout. The rule is now knee > 150 and (back lean > 20 or
  hip_thrust > 0.2). The false log is gone, and the demo is logged with both
  models (before: Tasks only). The audit's front-on "+30 deg lean" injection
  stays undetected, as before (2% -> 1% of frames): the sign of a lean cannot be
  read front-on.
- Not fixed: a clip that opens in the floor position reads 20-43 deg of incline
  before the lifter has ever stood (upright torso height unknown), so its first
  pull is not counted (btc_dl29: 0 for 1). Setting the bar down and then
  standing up counts as a rep (crawl_dl1: 2 for 1). The tutorial
  deadlift__deadlift_1 counts 9 / 7 for 4 across its camera cuts. Rounding and
  bar path are not judged (one 2D camera cannot see the spine; the bar is not
  tracked). The 6 regression sets changed only on deadlift clips, with no rep
  count changes.

## Pull-ups on 16 real clips (round 3)

12 raw clips (strict and kipping; front, back, side and 45-degree views) plus
the 4 vidtest clips, legacy Pose and Tasks "full", with reps and form judged by
eye on contact sheets. On the 13 clips with a countable truth, counts within
tolerance went from 10/13 to 13/13 (legacy) and from 11/13 to 13/13 (Tasks).
Exact counts went from 7 to 12 (legacy) and from 7 to 11 (Tasks).
- "PULL HIGHER" was a RED cue on every frame between the hang and the top, in
  both directions. That was 40-85% of the frames of correct reps, and the HUD
  showed it as a red fault. The app build now coaches the rep in two halves,
  like the curl: PULL HIGHER (orange) on the way up and LOWER SLOWLY (yellow) on
  the way down. "GRAB THE BAR" (white) shows while the hands are not on the bar.
  Red frames on pull-up clips are now 0%. The engine has no pull-up injury rule.
- Counting used only the 2D elbow angle, which depends on the view. A
  chin-over-bar rep read 50-65 deg side-on against a top line of 49 deg, so
  btc_pu25 counted 2 or 3 reps for 4. On a wide frame the elbow reads straighter
  than it is: bent top-range partials read 165-177 deg and counted as full reps
  (crawl_pu2: 14 for 7). Kipping reps from a portrait phone never read under
  49 deg (crawl_pu0: 0 for 14). A top now also counts when the shoulders are
  within TOP_HEIGHT (0.30) of the hands, measured in the lifter's own dead-hang
  height (`pull_height`). This is a y-only ratio, so it is the same from any
  side. Chin-over-bar tops read -0.55 to 0.20 on every clip, and pulls that stop
  short read 0.43 or more. A full hang needs the elbow over HANG_ELBOW (140) and
  the shoulders back down past HANG_HEIGHT (0.90). Strict hangs read 0.98 or
  more, and top-range partials turned at 0.75-0.90.
- Walking in, jumping onto the bar and dropping off it swing the arms through a
  "top", and that counted phantom reps (btc_pu11 and btc_pu19 +1,
  pull_Up__video14 +1). A top now needs the hands above the elbows for
  BAR_FRAMES (8) frames in a row (`on_bar`).
- Not fixed: kipping (crawl_pu0) is counted, not flagged. Its later reps barely
  return to a hang, so it counts 11 or 12 for 14. Kicking toward a front camera
  cannot be seen in 2D. Partial pulls that never reach the bar are silently not
  counted; there is no "half rep" cue (it would need a logged message). The
  parity build keeps the original spec.
- The 6 regression sets changed only on pull-up clips. The standalone tests are
  unchanged (only the known TBAR issue and the audit's existing flags); the
  PULLUP audit rows are all clean.

## Push-ups on 17 real clips (round 3)

14 raw push-up clips (data-btc push-up 0, 2, 19, 26, 36, 43, 45, 48, 51; data-crawl
push-up 3, 6, 7, 8, 9: side, 45-degree and head-on views, knee push-ups, a
1-minute max set, a clap/weighted-vest edit, a right/wrong demo) plus the 3
vidtest clips, legacy Pose and Tasks "full", reps and form judged by eye on
contact sheets and the video's own rep counter. On the 15 clips with a countable
truth, counts within tolerance went from 9/15 to 15/15 (legacy) and 10/15 to
15/15 (Tasks).
- Depth was the 2D elbow under 85 deg only. From 45 deg a chest-to-the-floor rep
  reads 108-141 deg (data-btc push-up 0: 0 reps for 2), knee push-ups 87-92 (0
  for 5), and a fast side-on set 76-92 (legacy 32 for 44). Depth now also counts
  when the shoulders are down to DROP_DEPTH_MAX (0.6) of their height above the
  hands at the top (`drop`, a y-only ratio, the same from any side), with the
  elbow under DROP_ELBOW_MAX (140). Chest-down reps bottomed at 0.07-0.57 on
  every clip; tops read 0.98-1.26.
- The top needed the elbow over 150 deg. In a 1-minute max set the reps in the
  middle stop at 140-149 deg, so 35-41 of 75 counted. A top now also counts
  within LOCKOUT_SOFT (15 deg) of it once the shoulders are back to DROP_TOP_MIN
  (0.9) of the top height: 76 counted. The HUD still marks those tops "warn".
- "TUCK ELBOWS (DON'T FLARE)" was red at the TOP of clean side and 45-degree reps
  (hip-shoulder-elbow there is the arm's angle to the body, 60-96 deg): up to 48%
  of frames, logged on 9 clips. Flare is now judged only with the elbows bent
  under FLARE_JUDGE_BELOW (100); clean bottoms read at most 59 deg. Head-on
  (shoulder yaw 3-6 deg, `_shoulder_yaw`) the torso points at the lens and both
  flare and the hip line read 90-180 deg on good reps, raised as red or as STEP
  BACK - CAN'T SEE YOUR KNEES on 32-94% of frames. Both are now judged only at a
  yaw of BODY_YAW_MIN (45) or more.
- Kept: HIPS SAGGING at the end of the 1-minute set (hips 30-45 deg low on the
  fatigued reps, seen on the video) is still raised and logged.
- Not fixed: flare seen head-on (two clips with visibly flared elbows) is not
  judged, since no 2D measure separated it from tucked reps there. A pike (hips
  high) has no rule: straight bodies from a raised 45-degree camera already read
  as piked as a real pike does side-on. Hips dropped to the floor with the chest
  up, a "worm", keeps the shoulder-hip-knee line straight and is not seen. The
  airborne phase of a clap push-up can count once more (15 for about 13).
- The 6 regression sets changed only on push-up clips. The standalone tests are
  unchanged: test_parity passes and only the known TBAR issue remains. The
  PUSHUP audit rows improved: fps_half counts 9 of 9 (was 8), the 4:3 aspect no
  longer shows HIPS SAGGING, and gated frames fell from 3% to 0%. The parity
  build keeps the original spec.

## Flat bench press on 15 real clips (round 3)

12 raw clips (side, head end, foot end, 45 degrees, a CGI demo, a failed max
attempt) plus the 4 vidtest clips (one of them the same video as btc_bp27), legacy
Pose and Tasks "full", with reps and form judged by eye on contact sheets. No
clip showed a clear flare or an uneven press. Counts within tolerance: 10 -> 13
of 15 (legacy), 10 -> 11 (Tasks).
- A foreshortened arm makes the 2D elbow angle jump 60-150 deg for one to three
  frames. One frame over REST_THR counted a rep: btc_bp56 (front-45) counted 5 for
  2, crawl_bp18 (head end) 7-8 for 4, btc_bp36 (foot end) 3 for 1. The counter
  now reads elbow_rep, the median of the last 5 elbow angles (REP_MEDIAN_FRAMES):
  3, 5 and 2 reps (btc_bp56 on Tasks, which tracks the wrong arm there, 1 -> 0).
  Clean side and 45-degree clips are unchanged.
- The same jumps fired the red cues on correct form: UNEVEN PRESS was logged on
  a side view whose far arm is invented (btc_bp34, both models) and on a Tasks
  head-end clip, and TUCK ELBOWS was logged twice on a CGI demo whose caption says
  "elbows in close to the body" (crawl_bp16, both models). Each now needs its
  condition for TUCK_FRAMES (8) / UNEVEN_FRAMES (10) frames in a row. On these
  clips a false cue held for 7 frames at most (crawl_bp16) and 6 (btc_bp34).
  Logged on correct form: 3 -> 0 (legacy), 7 -> 2 (Tasks). The audit's
  +30 deg flare is still logged, on 45% of its frames (was 83%).
- Left: bench_press_1 on Tasks (a mis-tracked far arm; it also counts 0 of 6).
  crawl_bp1 is a failed lift where the lifter ends up off the bench. It counts
  3-4 phantom reps, and once on Tasks it logs TUCK ELBOWS while the lifter is
  rolling on the floor. INCLINE and DECLINE share the code and are unchanged
  (the flag is off for them and in the parity build). The 6 regression sets
  changed only on flat bench clips. The standalone tests only changed where
  expected: the flare injection above, fewer phantom reps under the glitch
  corruption (OLD column 6 -> 3) and one fewer voice line.

## Tricep dips on 15 real clips (round 3)

11 raw clips (parallel bars and a dip machine; side, 45-degree, front and rear
views, two with an orbiting camera) plus the 4 vidtest clips, legacy Pose and
Tasks "full", reps and form judged by eye on contact sheets. Counts are
unchanged (12/13 usable clips within tolerance on both models; a dark machine
clip whose arms are not tracked was left out).
- "TOO DEEP (SHOULDER RISK)" was logged on 2 clean side-on clips (btc_dp1,
  tricep_dips_1: 2-3 times each, both models). It compared the elbow angle
  with TARGET - 10 (57 deg). The elbow angle also changes with how far the
  hands sit in front of the elbows: those reps read 50-55 deg with the upper
  arm only 11-28 deg below level, a normal full-depth dip. A trainer's much
  deeper chest dips (btc_dp9, 29-40 deg below level) read 56-61 deg and were
  mostly passed as PERFECT DEPTH. The check now uses `shoulder_height`, the
  shoulder's height above the elbow in upper-arm lengths (the length learned
  with the arms straight, when the upper arm hangs near vertical and shows its
  full length from any camera angle). It fires under DEEP_HEIGHT_MIN (-0.55,
  about 33 deg below level), side-on only as before. Clean side-on reps read
  -0.04 to -0.47. Logged on clean clips: 5 -> 0 (legacy), 4 -> 0 (Tasks);
  btc_dp9 is logged 3 times with each model (was 4 / 2).
- "GO LOWER" was red on 14-50% of the frames of every clip (the correct-form
  reference 45%) and was also shown on the way back up. It is orange now, as in
  the squat and push-up, and only on the way down; on the way up the cue is
  "PRESS UP" (yellow, the bench press's return cue). Red frames on dip clips:
  0%.
- PERFECT DEPTH also shows when the upper arm is within DEPTH_HEIGHT_MAX
  (0.25, about 15 deg) of level, because from the front or behind the elbow
  angle misreads the depth: full-depth reps read 82-112 deg from the front
  (crawl_dp0) and 115-120 deg from behind (btc_dp13). The rep counter is
  unchanged.
- Not fixed: an orbiting rear-view clip of a small lifter counts 3 / 4 for 7
  (btc_dp10: the elbow reads 95-130 deg at the bottom and the rear-view
  landmarks are noisy). Tricep_dips_1 misses its first rep, which starts under
  a title overlay. Forward lean (chest dip against tricep dip) is not judged.
  The 6 regression sets changed only on dip clips; the standalone tests only
  changed on DIP lines (golden green 23% -> 35%, fewer false injuries under
  jitter and glitch corruption).

## Incline and decline bench press on 28 real clips (round 3)

10 raw incline and 10 raw decline clips (side, 45 degrees from either end, the
foot end, a camera-cut montage, tutorials) plus the 8 vidtest clips, legacy Pose
and Tasks "full", reps and form judged by eye. Every clip shows correct form,
so every logged fault is false. Counts within tolerance (26 scored clips):
22 -> 24 (legacy), 17 -> 21 (Tasks); faults logged 22 -> 4 and 27 -> 4.
- Flat bench's median-of-5 rep counter and sustained TUCK / UNEVEN runs now
  also run for INCLINE and DECLINE. The same one-frame jumps double-counted
  here: a camera-cut incline montage 21-22 -> 14 / 12 reps (12 by eye),
  vidtest incline_bench_press_2 on Tasks 32 -> 12 (10), a decline tutorial
  31 -> 30 (28). Cost: a front-45 incline clip on Tasks, whose 2D elbow folds
  from 66 to 175 deg in one frame at each bottom, 6 -> 3 of 6. A median of 3
  was worse overall.
- UNEVEN PRESS also needs both projected upper arms within 0.7 of each other
  (UNEVEN_ARM_RATIO). From 45 deg off the head or foot end one arm points at the
  camera: on a symmetric decline press its elbow read 7-17 deg against 78-86 for
  the other arm, and UNEVEN PRESS was logged on every rep (crawl_dbp2). A
  lagging arm seen from the end of the bench still has two arms of equal length.
- DECLINE WORK_THR 84 -> 115. Its reference bottoms at 24 deg in 2D (depth
  clamped to 45), but on a side view of 7 reps (vidtest decline_bench_press_2)
  the median elbow bottoms at 90-105 deg: Tasks counted 1, legacy 3. Now 7 and
  6. This is agent A's depth flicker. The vidtest truth.csv says 4 reps for
  this clip, but a zoomed strip shows 7 bar-to-chest bottoms (1.4, 3.9, 5.8,
  7.5, 9.3, 11.2, 12.8 s). With 7, the vidtest DECLINE verdict goes from
  COUNT FAILS to WORKS on both models. With the file's 4 it goes WORKS ->
  COUNT FAILS on legacy.
- Left: a foot-end decline clip (both models lose the arms, 1 of 7), a side
  decline clip that Tasks tracks on something else (1 of 8), and UNEVEN PRESS
  while a lifter walks past the camera (incline_bench_press_2). The parity
  build is unchanged. The 6 regression sets changed only on incline/decline
  clips. The standalone tests changed only on INCLINE/DECLINE lines (the +30 deg
  flare injection is still logged; fewer phantom reps under jitter/glitch,
  4-5 -> 3).

## Romanian deadlift on 18 real clips (round 3)

14 raw clips (side, front-45, front-on and rear views; two tutorial clips with
close-ups and camera cuts) plus the 4 vidtest clips, legacy Pose and Tasks
"full", with reps and form judged by eye on contact sheets. By eye every clip
showed correct form.
- Counting used the hip angle, which only reads in profile. It missed front-45
  and rear-view clips (crawl_rdl1 0 for 3, crawl_rdl5 1 for 8, video16 1 / 0
  for 3). Reps now count on torso incline (`_dl_incline`, the same as DEADLIFT:
  vertical torso height against the tallest upright height), UP under 25 deg
  and DOWN over 45 deg, readable from any view. In profile (see below), a hip
  angle past REST_THR also counts as standing. This lets the golden clip, which
  ends mid-ascent at 45 deg of incline, finish its rep. DOWN is blocked while
  the shoulders overlap and the hip is within REST_HYST of REST_THR, so the two
  stand tests cannot flicker. Within one rep of the truth: legacy 13 -> 17 of
  18, Tasks 13 -> 16 of 18 (crawl_rdl5 1 -> 8, crawl_rdl1 0 -> 3, video16 1/0 -> 3,
  crawl_rdl8 3/4 -> 4, btc_rdl3 3/2 -> 2, romanian_deadlift_2 4/4 -> 5/4 for 6).
- TOO LOW and KNEES BENDING now need a true profile view: shoulders overlapping
  (spread 0.25 torso lengths or less), a 2D lean within 25 deg of the incline
  and at most 140 deg, and knee and ankle seen (visibility 0.8 or more, inside
  the frame). Close-ups with the legs cropped, plates hiding the knee, and
  camera cuts gave hip angles of 0-60 deg and knee angles of 30-90 deg. KNEES
  BENDING compares the knee with KNEE_SQUAT_MAX (130; correct soft-knee
  bottoms read 136-159) and must hold 12 frames in a row, because a hidden knee
  was drawn bent for up to 10. A synthetic squat (knee shifted forward) still
  fires. STAND TALL is judged only with the torso up (incline under 45).
  Logged faults on the clean clips: 16 (legacy) / 13 (Tasks) -> 0 / 0. Red
  frames: 234 / 215 -> 0 / 3. KNEES BENDING frames: up to 387 per clip -> 0.
  The audit's "30 deg too deep" injection is still logged (64% of frames). The
  legs_hidden phantom reps in test_robustness went from 5 to 0.
- Not fixed: the incline reference (tallest upright torso) is wrong after a
  camera cut or zoom, so the tutorial clips over- or under-count (crawl_rdl0
  8 / 7 for 5 full-body reps plus close-ups; romanian_deadlift_2 5 / 4 for 6).
  Rounding is not judged, because one 2D camera cannot see the spine. The
  front-on "+30 deg lean at top" injection stays undetected (0%, as before),
  because the sign of a lean cannot be read front-on. The audit's aspect 4:3
  golden gives 0 reps, as before. Tasks shows 3 red STAND TALL frames (lean
  16-17 deg, not logged) at romanian_deadlift_2's 5.2 s cut. The parity build
  is unchanged. The 6 regression sets changed only on the 4 RDL clips.

## Russian twists on 17 real clips (round 3)

13 raw clips (side, 45-degree, front and orbiting cameras; feet up and feet
down; bodyweight, plate, kettlebell and medicine ball) plus the 4 vidtest clips,
legacy Pose and Tasks "full". Reps and posture were judged by eye on contact
sheets. One rep is one full side-to-side twist, counted as complete
side-to-side cycles (the reference counts 6, as in test_robustness).
- A posture cue (orange) showed on 5% or more of the frames of 15 of 16 clean
  clips. LEAN BACK MORE showed on 40-100% of the frames of 10 of them, and
  SITTING TOO FAR BACK on about half of two. The torso-thigh angle narrows
  when the knees are lifted higher. Clean twists with the feet up read 45-65 deg (band 65-95) while the
  torso leaned back as far as the reference (15-22 deg from vertical in the
  picture; the reference reads 22). From the front the angle collapses to
  1-20 deg. Both posture cues now also need the torso itself too upright
  (`lean` under LEAN_MIN 6) or too far back (over LEAN_MAX 45). They are judged
  only side-on (`front` off: hips less than FRONT_HIP_WIDTH 0.22 torso lengths
  apart, averaged over about 1 s) and with a torso-thigh angle of at least
  CORE_SEEN_MIN 35 (`posture_seen`). Clean clips with a posture cue on 5% or
  more of frames: 15 -> 1 (both models).
- Counts: within 1 rep on 13 -> 15 of 16 clips (both models). The summed error
  went 11 -> 9 (legacy) and 12 -> 8 (Tasks). Front-on, the shoulder width
  narrows toward BOTH sides, so there the hands' sideways offset from the
  shoulders is counted instead (`hand_turn`). TWIST_MIN_SWING went 0.25 -> 0.18:
  quick, short twists swing 0.2-0.3, and the decaying extremes read them about
  a third smaller, so whole stretches were not counted (btc_tw9 6 -> 8 / 9
  for 9; btc_tw6 1 -> 3 for 4). The audit's idle clip still counts 0.
- Not fixed: a portrait (9:16) clip reads every horizontal distance 1.8x
  wider, so a good V-sit reads 47-52 deg of lean and still gets SITTING TOO FAR
  BACK (russian_twist_2, 57%). The engine is not told the camera's aspect. An
  arms-only twist with the legs flat (btc_tw10, a "worst twists" demo) is not
  flagged. Before, it got SITTING TOO FAR BACK, which described the wrong
  fault. The audit's posture injections are detected on fewer frames
  (+25 deg: 79% -> 64%; -25 deg: 75% -> 45%), and its two_sets flag (13 for 12)
  is unchanged. The HUD's view label reads the shoulder width, which turns with
  the twist, so side-on clips show "front view". The parity build is unchanged.
  The 6 regression sets changed only on the 4 vidtest TWIST clips.

## Chest fly machine on 15 real clips (round 3)

10 raw clips (pec deck and cable fly machines; front, 45-degree and oblique
views; three tutorials with camera cuts) plus the 5 vidtest clips, legacy Pose and
Tasks "full", with reps and form judged by eye on contact sheets. By eye every
clip showed correct form, apart from demonstrated shrugging and a slight extra
elbow bend in crawl_fly19 that the engine does not judge. Counts within
tolerance on the 13 clips with a clear truth: 9/13 -> 13/13 (both models).
- Reps were counted on fixed hand-spread lines from the oblique golden clip
  (squeeze under 0.32 torso lengths, open over 0.61). Hand spread depends on the
  camera and the machine: correct open positions read 0.8-3.1 torso lengths,
  and pec decks whose handles stop apart close at 0.4-0.5. So btc_fly24,
  crawl_fly3, btc_fly21 (Tasks) and chest_fly_machine_2 counted 0-1 of 1, 7, 1
  and 2. The counter now learns the lifter's own range once it spans
  FLY_MIN_RANGE (0.5): squeezed under 30% of the range, open over 70% of it
  (never under REST_THR), as AdaptiveRange does. The squeeze and open cues use
  the same learned lines. A squeeze also needs the torso upright (UPRIGHT_MIN)
  and the hands up at the chest (HANDS_MIN). Without that, bending over to set
  the seat and a camera panning over the legs counted phantom reps
  (chest_fly_machine_2 3 for 2, crawl_fly6 8 for 6).
- "TOO WIDE (SHOULDER CAPSULE STRAIN)" was red on 4-72% of the frames of 11 of
  the 15 clips (2,192 / 2,212 frames, 45 / 50 logged faults), all of them
  normal open positions. Opening too far means the arms swing behind the body,
  which is movement in depth. From the front, a correct open already puts the
  arms in line with the shoulders (wrist spread / 2D arm span 0.80-0.99), so no
  2D measure separates it from the fault. The rule is now in the legacy build
  only. The audit's "hands 1.8x wider" injection is no longer detected (74% ->
  0%).
- "DON'T BEND ARMS (HOLD THE ARC)" fired at the squeeze on front-view clips
  (542 / 533 frames), where the forearms point at the camera and the 2D elbow
  reads 9-60 deg. The bend is now judged only with the arms near their widest
  point (within 15% of the learned range). Frames: 542 / 533 -> 14 / 14, none
  logged. The audit's "elbows bent to ~80 deg" injection is detected on 29% of
  frames (was 62%; every injected frame near the open is caught).
- The HUD's squeeze and stretch checks grade against the engine's learned lines
  (squeeze_gap, open_gap metrics). The HUD has no injury check for the fly any
  more. Not fixed: shrugging is not judged, and the tutorials with camera cuts
  (crawl_fly7, chest_fly_machine_3) still count reps over close-ups. The parity
  build is unchanged (FLY is not a legacy mode). The 6 regression sets changed
  only on the 5 vidtest FLY clips (chest_fly_machine_2 1 -> 2, _3 2 -> 3).

## Planks on 14 real clips (round 3)

11 raw clips (data-btc plank 0, 1, 4; data-crawl plank 1, 3, 6 and plank_1, 2, 6,
7, 9: side, raised, floor-level, 45-degree and head-on cameras, a camera circling
the lifter, a tutorial with cuts, a right/wrong demo) plus the 3 vidtest clips,
legacy Pose and Tasks "full", hold time and form judged by eye on contact sheets.
By eye: one piked hold (crawl plank_1), two short pikes (plank_2), two sags
(plank_6 with the knees dropped, the demo in crawl 1), the rest correct.
- LOWER YOUR HIPS ran on correct planks: 89% of frames on crawl 3, all of the
  Perfect_form clip, 640 / 698 frames on the circling clip. Correct side-on
  planks read 14-33 deg "piked" on shoulder-hip-knee (MediaPipe's shoulder
  point sits high and 16:9 stretches the bend), so PIKE_MAX 20 is inside the
  normal range. The line now also runs shoulder -> ankle, the higher of the two
  bends counts (EMA 0.8), and PIKE_MAX is 30. Pike frames on correct clips:
  3,611 / 4,024 (legacy / Tasks) -> 110 / 57. The real pikes are still cued
  (crawl plank_1 566 of 566 frames; plank_2 57 / 61 frames, inside the pikes).
- A sag with the knees dropped (plank_6) kept shoulder-hip-knee straight
  (sag 0-9 deg) and read only as STRAIGHTEN KNEES. On the ankle line it reads
  17-20 deg: STRAIGHTEN HIPS 0 -> 558 / 581 frames, logged. SAG_MAX stays 15.
  A sag must now last SAG_FRAMES (30) frames: settling in dipped 13-31 deg below
  the line for up to 26 frames and was logged on crawl 3 (and btc 4 at 12).
- Hips and knees are judged only side-on (`judged`: smoothed shoulder yaw 45
  deg or more, the body line within 30 deg of horizontal, hip/knee/ankle
  visibility 0.5 or more). Head-on or end-on the line reads anywhere from -135
  to +45 deg and the hidden knees 105-150 deg. The HUD checks wait then.
- The timer: once the hold has started it keeps running down to a body line of
  35 deg (BODY_FLAT_EXIT). A head-on plank reads 48-53 around the entry limit
  of 50 and lost its settling every few frames: crawl plank_9 9.3 / 11.3 ->
  27.0 / 28.6 s of about 28.5. It stops while a side-on knee is under 120 deg
  (KNEEL_MAX): the vidtest plank_1 clip counted 1.9 s of kneeling (7.9 -> 6.0 s,
  plank held about 7.2 s).
- Not fixed: the circling clip still loses the timer while the camera is at the
  feet (body line vertical in the picture): 22.9 / 24.3 -> 24.6 / 25.9 s of 36.
  The pike limit is close to the highest correct plank (btc 1, a tutorial, 27
  deg; the legacy Plank.csv reference reads 32-33 deg and is cued from frame
  44). Unjudged views show the green default. The audit's "pike 25% torso"
  injection (26 deg on the new line) is no longer detected; "sag 20% torso" is
  (35% of frames, logged). The parity build is unchanged. The 6 regression sets
  changed only on the 3 vidtest PLANK clips; the standalone tests changed only
  on PLANK lines.

## T-bar row on 16 real clips (round 3)

12 raw clips (side, side-45, front-45 and front-on; one one-arm row, one cheat
row demo, one tutorial with camera cuts) plus the 4 vidtest clips, legacy Pose
and Tasks "full", with reps and form judged by eye on contact sheets.
- Counting used the 2D elbow angle, with the row at under 95 deg. Front-on the
  elbow points at the camera and reads 163-180 deg all set, so the golden clip
  counted 0 and test_all_exercises failed. Side-on rows that stop with the plate
  at the chest bottom at 100-140 deg. Reps now count on hand height
  (`hand_drop`: mean wrist y below mean shoulder y, in torso lengths) with an
  AdaptiveRange (hands high = row, min range 0.3, frac 0.3, 120-frame window).
  Until the range is learned the old elbow lines apply. Picking the bar up from
  the floor reads 2.5-3 and stretched the range (btc_tb3 0 reps), so values over
  HAND_CAP 1.8 count a quarter. Within 20% of the truth: 4 -> 14 of 15 usable
  clips on both models; absolute error 55 -> 6 (legacy), 56 -> 8 (Tasks). The
  golden clip counts 5, so test_all_exercises passes.
- HINGE FORWARD MORE is judged only side-on (smoothed shoulder spread under 0.3
  torso lengths). Front-on the 2D lean reads 0-20 deg for a correct hinge and
  the cue ran on 100% of frames of the golden clip, btc_tb19 and crawl_tb7.
  Clips with the cue on 5% of frames or more: 7 -> 3 (legacy), 8 -> 3 (Tasks).
- TORSO RISING compares with a per-rep baseline (the highest torso over the 3
  frames before the pull, HANG_FRAMES), not a running max over the whole set,
  and is judged only while a pull is under way and the baseline is at most 85
  deg (HANG_MAX). The baseline resets after a pull longer than 90 frames
  (PULL_MAX_FRAMES). Set-up, standing and walking frames had set a high max and
  the cue fired red on t_bar_row_2 (38 / 64% of frames -> 0), btc_tb3 (32 ->
  4%), crawl_tb5 (30 -> 6%) and t_bat_row_1 (31 / 33 -> 4 / 1%). Good-form
  clips with 3% or more red: 6 / 7 of 12 -> 4 / 3. The synthetic "torso rises
  20 deg" cheat still fires (50 frames). crawl_tb10 keeps 35% red: it heaves
  about 25 deg each rep.
- Not fixed: a rising torso front-on cannot be seen (btc_tb19, the cheat demo,
  shows no red; the audit's "torso rises 25 deg" injection stays at 0%).
  btc_tb19 counts 3 / 4 of 5 and t_bat_row_1 4 of 5. video20 counts 18 / 19 of
  15 (walk-in movements counted on the elbow fallback before the range is
  learned). The audit's fps_half golden counts 4 of 5 (the first rep comes before
  the range is learned). btc_tb10 (camera drifting) keeps 13 / 25% red. TORSO
  RISING is not in MISHAP_EXPLANATIONS, so it is shown but never logged. The
  parity build is unchanged. The 6 regression sets changed only on the 4
  vidtest TBAR clips.

## Leg extension on 14 real clips (round 3)

10 raw clips (plate-loaded and selectorised machines; side-on, side 45-degree,
front 45-degree and face-on views, several filmed from head height) plus the 4
vidtest clips, legacy Pose and Tasks "full", with reps and form judged by eye on
contact sheets. By eye every clip showed correct form except btc_le21 (every rep
stops around 135 deg, a partial extension); crawl_le9 is a tutorial with
close-ups of the legs and is left out of the counts. Counts within tolerance on
the 13 clips with a clear truth: 9/13 -> 13/13 (both models).
- Reps were counted on fixed ankle-height lines (ankle under 0.40 torso lengths
  below the knee = extended). Filmed from head height the straight leg still
  reads 0.31-0.72, so btc_le0, btc_le10, btc_le11 and btc_le21 counted 0-3 of
  1-6. The counter now learns the lifter's own range once it spans
  SHIN_MIN_RANGE (0.30), as AdaptiveRange does (rest line never under
  SHIN_REST).
- "HIPS LIFTING OFF THE SEAT" fired for the first 1-2 s of 4 clips of lifters
  sitting still (7 / 5 episodes, 228 / 190 frames, legacy / Tasks). pose_math.smoothed starts
  from 0, so the torso lean ramped up from ~3 deg and the seat baseline (a
  running minimum) kept that. The spec's EMAs are now seeded with the first
  frame, and seat drift is not judged past SEAT_LEAN_MAX (45 deg), which only a
  guessed upper body reaches. Episodes: 12 -> 0 (legacy) and 11 -> 5 (Tasks; all
  5 on crawl_le9's close-ups).
- "EXTEND FULLY" fired on the way up of nearly every rep, before the top (16 of
  20 reps of crawl_le3). It is now said once the ankle has dropped SHORT_BACK
  from the rep's top without a full extension. Full extension is the ankle under
  SHIN_FULL, or, filmed from the side (thigh across the picture, a real bend at
  rest), the knee at FULL_EXT. From the front the knee angle collapses or reads
  straight throughout, so a rep is called short there only when its ankle
  stayed over SHIN_SHORT (0.45) on a camera that has shown one under SHIN_FULL.
  Face-on from above (btc_le11) it is not judged. Reps called short: 37 / 36 ->
  7 / 8 (legacy / Tasks): all 5 partial reps of btc_le21, one borderline rep of
  btc_le18 (knee 144 deg) or btc_le10 (145 deg), and crawl_le9's close-ups.
- The HUD's full-extension check grades the same way (knee_short, ext_judged,
  SHIN_SHORT); face-on it shows "can't judge from this angle". No HUD injury
  check: the leg extension has no red cue. Not fixed: no reference line (drawPose
  has no knee-height line). LEGEXT is not a legacy mode, so the parity build is
  unchanged. The 6 regression sets changed only on the 4 vidtest LEGEXT clips
  (Perfect_form Tasks 3 -> 4 reps).

## Leg raises on 15 real clips (round 3)

11 raw clips (data-btc leg raises 0, 1, 7, 8, 11, 14, 18, 20; data-crawl leg
raises 0, 1, 6) plus the 4 vidtest clips, legacy Pose and Tasks "full", reps and
form judged by eye on contact sheets. Every clip, the golden one included, is a
hanging or captain's chair raise (front, 45-degree and side views; 2 portrait).
8 are straight-leg raises (one toes-to-bar pike) and 6 are tucked knee raises;
vidtest video12 is unusable (legs out of frame). Counts within tolerance:
legacy 13 -> 14 of 14, Tasks 11 -> 13 of 14.
- "KEEP LOWER BACK PRESSED DOWN" fired on 5-63% of the frames of 13 of 14
  clips: hanging, the straight body at the bottom IS the start position. The cue
  is for lying leg raises. It is now judged only when the torso is not upright
  (`upright`: hip -> shoulder within 45 deg of vertical and at least 0.5
  shoulder widths long, so that lying filmed from the feet still counts as
  lying). Frames: 0% on every clip (both models).
- "STRAIGHTEN YOUR LEGS" fired on 10-49% of the frames of all 8 straight-leg
  clips. Straight legs read 124-176 deg at the top (golden 134-151) against
  KNEE_MIN 150. At the hang, legs crossing and feet cropped out read 3-100 deg,
  and legs swinging past read bent for a few frames. The cue now needs the knee
  under KNEE_BENT 120 for KNEE_FRAMES 8 frames in a row, with the legs raised
  (hip under REST_THR) and knee and ankle seen (visibility 0.5, in the picture).
  Straight-leg clips: 0% of frames (one 3% streak at a dismount, legacy). Tucked
  knee raises are still told to straighten the legs (btc_lr0, btc_lr18,
  crawl_lr1, crawl_lr0: 5-32% of frames). Seen front-on or at a low angle, a tuck
  reads 107-159 deg (crawl_lr6, leg_raises_2) and is missed.
- Legs raised level with the hips read 63-106 deg from 45-degree views, and
  WORK_THR 85 missed them (leg_raises_1 6 for 10, btc_lr14 Tasks 3 for 6).
  WORK_THR is now 100. The hip angle jumps to 140-180 for 1-3 frames at the top
  of a tuck or pike, and each jump counted a rep (btc_lr18 legacy 6 for 5,
  btc_lr7 Tasks 5 for 3). Rest now has to hold 4 frames (REST_FRAMES) and the
  raise 2 (WORK_FRAMES). test_robustness legs_hidden: 13 -> 4 reps (true 4).
- Not fixed: Tasks loses the raised legs on single frames of btc_lr14 (4 for
  6). There is no lying leg raise clip, so the `upright` gate is untested
  on the case it protects. LEGRAISE is not a legacy mode, and the original
  build keeps its rules, so the parity build is unchanged. The 6 regression
  sets changed only on the 4 vidtest LEGRAISE clips (leg_raises_1 6 -> 10).

## Tricep pushdowns on 14 real clips (round 3)

11 raw clips (cable and band pushdowns; side, side-45, front-45, front and
behind-side views; one lifter leaning far over the bar) plus the 3 vidtest clips,
legacy Pose and Tasks "full", with reps and form judged by eye on contact sheets.
- Reps were counted on fixed elbow lines from the side-on golden clip
  (extended over EXT - BUFFER, about 149 deg; bent under FLEX + BUFFER, about
  103). Filmed from behind and to the side (tricep pushdown_1), straight arms
  read 125-145 deg in 2D, so the clip counted 0 of 7. Leaning over the bar
  (crawl_pd11), the arms only bent to 100-115 deg, so it counted 4 / 3 of 7.
  The counter now learns the lifter's own elbow range (AdaptiveRange: work
  high, min range 50 deg, frac 0.3). A counted rep must still bend under
  REST_MAX (115 deg). The lockout cue (FULL EXTENSION) and the HUD's lockout
  and return checks use the same learned lines (ext_gap and bend_gap metrics).
  Within 20% of the truth on the 13 usable clips: 11 -> 13 of 13 on both
  models (tricep pushdown_1 0 -> 6, crawl_pd11 4 / 3 -> 6, video22 3 -> 4 of 4).
  Without REST_MAX, the golden clip's first return counted at 123 deg and the
  audit's two_sets replay lost a rep.
- Cues: STOP LEANING ON THE BAR runs on all of crawl_pd11, which by eye leans
  about 50 deg with the elbows in front of the body (true positive). It also
  shows on 13 / 9 frames of a glitched skeleton at the start of tricep
  pushdown_1 (false positive, 3% of frames). PIN ELBOWS shows at the lockouts of
  crawl_pd8 (drift 30-31 against a limit of 30, 3% of frames; borderline). No
  missed fault was seen. Both cues are orange and never logged. The rules are
  unchanged.
- Not fixed: a last rep is not counted when a clip ends before the arms bend
  back (btc_pd37, crawl_pd1, Perfect_form: one short each; a live set
  returns). A clip that starts at lockout and ends at lockout (btc_pd20, one
  rep) counts 0. PUSHDOWN is not a legacy mode, so the parity build is
  unchanged. The 6 regression sets changed only on the 3 vidtest PUSHDOWN
  clips.

## Tucked knee raises and hammer-curl fixes (round 3)

- Leg raises: tucked knee raises are a valid variation. At the top a tuck
  folds the knee to 21-66 deg (crawl_lr6 side-45: 71-112). A straight-leg
  raise stays at 103-176 (one single-frame 61). A raise whose knee stays under
  TUCK_KNEE (90) for TUCK_FRAMES (3) frames is a tuck. After TUCK_REPS (1)
  tucked rep the next one is treated as a tuck too (`legs_tuck`); a rep
  without a fold resets this. The STRAIGHTEN YOUR LEGS cue is off during a
  tuck, and a folded frame ends the bent run, so only a partial bend (90-120
  deg for 8 frames) is cued. With TUCK_REPS 2, the way up of crawl_lr0's
  second tuck (90-120 for 8+ frames before the fold) was still cued. Clips
  flagged (cue on 3%+ of frames): tuck 4 / 4 of 6 -> 0 / 0 (legacy / Tasks),
  straight-leg 1 / 0 of 8 -> 0 / 0; cue frames on tuck clips -> 0. A synthetic
  partial bend (knee held to 110 deg at the top) is still cued on 8 / 7 of the
  8 straight-leg clips. A bend held at 140 is not cued, before or after:
  correct straight legs read 124-176 at the top. The HUD's "Legs straight"
  check now uses the engine's bent-run length (knee_bent_frames) and is "not
  judged" during tucks (legs_tuck).
- Hammer curls: correct close-up curls (vidtest hammer_curl_1 / _2, Tasks)
  read up to 0.165 elbow drift, over LATERAL_MAX 0.15, and both logged TUCK
  ELBOWS IN. Measuring drift in torso lengths, or against the resting drift,
  doesn't separate them either, so LATERAL_MAX for HAMMER is 0.19. The
  audit's constant "+30 deg" elbow injection reads 0.107-0.129: it was not
  detected before this change and still isn't (BICEP's is, 43%).
- Hammer curls: with the camera cutting the lifter off at the chest
  (video6), Tasks fits a body lying across the picture (torso 46-180 deg from
  vertical). Its frames passed every visibility gate and counted 2 reps. A
  standing curl reads 0.7-10 deg (single glitch frames up to 59). Past
  FRAMED_LEAN_MAX (60) the frame says "ADJUST CAMERA - BODY NOT FULLY VISIBLE
  (shoulders)", no rule is judged, and the elbow and resting flare keep their
  last framed values, so the counter holds. video6 Tasks: 2 -> 0 reps, 21 ->
  100% gated. Rep counts on the 14 full-frame clips are unchanged on both
  models. BICEP is unchanged. HAMMER is a legacy mode; all changes are gated
  by `gates`, so the parity build is unchanged. The 6 regression sets changed
  only on vidtest hammer_curl_1, _2 and video6 and leg_raises_1 and video12.

## Half-rep cues for pull-ups and hip thrusts

Like the squat's "HALF REP - GO DEEPER": an attempt that turns back before the
counted position was not counted, correctly, but passed silently. It now shows
and logs "HALF REP - CHIN OVER THE BAR" / "HALF REP - HIPS ALL THE WAY UP"
(orange, coaching evidence). Judged by eye on the round-3 clips (legacy Pose and
Tasks "full") plus synthetic half reps: one full rep of each of 9 pull-up and
10 hip-thrust clips cut to 40% / 60% of its rise in landmark space.
- Pull-up (`_pull_half_rep`): after 5 frames at a full hang, a pull that comes back to
  the hang without reaching the top and was under 0.70 hang heights for 8
  frames or more. Its lowest point must stay at 0.40 or above, because one that
  only just missed is too close to call. Letting go of the bar, skipped frames
  or a one-frame jump over 0.25 drop the pull. Bottom-range partials read
  0.43-0.66 and full reps 0.27 or less. Calls: all 14 visible partials on each
  model (crawl_pu2 7, crawl_pu0 7), plus crawl_pu0's first kip swing, which
  does not reach the bar (arguable). None on full reps or montage zoom blips.
  Synthetic: 4 of 12 (legacy) and 6 of 10 (Tasks) lost reps called, no call on a
  kept rep. The misses were near misses under 0.40 or synthesis artifacts.
- Hip thrust (`ht_half_rep`): judged on the counter's own learned lines, after a
  rep has reached the work line earlier in the set. It fires for a lift inside
  the lines for 8 frames or more that never reached the work line, with its top
  0.03 or more above it and the knee no straighter than 125 deg. Sitting on the floor with the legs out after a set reads
  0.5 below the line with the knees at 155-180 deg, so that is excluded. Calls:
  crawl_5's half-height rep on both models, plus, on Tasks only, a crawl_1 rep
  hidden by the plate that the counter also misses. Synthetic: 5 of 10 (legacy)
  and 6 of 11 (Tasks) lost reps called, no call on a kept rep. Near misses and
  foot-end views, where the knee reads over 125 deg, stay silent.
- Rep counts are unchanged on every clip. Both cues are app-build only (parity build
  unchanged). The 6 regression sets did not change (their pull-up and hip-thrust
  clips have no half reps). The HUD marks the attempt's reach check "half rep"
  (warn) for any engine cue starting "HALF REP".
