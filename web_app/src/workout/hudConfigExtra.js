// Coaching HUD configs for the 18 exercises hudConfig.js does not cover, in
// exactly its config shape (see the header there): what to chart, the rep
// phases, numbered live readings and the checks a trainer makes on each rep.
// hudFor() consults HUD_EXTRA after HUD and before the generic fallback.
//
// Every threshold is one of the engine's own params (GET /exercises ->
// params[MODE], defined in exercise_specs.py), so a rep is judged by the same
// lines the rep counter and the coaching cues use. Like hudConfig.js the only
// non-param numbers are the "warn" margins (how far past a limit still counts
// as close rather than a miss) and the axis ranges.
//
// Extra (optional) fields this file uses on top of hudConfig.js's shape:
// - primary.scale (repTracker supports it): when the counter's signal is not an
//   angle - hand spread, hip drop, ankle drop, twist position are fractions
//   (0-1.3) - it is charted as % (scale 100), so the chart's integer rounding
//   and the tracker's degree-sized segmentation (15 units of range, 30 units/s
//   of speed) work unchanged. rest/work (and adaptive.minRange) are given in
//   the same scaled units; checks keep reading the raw metric (% formatting).
// - primary.restLabel / workLabel: names for the chart's dashed lines.
// - primary.adaptive.window: the counter learns its range over the last N
//   frames instead of a decaying extreme (hip thrust only).
// - hold: true (PLANK): no reps; driven by holdTracker.js, not createRepTracker.
// - overlay: { trail, refLine } for drawPose (see useWorkoutHud.js).
//
// Exercises whose depth/height prompt was a RED engine cue (tricep dips
// "GO LOWER", pull-ups "PULL HIGHER") have no 'injury' check: it counted every
// red-cue frame and failed correct reps. The app build now sends these orange
// (with a yellow "PRESS UP" / "LOWER SLOWLY" on the way back); only the legacy
// parity build still sends them red.

const fmtDeg = v => `${Math.round(v)}°`;
const fmtS = v => `${v.toFixed(1)}\u00a0s`;
const fmtPct = v => `${Math.round(v * 100)}%`;
const pct = key => M => (Number.isFinite(M[key]) ? M[key] * 100 : null);

// Tone helpers for live readings (returns good|warn|bad|neutral).
const atMost = (limit, warnLimit) => v =>
  v <= limit ? 'good' : warnLimit != null && v <= warnLimit ? 'warn' : 'bad';
const atLeast = (limit, warnLimit) => v =>
  v >= limit ? 'good' : warnLimit != null && v >= warnLimit ? 'warn' : 'bad';

// Engine gates newer engine builds send as params: "judged" when the param is
// missing (an older backend), so the HUD never goes silent against a stale
// /exercises. Shared with hudConfig.js (BICEP), which imports them from here
// (this file must not import hudConfig.js: that would be a cycle).
const fin = Number.isFinite;
const below = (v, limit) => !fin(limit) || v < limit;

// Russian twist posture is judged when the engine reads it (side-on, torso-thigh
// angle readable: posture_seen); an older engine without it: always.
const twistPostureSeen = M => !fin(M.posture_seen) || M.posture_seen > 0;

// Curl tuck (engine: TUCK ELBOWS IN): judged once the curl is under way
// (elbow under FLARE_JUDGE_BELOW), on flare_rise = how far the upper arm has
// swung out from the lifter's own resting flare. The engine only sends
// flare_rise once it has seen the arms hanging; until then the check waits.
export const curlTuckJudged = (M, P) => below(M.elbow, P.FLARE_JUDGE_BELOW);

// Tone of the "upper arm vs torso" reading: by flare_rise (how far the arm
// swung out from rest) while the curl is under way, else neutral.
export function curlFlareTone(v, P, M) {
  if (!fin(M.flare_rise) || !fin(P.FLARE_RISE_MAX)) return 'neutral';
  if (!curlTuckJudged(M, P)) return 'neutral';
  return atMost(P.FLARE_RISE_MAX, P.FLARE_RISE_MAX + 10)(M.flare_rise);
}

// The two curl checks behind the engine's TUCK ELBOWS IN rule (BICEP and
// HAMMER), judged while the elbow is under FLARE_JUDGE_BELOW like the engine.
export function curlTuckChecks(fmtDegree) {
  return [
    { id: 'pinned', label: 'Elbow stays pinned', kind: 'limit', metric: 'flare_rise', dir: 'max',
      when: curlTuckJudged,
      good: P => P.FLARE_RISE_MAX, warn: P => P.FLARE_RISE_MAX + 10,
      fmt: v => `out ${fmtDegree(Math.max(0, v))}`, naText: 'arms not seen down yet',
      tip: 'Keep your elbows by your sides' },
    { id: 'drift', label: 'No elbow drift', kind: 'limit', metric: 'drift', dir: 'max',
      when: curlTuckJudged,
      good: P => P.LATERAL_MAX, warn: P => P.LATERAL_MAX + 0.05,
      fmt: v => `max ${Math.round(v * 100)}%`, tip: 'Keep your elbows still' },
  ];
}

const INJURY = { id: 'injury', label: 'Safe on the joints', kind: 'injury', weight: 1.5 };
const tempoCheck = label => ({ id: 'tempoDown', label, kind: 'tempo', seg: 'down', fmt: fmtS, tip: 'Slow it down' });

// Lat pulldown "bar down", same rule as the engine's pd_pulled: the elbow
// under WORK_THR, OR the hands (hand_height: torso lengths above the shoulder)
// between HAND_LAP and HAND_PULLED with the elbow bent under REST_THR. Older
// engines (no hand_height / HAND_* params): the elbow alone.
const pulldownPulled = (M, P) => M.elbow < P.WORK_THR || (fin(M.hand_height) && fin(P.HAND_PULLED)
  && M.elbow < P.REST_THR && M.hand_height > P.HAND_LAP && M.hand_height < P.HAND_PULLED);
// Quoted only when the hands passed the check (under HAND_PULLED).
const fmtHandHeight = v => (v <= -0.1 ? 'bar at the chest' : v <= 0.05 ? 'hands at the shoulders' : 'bar at the chin');

// Hip thrust, as the engine's lockout cues: hip angle past WORK_THR with the
// counter at the top (the stage is not part of the metrics, so: hips past
// halfway between the fixed lines). The feet check is only judged side-on
// (hip_spread under SIDE_ON_HIP_MAX) with knee and ankle seen; an older engine
// without those params or metrics judges it at the top from any view.
const hipThrustAtTop = (M, P) => M.hip > P.WORK_THR
  && (!fin(M.hip_drop) || M.hip_drop < (P.DROP_WORK + P.DROP_REST) / 2);
const hipThrustSideOn = (M, P) => !fin(P.SIDE_ON_HIP_MAX) || M.hip_spread < P.SIDE_ON_HIP_MAX;
const hipThrustFeetJudged = (M, P) => hipThrustAtTop(M, P) && hipThrustSideOn(M, P)
  && (!fin(P.FEET_MIN_VIS) || M.feet_seen >= P.FEET_MIN_VIS);

// Deadlift lockout checks, as the engine's lean-back rule: knees past
// LOCK_KNEE_MIN, judged side-on only (the engine's side_on metric; an older
// engine without it judges from any view, as before).
const deadliftLockoutSideOn = (M, P) => M.knee > P.LOCK_KNEE_MIN && (!fin(M.side_on) || M.side_on > 0);

// Leg raise gates, as the engine's LEGRAISE rules (metrics missing on an older
// engine = judged, as before). Knee: legs raised (hip under REST_THR) with the
// knee and ankle seen. Lower back: legs straight and the torso not upright
// (the cue is for lying leg raises, not hanging / captain's chair ones).
const legRaiseKneeJudged = (M, P) => !fin(M.legs_seen) || (M.legs_seen > 0 && below(M.hip, P.REST_THR));
// Tucked knee raises are a valid variation: not judged while the engine's
// legs_tuck is set (this raise, or the last one, folded the knees).
const legRaiseStraightJudged = (M, P) => legRaiseKneeJudged(M, P) && !(M.legs_tuck > 0);
const legRaiseBackJudged = (M, P) => M.knee > P.KNEE_MIN && !(M.upright > 0);

// Setup hint for the "paused" notice; modes without one say "Whole body in view".
const SIDE_HINT = 'Side-on, whole body in view';

const ARM_OVERLAY = { trail: true, refLine: null };

// Push-up gates, same rules as the engine's PUSHUP spec (params missing on an
// older engine = judged / elbow only). Depth: the elbow under TARGET + BUFFER,
// or the shoulders down to DROP_DEPTH_MAX of their top height (elbow under
// DROP_ELBOW_MAX). Hip line and flare need the body seen side-on or at an
// angle (shoulder yaw >= BODY_YAW_MIN); flare only with the elbows bent.
const pushupDeep = (M, P) => M.elbow < P.TARGET + P.BUFFER
  || (fin(M.drop) && fin(P.DROP_DEPTH_MAX) && M.drop <= P.DROP_DEPTH_MAX && below(M.elbow, P.DROP_ELBOW_MAX));
const pushupSideJudged = (M, P) => !fin(M.yaw) || !fin(P.BODY_YAW_MIN) || M.yaw >= P.BODY_YAW_MIN;
const pushupFlareJudged = (M, P) => pushupSideJudged(M, P) && below(M.elbow, P.FLARE_JUDGE_BELOW);

// Tricep dip gates, same rules as the engine's DIP spec (_dip_deep and the
// TOO DEEP rule). shoulder_height is the sine of the upper arm's angle to the
// floor (armDeg: in degrees, minus = shoulder below the elbow).
const dipDeep = (M, P) => M.elbow < P.TARGET + P.BUFFER
  || (fin(M.shoulder_height) && fin(P.DEPTH_HEIGHT_MAX) && M.shoulder_height <= P.DEPTH_HEIGHT_MAX);
const dipTooDeepJudged = (M, P) => fin(M.shoulder_height) && fin(P.DEEP_HEIGHT_MIN) && M.yaw >= P.SIDE_YAW_MIN;
const armDeg = h => Math.round((Math.asin(Math.max(-1, Math.min(1, h))) * 180) / Math.PI);
const fmtArm = h => {
  const d = armDeg(h);
  return Math.abs(d) <= 3 ? 'level' : `${Math.abs(d)}° ${d > 0 ? 'above' : 'below'} level`;
};

// ---------------------------------------------------------------- curls
// HAMMER is BICEP's spec with its own calibrated TARGET and FLARE_MAX (35):
// rest DOWN when elbow > EXTENDED, work UP when elbow < TARGET + BUFFER, with
// the same AdaptiveRange (min_range 35, frac 0.30) on the elbow. As BICEP, the
// fixed lines and check thresholds are the engine's absolute params; on 14
// hammer clips (side, 45°, front) full curls read 1-33° at the top (good),
// cross-body curls 41-53° (close) and short, fast curls 55-89° (miss).
// The one red cue (TUCK ELBOWS IN) is the same tuck rule as the two checks.
const HAMMER = {
  title: 'Hammer curl',
  viewHint: SIDE_HINT,
  // The engine's phase prompts (white / orange / yellow), not faults.
  prompts: ['ARMS EXTENDED', 'CURL HIGHER', 'LOWER DOWN'],
  restStage: 'DOWN',
  workStage: 'UP',
  workLow: true,
  workIsUp: true,
  primary: {
    key: 'elbow', label: 'Elbow angle', unit: '°', axis: [0, 180],
    rest: P => P.EXTENDED, work: P => P.TARGET + P.BUFFER, restLabel: 'Extended', workLabel: 'Curled',
    adaptive: { workHigh: false, minRange: 35, frac: 0.3, decay: 0.997 },
  },
  phases: [
    { id: 'rest', label: 'Arms long' },
    { id: 'toWork', label: 'Curl' },
    { id: 'hold', label: 'Squeeze' },
    // 'Lower' as BICEP: 'Lower slowly' was cut short in the phase strip.
    { id: 'return', label: 'Lower' },
  ],
  readings: [
    { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
      tone: (v, P) => (v <= P.TARGET + P.BUFFER || v >= P.EXTENDED ? 'good' : 'neutral') },
    { key: 'flare', label: 'Upper arm vs torso', unit: '°', joint: 'shoulder', tone: curlFlareTone },
    // Toned only while the engine judges drift (elbow under FLARE_JUDGE_BELOW).
    { key: 'drift', label: 'Elbow drift', unit: '%', joint: null, value: pct('drift'),
      tone: (v, P, M) => (curlTuckJudged(M, P) ? atMost(P.LATERAL_MAX * 100)(v) : 'neutral') },
  ],
  checks: [
    { id: 'extend', label: 'Full stretch at the bottom', kind: 'reach', metric: 'elbow', at: 'return',
      good: P => P.EXTENDED, warn: P => P.EXTENDED - 15, fmt: fmtDeg,
      tip: 'Straighten your arms fully at the bottom' },
    { id: 'curl', label: 'Full curl at the top', kind: 'reach', metric: 'elbow', at: 'work',
      good: P => P.TARGET + P.BUFFER, warn: P => P.TARGET + 2 * P.BUFFER, fmt: fmtDeg,
      tip: 'Curl all the way up' },
    // Same tuck rule as BICEP (flare_rise / FLARE_RISE_MAX, while the elbow
    // is under FLARE_JUDGE_BELOW); see curlTuckChecks above.
    ...curlTuckChecks(fmtDeg),
    tempoCheck('Controlled lowering'),
    INJURY,
  ],
  // Wrist trail = the dumbbell's arc; the elbow line is set with the arms
  // hanging and frozen through the rep, so an elbow swinging forward shows.
  overlay: { trail: true, refLine: { kind: 'elbow-vertical', label: 'Elbow line' } },
};

// --------------------------------------------------------- bench family
// rest UP when elbow > REST_THR, work DOWN when elbow < WORK_THR (30 % in from
// each end of the calibrated DEPTH..LOCKOUT range). No AdaptiveRange.
// Flare is judged as the engine does it: elbow path vs the reference recording
// (flare_dev, in sd), only in the bottom of the rep and only while the camera
// sits where the reference was filmed (flare_view_ok).
function bench(title) {
  return {
    title,
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: true,
    workIsUp: false,
    primary: {
      key: 'elbow', label: 'Elbow angle', unit: '°', axis: [0, 180],
      rest: P => P.REST_THR, work: P => P.WORK_THR, restLabel: 'Arms up', workLabel: 'Depth',
    },
    phases: [
      { id: 'rest', label: 'Arms locked' },
      { id: 'toWork', label: 'Lower' },
      { id: 'hold', label: 'At the chest' },
      { id: 'return', label: 'Press up' },
    ],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P) => (v <= P.WORK_THR || v >= P.LOCKOUT - 10 ? 'good' : 'neutral') },
      { key: 'flare_dev', label: 'Elbow path', unit: ' sd', joint: 'shoulder',
        value: (M, P) => (M.flare_view_ok > 0.5 && M.elbow < P.WORK_THR ? M.flare_dev : null),
        tone: (v, P) => atMost(P.FLARE_MARGIN)(v) },
      { key: 'wrist_stack', label: 'Wrist over elbow', unit: '%', joint: 'wrist', value: pct('wrist_stack'),
        tone: (v, P) => atMost(P.WRIST_STACK_MAX * 100)(v) },
    ],
    checks: [
      { id: 'depth', label: 'Bar down to the chest', kind: 'reach', metric: 'elbow', at: 'work',
        good: P => P.WORK_THR, warn: P => P.WORK_THR + 15, fmt: v => `lowest ${fmtDeg(v)}`,
        tip: 'Lower the bar to your chest' },
      { id: 'lockout', label: 'Arms locked at the top', kind: 'reach', metric: 'elbow', at: 'return',
        good: P => P.LOCKOUT - 10, warn: P => P.REST_THR, fmt: v => `top ${fmtDeg(v)}`,
        tip: 'Press all the way up' },
      { id: 'tucked', label: 'Elbows tucked at the bottom', kind: 'limit', metric: 'flare_dev', dir: 'max',
        when: (M, P) => M.flare_view_ok > 0.5 && M.elbow < P.WORK_THR,
        good: P => P.FLARE_MARGIN, warn: P => P.FLARE_MARGIN + 1, fmt: v => `max ${v.toFixed(1)} sd`,
        naText: 'needs side view', tip: 'Tuck your elbows in at the bottom' },
      { id: 'wrists', label: 'Wrists stacked over elbows', kind: 'limit', metric: 'wrist_stack', dir: 'max',
        good: P => P.WRIST_STACK_MAX, warn: P => P.WRIST_STACK_MAX + 0.03, fmt: v => `max ${fmtPct(v)}`,
        tip: 'Keep your wrists over your elbows' },
      tempoCheck('Controlled lowering'),
      INJURY,
    ],
    overlay: ARM_OVERLAY,
  };
}

// Flat bench (engine `steady` build, exercise_specs.py): the rep counter reads
// elbow_rep, the median of the last REP_MEDIAN_FRAMES elbow angles, so the
// chart follows that signal (raw elbow from an engine that doesn't send it).
// TUCK ELBOWS fires only once the flare has held TUCK_FRAMES (8) frames in a
// row; the tuck check asks for the same run, so a one-frame jump of a
// foreshortened arm fails neither.
const BENCH_FLAT = (() => {
  const b = bench('Bench press');
  return {
    ...b,
    viewHint: SIDE_HINT,
    primary: { ...b.primary, key: 'elbow_rep', fallbackKey: 'elbow' },
    phases: [
      { id: 'rest', label: 'Arms up' },
      { id: 'toWork', label: 'Lower' },
      { id: 'hold', label: 'Chest' },
      { id: 'return', label: 'Press up' },
    ],
    // Elbow path is judged at the bottom only, and only from the camera end
    // the reference was filmed from (flare_view_ok): say which, not "not seen".
    readings: b.readings.map(r => (r.key === 'flare_dev'
      ? { ...r, note: M => (M.flare_view_ok > 0.5 ? 'at the chest' : 'other camera angle') } : r)),
    // flare_dev under 0 = the elbows sit closer in than the reference's. The
    // reference is a 45-degree view, so a true side view isn't judged either.
    checks: b.checks.map(c => (c.id === 'tucked'
      ? { ...c, sustain: 8, fmt: v => (v <= 0 ? 'in close' : `out ${v.toFixed(1)} sd`),
        naText: 'not judged from this angle' } : c)),
    // The spec's phase prompts (where you are in the rep, not a fault):
    // neutral coach tone. STACK WRISTS OVER ELBOWS is a real form cue.
    prompts: ['ARMS LOCKED (LOWER SLOWLY)', 'LOWER TO CHEST', 'PRESS UP'],
  };
})();

// Incline / decline: the engine's robust build now runs the flat bench's
// rules for them too (elbow_rep median counter, TUCK ELBOWS after 8 frames in
// a row), so they share BENCH_FLAT's chart, checks and phase prompts. Their own
// engine changes need nothing here: UNEVEN PRESS has no HUD check, and
// DECLINE's raised WORK_THR (115) arrives with /exercises params, so its depth
// line and "Bar down to the chest" check follow it.
const benchAngled = title => ({ ...BENCH_FLAT, title });

export const HUD_EXTRA = {
  // ------------------------------------------------------------------ PLANK
  // Hold, no reps (no RepPhase): driven by holdTracker.js. Hips are judged
  // against the straight line (engine sag: the higher of the shoulder-knee and
  // shoulder-ankle bends, smoothed) - sag (hips below) > SAG_MAX is the injury
  // cue, pike (above) > PIKE_MAX the coaching one - knees against KNEE_MIN,
  // and only once the body is flat and settled (SETTLE_FRAMES), as the engine
  // does; the timer runs on the server's plankHoldDelta. Newer engines send
  // judged = 0 when the camera is not side-on (yaw, body line tilt, legs
  // hidden): the engine skips those cues then, so the checks wait (when) and
  // the hip / knee readings show "side view only". Older engines (no
  // judged): always judged.
  PLANK: {
    title: 'Plank',
    viewHint: SIDE_HINT,
    hold: true,
    // The engine's only neutral prompt (white; the timer waits meanwhile).
    prompts: ['GET INTO PLANK POSITION'],
    restStage: null,
    workStage: null,
    workLow: null,
    workIsUp: null,
    primary: {
      // Charted as hip HEIGHT (minus the engine's signed sag) so up on the
      // chart is up on the body: + = piked above the line, - = sagging. The
      // higher line goes in `work`: LiveChart flips the axis when work < rest.
      key: 'sag', label: 'Hips vs straight line', unit: '°', axis: [-40, 40], scale: -1,
      rest: P => -P.SAG_MAX, work: P => P.PIKE_MAX, restLabel: 'Sag limit', workLabel: 'Pike limit',
    },
    phases: [
      { id: 'setup', label: 'Get into position' },
      { id: 'hold', label: 'Hold' },
      { id: 'break', label: 'Break' },
    ],
    readings: [
      // Not side-on (judged 0): no value, no overlay marker, a muted note.
      { key: 'sag', label: 'Hips', unit: '°', joint: 'hip', note: 'side view only',
        value: M => (M.judged !== 0 && Number.isFinite(M.sag) ? -M.sag : null),
        tone: (v, P) => (v < -P.SAG_MAX ? 'bad' : v > P.PIKE_MAX ? 'warn' : 'good') },
      { key: 'knee', label: 'Knee angle', unit: '°', joint: 'knee', note: 'side view only',
        value: M => (M.judged !== 0 && Number.isFinite(M.knee) ? M.knee : null),
        tone: (v, P) => (v >= P.KNEE_MIN ? 'good' : 'warn') },
      // holdTracker fills this one from the hold timer.
      { key: 'holdS', label: 'Hold time', unit: ' s', joint: null, tone: () => 'neutral' },
    ],
    // Hold checks are evaluated over the last few seconds of the hold
    // (holdTracker.HOLD_WINDOW_S) and over the whole hold for the score.
    checks: [
      { id: 'noSag', label: "Hips don't sag", kind: 'holdLimit', metric: 'sag', dir: 'max',
        good: P => P.SAG_MAX, fmt: v => `${fmtDeg(Math.abs(v))} ${v > 0 ? 'below' : 'above'}`,
        when: M => M.judged !== 0, tip: 'Squeeze your glutes, hips up to the line', weight: 1.5 },
      { id: 'noPike', label: 'Hips not piked up', kind: 'holdLimit', metric: 'sag', dir: 'min',
        good: P => -P.PIKE_MAX, fmt: v => `${fmtDeg(Math.abs(v))} ${v > 0 ? 'below' : 'above'}`,
        when: M => M.judged !== 0, tip: 'Lower your hips into a straight line' },
      { id: 'knees', label: 'Knees straight', kind: 'holdLimit', metric: 'knee', dir: 'min',
        good: P => P.KNEE_MIN, fmt: fmtDeg, when: M => M.judged !== 0, tip: 'Straighten your knees' },
      { id: 'holding', label: 'Holding steady', kind: 'holdTime', fmt: fmtS },
    ],
    // The dashed shoulder-to-ankle body line (useWorkoutHud's OVERLAY sets the same).
    overlay: { trail: false, refLine: { kind: 'body-line', label: 'Body line' } },
  },

  // -------------------------------------------------------------------- DIP
  // RepPhase: rest UP when elbow > UP_STATE (150), work DOWN when elbow <
  // TARGET + BUFFER (~82), AdaptiveRange on the elbow (min_range 35).
  // shoulder_height (engine _dip_height) = shoulder height above the elbow in
  // upper-arm lengths: 1 arms locked out, 0 upper arm parallel to the floor,
  // negative = shoulder below the elbow; it reads the same from any side.
  // Depth (engine _dip_deep): elbow under TARGET + BUFFER OR shoulder_height
  // down to DEPTH_HEIGHT_MAX. Too deep (engine TOO DEEP (SHOULDER RISK),
  // orange): shoulder_height under DEEP_HEIGHT_MIN, judged side-on only (yaw
  // >= SIDE_YAW_MIN). Older engines (no shoulder_height): elbow depth only, and
  // the too-deep check reads "needs side view".
  DIP: {
    title: 'Tricep dip',
    viewHint: SIDE_HINT,
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: true,
    workIsUp: false,
    primary: {
      key: 'elbow', label: 'Elbow angle', unit: '°', axis: [30, 180],
      rest: P => P.UP_STATE, work: P => P.TARGET + P.BUFFER, restLabel: 'Arms straight', workLabel: 'Depth',
      adaptive: { workHigh: false, minRange: 35, frac: 0.3, decay: 0.997 },
    },
    phases: [
      { id: 'rest', label: 'Arms straight' },
      { id: 'toWork', label: 'Lower' },
      { id: 'hold', label: 'Bottom' },
      { id: 'return', label: 'Press up' },
    ],
    // The engine's phase prompts (where you are in the rep, not a fault).
    prompts: ['READY', 'GO LOWER', 'PRESS UP'],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P, M) => (dipDeep({ ...M, elbow: v }, P) || v >= P.UP_STATE ? 'good' : 'neutral') },
      // Upper arm to the floor in degrees: 90 arms straight, 0 level, minus = below level.
      { key: 'shoulder_height', label: 'Upper arm to floor', unit: '°', joint: 'shoulder',
        value: M => (fin(M.shoulder_height) ? armDeg(M.shoulder_height) : null),
        tone: (v, P, M) => (dipTooDeepJudged(M, P) && M.shoulder_height < P.DEEP_HEIGHT_MIN ? 'warn'
          : fin(P.DEPTH_HEIGHT_MAX) && M.shoulder_height <= P.DEPTH_HEIGHT_MAX ? 'good' : 'neutral') },
    ],
    checks: [
      { id: 'depth', label: 'Lower to depth', kind: 'reach', metric: 'elbow', at: 'work',
        good: P => P.TARGET + P.BUFFER, warn: P => P.TARGET + 2 * P.BUFFER, fmt: v => `lowest ${fmtDeg(v)}`,
        // From the front or behind the elbow angle misreads the depth; the
        // upper arm reaching level passes it too, as in the engine.
        alt: { metric: 'shoulder_height', good: P => P.DEPTH_HEIGHT_MAX, fmt: v => `upper arm ${fmtArm(v)}` },
        // Filmed from behind both can read a correct dip 100-125° / above level: a miss
        // there is "not judged" (repTracker reach `when`), a pass still counts.
        when: (M, P, f) => !(f && f.behind), naText: 'not judged from behind',
        tip: 'Lower until your upper arms are level' },
      { id: 'notTooDeep', label: 'Not too deep', kind: 'limit', metric: 'shoulder_height',
        dir: 'min', when: dipTooDeepJudged, sustain: 3,
        good: P => P.DEEP_HEIGHT_MIN, warn: P => P.DEEP_HEIGHT_MIN - 0.2, fmt: fmtArm,
        naText: 'needs side view', tip: 'Stop when your upper arms are about level' },
      { id: 'lockout', label: 'Arms straight at the top', kind: 'reach', metric: 'elbow', at: 'return',
        good: P => P.UP_STATE, warn: P => P.UP_STATE - 15, fmt: v => `top ${fmtDeg(v)}`,
        tip: 'Press all the way up' },
      tempoCheck('Controlled lowering'),
    ],
    overlay: { trail: 'shoulder', refLine: null },
  },

  // ----------------------------------------------------------------- PUSHUP
  // RepPhase (engine _pushup_deep / _pushup_top): work DOWN when elbow <
  // TARGET + BUFFER (~85) OR the shoulders are down to DROP_DEPTH_MAX (60%) of
  // their height above the hands at the top with the elbow under
  // DROP_ELBOW_MAX; rest UP when elbow > UP_STATE (150) OR within LOCKOUT_SOFT
  // of it with the shoulders back to DROP_TOP_MIN (90%). `drop` (shoulder
  // height above the hands / at the top) reads the same from any camera
  // angle; the 2D elbow does not (45-deg camera: 108-141° with the chest
  // down). The chart keeps the elbow, so it also works against an older
  // engine that sends no `drop`. Hip line on the signed sag (+ = hips below
  // the shoulder-knee line), limit 180 - HIP_MIN = 30, and elbow flare
  // (judged only with the elbows bent under FLARE_JUDGE_BELOW): both need the
  // body seen from the side or at an angle (shoulder yaw >= BODY_YAW_MIN).
  PUSHUP: {
    title: 'Push-up',
    viewHint: SIDE_HINT,
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: true,
    workIsUp: false,
    primary: {
      key: 'elbow', label: 'Elbow angle', unit: '°', axis: [30, 180],
      rest: P => P.UP_STATE, work: P => P.TARGET + P.BUFFER, restLabel: 'Arms straight', workLabel: 'Depth',
    },
    phases: [
      { id: 'rest', label: 'Arms straight' },
      { id: 'toWork', label: 'Lower' },
      { id: 'hold', label: 'Bottom' },
      { id: 'return', label: 'Push up' },
    ],
    // The engine's phase prompts (where you are in the rep, not a fault).
    prompts: ['ARMS EXTENDED (LOWER DOWN)', 'GO LOWER', 'PUSH BACK UP'],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P, M) => (pushupDeep({ ...M, elbow: v }, P) || v >= P.UP_STATE ? 'good' : 'neutral') },
      // Shoulder height above the hands, % of the top: the depth signal that
      // reads the same from any side.
      { key: 'drop', label: 'Shoulder height', unit: '%', joint: null, value: pct('drop'),
        tone: (v, P) => (fin(P.DROP_DEPTH_MAX) && v <= P.DROP_DEPTH_MAX * 100 ? 'good' : 'neutral') },
      { key: 'sag', label: 'Hip sag', unit: '°', joint: 'hip',
        value: (M, P) => (fin(M.sag) && pushupSideJudged(M, P) ? Math.max(0, M.sag) : null),
        tone: (v, P) => atMost(180 - P.HIP_MIN, 180 - P.HIP_MIN + 10)(v) },
      { key: 'flare', label: 'Elbow flare', unit: '°', joint: 'shoulder',
        value: (M, P) => (fin(M.flare) && pushupSideJudged(M, P) ? M.flare : null),
        tone: (v, P, M) => (pushupFlareJudged(M, P) ? atMost(P.FLARE_MAX, P.FLARE_MAX + 10)(v) : 'neutral') },
    ],
    checks: [
      // Depth by either signal, like the engine's counter: the elbow angle,
      // or (alt) the shoulders down to DROP_DEPTH_MAX of their top height.
      { id: 'depth', label: 'Chest down to depth', kind: 'reach', metric: 'elbow', at: 'work',
        good: P => P.TARGET + P.BUFFER, warn: P => P.TARGET + P.BUFFER + 15, fmt: v => `lowest ${fmtDeg(v)}`,
        alt: { metric: 'drop', good: P => P.DROP_DEPTH_MAX, fmt: v => `shoulders at ${fmtPct(Math.max(0, v))}` },
        tip: 'Lower your chest further' },
      { id: 'lockout', label: 'Arms straight at the top', kind: 'reach', metric: 'elbow', at: 'return',
        good: P => P.UP_STATE, warn: P => P.UP_STATE - 15, fmt: v => `top ${fmtDeg(v)}`,
        tip: 'Push all the way up' },
      { id: 'bodyLine', label: 'Body stays in a line', kind: 'limit', metric: 'sag', dir: 'max',
        when: (M, P) => pushupSideJudged(M, P) && !M.kneeling,
        good: P => 180 - P.HIP_MIN, warn: P => 180 - P.HIP_MIN + 10, naText: 'needs side view',
        fmt: v => (v > 0 ? `hips ${fmtDeg(v)} low` : 'hips level'), tip: "Brace your core, don't let your hips drop" },
      { id: 'tucked', label: 'Elbows tucked', kind: 'limit', metric: 'flare', dir: 'max',
        when: pushupFlareJudged, naText: 'needs side view',
        good: P => P.FLARE_MAX, warn: P => P.FLARE_MAX + 10, fmt: v => `max ${fmtDeg(v)}`,
        tip: 'Tuck your elbows closer to your body' },
      tempoCheck('Controlled lowering'),
      INJURY,
    ],
    overlay: { trail: 'shoulder', refLine: null },
  },

  // ----------------------------------------------------------------- PULLUP
  // RepPhase (app build): work UP at the top = on the bar (hands above the
  // elbows for BAR_FRAMES frames) and the elbow under TARGET_TOP + BUFFER OR
  // pull_height under TOP_HEIGHT (0.30: shoulders within 30 % of a hang height
  // of the hands); rest DOWN at a full hang = elbow over HANG_ELBOW (140) AND
  // pull_height over HANG_HEIGHT (0.90). Fixed thresholds. Charted as
  // shoulder_rise = 1 - pull_height (0 at the hang, 100 % with the shoulders
  // up at the hands), the reel's "shoulder height above the hang": it reads
  // the same from the front, back and side; the elbow angle doesn't.
  // No injury check: the engine has no injury rule for pull-ups.
  PULLUP: {
    title: 'Pull-up',
    restStage: 'DOWN',
    workStage: 'UP',
    workLow: false,
    workIsUp: true,
    primary: {
      key: 'shoulder_rise', label: 'Shoulder rise', unit: '%', axis: [0, 120], scale: 100,
      rest: P => (1 - P.HANG_HEIGHT) * 100, work: P => (1 - P.TOP_HEIGHT) * 100,
      restLabel: 'Hang', workLabel: 'Top',
    },
    phases: [
      { id: 'rest', label: 'Hang' },
      { id: 'toWork', label: 'Pull' },
      { id: 'hold', label: 'Top' },
      { id: 'return', label: 'Lower' },
    ],
    // The spec's phase prompts (where you are in the rep, not a fault).
    prompts: ['DEAD HANG', 'GRAB THE BAR', 'PULL HIGHER', 'LOWER SLOWLY'],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P) => (v <= P.TARGET_TOP + P.BUFFER || v >= P.HANG ? 'good' : 'neutral') },
      { key: 'shoulder_rise', label: 'Shoulder rise', unit: '%', joint: 'shoulder', value: pct('shoulder_rise'),
        tone: (v, P) => (v >= (1 - P.TOP_HEIGHT) * 100 ? 'good' : 'neutral') },
    ],
    checks: [
      // Shoulders up to within TOP_HEIGHT of the hands (chin over the bar).
      { id: 'height', label: 'Chin over the bar', kind: 'reach', metric: 'shoulder_rise', at: 'work',
        good: P => 1 - P.TOP_HEIGHT, warn: () => 0.55,
        // The engine's "HALF REP - CHIN OVER THE BAR" marks the attempt warn.
        fmt: v => `shoulders ${fmtPct(v)} up`, halfRep: true, tip: 'Pull higher, chin over the bar' },
      // Back down to HANG_HEIGHT of the hang (the engine's rest line).
      { id: 'hang', label: 'Full hang at the bottom', kind: 'reach', metric: 'shoulder_rise', at: 'return',
        good: P => 1 - P.HANG_HEIGHT, warn: () => 0.25,
        fmt: v => (v <= 0.03 ? 'dead hang' : `${fmtPct(v)} above the hang`),
        tip: 'Straighten your arms at the bottom' },
      tempoCheck('Controlled lowering'),
    ],
    // Shoulder trail = the body's path up and down; the centre line (frozen
    // during a rep, useWorkoutHud's OVERLAY row) shows swinging / kipping.
    overlay: { trail: 'shoulder', refLine: { kind: 'centre', label: 'Centre' } },
  },

  // ------------------------------------------------------------------ TWIST
  // RepPhase on turn_pos (signed shoulder width, rescaled to the user's own
  // running swing; 0.5 until it spans TWIST_MIN_SWING): rest SIDE_A when
  // turn_pos > TWIST_HIGH, work SIDE_B when < TWIST_LOW. One rep = one full
  // side-to-side twist. Front-on (the engine's `front`: hips spread wider than
  // FRONT_HIP_WIDTH) turn_pos follows the hands instead of the shoulders.
  // Posture, as the engine's rules: judged only side-on with a readable
  // torso-thigh angle (posture_seen); LEAN BACK MORE = core under
  // TARGET_POSTURE - BUFFER and the torso (lean, degrees from vertical) under
  // LEAN_MIN; SITTING TOO FAR BACK = core over TARGET_POSTURE + BUFFER and lean
  // over LEAN_MAX. The checks grade the torso lean (the part a trainer
  // corrects); the torso-thigh angle only colours its reading. No injury
  // check: the engine has no red cue for twists.
  TWIST: {
    title: 'Russian twist',
    viewHint: SIDE_HINT,
    // No phase prompts: both orange cues are posture faults.
    prompts: [],
    restStage: 'SIDE_A',
    workStage: 'SIDE_B',
    workLow: true,
    workIsUp: false,
    primary: {
      key: 'turn_pos', label: 'Twist', unit: '%', axis: [0, 100], scale: 100,
      rest: P => P.TWIST_HIGH * 100, work: P => P.TWIST_LOW * 100, restLabel: 'One side', workLabel: 'Other side',
    },
    phases: [
      { id: 'rest', label: 'One side' },
      { id: 'toWork', label: 'Twist across' },
      { id: 'hold', label: 'Other side' },
      { id: 'return', label: 'Twist back' },
    ],
    readings: [
      { key: 'lean', label: 'Torso lean back', unit: '°', joint: 'shoulder',
        tone: (v, P, M) => (!twistPostureSeen(M) ? 'neutral'
          : v < P.LEAN_MIN || v > P.LEAN_MAX ? 'warn' : 'good') },
      { key: 'core', label: 'Torso-thigh angle', unit: '°', joint: 'hip',
        tone: (v, P, M) => (!twistPostureSeen(M) ? 'neutral'
          : Math.abs(v - P.TARGET_POSTURE) <= P.BUFFER ? 'good'
            : (v < P.TARGET_POSTURE && M.lean < P.LEAN_MIN) || (v > P.TARGET_POSTURE && M.lean > P.LEAN_MAX)
              ? 'warn' : 'neutral') },
      { key: 'turn_pos', label: 'Twist position', unit: '%', joint: 'wrist', value: pct('turn_pos'),
        tone: () => 'neutral' },
    ],
    checks: [
      { id: 'both', label: 'Twist to both sides', kind: 'counted' },
      { id: 'lean', label: 'Leaning back enough', kind: 'limit', metric: 'lean', dir: 'min',
        when: twistPostureSeen, sustain: 3, naText: 'needs side view',
        good: P => P.LEAN_MIN, warn: P => P.LEAN_MIN - 3,
        fmt: v => `${fmtDeg(v)} back`, tip: 'Lean back into a V' },
      { id: 'back', label: 'Not sitting too far back', kind: 'limit', metric: 'lean', dir: 'max',
        when: twistPostureSeen, sustain: 3, naText: 'needs side view',
        good: P => P.LEAN_MAX, warn: P => P.LEAN_MAX + 10,
        fmt: v => `${fmtDeg(v)} back`, tip: 'Sit up a little' },
    ],
    // Wrist trail = the hands' sweep from side to side; the centre line is set
    // through the shoulders on one side and frozen through the twist, so the
    // hands should cross it both ways.
    overlay: { trail: true, refLine: { kind: 'centre', label: 'Centre' } },
  },

  HAMMER,

  BENCH: BENCH_FLAT,
  INCLINE: benchAngled('Incline bench press'),
  DECLINE: benchAngled('Decline bench press'),

  // -------------------------------------------------------------------- FLY
  // RepPhase on hand spread (wrist-to-wrist, torso lengths): rest OPEN when
  // spread > open_thr, work CLOSED when < squeeze_thr, with the torso upright
  // (upright >= UPRIGHT_MIN) and the hands up at the chest (hands_up >=
  // HANDS_MIN). Both lines are learned from the lifter's own range once it
  // spans FLY_MIN_RANGE (squeeze 30% in from the closest, open 30% in from the
  // widest but never under REST_THR), else WORK_THR / REST_THR; the engine
  // sends them (squeeze_thr, open_thr) and the gaps to them (squeeze_gap,
  // open_gap), so the checks grade against the same lines as the counter.
  // The elbow bend is judged only with the arms out near the widest point
  // (arc_judged): at the squeeze a front camera looks down the forearms.
  // No injury check: the engine's only red cue (TOO WIDE) is legacy-only,
  // because opening too far happens in depth, which one camera cannot see.
  // Opening is the lowering half (the stack drops), so workIsUp is true.
  FLY: {
    title: 'Chest fly',
    // The engine's phase prompts (orange / yellow), not faults.
    prompts: ['SQUEEZE CHEST TOGETHER', 'OPEN SLOWLY, CONTROL THE STRETCH'],
    restStage: 'OPEN',
    workStage: 'CLOSED',
    workLow: true,
    workIsUp: true,
    primary: {
      key: 'spread', label: 'Hand spread', unit: '%', axis: [0, 140], scale: 100,
      rest: P => P.REST_THR * 100, work: P => P.WORK_THR * 100, restLabel: 'Open', workLabel: 'Squeeze',
      adaptive: { workHigh: false, minRange: 50, frac: 0.3, decay: 0.997, restLimit: 'REST_THR' },
    },
    phases: [
      { id: 'rest', label: 'Arms open' },
      { id: 'toWork', label: 'Bring together' },
      { id: 'hold', label: 'Squeeze' },
      { id: 'return', label: 'Open slowly' },
    ],
    readings: [
      { key: 'spread', label: 'Hand spread', unit: '%', joint: 'wrist', value: pct('spread'),
        tone: (v, P, M) => ((fin(M.squeeze_gap) ? M.squeeze_gap <= 0 : v <= P.WORK_THR * 100) ? 'good' : 'neutral') },
      { key: 'elbow_both', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P, M) => (M.arc_judged === 0 ? 'neutral' : atLeast(P.ELBOW_MIN, P.ELBOW_MIN - 15)(v)) },
    ],
    checks: [
      { id: 'squeeze', label: 'Hands meet in the middle', kind: 'reach', metric: 'squeeze_gap', at: 'work',
        good: () => 0, warn: () => 0.1,
        fmt: v => (v <= 0 ? 'hands together' : `${Math.round(v * 100)}% short`),
        tip: 'Bring your hands all the way together' },
      { id: 'stretch', label: 'Open to a full stretch', kind: 'reach', metric: 'open_gap', at: 'return',
        good: () => 0, warn: () => -0.1,
        fmt: v => (v >= 0 ? 'full stretch' : `${Math.round(-v * 100)}% short`),
        tip: 'Open your arms wider' },
      // sustain 5 = the engine's fault log streak (FAULT_MIN_STREAK).
      { id: 'arc', label: 'Elbows hold the arc', kind: 'limit', metric: 'elbow_both', dir: 'min',
        when: M => M.arc_judged !== 0, sustain: 5,
        good: P => P.ELBOW_MIN, warn: P => P.ELBOW_MIN - 15, fmt: v => `min ${fmtDeg(v)}`,
        naText: 'arms not seen open', tip: "Keep the elbow bend fixed, don't press" },
      tempoCheck('Controlled opening'),
    ],
    // Wrist trail = the hands' arc; the centre line (frozen through the rep)
    // is where they should meet.
    overlay: { trail: true, refLine: { kind: 'centre', label: 'Centre' } },
  },

  // --------------------------------------------------------------- DEADLIFT
  // RepPhase on torso incline (degrees forward of vertical, read from any
  // view): rest UP when incline < INCL_TOP (25), work DOWN when > INCL_BOTTOM
  // (45), AdaptiveRange (work high, min_range 35). The set starts on the floor
  // (work stage). Lean-back at lockout, as the engine's rule: knees past
  // LOCK_KNEE_MIN and the signed back lean past BACK_LEAN_MAX or the hips
  // pushed HIP_THRUST_MAX torso lengths in front of the feet (hip_thrust). Both
  // are only read side-on (side_on; back_lean and hip_thrust are 0 otherwise).
  DEADLIFT: {
    title: 'Deadlift',
    viewHint: SIDE_HINT,
    // The engine's phase prompts (white / orange / yellow), not faults.
    prompts: ['LOCKED OUT - RESET', 'HINGE LOWER TO THE BAR', 'DRIVE HIPS THROUGH'],
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: false,
    workIsUp: false,
    primary: {
      key: 'incline', label: 'Torso tilt', unit: '°', axis: [0, 90],
      rest: P => P.INCL_TOP, work: P => P.INCL_BOTTOM, restLabel: 'Lockout', workLabel: 'Floor',
      adaptive: { workHigh: true, minRange: 35, frac: 0.3, decay: 0.997 },
    },
    phases: [
      { id: 'rest', label: 'Stand tall' },
      { id: 'toWork', label: 'Hinge down' },
      { id: 'hold', label: 'Bar at the floor' },
      { id: 'return', label: 'Drive up' },
    ],
    readings: [
      { key: 'incline', label: 'Torso tilt', unit: '°', joint: 'shoulder',
        tone: (v, P) => (v <= P.INCL_TOP || v >= P.INCL_BOTTOM ? 'good' : 'neutral') },
      { key: 'hip', label: 'Hip angle', unit: '°', joint: 'hip', tone: () => 'neutral' },
      { key: 'knee', label: 'Knee angle', unit: '°', joint: 'knee',
        tone: (v, P) => (v >= P.LOCK_KNEE_MIN ? 'good' : 'neutral') },
    ],
    checks: [
      { id: 'lockout', label: 'Stand fully upright', kind: 'reach', metric: 'incline', at: 'return',
        good: P => P.INCL_TOP, warn: P => P.INCL_TOP + 10, fmt: v => `top ${fmtDeg(v)} tilt`,
        tip: 'Finish standing tall, hips through' },
      { id: 'depth', label: 'Bar back to the floor', kind: 'reach', metric: 'incline', at: 'work',
        good: P => P.INCL_BOTTOM, warn: P => P.INCL_BOTTOM - 10, fmt: v => `${fmtDeg(v)} tilt`,
        tip: 'Hinge all the way down to the bar' },
      { id: 'noLeanBack', label: "Don't lean back at the top", kind: 'limit', metric: 'back_lean', dir: 'max',
        when: deadliftLockoutSideOn, sustain: 3,
        good: P => P.BACK_LEAN_MAX, warn: P => P.BACK_LEAN_MAX + 10,
        fmt: v => (v > 0 ? `${fmtDeg(v)} back` : 'upright'), naText: 'needs side view',
        tip: "Stand tall, don't lean back" },
      { id: 'hipsThrough', label: 'Hips over your feet at the top', kind: 'limit', metric: 'hip_thrust', dir: 'max',
        when: (M, P) => fin(P.HIP_THRUST_MAX) && deadliftLockoutSideOn(M, P), sustain: 3,
        good: P => P.HIP_THRUST_MAX, warn: P => P.HIP_THRUST_MAX + 0.08,
        fmt: v => (v > 0.05 ? `hips ${Math.round(v * 100)}% ahead` : 'stacked'), naText: 'needs side view',
        tip: "Squeeze your glutes, don't push your hips past your feet" },
      tempoCheck('Controlled lowering'),
      INJURY,
    ],
    overlay: { trail: true, refLine: { kind: 'centre', label: 'Bar line' } },
  },

  // -------------------------------------------------------------------- RDL
  // RepPhase on torso incline (degrees forward of vertical, read from any view,
  // as DEADLIFT): rest UP when incline < INCL_TOP (25) or, in profile, the hip
  // angle past REST_THR; work DOWN when incline > INCL_BOTTOM (45). Fixed
  // thresholds. Too low (hip under HIP_FLOOR) and squatting (knee under
  // KNEE_SQUAT_MAX) are judged in profile only (the engine's profile metric:
  // shoulders overlapping, 2D lean matching the incline, knee and ankle seen);
  // an older engine without it judges them side-on (shoulder_spread under
  // SIDE_ON_MAX_SPREAD) against KNEE_MIN. Lean-back: knees past LOCK_KNEE_MIN
  // with the torso up (incline under INCL_BOTTOM), signed back lean past
  // LEAN_BACK_MAX (0 unless side-on).
  RDL: {
    title: 'Romanian deadlift',
    viewHint: SIDE_HINT,
    // The engine's phase prompts (white / orange / yellow), not faults.
    prompts: ['STANDING TALL - RESET', 'PUSH HIPS BACK FURTHER', 'SQUEEZE GLUTES, STAND UP'],
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: false,
    workIsUp: false,
    primary: {
      key: 'incline', label: 'Torso tilt', unit: '°', axis: [0, 110],
      rest: P => P.INCL_TOP, work: P => P.INCL_BOTTOM, restLabel: 'Standing', workLabel: 'Hinge',
    },
    phases: [
      { id: 'rest', label: 'Stand tall' },
      { id: 'toWork', label: 'Hips back' },
      { id: 'hold', label: 'Hamstring stretch' },
      { id: 'return', label: 'Squeeze up' },
    ],
    readings: [
      { key: 'incline', label: 'Torso tilt', unit: '°', joint: 'shoulder',
        tone: (v, P) => (v <= P.INCL_TOP || v >= P.INCL_BOTTOM ? 'good' : 'neutral') },
      { key: 'hip', label: 'Hip angle', unit: '°', joint: 'hip',
        tone: (v, P, M) => ((fin(M.profile) ? M.profile > 0 : M.shoulder_spread < P.SIDE_ON_MAX_SPREAD)
          && v < P.HIP_FLOOR ? 'bad' : 'neutral') },
      { key: 'knee', label: 'Knee angle', unit: '°', joint: 'knee',
        tone: (v, P, M) => (fin(M.profile) && !(M.profile > 0) ? 'neutral'
          : atLeast((fin(P.KNEE_SQUAT_MAX) ? P.KNEE_SQUAT_MAX : P.KNEE_MIN) + 10,
            fin(P.KNEE_SQUAT_MAX) ? P.KNEE_SQUAT_MAX : P.KNEE_MIN)(v)) },
    ],
    checks: [
      { id: 'depth', label: 'Hips back to depth', kind: 'reach', metric: 'incline', at: 'work',
        good: P => P.INCL_BOTTOM, warn: P => P.INCL_BOTTOM - 10, fmt: v => `${fmtDeg(v)} tilt`,
        tip: 'Push your hips back further' },
      { id: 'lockout', label: 'Stand all the way up', kind: 'reach', metric: 'incline', at: 'return',
        good: P => P.INCL_TOP, warn: P => P.INCL_TOP + 10, fmt: v => `top ${fmtDeg(v)} tilt`,
        tip: 'Finish tall, squeeze your glutes' },
      { id: 'notTooLow', label: 'Back stays flat (not too low)', kind: 'limit', metric: 'hip', dir: 'min',
        when: (M, P) => (fin(M.profile) ? M.profile > 0 : M.shoulder_spread < P.SIDE_ON_MAX_SPREAD), sustain: 3,
        good: P => P.HIP_FLOOR, warn: P => P.HIP_FLOOR - 10, fmt: v => `lowest ${fmtDeg(v)}`,
        naText: 'needs side view', tip: 'Stop a little higher, keep your back flat' },
      { id: 'softKnees', label: "Hinge, don't squat", kind: 'limit', metric: 'knee', dir: 'min',
        // sustain 12 = the engine's KNEE_FRAMES (a knee hidden by a plate is
        // drawn bent for up to 10 frames).
        when: M => !fin(M.profile) || M.profile > 0, sustain: 12,
        good: P => (fin(P.KNEE_SQUAT_MAX) ? P.KNEE_SQUAT_MAX : P.KNEE_MIN),
        warn: P => (fin(P.KNEE_SQUAT_MAX) ? P.KNEE_SQUAT_MAX : P.KNEE_MIN) - 10, fmt: v => `min ${fmtDeg(v)}`,
        naText: 'needs side view', tip: 'Keep your knees softly bent, not squatting' },
      { id: 'noLeanBack', label: "Don't lean back at the top", kind: 'limit', metric: 'back_lean', dir: 'max',
        when: (M, P) => M.knee > P.LOCK_KNEE_MIN && (!fin(M.incline) || !fin(P.INCL_BOTTOM) || M.incline < P.INCL_BOTTOM),
        sustain: 3, good: P => P.LEAN_BACK_MAX, warn: P => P.LEAN_BACK_MAX + 10,
        fmt: v => (v > 0 ? `${fmtDeg(v)} back` : 'upright'), tip: "Stand tall, don't lean back" },
      tempoCheck('Controlled lowering'),
      INJURY,
    ],
    // Wrist trail = the bar path, which should slide down the legs; the
    // vertical line is set under the shoulders while standing and frozen
    // through the rep, as DEADLIFT.
    overlay: { trail: true, refLine: { kind: 'centre', label: 'Bar line' } },
  },

  // -------------------------------------------------------------- HIPTHRUST
  // RepPhase on hip_drop_rep: hip_drop (hips below the shoulder-knee line, in
  // torso lengths) with everything past DROP_CAP (0.6) squashed to a quarter,
  // so set-up shuffles don't count. Rest DOWN when > DROP_REST (0.35), work UP
  // when < DROP_WORK (0.12), with an AdaptiveRange over the last 150 frames
  // (min_range 0.2); the chart plots the same signal. The engine's lockout cues
  // need stage UP (here: hips back above DROP_REST past WORK_THR). "Move your
  // feet" (knee outside KNEE_TOP_TARGET +/- KNEE_TOP_TOLERANCE at the top) is
  // judged only side-on (hip_spread < SIDE_ON_HIP_MAX) with knee and ankle in
  // view (feet_seen >= FEET_MIN_VIS): from 45 deg or the foot end the 2D knee
  // angle of a correct lockout reads 140-175 deg.
  HIPTHRUST: {
    title: 'Hip thrust',
    viewHint: SIDE_HINT,
    // The spec's phase prompts (orange default at the bottom, yellow on the
    // way down), not faults. MOVE YOUR FEET is the one real fault cue.
    prompts: ['DRIVE HIPS HIGHER', 'LOWER UNDER CONTROL'],
    restStage: 'DOWN',
    workStage: 'UP',
    workLow: true,
    workIsUp: true,
    primary: {
      key: 'hip_drop_rep', fallbackKey: 'hip_drop', label: 'Hips below line', unit: '%', axis: [-10, 80], scale: 100,
      rest: P => P.DROP_REST * 100, work: P => P.DROP_WORK * 100, restLabel: 'Bottom', workLabel: 'Lockout',
      adaptive: { workHigh: false, minRange: 20, frac: 0.3, decay: 0.997, window: 150 },
    },
    phases: [
      { id: 'rest', label: 'Hips down' },
      { id: 'toWork', label: 'Drive up' },
      { id: 'hold', label: 'Squeeze' },
      { id: 'return', label: 'Lower slowly' },
    ],
    readings: [
      { key: 'hip', label: 'Hip angle', unit: '°', joint: 'hip',
        tone: (v, P, M) => (hipThrustAtTop(M, P) ? 'good' : 'neutral') },
      // Side-on only, like the engine's feet check: from other views the
      // 2D knee angle is not the real one.
      { key: 'knee', label: 'Knee angle', unit: '°', joint: 'knee',
        value: (M, P) => (hipThrustSideOn(M, P) ? M.knee : null), note: () => 'side view only',
        tone: (v, P, M) => (!hipThrustFeetJudged(M, P) ? 'neutral'
          : Math.abs(v - P.KNEE_TOP_TARGET) <= P.KNEE_TOP_TOLERANCE ? 'good' : 'warn') },
      { key: 'hip_drop', label: 'Hips below line', unit: '%', joint: null,
        value: M => (fin(M.hip_drop) ? Math.max(0, M.hip_drop * 100) : null),
        tone: (v, P) => (v <= P.DROP_WORK * 100 ? 'good' : 'neutral') },
    ],
    checks: [
      // Good past halfway between the fixed lines: the adaptive counter takes
      // reps whose top reads 0.15-0.36 when a plate hides the hips or the
      // camera is at 45 deg; short of the bottom line is a miss.
      { id: 'lockout', label: 'Hips all the way up', kind: 'reach', metric: 'hip_drop', at: 'work',
        good: P => (P.DROP_WORK + P.DROP_REST) / 2, warn: P => P.DROP_REST,
        fmt: v => (v <= 0.02 ? 'hips in line' : `${fmtPct(v)} below line`),
        // The engine's "HALF REP - HIPS ALL THE WAY UP" marks the attempt warn.
        halfRep: true, tip: 'Drive your hips all the way up' },
      { id: 'depth', label: 'Lower all the way', kind: 'reach', metric: 'hip_drop', at: 'return',
        good: P => P.DROP_REST, warn: P => P.DROP_REST - 0.08, fmt: v => `${fmtPct(v)} below line`,
        tip: 'Lower your hips fully between reps' },
      // Feet too far out opens the knee past the band (the common miss);
      // the engine's rule is two-sided, so both limits are listed.
      { id: 'shinsOut', label: 'Feet not too far out', kind: 'limit', metric: 'knee', dir: 'max',
        when: hipThrustFeetJudged, sustain: 3, cue: 'MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)',
        good: P => P.KNEE_TOP_TARGET + P.KNEE_TOP_TOLERANCE, warn: P => P.KNEE_TOP_TARGET + P.KNEE_TOP_TOLERANCE + 10,
        fmt: v => `knee ${fmtDeg(v)}`, naText: 'side view only', tip: 'Bring your feet in, shins vertical' },
      { id: 'shinsIn', label: 'Feet not too close', kind: 'limit', metric: 'knee', dir: 'min',
        when: hipThrustFeetJudged, sustain: 3,
        good: P => P.KNEE_TOP_TARGET - P.KNEE_TOP_TOLERANCE, warn: P => P.KNEE_TOP_TARGET - P.KNEE_TOP_TOLERANCE - 10,
        fmt: v => `knee ${fmtDeg(v)}`, naText: 'side view only', tip: 'Move your feet out, shins vertical' },
      tempoCheck('Controlled lowering'),
    ],
    overlay: { trail: 'hip', refLine: { kind: 'shoulder', label: 'Shoulder line' } },
  },

  // --------------------------------------------------------------- PULLDOWN
  // RepPhase: rest UP when elbow > REST_THR (and the hands above the
  // shoulders), work DOWN when elbow < WORK_THR (30 % in from each end of
  // PULL..START) OR the hands are down at chin / chest height with the elbows
  // bent (pulldownPulled, the engine's pd_pulled). Fixed thresholds. Pulling
  // lifts the stack, so the return (eccentric) is the timed "down".
  PULLDOWN: {
    title: 'Lat pulldown',
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: true,
    workIsUp: true,
    primary: {
      key: 'elbow', label: 'Elbow angle', unit: '°', axis: [0, 180],
      rest: P => P.REST_THR, work: P => P.WORK_THR, restLabel: 'Arms up', workLabel: 'Pulled',
    },
    phases: [
      { id: 'rest', label: 'Arms up' },
      { id: 'toWork', label: 'Pull' },
      { id: 'hold', label: 'Squeeze' },
      { id: 'return', label: 'Let it up' },
    ],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P, M) => (pulldownPulled({ ...M, elbow: v }, P) || v >= P.START - 10 ? 'good' : 'neutral') },
      { key: 'torso', label: 'Torso lean', unit: '°', joint: 'hip',
        tone: (v, P) => atMost(P.LEAN_MAX, P.LEAN_MAX + 10)(v) },
    ],
    checks: [
      // Pulled by either signal, like the engine: the elbow angle, or `alt`,
      // the hands' height over the shoulders (a wide grip filmed from behind
      // reads ~95° at the chin, under no elbow line; the hands still reach it).
      { id: 'pull', label: 'Bar down to the chest', kind: 'reach', metric: 'elbow', at: 'work',
        good: P => P.WORK_THR, warn: P => P.WORK_THR + 15, fmt: v => `lowest ${fmtDeg(v)}`,
        alt: { metric: 'hand_height', good: P => P.HAND_PULLED, fmt: fmtHandHeight },
        tip: 'Pull the bar down to your chest' },
      { id: 'stretch', label: 'Arms fully extended at the top', kind: 'reach', metric: 'elbow', at: 'return',
        good: P => P.START - 10, warn: P => P.REST_THR, fmt: v => `top ${fmtDeg(v)}`,
        tip: 'Let your arms straighten at the top' },
      { id: 'upright', label: "Don't lean back", kind: 'limit', metric: 'torso', dir: 'max',
        good: P => P.LEAN_MAX, warn: P => P.LEAN_MAX + 10, fmt: v => `max ${fmtDeg(v)}`,
        tip: 'Sit tall, pull with your back not your body' },
      tempoCheck('Controlled return'),
      INJURY,
    ],
    // Wrist trail = the bar path; the shoulder line is where the hands should
    // arrive (useWorkoutHud's OVERLAY row draws it).
    overlay: { trail: true, refLine: { kind: 'shoulder', label: 'Shoulder line' } },
  },

  // ------------------------------------------------------------------- TBAR
  // RepPhase on hand_drop (both hands' height below the shoulders, torso
  // lengths; squashed above HAND_CAP), with an AdaptiveRange over the last
  // HAND_WINDOW (120) frames (min_range 0.3, frac 0.3): the 2D elbow angle
  // misses rows filmed front-on (163-180 deg) or ending at a plate against the
  // chest (100-140). Until a range is learned the engine uses the fixed elbow
  // lines (rest > START - BUFFER, work < PULL + BUFFER). The engine's cue
  // tests are mirrored below: hands "long" / "pulled" = row_pos (0 at the
  // learned hang, 1 rowed in) under / over HAND_FRAC from each end. Hinge is
  // judged side-on only (spread < HINGE_SIDE_MAX); torso rise is judged while
  // a pull is under way, from the torso at that pull's start (torso_baseline),
  // when that start was a real hinge (<= HANG_MAX).
  TBAR: (() => {
    const learned = M => fin(M.row_pos) && M.row_pos >= 0;
    const handsLong = (M, P) => (learned(M) ? M.row_pos < P.HAND_FRAC : M.elbow > P.START - P.BUFFER);
    const pulled = (M, P) => (learned(M) ? M.row_pos > 1 - P.HAND_FRAC : M.elbow <= P.PULL + P.BUFFER);
    const pulling = (M, P) => !handsLong(M, P) && M.elbow <= P.START - 10;
    const riseJudged = (M, P) => pulling(M, P) && (!fin(P.HANG_MAX) || !(M.torso_baseline > P.HANG_MAX));
    const sideOn = (M, P) => !fin(P.HINGE_SIDE_MAX) || !fin(M.spread) || M.spread < P.HINGE_SIDE_MAX;
    return {
      title: 'T-bar row',
      viewHint: SIDE_HINT,
      // The engine's phase prompts (white / orange / yellow), not faults.
      // HINGE FORWARD MORE (orange) and TORSO RISING (red) are real form cues.
      prompts: ['ARMS EXTENDED - BEGIN ROW', 'ROW HIGHER, ELBOWS BACK', 'LOWER UNDER CONTROL'],
      restStage: 'UP',
      workStage: 'DOWN',
      workLow: true,
      workIsUp: true,
      primary: {
        key: 'hand_drop', label: 'Hands below shoulders', unit: '%', axis: [0, 220], scale: 100,
        restLabel: 'Arms long', workLabel: 'Rowed',
        adaptive: { workHigh: false, minRange: 30, frac: 0.3, decay: 0.997, window: 120 },
      },
      phases: [
        { id: 'rest', label: 'Arms long' },
        { id: 'toWork', label: 'Row' },
        { id: 'hold', label: 'Squeeze' },
        { id: 'return', label: 'Lower slowly' },
      ],
      readings: [
        { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
          tone: (v, P, M) => (pulled(M, P) || (v >= P.START - 10 && handsLong(M, P)) ? 'good' : 'neutral') },
        // Side-on only, like the engine's hinge cue: front-on a hinge toward
        // the camera reads nearly upright.
        { key: 'torso', label: 'Hinge', unit: '°', joint: 'hip',
          value: (M, P) => (sideOn(M, P) ? M.torso : null), note: () => 'side view only',
          tone: (v, P) => atLeast(P.HINGE_MIN, P.HINGE_MIN - 10)(v) },
        { key: 'torso_rise', label: 'Torso rise', unit: '°', joint: 'shoulder',
          value: M => (fin(M.torso_rise) ? Math.max(0, M.torso_rise) : null),
          tone: (v, P, M) => (riseJudged(M, P) ? atMost(P.TORSO_RISE_MAX, P.TORSO_RISE_MAX + 5)(v) : 'neutral') },
      ],
      checks: [
        // A rep only counts once the hands reach the learned "rowed" line.
        { id: 'row', label: 'Handle rowed in', kind: 'counted' },
        { id: 'armsLong', label: 'Arms long at the bottom', kind: 'reach', metric: 'elbow', at: 'return',
          good: P => P.START - 10, warn: P => P.START - P.BUFFER, fmt: v => `bottom ${fmtDeg(v)}`,
          tip: 'Let your arms straighten at the bottom' },
        // sustain 6: the engine's torso lean is an EMA started at 0, so the
        // first ~4 frames of a set read under HINGE_MIN on a good hinge.
        { id: 'hinge', label: 'Stay hinged over', kind: 'limit', metric: 'torso', dir: 'min', when: sideOn, sustain: 6,
          good: P => P.HINGE_MIN, warn: P => P.HINGE_MIN - 10, fmt: v => `min ${fmtDeg(v)}`,
          naText: 'needs side view', tip: 'Hinge forward more' },
        // Front-on the elbow reads straight through the pull, so no pull is
        // seen under way and the rise is not judged (as the engine).
        { id: 'steady', label: 'Torso stays still', kind: 'limit', metric: 'torso_rise', dir: 'max', when: riseJudged,
          good: P => P.TORSO_RISE_MAX, warn: P => P.TORSO_RISE_MAX + 5, fmt: v => `rose ${fmtDeg(Math.max(0, v))}`,
          naText: 'needs side view', tip: "Hold your hinge, don't stand up into the row" },
        tempoCheck('Controlled lowering'),
        INJURY,
      ],
      // Wrist trail = the handle's path up to the torso and back.
      overlay: ARM_OVERLAY,
    };
  })(),

  // ----------------------------------------------------------------- LEGEXT
  // RepPhase on shin_drop (ankle below knee, torso lengths; reads the same
  // side-on or at 45 degrees): rest DOWN when > SHIN_REST (0.75), work UP when
  // < SHIN_WORK (0.40); once the range spans SHIN_MIN_RANGE (0.30) the
  // engine's AdaptiveRange (30 % in from each end, a rep still returning past
  // SHIN_REST): filmed from head height the straight leg reads 0.31-0.72.
  // Full extension (the engine's FULL EXTENSION line): ankle under SHIN_FULL
  // (0.30), or, filmed from the side (knee_judged), the knee at FULL_EXT
  // (knee_short <= 0). A short rep is only judged where the camera can show a
  // full one (ext_judged; face-on from above it can't), and from the front
  // only past SHIN_SHORT, like the engine's EXTEND FULLY. Hips lifting =
  // seat_drift > SEAT_DRIFT_MAX with the torso under SEAT_LEAN_MAX. No injury
  // check: the engine has no red cue for the leg extension.
  LEGEXT: {
    title: 'Leg extension',
    // The engine's phase prompts (orange default at rest, yellow on the way
    // down), not faults. EXTEND FULLY and HIPS LIFTING are the fault cues.
    prompts: ['EXTEND HIGHER', 'LOWER SLOWLY'],
    restStage: 'DOWN',
    workStage: 'UP',
    workLow: true,
    workIsUp: true,
    primary: {
      key: 'shin_drop', label: 'Ankle below knee', unit: '%', axis: [0, 140], scale: 100,
      rest: P => P.SHIN_REST * 100, work: P => P.SHIN_WORK * 100, restLabel: 'Bent', workLabel: 'Extended',
      adaptive: { workHigh: false, minRange: 30, frac: 0.3, decay: 0.997, restLimit: 'SHIN_REST' },
    },
    phases: [
      { id: 'rest', label: 'Knees bent' },
      { id: 'toWork', label: 'Extend' },
      { id: 'hold', label: 'Squeeze' },
      { id: 'return', label: 'Lower slowly' },
    ],
    readings: [
      // Side view only, like the engine's knee check: from the front the 2D
      // knee angle collapses (45 deg) or reads straight throughout.
      { key: 'knee', label: 'Knee angle', unit: '°', joint: 'knee',
        value: M => (!fin(M.knee_judged) || M.knee_judged > 0 ? M.knee : null), note: () => 'side view only',
        tone: (v, P, M) => (M.knee_judged > 0 && v >= P.FULL_EXT ? 'good' : 'neutral') },
      { key: 'shin_drop', label: 'Ankle below knee', unit: '%', joint: 'ankle', value: pct('shin_drop'),
        tone: (v, P) => (v <= P.SHIN_FULL * 100 ? 'good' : 'neutral') },
      { key: 'seat_drift', label: 'Hips off the seat', unit: '°', joint: 'hip',
        tone: (v, P, M) => (fin(M.torso) && M.torso >= P.SEAT_LEAN_MAX ? 'neutral'
          : atMost(P.SEAT_DRIFT_MAX, P.SEAT_DRIFT_MAX + 5)(v)) },
    ],
    checks: [
      // Passed by the ankle reaching knee height or, side-on, a straight knee
      // (alt). Short of SHIN_SHORT is close (warn), past it a miss.
      { id: 'fullExt', label: 'Legs fully extended', kind: 'reach', metric: 'shin_drop', at: 'work',
        good: P => P.SHIN_FULL, warn: P => (fin(P.SHIN_SHORT) ? P.SHIN_SHORT : P.SHIN_WORK),
        fmt: v => `ankle ${fmtPct(v)} below`,
        alt: { metric: 'knee_short', good: () => 0, fmt: () => 'knee straight' },
        when: M => !fin(M.ext_judged) || M.ext_judged > 0, naText: "can't judge from this angle",
        tip: 'Straighten your legs fully' },
      { id: 'lower', label: 'Lower all the way', kind: 'reach', metric: 'shin_drop', at: 'return',
        good: P => P.SHIN_REST, warn: P => P.SHIN_REST - 0.1, fmt: v => `ankle ${fmtPct(v)} below`,
        tip: 'Lower all the way between reps' },
      { id: 'seat', label: 'Hips stay on the seat', kind: 'limit', metric: 'seat_drift', dir: 'max',
        when: (M, P) => !fin(M.torso) || !fin(P.SEAT_LEAN_MAX) || M.torso < P.SEAT_LEAN_MAX, sustain: 3,
        good: P => P.SEAT_DRIFT_MAX, warn: P => P.SEAT_DRIFT_MAX + 5, fmt: v => `max ${fmtDeg(v)}`,
        tip: 'Keep your hips down on the seat' },
      tempoCheck('Controlled lowering'),
    ],
    // Ankle trail = the foot's arc up to full extension.
    overlay: { trail: 'ankle', refLine: null },
  },

  // --------------------------------------------------------------- LEGRAISE
  // RepPhase: rest DOWN when hip > REST_THR for REST_FRAMES frames, work UP
  // when hip < WORK_THR (100: legs level with the hips) for WORK_FRAMES.
  // Bent legs: the engine cues STRAIGHTEN YOUR LEGS once the knee is between
  // TUCK_KNEE and KNEE_BENT for KNEE_FRAMES frames with the legs raised (hip <
  // REST_THR) and knee and ankle seen (legs_seen); never during a tucked knee
  // raise (legs_tuck). An older engine without knee_bent_frames leaves the
  // check unscored. The lower-back cue (legs settling flat,
  // knee > KNEE_MIN, hip > LUMBAR_RISK) is a lying leg raise cue: hanging or in
  // a captain's chair (upright torso, `upright`) it is not judged. Both are
  // coaching, so they are only ever a warn. An older engine without those
  // metrics: knee >= KNEE_MIN and the lower back always judged.
  // The engine has no red cue here, so there is no injury check.
  LEGRAISE: {
    title: 'Leg raise',
    // The engine's phase prompts (orange default / yellow), not faults.
    prompts: ['RAISE LEGS HIGHER', 'LOWER SLOWLY, KEEP BACK FLAT'],
    restStage: 'DOWN',
    workStage: 'UP',
    workLow: true,
    workIsUp: true,
    primary: {
      key: 'hip', label: 'Hip angle', unit: '°', axis: [20, 180],
      rest: P => P.REST_THR, work: P => P.WORK_THR, restLabel: 'Legs down', workLabel: 'Raised',
    },
    phases: [
      { id: 'rest', label: 'Legs down' },
      { id: 'toWork', label: 'Raise' },
      { id: 'hold', label: 'Top' },
      { id: 'return', label: 'Lower slowly' },
    ],
    readings: [
      { key: 'hip', label: 'Hip angle', unit: '°', joint: 'hip',
        tone: (v, P, M) => (legRaiseBackJudged(M, P) && v > P.LUMBAR_RISK ? 'warn' : v <= P.WORK_THR ? 'good' : 'neutral') },
      { key: 'knee', label: 'Knee angle', unit: '°', joint: 'knee',
        tone: (v, P, M) => (!legRaiseStraightJudged(M, P) || (fin(P.TUCK_KNEE) && v < P.TUCK_KNEE) ? 'neutral'
          : fin(P.KNEE_BENT) ? (v >= P.KNEE_BENT ? 'good' : 'warn') : atLeast(P.KNEE_MIN, P.KNEE_MIN - 10)(v)) },
    ],
    checks: [
      { id: 'height', label: 'Legs up to hip height', kind: 'reach', metric: 'hip', at: 'work',
        good: P => P.WORK_THR, warn: P => P.WORK_THR + 15, fmt: v => `top ${fmtDeg(v)}`,
        tip: 'Raise your legs up to hip height' },
      // Graded on the engine's own bent run (knee_bent_frames: frames in a row
      // of a partial bend, TUCK_KNEE-KNEE_BENT, outside a tuck), so it fails
      // exactly when the engine cues. The median of 3 takes one frame off a
      // run's peak: a run of KNEE_FRAMES reads KNEE_FRAMES - 1 (7 = cued).
      // Tucked knee raises (legs_tuck) are not judged.
      { id: 'straight', label: 'Legs straight', kind: 'limit', metric: 'knee_bent_frames', dir: 'max',
        when: legRaiseStraightJudged,
        good: P => P.KNEE_FRAMES - 2, warn: () => Infinity, fmt: v => (v < 7 ? 'straight' : 'knees bent'),
        naText: 'tucked or not seen', tip: 'Keep your legs straight, no half bend' },
      { id: 'backFlat', label: 'Lower back stays down', kind: 'limit', metric: 'hip', dir: 'max',
        when: legRaiseBackJudged,
        good: P => P.LUMBAR_RISK, warn: () => 180, fmt: v => `lowest ${fmtDeg(v)}`,
        naText: 'not judged hanging', tip: 'Stop just above the floor, back pressed down' },
      tempoCheck('Controlled lowering'),
    ],
    // Ankle trail = the legs' arc; the dashed hip line is where the feet
    // should come up to (legs level with the hips).
    overlay: { trail: 'ankle', refLine: { kind: 'hip', label: 'Hip line' } },
  },

  // --------------------------------------------------------------- PUSHDOWN
  // RepPhase: rest UP when elbow < FLEX + BUFFER (~103), work DOWN when elbow
  // > EXT - BUFFER (~149), with an AdaptiveRange (work high, min_range 50,
  // frac 0.3, decay 0.997, bent line never over REST_MAX 115): from behind or
  // leaning over the bar the 2D elbow
  // locks out at 125-145 or only bends to 100-115. The lockout and return
  // checks grade against the counter's own lines (ext_gap / bend_gap: elbow
  // minus the extended / bent line; an older engine without them leaves the
  // two checks unscored). The worked position is the HIGH elbow angle (arms
  // straight), and pushing lifts the stack. No injury check: the engine has
  // no red cue for the pushdown. Elbow drift is judged as the engine does,
  // only while not leaning (leaning over the bar swings the torso off the
  // upper arm).
  PUSHDOWN: {
    title: 'Tricep pushdown',
    // The engine's phase prompts (orange default at the bend, yellow on the
    // way back), not faults.
    prompts: ['PUSH ALL THE WAY DOWN', 'RETURN SLOWLY'],
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: false,
    workIsUp: true,
    primary: {
      key: 'elbow', label: 'Elbow angle', unit: '°', axis: [40, 180],
      rest: P => P.FLEX + P.BUFFER, work: P => P.EXT - P.BUFFER, restLabel: 'Bent', workLabel: 'Extended',
      adaptive: { workHigh: true, minRange: 50, frac: 0.3, decay: 0.997, restLimit: 'REST_MAX' },
    },
    phases: [
      { id: 'rest', label: 'Elbows bent' },
      { id: 'toWork', label: 'Push down' },
      { id: 'hold', label: 'Squeeze' },
      { id: 'return', label: 'Return slowly' },
    ],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P, M) => (v >= (fin(M.ext_thr) ? M.ext_thr : P.EXT - P.BUFFER) ? 'good' : 'neutral') },
      { key: 'flare', label: 'Elbow drift', unit: '°', joint: 'shoulder',
        tone: (v, P, M) => (M.torso > P.LEAN_MAX ? 'neutral' : atMost(P.FLARE_MAX, P.FLARE_MAX + 10)(v)) },
      { key: 'torso', label: 'Torso lean', unit: '°', joint: 'hip',
        tone: (v, P) => atMost(P.LEAN_MAX, P.LEAN_MAX + 10)(v) },
    ],
    checks: [
      { id: 'lockout', label: 'Arms fully straight', kind: 'reach', metric: 'ext_gap', at: 'work',
        good: () => 0, warn: () => -10,
        fmt: v => (v >= 0 ? 'arms straight' : `${fmtDeg(-v)} short`), tip: 'Push all the way down' },
      { id: 'return', label: 'Let the bar come back up', kind: 'reach', metric: 'bend_gap', at: 'return',
        good: () => 0, warn: () => 10,
        fmt: v => (v <= 0 ? 'full bend' : `${fmtDeg(v)} short`), tip: 'Let your forearms come up to the bend' },
      // sustain 5: a flicker of a frame or two is tracking noise.
      { id: 'pinned', label: 'Elbows pinned to your sides', kind: 'limit', metric: 'flare', dir: 'max',
        when: (M, P) => !(M.torso > P.LEAN_MAX), sustain: 5,
        good: P => P.FLARE_MAX, warn: P => P.FLARE_MAX + 10, fmt: v => `max ${fmtDeg(v)}`,
        tip: 'Pin your elbows to your sides' },
      { id: 'upright', label: "Don't lean on the bar", kind: 'limit', metric: 'torso', dir: 'max', sustain: 5,
        good: P => P.LEAN_MAX, warn: P => P.LEAN_MAX + 10, fmt: v => `max ${fmtDeg(v)}`,
        tip: 'Stand tall, let your triceps do it' },
      tempoCheck('Controlled return'),
    ],
    // Wrist trail = the hands' path down and back; the vertical elbow line is
    // set at the rep's start and frozen through it, so an elbow drifting
    // forward off it shows (the pivot must not travel).
    overlay: { trail: true, refLine: { kind: 'elbow-vertical', label: 'Elbow line' } },
  },
};
