// Turns the stream of WebSocket replies from the engine into the coaching HUD
// state: live chart series, the rep phase, numbered live readings, the checks a
// trainer makes on the rep in progress, and a scored card per finished rep.
// Pure JS (no React / DOM). See hudConfig.js for what each exercise checks.
//
//   const tracker = createRepTracker('BICEP', params.BICEP, { work: 'UP', rest: 'DOWN' });
//   const hud = tracker.push(msg, performance.now() /*, landmarks, { aspect, occluded } (optional) */);
//
// landmarks (the frame's 33 points) label the camera view and tell whether
// both arms / the knees can be judged (hudConfig VIEW_GATES); aspect = image
// width / height (default 16:9). occluded = someone else overlaps the user
// (personLock): scoring pauses exactly like a camera that can't see the body.
//
// How reps are cut: a rep is the span between two consecutive repCompleted
// messages (the first one starts at the first frame the camera could see the
// body). Every check is a pure function of that span's frames, so live and
// final verdicts use the same code; a check stays 'waiting' until it has the
// evidence to resolve. Because a rep is counted the moment the athlete crosses
// back over the rest line (which the adaptive counters put short of full
// extension), a finished rep stays open for a short grace period (GRACE_S, or
// until the athlete starts the next rep) so its "full lockout / full stretch"
// check and lowering time can still see the end of the movement.

import { VIEW_GATES, hudFor, tempoFor } from './hudConfig.js';

const SERIES_WINDOW_S = 8;
const GRACE_S = 0.8;
const BANNER_S = 2.0;              // the finished rep's summary line stays up this long
const EVENT_S = 1.5;               // ... a check just scored on the rep in progress
const MIN_SHOW_S = 1.0;            // any coaching line stays up this long unless a more urgent one comes
const IDLE_S = 2.0;                // at rest this long = between reps/sets (current.active off)
const MAX_REP_FRAMES = 900;       // ~30 s at 30 fps; older frames of a long pause are dropped
const MIN_SPAN = 15;              // degrees of primary-metric range before a rep can be segmented
const REST_BAND = 0.15;           // fraction of the rep's range counted as "at rest"
const WORK_BAND = 0.85;           // ... and as "in the worked position"
const DIR_DEADBAND = 30;          // deg/s of primary-metric speed below which we call it still
const DIR_HOLD_FRAMES = 3;        // motion.dir switches only after this many frames agree (no flicker)
const MIN_TEMPO_TEXT_S = 0.15;     // a transit "faster" than this is a held/jumping metric, not a speed to coach on
const RED_FRAMES_BAD = 3;         // red cue on >= this many frames of a rep = bad; fewer = warn (a blip)
const TEMPO_REST_BAND = 0.05;     // tempo transits are timed between these bands of the rep's range...
const TEMPO_WORK_BAND = 0.95;     // ... (15/85 % read about half the real time)
const JUMP_MAX = 60;              // primary-metric change per frame above which a frame is a pose glitch
const RETURN_SETTLE = 8;          // unit/s: the "return" phase holds until the speed is about 0
const LEAVE_REST_MIN = 6;         // the next rep has started once the metric left the rest end by this much...
const LEAVE_REST_FRAC = 0.05;     // ... or this share of the last rep's range, whichever is more
const OCC_REWIND_S = 0.3;         // frames this close before an occlusion was reported are dropped too
const GEO_SMOOTH = 0.3;           // EMA weight of a frame's shoulder / hip width over torso length
// Live, a rep has turned (left the worked extreme for good) only once it has been out of the
// worked band for TURN_HOLD_S and is back at least 1 - TURN_BACK_P of the rep's range: a slow
// lowering that pauses or wobbles must not be scored (and bannered) as its bottom.
const TURN_HOLD_S = 0.2;
const TURN_BACK_P = 0.7;

// Shown while someone else overlaps the user (scoring paused).
const OCCLUDED_TEXT = 'Paused while someone is in front of you';
const OCCLUDED_HINT = 'Someone\u2019s in front of you';
const BLOCKED_TEXT = 'view was blocked';   // a check of a rep someone covered
const BLOCKED_REP_NOTE = 'not scored, view blocked';   // a rep whose main range check was covered

// Engine cue for a squat descent that stood back up without reaching depth
// (not counted). It marks the depth check of the attempt "close" (warn).
const HALF_REP_CUE = 'HALF REP - GO DEEPER';

// Engine phase prompts: they say where you are in the rep, not how well you
// move. Shown in the neutral (coach) tone whatever the engine's colour, so a
// clean rep never reads yellow at rest, and they never cut an event line short.
const PROMPTS = {
  SQUAT: ['STAND READY', 'GO LOWER', 'STAND UP'],
  LATERAL: ['RAISE ARMS HIGHER', 'LOWER ARMS'],
  BICEP: ['ARMS EXTENDED', 'LOWER WEIGHT SLOWLY', 'CURL HIGHER'],
  HAMMER: ['ARMS EXTENDED', 'LOWER DOWN', 'CURL HIGHER'],
  PRESS: ['RAISE WEIGHTS TO SHOULDERS', 'LOWER ALL THE WAY DOWN', 'PRESS HIGHER (LOCKOUT)'],
  PULLDOWN: ['ARMS EXTENDED - BEGIN PULL', 'PULL TO YOUR CHEST', 'CONTROL THE RETURN'],
};
// Any exercise config may list more of its engine's phase prompts: cfg.prompts (engine message
// strings, merged with the table above).
const promptsFor = (mode, cfg) =>
  new Set([...(PROMPTS[mode] || []), ...((cfg && Array.isArray(cfg.prompts)) ? cfg.prompts : [])]
    .map(x => String(x).trim().toUpperCase()));

const GATE_RE = /CAN'T SEE|NOT VISIBLE|NOT FULLY VISIBLE|STEP BACK|ADJUST CAMERA/i;

const STATUS_VALUE = { good: 1, warn: 0.5, bad: 0 };
const STATUS_RANK = { bad: 0, warn: 1, good: 2 };
const SEVERITY = { neutral: 0, good: 0, warn: 1, bad: 2 };

export function toneOfColor(color) {
  const m = /rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(color || '');
  if (!m) return 'neutral';
  const [r, g, b] = [Number(m[1]), Number(m[2]), Number(m[3])];
  if (g > 200 && r < 100) return 'good';
  if (r > 200 && g < 100) return 'bad';
  if (r > 200 && b < 100) return 'warn';
  return 'neutral';
}

// Engine cues that read long or stiff once sentence-cased, rewritten in a
// short coach voice (aim: 40 characters, one line at 390 px). Anything not
// listed goes through the generic rewrite below.
const COACH_COPY = {
  'STRAIGHTEN ARMS (TOO BENT)': 'Straighten your arms a little',
  'TOO HIGH (LOWER ARMS)': 'Too high, stop at shoulder height',
  'UNEVEN PRESS (BALANCE ARMS)': 'Press both arms evenly',
  'PRESS HIGHER (LOCKOUT)': 'Press all the way up',
  "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)": 'Elbows in, press straight up',
  'STOP LEANING BACK (LOWER BACK STRAIN)': 'Stop leaning back, save your lower back',
  "STAND TALL - DON'T LEAN AT LOCKOUT": "Stand tall at the top, don't lean",
  "KEEP TORSO UPRIGHT (DON'T LEAN)": 'Keep your torso upright',
  'KNEES CAVING IN! (PUSH OUT)': 'Push your knees out',
  'ELBOWS TOO FAR FORWARD (ROTATE BACK)': 'Elbows drifting forward, bring them back',
  'ELBOWS TOO FAR BACK (BRING FORWARD SLIGHTLY)': 'Elbows too far back, ease them forward',
  'TOO DEEP (SHOULDER RISK)': 'Too deep, go easy on your shoulders',
  'TOO DEEP (SPINE RISK)': 'Too deep, go easy on your spine',
  'TOO WIDE (SHOULDER CAPSULE STRAIN)': 'Too wide, go easy on your shoulders',
  'TOO LOW (LOWER BACK ROUNDING)': 'Too low, your lower back is rounding',
  'HIPS TOO HIGH (BACK IS DOING THE LIFT)': 'Hips too high, lift with your legs',
  'STOP LEANING ON THE BAR (USE YOUR TRICEPS)': 'Stop leaning on the bar, use triceps',
  'TUCK ELBOWS (SHOULDER RISK)': 'Tuck your elbows in, save your shoulders',
  'MOVE YOUR FEET (SHINS SHOULD BE VERTICAL)': 'Move your feet, shins vertical',
  [HALF_REP_CUE]: 'Half rep, sink a bit deeper',
};

// "DON'T FLARE ELBOWS (PRESS STRAIGHT UP)" -> "Don't flare elbows, press straight up"
export function friendlyCue(text) {
  if (!text) return '';
  const copy = COACH_COPY[String(text).trim().toUpperCase()];
  if (copy) return copy;
  let s = String(text).trim().toLowerCase()
    .replace(/\s+-\s+/g, ', ')
    .replace(/\s*\(([^)]*)\)/g, ', $1')
    .replace(/!+\s*,/g, ',')
    .replace(/\s+/g, ' ');
  s = s.charAt(0).toUpperCase() + s.slice(1);
  return s;
}

export function isGatedMsg(msg) {
  if (!msg) return true;
  if (GATE_RE.test(msg.feedback || '')) return true;
  const M = msg.metrics;
  return !M || Object.keys(M).length === 0;
}

const median3 = arr => arr.map((v, i) => {
  if (i === 0 || i === arr.length - 1) return v;
  const a = arr[i - 1], b = v, c = arr[i + 1];
  return Math.max(Math.min(a, b), Math.min(Math.max(a, b), c));
});
// Live verdicts leave out the newest value: the median can't filter the end
// of the series yet, so a one-frame pose glitch there would read as e.g. a
// full return in 0.0 s. One frame (~33 ms) later it is filtered like the rest.
const settled = (vals, final) => (final ? vals : vals.slice(0, -1));

const fin = Number.isFinite;

// Camera view from the shoulder line's yaw (degrees: ~0 filmed from the front
// or behind, ~90 side-on), the engine's own `yaw` metric where the mode sends
// it (PUSHUP, DIP) and else the same formula on the landmarks. Used for the
// exercises done lying / on the floor: their torso runs across the picture, so
// the shoulder width over torso length that labels the standing exercises
// reads "front view" side-on (the far shoulder shows above the near one).
// Bands measured on the labelled clips: head-on 2-14, angled 35-55, side-on 60-89.
export const HORIZONTAL_MODES = new Set(['PUSHUP', 'PLANK', 'HIPTHRUST', 'BENCH', 'INCLINE', 'DECLINE', 'LEGRAISE']);
const YAW_FRONT_MAX = 30;
const YAW_SIDE_MIN = 60;
const YAW_SMOOTH = 0.2;            // EMA weight of a frame, as the engine's _shoulder_yaw
export function landmarkYaw(L) {
  const ls = L && L[11], rs = L && L[12];
  if (!ls || !rs || !fin(ls.z) || !fin(rs.z)) return null;
  return (Math.atan2(Math.abs(ls.z - rs.z), Math.abs(ls.x - rs.x)) * 180) / Math.PI;
}
export const viewOfYaw = yaw => (yaw < YAW_FRONT_MAX ? 'front view' : yaw < YAW_SIDE_MIN ? 'angled view' : 'side view');
// Filmed from behind (standing exercises): the face is hidden, or - since
// BlazePose rates the face visible on almost every frame either way - the
// person's left shoulder is on the left of the (unmirrored) picture and the
// nose sits behind the ears. On the clips: front views +1 / -0.07..-0.28,
// back views (lat pulldowns, dips filmed from behind) -1 / +0.10..+0.29.
// 1 = looks like a back view, 0 = front, null = can't tell.
const BACK_NOSE_Z = 0.05;
export function backVote(L) {
  if (!Array.isArray(L) || L.length < 13) return null;
  const [nose, le, re, lear, rear, ls, rs] = [L[0], L[2], L[5], L[7], L[8], L[11], L[12]];
  if (!nose || !ls || !rs || (ls.visibility ?? 1) < 0.5 || (rs.visibility ?? 1) < 0.5) return null;
  const faceVis = Math.max(nose.visibility ?? 1, le?.visibility ?? 0, re?.visibility ?? 0);
  if (faceVis < 0.5) return 1;
  if (!lear || !rear || !fin(nose.z) || !fin(lear.z) || !fin(rear.z)) return null;
  return ls.x < rs.x && nose.z - (lear.z + rear.z) / 2 > BACK_NOSE_Z ? 1 : 0;
}
const BACK_ON = 0.6;               // smoothed back votes: hysteresis so the label doesn't flicker
const BACK_OFF = 0.4;
// The view chip shown in the panel changes only once a new view has held this
// long (s): the yaw / width of a lying press or a curl swings with every rep
// and flipped the label side -> angled -> front within a second. The first
// label shows at once. Display only: checks and readings use viewLabel().
const VIEW_SHOW_HOLD_S = 1.5;

// Split a rep's frames into rest -> work -> hold -> rest using the rep's own
// range of the primary metric (so it works for adaptive counters and any view).
// Returns null while the range is too small to tell. Times in seconds.
function segment(frames, workLow, live = false) {
  let pts = frames.filter(f => fin(f.v));
  if (pts.length < 3) return null;
  let vals = median3(pts.map(f => f.v));
  if (live) { pts = pts.slice(0, -1); vals = vals.slice(0, -1); }
  let lo = Infinity, hi = -Infinity;
  for (const v of vals) { if (v < lo) lo = v; if (v > hi) hi = v; }
  const span = hi - lo;
  if (span < MIN_SPAN) return null;
  const p = vals.map(v => (workLow ? (hi - v) / span : (v - lo) / span));
  let k = 0;
  for (let i = 1; i < p.length; i++) if (p[i] > p[k]) k = i;
  let j = k; while (j > 0 && p[j - 1] >= WORK_BAND) j--;
  let l = k; while (l < p.length - 1 && p[l + 1] >= WORK_BAND) l++;
  let i0 = null; for (let i = j - 1; i >= 0; i--) if (p[i] <= REST_BAND) { i0 = i; break; }
  let m = null; for (let i = l + 1; i < p.length; i++) if (p[i] <= REST_BAND) { m = i; break; }
  const t = idx => pts[idx].t;
  const leftWork = l < p.length - 1;
  // A camera gap inside a transit makes its duration meaningless.
  const gapIn = (a, b) => { for (let x = a + 1; x <= b; x++) if (pts[x].afterGap) return true; return false; };
  if (i0 != null && gapIn(i0, j)) i0 = null;
  if (m != null && gapIn(l, m)) m = null;
  const returnGap = gapIn(l, pts.length - 1);
  // Tempo transits: from the moment the movement left the rest end (last frame
  // in the 5 % band, or already slowed under the dead band past halfway) to
  // the turnaround (left the 95 % band), and back. vel = the tracker's
  // smoothed speed on that frame.
  let j2 = k; while (j2 > 0 && p[j2 - 1] >= TEMPO_WORK_BAND) j2--;
  let l2 = k; while (l2 < p.length - 1 && p[l2 + 1] >= TEMPO_WORK_BAND) l2++;
  const still = i => p[i] <= TEMPO_REST_BAND ||
    (p[i] <= 0.5 && fin(pts[i].vel) && Math.abs(pts[i].vel) < DIR_DEADBAND);
  let s0 = null; if (i0 != null) for (let i = j2 - 1; i >= 0; i--) if (still(i)) { s0 = i; break; }
  let e1 = null; if (m != null || l2 < p.length - 1) for (let i = l2 + 1; i < p.length; i++) if (still(i)) { e1 = i; break; }
  if (s0 != null && gapIn(s0, j2)) s0 = null;
  if (e1 != null && gapIn(l2, e1)) e1 = null;
  const leftWork2 = l2 < p.length - 1;
  // The turnaround has really happened (see TURN_HOLD_S): out of the worked band for a while and
  // clearly on the way back.
  const last = p.length - 1;
  const turnHeld = leftWork && t(last) - t(l + 1) >= TURN_HOLD_S && p[last] <= TURN_BACK_P;
  return {
    turnHeld,
    toWorkTempoS: s0 != null && leftWork2 ? t(j2) - t(s0) : null,
    toRestTempoS: e1 != null ? t(e1) - t(l2) : null,
    tLeftWork2: leftWork2 ? t(l2) : null,
    pts, k, j, l, leftWork,
    // The worked extreme was reached from a rest frame. False while the only
    // "peak" is the tail of the previous rep (a rep is counted short of the
    // rest position, so the next rep's frames open on that tail).
    fromRest: i0 != null,
    tExtreme: t(k), tLeftWork: leftWork ? t(l + 1) : null,
    toWorkS: i0 != null && leftWork ? t(j) - t(i0) : null,
    holdS: leftWork ? t(l) - t(j) : null,
    toRestS: m != null ? t(m) - t(l) : null,
    toRestEndT: m != null ? t(m) : null,
    lastT: t(pts.length - 1),
    returnGap,
  };
}

function tempoOf(cfg, seg, final) {
  if (!seg) return { upS: null, downS: null, holdS: null };
  // Live, no transit is timed before the turnaround has really happened: a pause in a slow
  // lowering would time it short (and the rep's final check would disagree).
  if (!final && !seg.turnHeld) return { upS: null, downS: null, holdS: null };
  let toRest = seg.toRestTempoS;
  // At the end of the rep (incl. grace) the athlete is back at rest even if
  // the last frame never settled inside the band.
  if (toRest == null && final && seg.tLeftWork2 != null && !seg.returnGap) toRest = seg.lastT - seg.tLeftWork2;
  const r = x => (x == null ? null : Math.round(x * 100) / 100);
  const up = cfg.workIsUp ? seg.toWorkTempoS : toRest;
  const down = cfg.workIsUp ? toRest : seg.toWorkTempoS;
  return { upS: r(up), downS: r(down), holdS: r(seg.holdS) };
}

function grade(value, good, warn, wantLow) {
  if (wantLow) return value <= good ? 'good' : warn != null && value <= warn ? 'warn' : 'bad';
  return value >= good ? 'good' : warn != null && value >= warn ? 'warn' : 'bad';
}

// Evaluate one check over a rep's frames. final = the rep is over.
// Live, a check is scored at the turnaround (the rep has left the worked
// extreme), so the list fills in during the rep: reach-the-work checks with
// their extreme, limit checks with what they saw on the way there (a limit
// that fails earlier shows at once). Return checks wait for the rep's end.
// blocked = someone else covered the user during this rep: its frames from
// then are missing, so a missed reach or a timing is not known (not a fault).
function evalCheck(c, cfg, P, frames, seg, tempo, final, view, blocked = false) {
  const out = { id: c.id, label: c.label, status: 'waiting', valueText: '' };
  const na = text => Object.assign(out, { status: 'waiting', valueText: text, na: true });
  const turned = Boolean(seg && seg.leftWork && seg.fromRest && (final || seg.turnHeld));
  if (c.notSideView && view === 'side view') return final ? na(c.naText || 'needs front view') : out;
  switch (c.kind) {
    case 'reach': {
      const wantLow = (c.at === 'work') === cfg.workLow;
      // Optional gate c.when(M, P, f): a miss counts only when most of the rep's frames pass
      // it, else it is "not judged" (a pass always counts). The extreme is still taken over
      // all frames: dropping single frames would drop the rep's bottom. E.g. dip depth
      // filmed from behind, where the elbow angle and upper-arm height misread it.
      let gateOff = false;
      if (c.when) {
        const seen = frames.filter(f => f.M && Object.keys(f.M).length);
        gateOff = seen.length > 0 && seen.filter(f => c.when(f.M, P, f)).length * 2 < seen.length;
      }
      let src = frames;
      if (c.at === 'return') {
        if (!seg || !seg.leftWork) {
          if (!final) return out;
        } else {
          src = frames.filter(f => f.t > seg.tExtreme);
        }
      }
      const vals = settled(median3(src.map(f => f.M[c.metric]).filter(fin)), final);
      if (!vals.length) return final ? na('not seen') : out;
      const ext = wantLow ? Math.min(...vals) : Math.max(...vals);
      let g = grade(ext, c.good(P), c.warn ? c.warn(P) : null, wantLow);
      out.valueText = c.fmt ? c.fmt(ext) : String(Math.round(ext));
      out.raw = ext;
      const hidden = () => (final ? na(BLOCKED_TEXT) : Object.assign(out, { valueText: '', raw: undefined }));
      // Second signal that also passes the check (squat: hip height, read
      // the same from any camera angle). Quoted when it is the one that passed.
      if (g !== 'good' && c.alt && fin(c.alt.good(P))) {
        const alt = settled(median3(src.map(f => f.M[c.alt.metric]).filter(fin)), final);
        const aExt = alt.length ? (wantLow ? Math.min(...alt) : Math.max(...alt)) : null;
        if (aExt != null && (wantLow ? aExt < c.alt.good(P) : aExt > c.alt.good(P))) {
          g = 'good';
          out.valueText = c.alt.fmt ? c.alt.fmt(aExt) : String(Math.round(aExt * 100) / 100);
          out.raw = null;
        }
      }
      if (g !== 'good' && blocked) return hidden();
      if (g !== 'good' && gateOff) return final ? na(c.naText || 'not judged') : Object.assign(out, { valueText: '', raw: undefined });
      // The engine called this attempt a half rep: close, not yet a miss.
      if (g !== 'good' && c.halfRep && src.some(f => f.half)) {
        out.status = final ? g : 'warn';
        out.valueText = `half rep, ${out.valueText}`;
        return out;
      }
      // Reaching the rest end is only known once the rep is over (it is
      // counted on the way back, then the grace period sees the finish).
      if (final || (c.at !== 'return' && turned)) out.status = g;
      return out;
    }
    case 'limit': {
      const ok = f => fin(f.M[c.metric]) && (!c.when || c.when(f.M, P, f));
      const judged = frames.filter(ok);
      if (!judged.length) return final ? na(c.naText || 'not judged') : out;
      const vals = settled(median3(judged.map(f => f.M[c.metric])), final);
      if (!vals.length) return out;
      const wantLow = c.dir === 'max';
      let ext = wantLow ? Math.max(...vals) : Math.min(...vals);
      // sustain N: a fault must hold for N judged frames in a row (the value
      // reported is the worst one held that long), so a pose blip can't fail it.
      if (c.sustain > 1) ext = sustainedExtreme(frames, ok, c.metric, c.sustain, wantLow, vals);
      const g = grade(ext, c.good(P), c.warn ? c.warn(P) : null, wantLow);
      out.valueText = c.fmt ? c.fmt(ext) : String(Math.round(ext));
      out.raw = ext;
      if (final || g !== 'good' || turned) out.status = g;
      return out;
    }
    case 'tempo': {
      const d = c.seg === 'up' ? tempo.upS : tempo.downS;
      if (d == null) return final ? na('not seen') : out;
      // A transit faster than MIN_TEMPO_TEXT_S is a held or jumping metric,
      // not a speed: not measurable, so it is not scored.
      if (d < MIN_TEMPO_TEXT_S) return na('not measurable');
      out.valueText = c.fmt ? c.fmt(d) : `${d.toFixed(1)}\u00a0s`;
      // Graded on the tenth of a second shown, so "0.7 s" never reads as a miss.
      const shown = Math.round(d * 10) / 10;
      const T = cfg.tempo || tempoFor(null);
      out.status = shown >= T.DOWN_GOOD_S ? 'good' : shown >= T.DOWN_WARN_S ? 'warn' : 'bad';
      if (blocked && out.status !== 'good') {
        out.status = 'waiting';
        out.valueText = '';
        if (final) na(BLOCKED_TEXT);
      }
      return out;
    }
    case 'injury': {
      const red = frames.filter(f => f.tone === 'bad' && !f.grace);
      if (red.length) {
        const counts = {};
        for (const f of red) counts[f.cue] = (counts[f.cue] || 0) + 1;
        const cue = Object.keys(counts).sort((a, b) => counts[b] - counts[a])[0];
        out.status = red.length >= RED_FRAMES_BAD ? 'bad' : 'warn';
        // Short value: the row must not repeat its neighbour in long red text.
        // The cue itself goes in the row's tooltip and the coaching line.
        out.valueText = out.status === 'bad' ? 'risky' : 'careful';
        out.cue = cue;
      } else if (final || turned) {
        out.status = 'good';
        out.valueText = 'all clear';
      }
      return out;
    }
    case 'counted':
      if (final) Object.assign(out, { status: 'good', valueText: 'counted' });
      return out;
    default:
      return out;
  }
}

// The worst value of `metric` held for n judged frames in a row (a sliding
// window's best value, worst over the windows). Falls back to the median of
// all judged values when no run is that long.
function sustainedExtreme(frames, ok, metric, n, wantLow, vals) {
  let best = null;
  let run = [];
  const flush = () => {
    for (let i = 0; i + n <= run.length; i++) {
      const w = run.slice(i, i + n);
      const held = wantLow ? Math.min(...w) : Math.max(...w);
      if (best == null || (wantLow ? held > best : held < best)) best = held;
    }
    run = [];
  };
  for (const f of frames) { if (ok(f)) run.push(f.M[metric]); else flush(); }
  flush();
  if (best != null) return best;
  const sorted = [...vals].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
}

function scoreOf(checks, cfg) {
  let num = 0, den = 0;
  for (const ch of checks) {
    if (!(ch.status in STATUS_VALUE)) continue;     // waiting / not judged
    const w = cfg.checks.find(c => c.id === ch.id)?.weight ?? 1;
    num += w * STATUS_VALUE[ch.status];
    den += w;
  }
  return den ? Math.round((100 * num) / den) : null;
}

// Absolute peak primary-metric speed over a rep's frames, in the primary's
// display unit per second. Measured over spans of at least SPEED_SPAN_S so
// that frame-timing jitter (two frames handled in the same millisecond) can't
// make a spike, on the median-filtered metric; spans across a camera gap are
// skipped.
const SPEED_SPAN_S = 0.1;
function peakSpeedOf(frames) {
  const pts = frames.filter(f => fin(f.v));
  const v = median3(pts.map(f => f.v));       // one-frame pose glitches out
  let peak = null;
  let a = 0;
  for (let b = 1; b < pts.length; b++) {
    if (pts[b].afterGap) { a = b; continue; }
    while (a < b - 1 && pts[b].t - pts[a + 1].t >= SPEED_SPAN_S) a++;
    const dt = pts[b].t - pts[a].t;
    if (dt < SPEED_SPAN_S) continue;
    const sp = Math.abs(v[b] - v[a]) / dt;
    if (peak == null || sp > peak) peak = sp;
  }
  return peak == null ? null : Math.round(peak);
}

function evaluate(cfg, P, allFrames, final, view = null, blocked = false) {
  const frames = allFrames.filter(f => !f.glitch);   // one-frame pose jumps out
  let seg = cfg.workLow == null ? null : segment(frames, cfg.workLow, !final);
  // Live: until this rep has left the rest position its only "return" is the
  // previous rep's tail, which must not score this rep's lowering / lockout.
  if (!final && seg && !seg.fromRest) seg = null;
  const tempo = tempoOf(cfg, seg, final);
  const checks = cfg.checks.map(c => evalCheck(c, cfg, P, frames, seg, tempo, final, view, blocked));
  return { seg, tempo, checks };
}

// opts (optional): { title } - display name for exercises without a HUD config.
export function createRepTracker(mode, params, repTransition, opts = {}) {
  const P = {};
  for (const [k, v] of Object.entries(params || {})) if (typeof v === 'number') P[k] = v;
  const tr = Array.isArray(repTransition)
    ? { work: repTransition[0], rest: repTransition[1] } : (repTransition || {});
  // Own copy, with this exercise's lowering-tempo targets (hudConfig tempoFor).
  let cfg = { ...hudFor(mode, { title: opts.title, restStage: tr.rest, workStage: tr.work }), tempo: tempoFor(mode) };
  const prompts = promptsFor(mode, cfg);
  const workStage = tr.work || cfg.workStage;
  const horizontal = HORIZONTAL_MODES.has(mode);

  let S;
  function reset() {
    S = {
      t0: null, started: false,
      series: [], repMarkers: [], reps: [],
      cur: [], open: null,             // open = finished rep still in its grace period
      ad: { buf: [], win: [], hi: null, lo: null, thr: null },
      lastV: null, lastT: null, vel: 0, gatedSince: null,
      phaseId: cfg.phases[0]?.id ?? null, phaseCand: null,
      viewRatio: null, viewMetric: null, viewYaw: null, viewFront: null, backEma: null, back: false,
      viewShown: null, viewCand: null, viewCandSince: 0,   // debounced view chip (VIEW_SHOW_HOLD_S)
      banner: null, bannerUntil: 0, bannerSince: -Infinity, activeUntil: -Infinity,
      review: null,
      motionDir: 0, dirCand: 0, dirCount: 0,                    // index into reps: its scored checks stay listed until the next rep starts
      lastReadings: [], lastPrimary: null,
      liveChecks: cfg.checks.map(c => ({ id: c.id, label: c.label, status: 'waiting', valueText: '' })),
      liveMin: null, jumpV: null, shown: null,
      geo: { sr: null, hr: null, bothArms: null },   // smoothed camera geometry (see updateGeometry)
      occluded: false, calmFeedback: null,
      curBlocked: false,                              // someone covered the user during the rep in progress
      restExt: null, lastSpan: 0,                     // most-rest value since the last count; that rep's range
    };
  }
  reset();

  const primaryKey = () => cfg.primary.key;
  const primaryOf = M => {
    let v = M[cfg.primary.key];
    if (!fin(v) && cfg.primary.fallbackKey) v = M[cfg.primary.fallbackKey];
    return fin(v) ? v * (cfg.primary.scale || 1) : undefined;
  };

  // Mirror of spec_framework._adaptive_thresholds (decay variant) so the chart
  // lines match what the counter really uses once the range is learned.
  function updateAdaptive(M) {
    const a = cfg.primary.adaptive;
    if (!a) return;
    const x = primaryOf(M);
    if (!fin(x)) return;
    const st = S.ad;
    st.buf.push(x); if (st.buf.length > 5) st.buf.shift();
    if (st.buf.length < 5) return;
    const v = [...st.buf].sort((p, q) => p - q)[2];
    if (a.window > 0) {
      // AdaptiveRange.window: the extremes of the last `window` frames (not decaying
      // ones), as the engine does, so a pose held before the set is forgotten.
      (st.win ||= []).push(v);
      if (st.win.length > a.window) st.win.shift();
      st.hi = Math.max(...st.win);
      st.lo = Math.min(...st.win);
    } else {
      if (st.hi == null) { st.hi = v; st.lo = v; }
      st.hi = v >= st.hi ? v : st.hi + (v - st.hi) * (1 - a.decay);
      st.lo = v <= st.lo ? v : st.lo + (v - st.lo) * (1 - a.decay);
    }
    const span = st.hi - st.lo;
    if (span < a.minRange) { st.thr = null; return; }
    st.thr = a.workHigh
      ? { rest: st.lo + a.frac * span, work: st.hi - a.frac * span }
      : { rest: st.hi - a.frac * span, work: st.lo + a.frac * span };
    // AdaptiveRange.rest_limit: the learned rest line is never easier than
    // this param (press: a counted rep must reach REP_EXTENSION_MIN).
    const lim = a.restLimit ? P[a.restLimit] * (cfg.primary.scale || 1) : null;
    if (fin(lim)) st.thr.rest = a.workHigh ? Math.min(st.thr.rest, lim) : Math.max(st.thr.rest, lim);
  }

  function updateView(M, landmarks) {
    // Russian twist: the shoulders turn every rep, so their width says nothing about the
    // camera; the engine's `front` (hips wider than FRONT_HIP_WIDTH, over ~1 s) does.
    if (mode === 'TWIST' && fin(M.front)) S.viewFront = S.viewFront == null ? M.front : S.viewFront * 0.9 + M.front * 0.1;
    // Yaw: the engine's when it sends one, else (lying / floor exercises) from the landmarks.
    if (fin(M.yaw)) {
      S.viewYaw = M.yaw;
    } else if (horizontal) {
      const y = landmarkYaw(landmarks);
      if (y != null) S.viewYaw = S.viewYaw == null ? y : S.viewYaw + (y - S.viewYaw) * YAW_SMOOTH;
    }
    if (!horizontal) {
      const b = backVote(landmarks);
      if (b != null) {
        S.backEma = S.backEma == null ? b : S.backEma * 0.9 + b * 0.1;
        S.back = S.back ? S.backEma > BACK_OFF : S.backEma >= BACK_ON;
      }
    }
    let ratio = null;
    if (Array.isArray(landmarks) && landmarks.length >= 25) {
      const [ls, rs, lh, rh] = [landmarks[11], landmarks[12], landmarks[23], landmarks[24]];
      if (ls && rs && lh && rh) {
        const sw = Math.hypot(ls.x - rs.x, ls.y - rs.y);
        const torso = Math.hypot((ls.x + rs.x) / 2 - (lh.x + rh.x) / 2, (ls.y + rs.y) / 2 - (lh.y + rh.y) / 2);
        if (torso > 1e-3) ratio = sw / torso;
      }
    } else if (fin(M.shoulder_width)) {
      ratio = M.shoulder_width;         // press: already shoulder width / torso length (EMA)
    }
    if (ratio != null) {
      S.viewRatio = S.viewRatio == null ? ratio : S.viewRatio * 0.9 + ratio * 0.1;
    } else if (fin(M.hip_width)) {
      // squat only reports the hips' x gap (image widths): a rough proxy.
      S.viewMetric = S.viewMetric == null ? M.hip_width : S.viewMetric * 0.9 + M.hip_width * 0.1;
    }
  }

  // Camera geometry of one frame, from its landmarks (pixel units: x scaled by
  // the aspect): shoulder width and hip gap over the torso length, and whether
  // the far arm (the side the engine does not read) has its elbow and wrist in
  // view. Smoothed; bothArms has hysteresis (VIEW_GATES). null without landmarks.
  function updateGeometry(landmarks, aspect, side) {
    if (!Array.isArray(landmarks) || landmarks.length < 29) return null;
    const a = fin(aspect) && aspect > 0 ? aspect : 16 / 9;
    const [ls, rs, lh, rh] = [landmarks[11], landmarks[12], landmarks[23], landmarks[24]];
    if (!ls || !rs || !lh || !rh) return null;
    const torso = Math.hypot(((ls.x + rs.x) / 2 - (lh.x + rh.x) / 2) * a, (ls.y + rs.y) / 2 - (lh.y + rh.y) / 2);
    if (!(torso > 1e-3)) return null;
    const sr = Math.hypot((ls.x - rs.x) * a, ls.y - rs.y) / torso;
    const hr = (Math.abs(lh.x - rh.x) * a) / torso;
    const g = S.geo;
    g.sr = g.sr == null ? sr : g.sr + (sr - g.sr) * GEO_SMOOTH;
    g.hr = g.hr == null ? hr : g.hr + (hr - g.hr) * GEO_SMOOTH;
    const far = side === 'l' ? [landmarks[14], landmarks[16]] : [landmarks[13], landmarks[15]];
    const farSeen = far.every(p => p && (p.visibility ?? 1) >= VIEW_GATES.FAR_ARM_VIS);
    const wide = g.bothArms ? g.sr >= VIEW_GATES.BOTH_ARMS_OFF : g.sr >= VIEW_GATES.BOTH_ARMS_ON;
    g.bothArms = wide && farSeen;
    return { bothArms: g.bothArms, hipRatio: g.hr };
  }

  function viewLabel() {
    const v = baseViewLabel();
    // 'back view' counts as frontal wherever a check asks for the front (both sides in view).
    return v === 'front view' && S.back ? 'back view' : v;
  }

  // The view chip: the first known view at once, then a new one only after it
  // has held VIEW_SHOW_HOLD_S (a brief other view in between restarts the wait).
  function updateShownView(t) {
    const v = viewLabel();
    if (v == null) return;
    if (S.viewShown == null || v === S.viewShown) {
      S.viewShown = v; S.viewCand = null;
    } else if (v !== S.viewCand) {
      S.viewCand = v; S.viewCandSince = t;
    } else if (t - S.viewCandSince >= VIEW_SHOW_HOLD_S) {
      S.viewShown = v; S.viewCand = null;
    }
  }

  function baseViewLabel() {
    if (S.viewFront != null) return S.viewFront >= 0.5 ? 'front view' : 'side view';
    if (S.viewYaw != null) return viewOfYaw(S.viewYaw);
    if (horizontal) return null;   // lying down: the width ratio below reads side-on as front
    if (S.viewRatio != null) {
      // Shoulder width / torso length in normalised image units. Measured on
      // labelled clips (16:9): side 0.05-0.19, angled 0.23-0.33, front
      // 0.37-0.41 (taller frames read wider, i.e. more frontal).
      return S.viewRatio < 0.2 ? 'side view' : S.viewRatio < 0.345 ? 'angled view' : 'front view';
    }
    if (S.viewMetric != null) {
      return S.viewMetric < 0.04 ? 'side view' : S.viewMetric > (P.HIP_WIDTH_MIN ?? 0.1) ? 'front view' : 'angled view';
    }
    return null;   // unknown (no landmarks passed and no width metric for this exercise)
  }

  function inferPhase(stage) {
    if (cfg.generic) return stage === workStage ? 'work' : 'rest';
    const toward = cfg.workLow ? -S.vel : S.vel;
    const dir = toward > DIR_DEADBAND ? 1 : toward < -DIR_DEADBAND ? -1 : 0;
    // "How far into the movement" relative to the counter's lines, so a brief
    // slowdown halfway down (or up) keeps its phase instead of reading as a hold.
    const { rest, work } = currentLines();
    const v = S.lastV;
    const pastRest = rest != null && v != null && (cfg.workLow ? v < rest - 10 : v > rest + 10);
    const shortOfWork = work != null && v != null && (cfg.workLow ? v > work + 10 : v < work - 10);
    if (stage === workStage) {
      if (dir > 0) return 'toWork';
      if (dir < 0) return 'return';
      return S.phaseId === 'return' && shortOfWork ? 'return' : 'hold';
    }
    if (dir > 0) return 'toWork';
    if (dir === 0 && S.phaseId === 'toWork' && pastRest) return 'toWork';
    // Counted already (an adaptive counter fires short of full extension) but
    // still travelling home: keep showing the return phase until the speed is
    // about 0, not just under the dead band.
    if (S.phaseId === 'return' && toward < -RETURN_SETTLE) return 'return';
    // Turned back before reaching the worked position (a half rep): that is
    // the way back too, not the rest position.
    if (S.phaseId === 'toWork' && dir < 0) return 'return';
    return 'rest';
  }

  function currentLines() {
    const pc = cfg.primary;
    const thr = S.ad.thr;
    const rest = thr ? thr.rest : pc.rest ? pc.rest(P) : null;
    const work = thr ? thr.work : pc.work ? pc.work(P) : null;
    return { rest: fin(rest) ? rest : null, work: fin(work) ? work : null };
  }

  function readingsOf(M, gated, geo = null) {
    const view = viewLabel();
    let n = 0;
    return cfg.readings.map(r => {
      let v = gated ? null : r.value ? r.value(M, P, geo) : M[r.key];
      if (!fin(v)) v = null;
      const tone = v == null ? 'neutral' : (r.tone ? r.tone(v, P, M) : 'neutral');
      // Numbered only when a marker with the same number is drawn on the body
      // (readings tied to a joint); the rest show an unnumbered dot.
      const out = { n: r.joint ? (n += 1) : null, label: r.label, value: v == null ? null : Math.round(v), unit: r.unit, tone, joint: r.joint };
      // Why there is no number (instead of a lone dash): most view-gated
      // readings (knee width, left vs right) only exist from the front.
      if (v == null && !gated) {
        out.note = r.note ? r.note(M, P, view, geo) : view && view !== 'front view' && view !== 'back view' ? 'front view only' : 'not seen';
      }
      return out;
    });
  }

  function finalizeOpen() {
    const o = S.open;
    if (!o) return;
    S.open = null;
    const rep = S.reps[o.idx];
    // Coaching line for the finished rep: its weakest check's tip, or praise.
    const worst = rep.checks
      .filter(ch => ch.status in STATUS_RANK && ch.status !== 'good' && !implausibleTempo(ch, rep.tempo))
      .sort((a, b) => STATUS_RANK[a.status] - STATUS_RANK[b.status])[0];
    let text, tone;
    if (rep.score == null && rep.note) {
      text = `Rep ${rep.index}: ${rep.note}`; tone = 'neutral';
    } else if (!worst) {
      text = `Rep ${rep.index}: ${rep.score}/100, ${rep.score >= 90 ? 'great' : 'good'} rep`; tone = 'good';
    } else {
      const c = cfg.checks.find(x => x.id === worst.id);
      if (c?.kind === 'tempo') {
        text = `${c.tip}: ${worst.valueText}, ${cfg.tempo.AIM_TEXT}`;
      } else if (c?.kind === 'injury') {
        const cue = worst.cue || worst.valueText;
        text = `Rep ${rep.index}: ${cue.charAt(0).toLowerCase()}${cue.slice(1)}`;
      } else {
        text = `${c?.tip || worst.label}: ${spoken(c, worst)}`;
      }
      tone = 'warn';
    }
    postBanner(text, tone, BANNER_S, S.lastT, null);
  }

  // Event-driven coaching line: written when something gets scored, held for
  // holdS, then the engine's own feedback shows again. A fresh correction is
  // never covered by praise during its first EVENT_S.
  function postBanner(text, tone, holdS, t, checkId = null) {
    const cur = S.banner && t < S.bannerUntil ? S.banner : null;
    if (cur && SEVERITY[cur.tone] > SEVERITY[tone] && t < S.bannerSince + EVENT_S) return;
    S.banner = { text, tone };
    S.bannerSince = t;
    S.bannerUntil = t + holdS;
    S.bannerCheck = checkId;
  }

  // A tempo verdict from a transit of under MIN_TEMPO_TEXT_S (e.g. a metric
  // that is held and then jumps): true, but "0.0 s down" is no advice.
  function implausibleTempo(ch, tempo) {
    const c = cfg.checks.find(x => x.id === ch.id);
    if (c?.kind !== 'tempo' || !tempo) return false;
    const d = c.seg === 'up' ? tempo.upS : tempo.downS;
    return fin(d) && d < MIN_TEMPO_TEXT_S;
  }

  // The measured number as the coaching line says it: the check's `say(raw)`
  // when it has one ("elbows at 135°"), else the row's own value text.
  function spoken(c, ch) {
    return c?.say && fin(ch.raw) ? c.say(ch.raw) : ch.valueText;
  }

  // The line for a check of the rep in progress that was just scored (or got
  // worse), quoting the measured number. null = nothing worth saying.
  function checkEvent(ch, tempo) {
    const c = cfg.checks.find(x => x.id === ch.id);
    if (!c || ch.na || !ch.valueText || !(ch.status in STATUS_VALUE)) return null;
    if (implausibleTempo(ch, tempo)) return null;
    if (c.kind === 'injury' || c.kind === 'counted') return null;   // the engine's own cue says it
    if (ch.status === 'good') return { text: `${c.label}: ${ch.valueText}`, tone: 'good' };
    if (c.kind === 'tempo') {
      return { text: `${c.tip}: ${ch.valueText}, ${cfg.tempo.AIM_TEXT}`, tone: ch.status };
    }
    return { text: `${c.tip || c.label}: ${spoken(c, ch)}`, tone: ch.status };
  }

  function bannerForNewlyScored(prev, next, tempo, t) {
    // The line about a check that has gone back to waiting (its verdict was early) is taken down,
    // so the line, the check row and the highlight never disagree.
    if (S.bannerCheck && S.banner && t < S.bannerUntil) {
      const ch = next.find(x => x.id === S.bannerCheck);
      if (ch && !(ch.status in STATUS_VALUE)) {
        S.bannerUntil = t;
        S.bannerCheck = null;
        if (S.shown && S.shown.text === S.banner.text) S.shown = null;
      }
    }
    const before = {};
    for (const ch of prev || []) before[ch.id] = ch.status;
    let pick = null;
    for (const ch of next) {
      const was = before[ch.id];
      const scored = ch.status in STATUS_VALUE && !(was in STATUS_VALUE);
      const worse = was in STATUS_VALUE && ch.status in STATUS_VALUE && STATUS_RANK[ch.status] < STATUS_RANK[was];
      if (!scored && !worse) continue;
      const ev = checkEvent(ch, tempo);
      if (ev && (!pick || SEVERITY[ev.tone] > SEVERITY[pick.tone])) pick = { ...ev, id: ch.id };
    }
    // The line quotes the number as it was when the check was scored; it is
    // not updated in place while it shows.
    if (pick) postBanner(pick.text, pick.tone, EVENT_S, t, pick.id);
  }

  // A rep's score, or null when its main range check (the reach check on the primary metric:
  // curl height, press lockout / depth, squat depth) could not be judged because someone covered
  // the user: the engine counted it, but it is not scored (rep.note says why).
  function scoreRep(rep, checks) {
    const main = cfg.checks.filter(c => c.kind === 'reach' && c.metric && (c.metric === cfg.primary.key || c.metric === cfg.primary.fallbackKey));
    const blocked = main.some(c => { const ch = checks.find(x => x.id === c.id); return ch && ch.na && ch.valueText === BLOCKED_TEXT; });
    rep.score = blocked ? null : scoreOf(checks, cfg);
    if (blocked) rep.note = BLOCKED_REP_NOTE; else delete rep.note;
  }

  function reevalOpen(final = true) {
    const o = S.open;
    const res = evaluate(cfg, P, o.frames, final, viewLabel(), Boolean(o.blocked));
    const rep = S.reps[o.idx];
    rep.checks = res.checks;
    rep.tempo = res.tempo;
    scoreRep(rep, res.checks);
  }

  // Score of the rep in progress from the checks scored so far: 100 at the
  // start of a rep, dropping as checks fail. null before the camera saw anyone.
  // 100 minus the weighted penalties of the checks failed so far over the
  // weight of all the checks, and never back up within a rep, so it only
  // falls (the reel's 100 -> 96 -> 92); the finished rep's card then shows
  // the final score.
  // Each check's penalty is its worst verdict so far this rep, and only while it is scored: a
  // check that goes back to waiting (an early verdict) takes its penalty away, so the score
  // never drops on a check that is still waiting.
  function liveScore(gated) {
    if (!S.started) return null;
    if (gated && !S.reps.length && S.liveMin == null) return null;
    if (!S.livePen) S.livePen = {};
    let pen = 0, tot = 0;
    for (const c of cfg.checks) {
      const w = c.weight ?? 1;
      tot += w;
      const ch = S.liveChecks.find(x => x.id === c.id);
      if (ch && ch.status in STATUS_VALUE) S.livePen[c.id] = Math.max(S.livePen[c.id] ?? 0, 1 - STATUS_VALUE[ch.status]);
      else delete S.livePen[c.id];
      pen += w * (S.livePen[c.id] ?? 0);
    }
    S.liveMin = tot ? Math.round(100 - (100 * pen) / tot) : 100;
    return S.liveMin;
  }

  // A rep is under way: the athlete has left the rest position, or a check of
  // the new rep has been scored already. Stays on through the short pause
  // between reps (IDLE_S), so the HUD's big live score does not flicker back
  // to the set score at every bottom/top.
  function repMoving() {
    if (S.phaseId && S.phaseId !== 'rest') return true;
    return S.liveChecks.some(c => c.status in STATUS_VALUE && c.id !== 'counted');
  }
  function repActive(gated, t) {
    if (!S.started || gated) return false;
    return t < S.activeUntil;
  }

  // Primary-metric speed, + = toward the worked position. dir has a little
  // hysteresis: a new direction must hold for DIR_HOLD_FRAMES frames.
  const towardOf = () => (cfg.workLow == null ? S.vel : cfg.workLow ? -S.vel : S.vel);
  function updateMotionDir() {
    const toward = towardOf();
    const raw = toward > DIR_DEADBAND ? 1 : toward < -DIR_DEADBAND ? -1 : 0;
    if (raw === S.motionDir) { S.dirCand = raw; S.dirCount = 0; return; }
    if (raw === S.dirCand) S.dirCount++; else { S.dirCand = raw; S.dirCount = 1; }
    if (S.dirCount >= DIR_HOLD_FRAMES) { S.motionDir = raw; S.dirCount = 0; }
  }
  function motion(gated) {
    if (gated || !S.started) return { velocity: 0, dir: 0 };
    return { velocity: Math.round(towardOf() * 10) / 10, dir: S.motionDir };
  }

  function leftRest() {
    if (cfg.workLow == null || S.restExt == null || !fin(S.lastV) || S.open) return false;
    const need = Math.max(LEAVE_REST_MIN, LEAVE_REST_FRAC * (S.lastSpan || 0));
    const moved = cfg.workLow ? S.restExt - S.lastV : S.lastV - S.restExt;
    return moved > need;
  }

  function setScore() {
    const s = S.reps.map(r => r.score).filter(fin);
    return s.length ? Math.round(s.reduce((a, b) => a + b, 0) / s.length) : null;
  }

  // Someone else overlaps the user (opts.occluded): from now on frames are
  // not scored, as if the camera lost the body. The pose was already pulled
  // toward the other person a moment before the lock noticed, so the last
  // OCC_REWIND_S of frames are dropped too and the live checks, live score
  // and coaching line go back to what they were before.
  function startOcclusion(t) {
    const keep = f => f.t <= t - OCC_REWIND_S;
    if (S.cur.length > 1) {
      const kept = S.cur.filter(keep);
      S.cur = kept.length ? kept : S.cur.slice(0, 1);
    }
    if (S.open) {
      S.open.blocked = true;
      S.open.frames = S.open.frames.filter(f => !f.grace || keep(f));
      reevalOpen();
    }
    S.curBlocked = true;
    if (S.open) S.open.blocked = true;
    S.liveChecks = evaluate(cfg, P, S.cur, false, viewLabel(), true).checks;
    S.liveMin = null;
    S.livePen = null;
    S.bannerUntil = t;
    S.shown = null;
  }

  // The engine's cue of a check that is not applicable on this frame (press
  // "uneven" while the far arm can't be seen): not a fault, not shown.
  function naCue(msg, M, geo) {
    const raw = String((msg && msg.feedback) || '').trim().toUpperCase();
    if (!raw) return false;
    return cfg.checks.some(c => c.cue === raw && c.when && !c.when(M, P, geo || {}));
  }

  function push(msg, tMs, landmarks, opts = {}) {
    if (S.t0 == null) S.t0 = tMs;
    const t = (tMs - S.t0) / 1000;
    // Someone else covers the user: that is the reason for the pause even when the engine's reply
    // is gated (the app hides the covered joints from it) or there is no reply (msg.paused, see
    // useWorkoutHud pauseFrame).
    const occluded = Boolean(opts && opts.occluded);
    if (occluded && !S.occluded && S.started) startOcclusion(t);
    S.occluded = occluded;
    const gated = isGatedMsg(msg) || occluded;
    const M = (msg && msg.metrics) || {};
    const geo = gated ? null : updateGeometry(landmarks, opts && opts.aspect, msg && msg.side);
    let tone = toneOfColor(msg && msg.color);
    if (!gated && tone === 'bad' && naCue(msg, M, geo)) {
      msg = { ...msg, feedback: S.calmFeedback || '', color: null };
      tone = toneOfColor(null);
    } else if (!gated && tone !== 'bad' && msg && msg.feedback) {
      S.calmFeedback = msg.feedback;
    }
    const stage = msg && msg.stage;

    if (cfg.generic && !cfg.primary.key && !gated) {
      const key = Object.keys(M).find(k => fin(M[k]));
      if (key) {
        const label = key.charAt(0).toUpperCase() + key.slice(1).replace(/_/g, ' ');
        // Most engine metrics are angles; small values are ratios / image
        // fractions, shown as % so every reading carries a unit.
        const ratio = Math.abs(M[key]) <= 2;
        const unit = ratio ? '%' : '°';
        const scale = ratio ? 100 : 1;
        cfg = { ...cfg, primary: { ...cfg.primary, key, label, unit, scale },
          readings: [{ key, label, unit, joint: null, value: X => X[key] * scale, tone: () => 'neutral' }] };
      }
    }

    if (!gated) {
      if (!S.started) S.started = true;
      let v = primaryOf(M);
      const f = { t, v: fin(v) ? v : null, M, tone, cue: tone === 'bad' ? friendlyCue(msg.feedback) : null };
      if (geo) { f.bothArms = geo.bothArms; f.hipRatio = geo.hipRatio; }
      if (/^HALF REP\b/.test(String(msg.feedback || ''))) f.half = true;   // any mode's half-rep cue
      // First frame after the camera lost the body: timings across it are unknown.
      if (S.gatedSince != null) { f.afterGap = true; S.gatedSince = null; }
      // A jump of more than JUMP_MAX in one frame (front views: 158° -> 4°)
      // is no real speed. A one-frame spike is a pose glitch: left out of the
      // speed, tempo, peak speed, chart, checks and readings. When the next
      // frame confirms the new level (the 2D angle really flipped) it is kept,
      // but as a discontinuity, like a camera gap: no speed across it, and a
      // transit containing it has no measurable time.
      if (fin(v) && S.lastV != null && !f.afterGap && Math.abs(v - S.lastV) > JUMP_MAX) {
        if (S.jumpV != null && Math.abs(v - S.jumpV) <= JUMP_MAX) {
          S.jumpV = null;
          f.afterGap = true;
          S.lastV = null;
          S.vel = 0;
        } else {
          S.jumpV = v;
          f.glitch = true;
          f.v = null;
          v = undefined;
        }
      } else {
        S.jumpV = null;
      }
      updateAdaptive(M);
      updateView(M, landmarks);
      updateShownView(t);
      // Filmed from behind at this frame (smoothed, see backVote): a check's `when` may use it.
      if (S.back) f.behind = true;
      if (fin(v)) {
        if (S.lastV != null && t > S.lastT) {
          const rate = (v - S.lastV) / Math.max(t - S.lastT, 1 / 60);
          S.vel = S.vel * 0.6 + rate * 0.4;
        }
        S.lastV = v;
        f.vel = S.vel;
        updateMotionDir();
        S.series.push({ t: Math.round(t * 1000) / 1000, v: Math.round(v * 10) / 10 });
      }
      S.lastT = t;
      S.cur.push(f);
      if (S.cur.length > MAX_REP_FRAMES) S.cur.splice(0, S.cur.length - MAX_REP_FRAMES);

      // Grace period of the rep just finished: keep feeding it while the
      // athlete is still settling into the rest position.
      if (S.open && !(msg && msg.repCompleted)) {
        const o = S.open;
        const pastRest = fin(v) && o.restExt != null &&
          (cfg.workLow ? v < o.restExt - 5 : v > o.restExt + 5);
        if (t - o.tCount > GRACE_S || pastRest) {
          finalizeOpen();
        } else {
          o.frames.push({ ...f, grace: true });
          if (fin(v)) o.restExt = o.restExt == null ? v : (cfg.workLow ? Math.max(o.restExt, v) : Math.min(o.restExt, v));
          reevalOpen();
        }
      }
      // A new phase must show on two frames in a row, so a brief slowdown
      // mid-movement does not flicker the phase pills.
      const cand = inferPhase(stage);
      if (cand === S.phaseId || cand === S.phaseCand) { S.phaseId = cand; S.phaseCand = null; }
      else S.phaseCand = cand;
      if (!f.glitch) S.lastReadings = readingsOf(M, false, geo);
      // Most-rest value since the last count: the next rep has begun once the
      // metric leaves it (see the review below).
      if (fin(v) && S.review != null && cfg.workLow != null) {
        S.restExt = S.restExt == null ? v : cfg.workLow ? Math.max(S.restExt, v) : Math.min(S.restExt, v);
      }
      S.lastPrimary = fin(v) ? v : S.lastPrimary;
    } else {
      S.lastReadings = readingsOf(M, true);
      if (S.started && S.gatedSince == null) S.gatedSince = t;
      if (S.lastT == null || t > S.lastT) S.lastT = t;
      if (S.open && t - S.open.tCount > GRACE_S) finalizeOpen();
    }

    // Rep completed: close the current span into a rep card.
    if (msg && msg.repCompleted && S.started) {
      if (S.open) finalizeOpen();
      const frames = S.cur;
      const blocked = S.curBlocked;
      const res = evaluate(cfg, P, frames, true, viewLabel(), blocked);
      const rep = { index: S.reps.length + 1, score: null, checks: res.checks, tempo: res.tempo,
        peakSpeed: peakSpeedOf(frames) };
      scoreRep(rep, res.checks);
      S.reps.push(rep);
      S.repMarkers.push(Math.round(t * 1000) / 1000);
      const last = frames[frames.length - 1];
      S.review = S.reps.length - 1;
      const vs = frames.map(x => x.v).filter(fin);
      S.lastSpan = vs.length ? Math.max(...vs) - Math.min(...vs) : 0;
      S.restExt = last && fin(last.v) ? last.v : null;
      S.open = { idx: S.reps.length - 1, tCount: t, frames: frames.slice(),
        restExt: last && fin(last.v) ? last.v : null, blocked };
      S.curBlocked = S.occluded;
      // The next rep starts from the count frame (the athlete is at rest).
      S.cur = last ? [last] : [];
      S.liveMin = null;
      S.livePen = null;
    }

    // Live checks for the rep in progress (a counted rep starts the next one
    // from all-waiting, so its own checks never re-announce).
    if (!gated || (msg && msg.repCompleted)) {
      const prev = msg && msg.repCompleted ? null : S.liveChecks;
      const live = evaluate(cfg, P, S.cur, false, viewLabel(), S.curBlocked);
      // Before the engine has counted a rep, a start-of-set wobble (settling on the seat,
      // un-racking) can turn short of the work line and score the reach-the-work check as
      // a miss, with a red line. Until the first rep is counted such a live miss stays
      // waiting; the counted rep is then scored in full. An engine half-rep call still shows.
      if (!S.reps.length) {
        for (const ch of live.checks) {
          const c = cfg.checks.find(x => x.id === ch.id);
          if (c && c.kind === 'reach' && c.at !== 'return' && (ch.status === 'bad' || ch.status === 'warn')
              && !String(ch.valueText).startsWith('half rep')) {
            Object.assign(ch, { status: 'waiting', valueText: '', raw: undefined });
          }
        }
      }
      S.liveChecks = live.checks;
      if (!gated) bannerForNewlyScored(prev, S.liveChecks, live.tempo, t);
    }
    if (!gated && S.started && repMoving()) S.activeUntil = t + IDLE_S;
    // The finished rep's checks stay listed (all scored) while the athlete is
    // between reps; the list resets to "waiting" once the next rep gets going.
    // "Going" = the phase says so, a check of the new rep was scored, or the
    // metric has left the rest end toward the work by LEAVE_REST_MIN /
    // LEAVE_REST_FRAC of the last rep's range (the phase lags a few frames
    // behind that), whichever comes first.
    if (S.review != null && !gated && (['toWork', 'work', 'hold'].includes(S.phaseId) || leftRest() ||
        S.liveChecks.some(c => c.status in STATUS_VALUE && c.id !== 'counted'))) S.review = null;

    // Keep only the chart window.
    const tMin = t - SERIES_WINDOW_S;
    while (S.series.length && S.series[0].t < tMin) S.series.shift();
    while (S.repMarkers.length && S.repMarkers[0] < tMin) S.repMarkers.shift();

    return snapshot(msg, gated, tone, t);
  }

  function snapshot(msg, gated, engineTone, t) {
    const pc = cfg.primary;
    const raw = String((msg && msg.feedback) || '').trim().toUpperCase();
    const tone = engineTone !== 'bad' && prompts.has(raw) ? 'neutral' : engineTone;
    const thr = S.ad.thr;
    const { rest, work } = currentLines();
    let [lo, hi] = pc.axis || [Infinity, -Infinity];
    for (const s of S.series) { if (s.v < lo) lo = s.v; if (s.v > hi) hi = s.v; }
    for (const x of [rest, work]) if (x != null) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
    if (!fin(lo) || !fin(hi)) { lo = 0; hi = 180; }
    if (!pc.axis) { const pad = Math.max(5, (hi - lo) * 0.1); lo -= pad; hi += pad; }

    let banner;
    if (S.occluded) {
      banner = { text: OCCLUDED_TEXT, tone: 'warn' };
    } else if (gated) {
      banner = { text: msg && msg.feedback && GATE_RE.test(msg.feedback)
        ? friendlyCue(msg.feedback) : 'Step back so the camera can see you', tone: 'warn' };
    } else if (tone === 'bad') {
      banner = { text: friendlyCue(msg.feedback), tone: 'bad' };
    } else if (S.banner && t < S.bannerUntil && (S.banner.tone !== 'good' || tone === 'good' || tone === 'neutral')) {
      // Event / last rep's summary line: a coaching tip beats everything but
      // an injury cue; praise only replaces neutral/positive cues, never a
      // live correction.
      banner = S.banner;
    } else {
      // Praise that a live correction just replaced is dropped, so it can't
      // flash back up when that cue clears.
      if (S.banner && t < S.bannerUntil && !gated) S.bannerUntil = t;
      banner = { text: friendlyCue(msg && msg.feedback), tone };
    }
    // Readable lines: whatever is on screen stays at least MIN_SHOW_S, unless
    // the new line is more urgent (a correction over praise, an injury cue
    // over a tip) or the camera lost the body. Stops one-frame engine cues
    // and back-to-back events from flickering past.
    const shown = S.shown;
    if (!gated && shown && banner.text !== shown.text && t - shown.since < MIN_SHOW_S &&
        SEVERITY[banner.tone] <= SEVERITY[shown.tone]) {
      banner = { text: shown.text, tone: shown.tone };
    } else if (!shown || banner.text !== shown.text) {
      S.shown = { text: banner.text, tone: banner.tone, since: t };
    }

    return {
      title: cfg.title,
      viewLabel: S.viewShown,            // debounced (updateShownView); checks use viewLabel()
      viewHint: cfg.viewHint || 'Whole body in view',
      phases: cfg.phases,
      phaseId: S.phaseId,
      primary: {
        label: pc.label, unit: pc.unit || '°',
        restLabel: pc.restLabel || 'Start', workLabel: pc.workLabel || 'Target',
        value: S.lastPrimary == null ? null : Math.round(S.lastPrimary),
        rest: rest == null ? null : Math.round(rest),
        work: work == null ? null : Math.round(work),
        min: Math.floor(lo), max: Math.ceil(hi),
        adaptive: Boolean(thr),          // lines follow the counter's learned range
        // Lines are trustworthy: fixed lines always; adaptive ones once the
        // counter has learned the range from a counted rep.
        ready: pc.adaptive ? Boolean(thr) && S.reps.length > 0 : true,
      },
      series: S.series.slice(),
      repMarkers: S.repMarkers.slice(),
      readings: S.lastReadings,
      // checks = the rep in progress, or (review set) the rep just finished,
      // shown scored until the next one starts. review = that rep's index.
      current: { index: S.reps.length + 1,
        checks: S.review != null && S.reps[S.review] ? S.reps[S.review].checks.slice() : S.liveChecks,
        review: S.review != null && S.reps[S.review] ? S.reps[S.review].index : null,
        liveScore: liveScore(gated), active: repActive(gated, t) },
      motion: motion(gated),
      reps: S.reps.map(r => ({ ...r, checks: r.checks.slice() })),
      setScore: setScore(),
      banner,
      gated,
      // Why scoring is paused: 'occluded' = someone else overlaps the user,
      // 'camera' = the camera can't see the body. pauseHint: what to show.
      occluded: S.occluded,
      pause: S.occluded ? 'occluded' : gated ? 'camera' : null,
      pauseHint: S.occluded ? OCCLUDED_HINT : null,
    };
  }

  return { push, reset, get config() { return cfg; }, get primaryKey() { return primaryKey(); } };
}
