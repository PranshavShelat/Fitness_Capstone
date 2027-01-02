// Per-exercise coaching HUD config: what to chart, which phases a rep goes
// through, which live readings to number on the body and which checks a trainer
// would make on every rep. Pure data + small pure functions (no React / DOM);
// repTracker.js evaluates it frame by frame.
//
// Every threshold below comes from the engine's own params (GET /exercises ->
// params[MODE], defined in exercise_specs.py) so the HUD judges a rep by the same
// lines the rep counter and the coaching cues use. The only constants that are
// not engine params are the tempo targets (TEMPO) and the "warn" margins, which
// say how far past a limit still counts as "close" rather than a miss.
//
// Orientation: `workLow` is true when the worked position has the LOWER value
// of the primary metric (squat: knee angle drops; curl/press: elbow angle
// drops); false when it is higher (lateral raise: arm angle rises).
// `workIsUp` says whether going rest -> work moves the weight (or body) UP; it
// decides which transit is the "lowering" for the tempo numbers.

import { HUD_EXTRA, curlFlareTone, curlTuckChecks } from './hudConfigExtra.js';

// Controlled-lowering target (seconds), the lead's call. Not an engine param.
// Timed from the turnaround (leaving the 95 % band) to arriving back (5 %
// band, or the speed under the dead band). On 26 demo clips with clean form
// the lowering took 0.5-1.4 s (median 0.8 s). 0.7 s or more is "controlled",
// 0.35-0.7 s is "a bit quick" (warn) and under 0.35 s the weight is basically
// dropped (bad); the tip asks for about 1 s. Transits under MIN_TEMPO_TEXT_S
// (repTracker) are not measurable and are not scored.

// Numbers and their units are joined by a no-break space (U+00A0), so a
// coaching line never wraps with a lone "s" on the next line.
export const TEMPO = { DOWN_GOOD_S: 0.7, DOWN_WARN_S: 0.35, AIM_TEXT: 'aim for about 1\u00a0s' };

// Per-exercise overrides of TEMPO (the lead's call): a bodyweight squat lowered in 0.5-0.6 s is
// controlled, so the squat's lowering is good from 0.5 s and a bit quick from 0.3 s.
export const TEMPO_BY_MODE = {
  SQUAT: { DOWN_GOOD_S: 0.5, DOWN_WARN_S: 0.3, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  // Tricep dips: the same targets as the squat (lead's call).
  DIP: { DOWN_GOOD_S: 0.5, DOWN_WARN_S: 0.3, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  // Measured on correct-form reps of the round-3 clips (both pose models, as the HUD times
  // them): good at about the 25th percentile, warn at about the 5th, never under 0.3 shown
  // (0.25 s raw). Graded on the shown tenth, so 0.5 means 0.45 s or more. Leg raise and fly
  // sit a bit lower (their golden / clean 0.4-0.6 s lowerings). Decline reads about half its
  // wrist-trace time (the 2D elbow angle turns late), hence the low line.
  BICEP: { DOWN_GOOD_S: 0.5, DOWN_WARN_S: 0.3, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  PRESS: { DOWN_GOOD_S: 0.6, DOWN_WARN_S: 0.4, AIM_TEXT: 'aim for at least 0.6\u00a0s' },
  INCLINE: { DOWN_GOOD_S: 0.6, DOWN_WARN_S: 0.3, AIM_TEXT: 'aim for at least 0.6\u00a0s' },
  DECLINE: { DOWN_GOOD_S: 0.4, DOWN_WARN_S: 0.3, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  FLY: { DOWN_GOOD_S: 0.5, DOWN_WARN_S: 0.4, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  HIPTHRUST: { DOWN_GOOD_S: 0.6, DOWN_WARN_S: 0.4, AIM_TEXT: 'aim for at least 0.6\u00a0s' },
  LEGEXT: { DOWN_GOOD_S: 0.5, DOWN_WARN_S: 0.4, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  LEGRAISE: { DOWN_GOOD_S: 0.4, DOWN_WARN_S: 0.3, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  PULLUP: { DOWN_GOOD_S: 0.6, DOWN_WARN_S: 0.4, AIM_TEXT: 'aim for at least 0.6\u00a0s' },
  PUSHUP: { DOWN_GOOD_S: 0.4, DOWN_WARN_S: 0.3, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
  TBAR: { DOWN_GOOD_S: 0.5, DOWN_WARN_S: 0.4, AIM_TEXT: 'aim for at least 0.5\u00a0s' },
};
// The lowering-tempo targets for an exercise: TEMPO with its TEMPO_BY_MODE overrides.
export function tempoFor(mode) {
  return { ...TEMPO, ...(TEMPO_BY_MODE[mode] || {}) };
}

// Camera-geometry gates (not engine params), read by repTracker from the
// landmarks of each frame (`f` below: the frame, with f.bothArms / f.hipRatio
// when landmarks were passed; without landmarks the engine metric gates apply).
// Shoulder width over torso length (in pixels) at or above BOTH_ARMS_ON means
// the far arm is in view; it is lost again under BOTH_ARMS_OFF, or when the far
// elbow or wrist is hidden. On 15 labelled press clips: side-on 0.2-0.41
// (median 0.33), facing or angled 0.35-0.81 (medians 0.49-0.72).
// Hip gap over torso length at or above KNEE_VIEW_MIN = front enough to judge
// the knees (on 15 squat clips: side 0.0-0.2, angled 0.2-0.33, front 0.35-0.56,
// whatever the figure's size in the frame).
export const VIEW_GATES = { BOTH_ARMS_ON: 0.45, BOTH_ARMS_OFF: 0.4, FAR_ARM_VIS: 0.5, KNEE_VIEW_MIN: 0.3 };

// Label of the row that turns red when the engine raises an injury cue.
// Its value is short ("all clear" / "careful" / "risky"); the full cue is in
// the row's tooltip and the coaching line.
export const INJURY_LABEL = 'Safe on the joints';

// Setup hints for the "paused" notice (camera can't see the body).
export const VIEW_HINT = {
  side: 'Side-on, whole body in view',
  front: 'Face the camera, arms in view',
  any: 'Whole body in view',
};

const fmtDeg = v => `${Math.round(v)}°`;
const fmtS = v => `${v.toFixed(1)}\u00a0s`;

const fin = Number.isFinite;

// Engine gate sent as a param by newer engine builds; "judged" when the
// param is missing (an older backend), so the HUD never goes silent against
// a stale /exercises.
const above = (v, limit) => !fin(limit) || v > limit;

// Knees judged from the front: by the hip gap over the torso length when the
// tracker has landmarks (any figure size), else by the engine's own gate (the
// hips' gap as a share of the image width, which a small or distant figure
// never reaches). `f` = the frame / reading context, see VIEW_GATES.
const kneesJudged = (M, P, f) => (fin(f?.hipRatio) ? f.hipRatio >= VIEW_GATES.KNEE_VIEW_MIN : M.hip_width > P.HIP_WIDTH_MIN);

// Squat depth, same rule as the engine's _squat_depth: the knee angle under
// BUF_MAX, OR the hips within DEPTH_HIP_HEIGHT thigh lengths of knee height
// (hip_height: 1 standing, 0 hips level with the knees). Hip height reads the
// same from any camera angle; the knee angle doesn't.
const squatDepth = (M, P) => M.leg < P.BUF_MAX || (fin(M.hip_height) && fin(P.DEPTH_HIP_HEIGHT) && M.hip_height < P.DEPTH_HIP_HEIGHT);
const fmtHipHeight = v => (v <= 0 ? 'hips below knees' : `hips ${Math.round(v * 100)}% over knees`);

// Tone helpers for live readings (returns good|warn|bad|neutral).
const atMost = (limit, warnLimit) => v =>
  v <= limit ? 'good' : warnLimit != null && v <= warnLimit ? 'warn' : 'bad';

// Press balance is judged only with both arms in view (f.bothArms, from the
// landmarks: never side-on, where the far arm hides behind the head), facing
// the camera by the engine's own gate too, and in the top half of the press,
// like the engine's UNEVEN PRESS rule.
const pressEvenJudged = (M, P, f) =>
  f?.bothArms !== false && M.shoulder_width > P.SIDE_ON_WIDTH_MAX && above(M.elbow, P.UNEVEN_JUDGE_ABOVE);

export const HUD = {
  // ------------------------------------------------------------------ SQUAT
  // RepPhase: rest UP when leg > STAND (160); work DOWN when leg < BUF_MAX
  // (TARGET + 15 = 105). Fixed thresholds (no AdaptiveRange).
  SQUAT: {
    title: 'Squat',
    viewHint: VIEW_HINT.side,
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: true,
    workIsUp: false,
    primary: {
      key: 'leg', label: 'Knee angle', unit: '°', axis: [20, 180],
      rest: P => P.STAND, work: P => P.BUF_MAX, restLabel: 'Standing', workLabel: 'Depth',
    },
    phases: [
      { id: 'rest', label: 'Stand' },
      { id: 'toWork', label: 'Sit down' },
      { id: 'hold', label: 'Bottom' },
      { id: 'return', label: 'Drive up' },
    ],
    readings: [
      { key: 'leg', label: 'Knee angle', unit: '°', joint: 'knee',
        tone: (v, P, M) => (squatDepth({ ...M, leg: v }, P) ? 'good' : 'neutral') },
      { key: 'back', label: 'Torso lean', unit: '°', joint: 'hip',
        tone: (v, P) => atMost(P.BACK_PERFECT_MAX, P.BACK_WARNING_MAX)(v) },
      // Knee gap as % of hip gap. Only meaningful from the front (kneesJudged).
      { key: 'knee_ratio', label: 'Knee width', unit: '%', joint: null,
        value: (M, P, f) => (kneesJudged(M, P, f) ? M.knee_ratio * 100 : null),
        tone: (v, P, M) => (M.leg < P.CAVE_BELOW && v < P.KNEE_WIDTH_RATIO * 100 ? 'bad' : 'neutral') },
    ],
    checks: [
      // Depth by either signal (see squatDepth): the knee angle, or `alt`, the
      // hip height, which passes the check (and is quoted) when the knee angle
      // doesn't. The engine's "HALF REP - GO DEEPER" marks the attempt warn.
      { id: 'depth', label: 'Hips down to depth', kind: 'reach', metric: 'leg', at: 'work',
        good: P => P.BUF_MAX, warn: P => P.BUF_MAX + 15, fmt: v => `lowest ${fmtDeg(v)}`,
        alt: { metric: 'hip_height', good: P => P.DEPTH_HIP_HEIGHT, fmt: fmtHipHeight },
        halfRep: true, tip: 'Sit a little deeper' },
      { id: 'standTall', label: 'Stand all the way up', kind: 'reach', metric: 'leg', at: 'return',
        good: P => P.STAND, warn: P => P.STAND - 15, fmt: fmtDeg,
        tip: 'Finish each rep standing tall' },
      { id: 'chest', label: 'Chest stays up', kind: 'limit', metric: 'back', dir: 'max',
        good: P => P.BACK_PERFECT_MAX, warn: P => P.BACK_WARNING_MAX, fmt: v => `max ${fmtDeg(v)}`,
        tip: 'Keep your chest up as you sit down' },
      { id: 'knees', label: 'Knees track over toes', kind: 'limit', metric: 'knee_ratio', dir: 'min',
        // Like the engine's knee-cave rule: front-on (kneesJudged), bent past CAVE_BELOW.
        when: (M, P, f) => kneesJudged(M, P, f) && M.leg < P.CAVE_BELOW,
        good: P => P.KNEE_WIDTH_RATIO, warn: P => P.KNEE_WIDTH_RATIO - 0.1,
        fmt: v => `${Math.round(v * 100)}% of hips`, naText: 'needs front view',
        tip: 'Push your knees out over your toes' },
      { id: 'tempoDown', label: 'Controlled way down', kind: 'tempo', seg: 'down', fmt: fmtS,
        tip: 'Slow it down' },
      { id: 'injury', label: INJURY_LABEL, kind: 'injury', weight: 1.5 },
    ],
  },

  // ---------------------------------------------------------------- LATERAL
  // RepPhase: rest DOWN when raise < DOWN (30); work UP when raise >
  // TARGET_UP - BUFFER (85 - 15 = 70). Fixed thresholds (no AdaptiveRange).
  LATERAL: {
    title: 'Lateral raise',
    viewHint: VIEW_HINT.front,
    restStage: 'DOWN',
    workStage: 'UP',
    workLow: false,
    workIsUp: true,
    primary: {
      key: 'raise', label: 'Arm raise', unit: '°', axis: [0, 140],
      rest: P => P.DOWN, work: P => P.TARGET_UP - P.BUFFER, restLabel: 'Arms down', workLabel: 'Height',
    },
    phases: [
      { id: 'rest', label: 'Down' },
      { id: 'toWork', label: 'Raise' },
      { id: 'hold', label: 'Hold' },
      { id: 'return', label: 'Lower' },
    ],
    readings: [
      { key: 'raise', label: 'Arm raise', unit: '°', joint: 'shoulder',
        tone: (v, P) => (v > P.HIGH_MAX ? 'bad' : v >= P.TARGET_UP - P.BUFFER ? 'good' : 'neutral') },
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P, M) => (!above(M.raise, P.ELBOW_JUDGE_ABOVE ?? P.DOWN) ? 'neutral' : v >= P.ELBOW_MIN ? 'good' : 'bad') },
    ],
    checks: [
      { id: 'height', label: 'Arms reach shoulder height', kind: 'reach', metric: 'raise', at: 'work',
        good: P => P.TARGET_UP - P.BUFFER, warn: P => P.TARGET_UP - 2 * P.BUFFER,
        fmt: v => `top ${fmtDeg(v)}`, tip: 'Raise to shoulder height' },
      { id: 'notTooHigh', label: 'Not above the shoulders', kind: 'limit', metric: 'raise', dir: 'max',
        good: P => P.HIGH_MAX, warn: P => P.HIGH_MAX + 10, fmt: v => `max ${fmtDeg(v)}`,
        tip: 'Stop at shoulder height' },
      // Like the engine's STRAIGHTEN ARMS rule: the elbow is judged only with
      // the arm raised past ELBOW_JUDGE_ABOVE (with the arm hanging a bent
      // elbow carries no load). Older engines: past the rest line.
      { id: 'elbows', label: 'Arms long, elbows soft', kind: 'limit', metric: 'elbow', dir: 'min',
        when: (M, P) => above(M.raise, P.ELBOW_JUDGE_ABOVE ?? P.DOWN),
        good: P => P.ELBOW_MIN, warn: P => P.ELBOW_MIN - 20, fmt: v => `min ${fmtDeg(v)}`,
        tip: 'Keep arms long', say: v => `elbows at ${fmtDeg(v)}` },
      { id: 'armsDown', label: 'Arms all the way down', kind: 'reach', metric: 'raise', at: 'return',
        good: P => P.DOWN, warn: P => P.DOWN + 15, fmt: fmtDeg,
        tip: 'Bring your arms all the way down' },
      { id: 'tempoDown', label: 'Controlled lowering', kind: 'tempo', seg: 'down', fmt: fmtS,
        tip: 'Slow it down' },
      { id: 'injury', label: INJURY_LABEL, kind: 'injury', weight: 1.5 },
    ],
  },

  // ------------------------------------------------------------------ PRESS
  // RepPhase: rest UP when elbow > TARGET_EXTENSION - BUFFER (~155); work DOWN
  // when elbow <= TARGET_START (70). Counting runs on press_elbow with an
  // AdaptiveRange (frac 0.30, min_range 35), so once the user has moved 35°+
  // the counter's real lines follow their own range; repTracker mirrors that for
  // the chart lines. The checks below keep the absolute engine params, exactly
  // like the engine's "PRESS HIGHER (LOCKOUT)" cue does.
  PRESS: {
    title: 'Shoulder press',
    viewHint: VIEW_HINT.front,
    restStage: 'UP',
    workStage: 'DOWN',
    workLow: true,
    workIsUp: false,
    primary: {
      // press_elbow = the average elbow angle, held while the weights are below
      // the shoulders - the signal the rep counter actually uses.
      key: 'press_elbow', fallbackKey: 'elbow', label: 'Elbow angle', unit: '°', axis: [0, 180],
      rest: P => P.TARGET_EXTENSION - P.BUFFER, work: P => P.TARGET_START,
      restLabel: 'Lockout', workLabel: 'Shoulders',
      // restLimit: the learned rest line is never easier than this param
      // (engine AdaptiveRange.rest_limit), so the lines match the counter.
      adaptive: { workHigh: false, minRange: 35, frac: 0.3, decay: 0.997, restLimit: 'REP_EXTENSION_MIN' },
    },
    phases: [
      { id: 'rest', label: 'Arms up' },
      { id: 'toWork', label: 'Lower' },
      { id: 'hold', label: 'Shoulders' },
      { id: 'return', label: 'Press up' },
    ],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P) => (v >= P.TARGET_EXTENSION - P.BUFFER || v <= P.TARGET_START ? 'good' : 'neutral') },
      // Hand height gap in % of upper-arm length (engine: wrist_asym), read
      // where the engine judges it: facing the camera, top half of the press.
      { key: 'wrist_asym', label: 'Hand height gap', unit: '%', joint: null,
        value: (M, P, f) => (pressEvenJudged(M, P, f) && fin(M.wrist_asym) ? M.wrist_asym * 100 : null),
        note: (M, P, view, f) => {
          if (f?.bothArms === false) return 'both arms in view only';
          if (f?.bothArms == null && view && view !== 'front view' && view !== 'back view') return 'front view only';
          return 'top half only';
        },
        tone: (v, P) => atMost(P.WRIST_ASYM_MAX * 100 * 0.6, P.WRIST_ASYM_MAX * 100)(v) },
      { key: 'back', label: 'Torso lean', unit: '°', joint: 'hip',
        tone: (v, P) => atMost(P.BACK_LEAN_MAX * 0.75, P.BACK_LEAN_MAX)(v) },
    ],
    checks: [
      { id: 'lockout', label: 'Full lockout overhead', kind: 'reach', metric: 'elbow', at: 'return',
        good: P => P.TARGET_EXTENSION - P.BUFFER, warn: P => P.TARGET_EXTENSION - 2 * P.BUFFER,
        fmt: v => `top ${fmtDeg(v)}`, tip: 'Press all the way up' },
      { id: 'depth', label: 'Weights down to shoulders', kind: 'reach', metric: 'press_elbow', at: 'work',
        good: P => P.TARGET_START, warn: P => P.TARGET_START + 15,
        fmt: v => `lowest ${fmtDeg(v)}`, tip: 'Bring the weights down to your shoulders' },
      { id: 'torso', label: 'Torso stays upright', kind: 'limit', metric: 'back', dir: 'max',
        good: P => P.BACK_LEAN_MAX, warn: P => P.BACK_LEAN_MAX + 10, fmt: v => `max ${fmtDeg(v)}`,
        tip: "Brace and don't lean back" },
      // Engine UNEVEN PRESS: hand heights more than WRIST_ASYM_MAX upper-arm
      // lengths apart, judged facing the camera and in the top half of the
      // press (elbow above UNEVEN_JUDGE_ABOVE).
      { id: 'even', label: 'Both arms move together', kind: 'limit', metric: 'wrist_asym', dir: 'max',
        // Not applicable while the far arm can't be seen (side-on); a fault must
        // hold for 3 judged frames in a row.
        when: pressEvenJudged, notSideView: true, sustain: 3,
        good: P => P.WRIST_ASYM_MAX, warn: P => P.WRIST_ASYM_MAX + 0.2,
        fmt: v => `gap ${Math.round(v * 100)}%`,
        naText: 'needs both arms in view', tip: 'Press both arms evenly',
        // The engine's cue for this check: not counted (nor shown) on frames
        // where the check is not applicable.
        cue: 'UNEVEN PRESS (BALANCE ARMS)' },
      { id: 'tempoDown', label: 'Controlled lowering', kind: 'tempo', seg: 'down', fmt: fmtS,
        tip: 'Slow it down' },
      { id: 'injury', label: INJURY_LABEL, kind: 'injury', weight: 1.5 },
    ],
  },

  // ------------------------------------------------------------------ BICEP
  // RepPhase: rest DOWN when elbow > EXTENDED (150); work UP when elbow <
  // TARGET + BUFFER (~41). Counting uses an AdaptiveRange on elbow
  // (min_range 35, frac 0.30): from side-on a curl may read 67-145° and still
  // count. The fixed lines/check thresholds here are the engine's absolute
  // params and only a guide for such views; repTracker mirrors the adaptive
  // lines on the chart.
  BICEP: {
    title: 'Bicep curl',
    viewHint: VIEW_HINT.side,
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
      { id: 'return', label: 'Lower' },
    ],
    readings: [
      { key: 'elbow', label: 'Elbow angle', unit: '°', joint: 'elbow',
        tone: (v, P) => (v <= P.TARGET + P.BUFFER || v >= P.EXTENDED ? 'good' : 'neutral') },
      { key: 'flare', label: 'Upper arm vs torso', unit: '°', joint: 'shoulder', tone: curlFlareTone },
      { key: 'drift', label: 'Elbow drift', unit: '%', joint: null,
        value: M => M.drift * 100,
        tone: (v, P) => atMost(P.LATERAL_MAX * 100)(v) },
    ],
    checks: [
      { id: 'extend', label: 'Full stretch at the bottom', kind: 'reach', metric: 'elbow', at: 'return',
        good: P => P.EXTENDED, warn: P => P.EXTENDED - 15, fmt: fmtDeg,
        tip: 'Straighten your arms fully at the bottom' },
      { id: 'curl', label: 'Full curl at the top', kind: 'reach', metric: 'elbow', at: 'work',
        good: P => P.TARGET + P.BUFFER, warn: P => P.TARGET + 2 * P.BUFFER,
        fmt: fmtDeg, tip: 'Curl all the way up' },
      ...curlTuckChecks(fmtDeg),
      { id: 'tempoDown', label: 'Controlled lowering', kind: 'tempo', seg: 'down', fmt: fmtS,
        tip: 'Slow it down' },
      { id: 'injury', label: INJURY_LABEL, kind: 'injury', weight: 1.5 },
    ],
  },
};

// Sentence-case a mode id or stage name: "LEGEXT" -> "Legext", "UP" -> "Up".
const sentence = s => (s ? s.charAt(0).toUpperCase() + s.slice(1).toLowerCase() : '');

// Generic fallback for every other mode: chart the first numeric metric, phases
// from the engine stage only, and the two checks that need no exercise
// knowledge. `sampleMetrics` (optional) is a msg.metrics object used to pick
// the primary key; without it the tracker picks it from the first frame.
export function genericHud(mode, { title, restStage, workStage, sampleMetrics } = {}) {
  restStage = restStage || 'UP';
  workStage = workStage || 'DOWN';
  const key = sampleMetrics ? Object.keys(sampleMetrics).find(k => Number.isFinite(sampleMetrics[k])) : null;
  return {
    generic: true,
    title: title || sentence(mode),
    viewHint: VIEW_HINT.any,
    restStage,
    workStage,
    workLow: null,
    workIsUp: null,
    primary: { key, label: key ? sentence(key.replace(/_/g, ' ')) : 'Movement', unit: '°',
      axis: null, rest: null, work: null },
    phases: [
      { id: 'rest', label: sentence(restStage).slice(0, 9) || 'Start' },
      { id: 'work', label: sentence(workStage).slice(0, 9) || 'Work' },
    ],
    readings: key ? [{ key, label: sentence(key.replace(/_/g, ' ')), unit: '°', joint: null, tone: () => 'neutral' }] : [],
    checks: [
      { id: 'counted', label: 'Rep completed', kind: 'counted' },
      { id: 'injury', label: INJURY_LABEL, kind: 'injury', weight: 1.5 },
    ],
  };
}

// Config for a mode, or the generic fallback.
export function hudFor(mode, opts) {
  return HUD[mode] || HUD_EXTRA[mode] || genericHud(mode, opts);
}
