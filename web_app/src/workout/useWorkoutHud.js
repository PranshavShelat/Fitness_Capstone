// Glue between WorkoutView and the workout HUD modules.
//
//   const { hud, hudRef, sideRef, onServerMessage, drawOverlay } =
//     useWorkoutHud({ mode, sessionActive });
//
// - fetches GET /exercises once (engine params + rep transitions per mode)
// - keeps one rep tracker (repTracker.js) for the current exercise; a new one is
//   made when the exercise changes or a new session starts
// - onServerMessage(data): feed every per-frame WebSocket reply to it. The
//   latest hudState is kept in hudRef at frame rate and copied to React state
//   (`hud`) at most ~12 times a second, so the panel does not re-render at 30 fps
// - drawOverlay(ctx, landmarks, info): draws the camera overlay (drawPose.js) for
//   one frame using the latest hudState's readings as numbered joint markers; it
//   also remembers the landmarks, the image aspect and info.occluded (pose.js:
//   someone else overlaps the user) for the next push(), which labels the
//   camera view from them and pauses scoring while the user is covered.
//   Failing checks (hud.current.checks, and the last rep's for a moment after it
//   is counted, until the next rep starts) light up the body segment they are
//   about (segmentTones), held for ~1 s so they don't flicker; nothing is lit
//   while the user is covered. Vertical reference lines (elbow line, centre
//   line) follow the body while resting and freeze while a rep is in progress,
//   so drift and sway show up against them.
//
// onServerMessage, drawOverlay and reset never change identity, so they are safe
// to use inside mount-once effects (the WebSocket and camera loops).
import { useCallback, useEffect, useRef, useState } from 'react';
import { createRepTracker } from './repTracker';
import { createHoldTracker } from './holdTracker';
import { hudFor } from './hudConfig';
import { drawPose, resetPoseState, refLineX } from './drawPose';
import { createFramingFilter, framingOf, seenBodyJoints } from './framing';

const EXERCISES_URL = 'http://localhost:8000/exercises';
const FETCH_RETRY_MS = 3000;
const FETCH_MAX_TRIES = 20;
// ~12 React updates a second for the panel.
const HUD_UPDATE_MS = 83;
// personLock's occluded flag stays on this long after it drops: the lock lets
// go a moment before the other person is fully clear (on N's walk-in clips the
// skeleton is still pulled toward them for ~0.3 s), and a frame or two of clear
// view inside an overlap must not restart scoring.
const OCCLUDED_HOLD_MS = 600;
// Framing check (framing.js; steadied over ~1 s by createFramingFilter so the guide
// and its message don't flicker). The skeleton is not drawn while the framing check
// says the user sits too close (the pose model then guesses the body), nor with fewer
// than MIN_SKELETON_JOINTS limb / torso joints in view (a lone stray segment).
const MIN_SKELETON_JOINTS = 3;

// Overlay extras per exercise: a wrist trail for arm movements, a dashed hip
// line for squats, a vertical elbow line for curls (elbow drift) and a body
// centre line for the standing shoulder lifts (sway, left/right balance).
// hudFor(mode).overlay, if the config provides one, sets the trail; its refLine
// is used when this table has none for the mode.
const OVERLAY = {
  BICEP: { trail: true, refLine: { kind: 'elbow-vertical', label: 'Elbow line' } },
  HAMMER: { trail: true, refLine: { kind: 'elbow-vertical', label: 'Elbow line' } },
  LATERAL: { trail: true, refLine: { kind: 'centre', label: 'Centre' } },
  PRESS: { trail: true, refLine: { kind: 'centre', label: 'Centre' } },
  SQUAT: { trail: false, refLine: { kind: 'hip', label: 'Hip line' } },
  // Wrist trail = the bar path, down to the shoulder line (hands at the shoulders = bar down).
  PULLDOWN: { trail: true, refLine: { kind: 'shoulder', label: 'Shoulder line' } },
  // Hip trail = the hip's arc; at a side-on lockout the hips come up to the
  // shoulders' height (shoulders rest on the bench).
  HIPTHRUST: { trail: 'hip', refLine: { kind: 'shoulder', label: 'Shoulder line' } },
  // Wrist trail = the bar path; lying down, the bar comes down to just above
  // the shoulder line (from the side or either end of the bench).
  BENCH: { trail: true, refLine: { kind: 'shoulder', label: 'Shoulder line' } },
  INCLINE: { trail: true, refLine: { kind: 'shoulder', label: 'Shoulder line' } },
  DECLINE: { trail: true, refLine: { kind: 'shoulder', label: 'Shoulder line' } },
  // Wrist trail = the bar path; the vertical line is set under the shoulders
  // while standing (side-on: over mid-foot, where the bar hangs at lockout) and
  // frozen through the rep, so a bar drifting away from the legs shows.
  DEADLIFT: { trail: true, refLine: { kind: 'centre', label: 'Bar line' } },
  // Romanian deadlift, as DEADLIFT: the bar (wrist trail) should slide down the
  // legs, close to the line frozen under the shoulders at the top.
  RDL: { trail: true, refLine: { kind: 'centre', label: 'Bar line' } },
  // Shoulder trail = the body's path (the hands stay on the bar); the centre
  // line is frozen through the rep, so swinging / kipping moves off it.
  PULLUP: { trail: 'shoulder', refLine: { kind: 'centre', label: 'Centre' } },
  // Shoulder trail = the chest's path down and up; the dashed body line runs
  // from the shoulder through the ankle, so sagging or piked hips show.
  PUSHUP: { trail: 'shoulder', refLine: { kind: 'body-line', label: 'Body line' } },
  // Plank: the dashed shoulder-to-ankle line; hips sagging below it or piking above show.
  PLANK: { trail: false, refLine: { kind: 'body-line', label: 'Body line' } },
  // Shoulder trail = how far the shoulders sink (the hands stay on the bars);
  // the centre line is set through the shoulders at the top and frozen through
  // the rep, so leaning forward over the bars (a chest dip) shows.
  DIP: { trail: 'shoulder', refLine: { kind: 'centre', label: 'Centre' } },
  // Russian twist: wrist trail = the hands' sweep from side to side; the centre
  // line is set through the shoulders on one side and frozen through the
  // twist, so the hands should cross it both ways.
  TWIST: { trail: true, refLine: { kind: 'centre', label: 'Centre' } },
  // Chest fly: wrist trail = the hands' arc; the centre line is set through the
  // shoulders with the arms open and frozen through the rep: the hands should
  // meet on it.
  FLY: { trail: true, refLine: { kind: 'centre', label: 'Centre' } },
  // Leg raise: ankle trail = the legs' arc; the dashed hip line is where the
  // feet should come up to (legs level with the hips, hanging or in a chair).
  LEGRAISE: { trail: 'ankle', refLine: { kind: 'hip', label: 'Hip line' } },
  // Leg extension: ankle trail = the foot's arc up to full extension. No
  // reference line: the target (ankle up at knee height) would need a knee
  // line, which drawPose does not draw; a hip line misleads from the front.
  LEGEXT: { trail: 'ankle', refLine: null },
  // Tricep pushdown: wrist trail = the hands' path; the vertical elbow line
  // (set at the rep's start, frozen through it) shows the elbow drifting
  // forward off the pivot.
  PUSHDOWN: { trail: true, refLine: { kind: 'elbow-vertical', label: 'Elbow line' } },
};
const NO_OVERLAY = { trail: false, refLine: null };

// Faulty-segment highlight. Check id -> drawPose segments, per exercise; checks
// not listed are mapped from their metric (METRIC_SEGMENTS); tempo, counted and
// unknown metrics map to nothing; injury checks go by the words of their cue.
const ARM = ['upperArm', 'forearm'];
const CHECK_SEGMENTS = {
  SQUAT: { depth: ['thigh'], standTall: ['thigh', 'shin'], chest: ['torso'], knees: ['shin'] },
  LATERAL: { height: ['upperArm'], notTooHigh: ['upperArm'], elbows: ['forearm'], armsDown: ['upperArm'] },
  PRESS: { lockout: ARM, depth: ARM, torso: ['torso'], even: ARM },
  BICEP: { extend: ['forearm'], curl: ['forearm'], pinned: ['upperArm'], drift: ['upperArm'] },
  HAMMER: { extend: ['forearm'], curl: ['forearm'], pinned: ['upperArm'], drift: ['upperArm'] },
  PULLDOWN: { pull: ARM, stretch: ARM, upright: ['torso'] },
  HIPTHRUST: { lockout: ['torso', 'thigh'], depth: ['thigh'], shinsOut: ['shin'], shinsIn: ['shin'] },
  BENCH: { depth: ARM, lockout: ARM, tucked: ['upperArm'], wrists: ['forearm'] },
  INCLINE: { depth: ARM, lockout: ARM, tucked: ['upperArm'], wrists: ['forearm'] },
  DECLINE: { depth: ARM, lockout: ARM, tucked: ['upperArm'], wrists: ['forearm'] },
  DEADLIFT: { lockout: ['torso'], depth: ['torso'], noLeanBack: ['torso'], hipsThrough: ['thigh'] },
  RDL: { depth: ['torso'], lockout: ['torso'], notTooLow: ['torso'], softKnees: ['thigh', 'shin'], noLeanBack: ['torso'] },
  PULLUP: { height: ARM, hang: ARM },
  PUSHUP: { depth: ARM, lockout: ARM, bodyLine: ['torso', 'thigh'], tucked: ['upperArm'] },
  // Plank: a sag or pike bends the body line at the hips (torso + thigh).
  PLANK: { noSag: ['torso', 'thigh'], noPike: ['torso', 'thigh'], knees: ['thigh', 'shin'] },
  DIP: { depth: ARM, notTooDeep: ['upperArm'], lockout: ARM },
  TWIST: { lean: ['torso'], back: ['torso'] },
  FLY: { squeeze: ['upperArm'], stretch: ['upperArm'], arc: ARM },
  // Leg raise: height is the thigh's lift, bent legs light thigh and shin.
  LEGRAISE: { height: ['thigh'], straight: ['thigh', 'shin'], backFlat: ['torso'] },
  // Leg extension: range checks light the shin; hips peeling off the seat
  // show as the torso rocking back over the thigh.
  LEGEXT: { fullExt: ['shin'], lower: ['shin'], seat: ['torso', 'thigh'] },
  // Tricep pushdown: lockout / return are the forearm's swing about the
  // elbow; drift is the upper arm leaving the side; leaning is the torso.
  PUSHDOWN: { lockout: ['forearm'], return: ['forearm'], pinned: ['upperArm'], upright: ['torso'] },
};
const METRIC_SEGMENTS = {
  elbow: ARM, elbow_both: ARM, r_elbow: ARM, l_elbow: ARM, press_elbow: ARM, asym: ARM,
  flare: ['upperArm'], flare_dev: ['upperArm'], drift: ['upperArm'], raise: ['upperArm'], spread: ['upperArm'],
  wrist_stack: ['forearm'], wrist_vs_shoulder: ['forearm'],
  back: ['torso'], torso: ['torso'], back_lean: ['torso'], core: ['torso'], incline: ['torso'],
  torso_rise: ['torso'], sag: ['torso'], shoulder_height: ['upperArm'],
  leg: ['thigh', 'shin'], knee: ['thigh', 'shin'], knee_ratio: ['shin'], shin_drop: ['shin'],
  hip: ['thigh'], hip_drop: ['thigh'], seat_drift: ['thigh'],
};
const INJURY_SEGMENTS = [
  [/knee/i, ['shin']],
  [/elbow|wrist|arm|shoulder/i, ARM],
  [/lean|back|torso|spine|chest|hip/i, ['torso']],
  [/deep|leg/i, ['thigh']],
];
const SEGMENT_HOLD_MS = 1000; // a lit segment stays lit at least this long
const REP_FLASH_MS = 1500;    // the counted rep's faults stay lit this long
// Checks judged on the return to rest (full lockout / stretch) are still being
// revised for a moment after the count (repTracker's GRACE_S, 0.8 s), so the
// counted rep's result for them is only shown once that has passed.
const REP_SETTLE_MS = 800;
// Vertical reference lines: follow the joint while resting (smoothed), frozen
// during a rep; a line frozen this long starts following again.
const REF_FOLLOW = 0.25;
const REF_FREEZE_MAX_MS = 8000;

function overlayFor(mode) {
  let cfg = null;
  try {
    cfg = mode ? hudFor(mode) : null;
  } catch {
    cfg = null;
  }
  const base = OVERLAY[mode] || NO_OVERLAY;
  const o = cfg && cfg.overlay && typeof cfg.overlay === 'object' ? cfg.overlay : null;
  return {
    trail: o && 'trail' in o ? o.trail : base.trail,
    refLine: base.refLine || (o && 'refLine' in o ? o.refLine : null),
  };
}

// Check id -> { segs: segment list | 'injury' | null, late } for a mode, from the
// tables above; late = judged on the return to rest (see REP_SETTLE_MS).
function segmentMapFor(mode) {
  const out = {};
  if (!mode) return out;
  let cfg = null;
  try {
    cfg = hudFor(mode);
  } catch {
    cfg = null;
  }
  const explicit = CHECK_SEGMENTS[mode] || {};
  const checks = cfg && Array.isArray(cfg.checks) ? cfg.checks : [];
  for (const c of checks) {
    if (!c || !c.id) continue;
    const segs = c.kind === 'injury' ? 'injury' : explicit[c.id] || (c.kind !== 'tempo' && METRIC_SEGMENTS[c.metric]) || null;
    out[c.id] = { segs, late: c.kind === 'reach' && c.at === 'return' };
  }
  for (const id of Object.keys(explicit)) if (!(id in out)) out[id] = { segs: explicit[id], late: false };
  return out;
}

const TONE_RANK = { warn: 1, bad: 2 };

// Add the segments of the failing checks in `checks` to `want` (key -> tone, worst
// wins). age = ms since the rep was counted, or null for the rep in progress.
function collectFaults(checks, segMap, want, age) {
  if (!Array.isArray(checks)) return;
  for (const ch of checks) {
    if (!ch || ch.na || !(ch.status in TONE_RANK)) continue;
    const m = segMap[ch.id];
    if (!m) continue;
    if (age != null && (m.late ? age < REP_SETTLE_MS || age >= REP_SETTLE_MS + REP_FLASH_MS : age >= REP_FLASH_MS)) continue;
    let segs = m.segs;
    if (segs === 'injury') {
      segs = null;
      const cue = ch.cue || ch.valueText || '';
      for (const [re, list] of INJURY_SEGMENTS) if (re.test(cue)) { segs = list; break; }
    }
    if (!segs) continue;
    for (const key of segs) {
      if (!want[key] || TONE_RANK[ch.status] > TONE_RANK[want[key]]) want[key] = ch.status;
    }
  }
}

// hudState.readings -> drawPose markers. Only readings tied to a joint and with
// a number to show become markers.
function markersFrom(hudState) {
  const readings = hudState && Array.isArray(hudState.readings) ? hudState.readings : [];
  const out = [];
  for (const r of readings) {
    if (!r || !r.joint || typeof r.value !== 'number' || !Number.isFinite(r.value)) continue;
    out.push({
      n: r.n,
      joint: r.joint,
      text: `${Math.round(r.value)}${r.unit || ''}`,
      tone: r.tone || 'neutral',
    });
  }
  return out;
}

function resetOverlayExtras(seg, anchor) {
  seg.src = undefined;
  seg.want = {};
  seg.held = {};
  seg.tones = {};
  seg.repCount = 0;
  seg.repAt = -Infinity;
  seg.rep = null;
  anchor.x = null;
  anchor.side = null;
  anchor.frozenAt = 0;
}

// Held segment tones for this frame (drawPose's segmentTones), or null when none.
// Wanted tones come from the rep in progress (its failing checks so far) plus,
// for REP_FLASH_MS after a rep is counted, that rep's final failing checks
// (depth/lockout misses are only judged when the rep ends; return checks are
// shown from REP_SETTLE_MS, once the tracker has stopped revising them). A segment stays lit
// SEGMENT_HOLD_MS after it was last wanted; bad replaces warn at once.
function segmentTonesFor(seg, segMap, hs, now) {
  if (seg.src !== hs) {
    seg.src = hs;
    const want = {};
    const reps = hs && Array.isArray(hs.reps) ? hs.reps : null;
    const n = reps ? reps.length : 0;
    if (n > seg.repCount) seg.repAt = now;
    else if (n < seg.repCount) seg.repAt = -Infinity;
    seg.repCount = n;
    // The tracker may still revise the counted rep's checks for a moment (its
    // grace window), so read the latest copy rather than the one at the count.
    // Its flash ends early once the next rep is under way (review cleared).
    const reviewing = Boolean(hs && hs.current && hs.current.review != null);
    seg.rep = n && reviewing && now - seg.repAt < REP_SETTLE_MS + REP_FLASH_MS ? reps[n - 1] : null;
    if (hs && hs.occluded) {
      // Someone else covers the user: whatever was lit is not about them.
      seg.held = {};
      seg.tones = {};
    } else if (hs && !hs.gated) {
      // current.checks may be the counted rep under review (current.review set)
      // rather than the rep in progress: same flash window as that rep then.
      const cur = hs.current;
      collectFaults(cur && cur.checks, segMap, want, cur && cur.review != null ? now - seg.repAt : null);
      if (seg.rep) collectFaults(seg.rep.checks, segMap, want, now - seg.repAt);
    }
    seg.want = want;
  } else if (seg.rep) {
    seg.src = undefined; // the counted rep's flash window moves with time: recompute next frame
  }
  const held = seg.held;
  for (const key in seg.want) {
    const tone = seg.want[key];
    const h = held[key];
    if (!h) held[key] = { tone, until: now + SEGMENT_HOLD_MS };
    else {
      if (TONE_RANK[tone] >= TONE_RANK[h.tone] || now >= h.until) h.tone = tone;
      if (tone === h.tone) h.until = now + SEGMENT_HOLD_MS;
    }
  }
  const tones = seg.tones;
  let any = false;
  for (const key in held) {
    if (now >= held[key].until && !seg.want[key]) {
      delete held[key];
      delete tones[key];
    } else {
      tones[key] = held[key].tone;
      any = true;
    }
  }
  return any ? tones : null;
}

// The refLine for this frame. Vertical lines get an x anchor: it follows the
// joint (smoothed) while the athlete rests between reps and stays frozen while
// a rep is in progress, so the elbow drifting or the body swaying moves off it.
function refLineFor(ref, anchor, landmarks, hs, side, now) {
  if (!ref || (ref.kind !== 'elbow-vertical' && ref.kind !== 'centre')) return ref || null;
  const x = refLineX(landmarks, ref.kind, side);
  if (anchor.side !== side) {
    anchor.side = side;
    anchor.x = null;
  }
  const phase = hs && hs.phaseId;
  const resting = !hs || hs.gated || !phase || phase === 'rest';
  if (x != null) {
    if (anchor.x == null) {
      anchor.x = x;
      anchor.frozenAt = now;
    } else if (resting || now - anchor.frozenAt > REF_FREEZE_MAX_MS) {
      anchor.x += (x - anchor.x) * REF_FOLLOW;
      if (resting) anchor.frozenAt = now;
    }
  }
  if (anchor.x == null) return null;
  if (!anchor.line || anchor.line.kind !== ref.kind || anchor.line.label !== ref.label) {
    anchor.line = { kind: ref.kind, label: ref.label, x: anchor.x };
  }
  anchor.line.x = anchor.x;
  return anchor.line;
}

/** The engine's feedback colour "rgb(r, g, b)" -> 'good' | 'warn' | 'bad' | 'neutral'. */
export function toneFromColor(rgb) {
  const m = /rgb\((\d+),\s*(\d+),\s*(\d+)\)/.exec(rgb || '');
  const [r, g, b] = m ? m.slice(1).map(Number) : [255, 255, 255];
  if (g > 200 && r < 100) return 'good';
  if (r > 200 && g < 100) return 'bad';
  if (r > 200 && b < 100) return 'warn';
  return 'neutral';
}

export default function useWorkoutHud({ mode, sessionActive }) {
  const [meta, setMeta] = useState({ loaded: false, params: {}, repTransitions: {} });
  const [hud, setHud] = useState(null);

  const hudRef = useRef(null);
  const sideRef = useRef('r');
  // Latest landmarks drawn (the tracker uses them for the side/front view label).
  const landmarksRef = useRef(null);
  // Camera image width / height, and personLock's "someone overlaps the user"
  // (with the time it was last on), passed to every push().
  const frameRef = useRef({ aspect: null, occluded: false, occludedAt: -Infinity });
  const modeRef = useRef(mode);
  // { tracker, mode, loaded } - the tracker for the current exercise, or null.
  const trackerRef = useRef(null);
  const drawStateRef = useRef({});
  const overlayRef = useRef(NO_OVERLAY);
  const markerCacheRef = useRef({ src: undefined, markers: [] });
  // Faulty-segment highlight: check id -> segments for the mode, the wanted
  // tones of the latest hudState, and the held tones drawn (key -> {tone, until}).
  const segMapRef = useRef({});
  const segRef = useRef({ src: undefined, want: {}, held: {}, tones: {}, repCount: 0, repAt: -Infinity, rep: null });
  // Vertical reference line anchor (raw image x, 0-1) and the refLine object passed to drawPose.
  const refAnchorRef = useRef({ x: null, side: null, frozenAt: 0, line: null });
  const lastPushRef = useRef(0);
  const timerRef = useRef(null);
  // Framing check: the state shown ({ ok, reason, message }, null = nobody / no exercise)
  // and the candidate waiting out its hold time.
  const [framing, setFraming] = useState(null);
  const framingRef = useRef({ filter: createFramingFilter(), shown: null });

  // Engine params + rep transitions, once. Retries while the server is not up yet.
  useEffect(() => {
    let cancelled = false;
    let timer = null;
    let tries = 0;
    const load = () => {
      tries += 1;
      fetch(EXERCISES_URL)
        .then((res) => res.json())
        .then((data) => {
          if (cancelled) return;
          setMeta({
            loaded: true,
            params: (data && data.params) || {},
            repTransitions: (data && data.repTransitions) || {},
          });
        })
        .catch(() => {
          if (!cancelled && tries < FETCH_MAX_TRIES) timer = setTimeout(load, FETCH_RETRY_MS);
        });
    };
    load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, []);

  const publish = useCallback((state) => {
    clearTimeout(timerRef.current);
    timerRef.current = null;
    lastPushRef.current = performance.now();
    // Shallow copy so React sees a change even if the tracker mutates its state object.
    setHud(state ? { ...state } : null);
  }, []);

  // (Re)create the tracker when the exercise changes or a session starts.
  useEffect(() => {
    modeRef.current = mode;
    overlayRef.current = overlayFor(mode);
    segMapRef.current = segmentMapFor(mode);
    resetOverlayExtras(segRef.current, refAnchorRef.current);
    const cur = trackerRef.current;
    if (!mode) {
      trackerRef.current = null;
      hudRef.current = null;
      resetPoseState(drawStateRef.current);
      publish(null);
      return;
    }
    // Ending a session keeps the finished set on screen; only a mode change, a
    // new session, or the engine params arriving late start a fresh tracker.
    if (!sessionActive && cur && cur.mode === mode && cur.loaded === meta.loaded) return;
    let tracker = null;
    try {
      tracker = hudFor(mode).hold
        ? createHoldTracker(mode, meta.params[mode] || {})
        : createRepTracker(mode, meta.params[mode] || {}, meta.repTransitions[mode] || null);
    } catch (err) {
      console.error('Could not create the rep tracker', err);
    }
    trackerRef.current = tracker ? { tracker, mode, loaded: meta.loaded } : null;
    hudRef.current = null;
    resetPoseState(drawStateRef.current);
    publish(null);
  }, [mode, sessionActive, meta, publish]);

  useEffect(() => () => clearTimeout(timerRef.current), []);

  /** Feed one per-frame WebSocket reply ({feedback, color, stage, metrics, side, ...}). */
  const onServerMessage = useCallback((data) => {
    if (!data || typeof data !== 'object') return;
    if (data.side === 'l' || data.side === 'r') sideRef.current = data.side;
    const cur = trackerRef.current;
    if (!cur || (data.mode !== undefined && data.mode !== cur.mode)) return;
    let state;
    try {
      const fr = frameRef.current;
      state = cur.tracker.push(data, performance.now(), landmarksRef.current,
        { aspect: fr.aspect, occluded: fr.occluded });
    } catch (err) {
      console.error('Rep tracker failed on a frame', err);
      return;
    }
    hudRef.current = state;
    const wait = HUD_UPDATE_MS - (performance.now() - lastPushRef.current);
    if (wait <= 0) {
      publish(hudRef.current);
    } else if (timerRef.current == null) {
      // Trailing update so the last frame of a burst still reaches the panel.
      timerRef.current = setTimeout(() => publish(hudRef.current), wait);
    }
  }, [publish]);

  /**
   * True while the framing check says the user sits so close that only the chest is in
   * view: the pose model then guesses the rest of the body (a face on the chest, arms that
   * "curl"), and those frames would count phantom reps, so WorkoutView does not send them.
   */
  const tooClose = useCallback(() => Boolean(framingRef.current.shown && framingRef.current.shown.reason === 'chest'), []);

  /** Draw the overlay for one camera frame. The canvas must be sized to the image. */
  const drawOverlay = useCallback((ctx, landmarks, info) => {
    landmarksRef.current = landmarks || null;
    const fr = frameRef.current;
    const t = performance.now();
    if (info && info.occluded) fr.occludedAt = t;
    fr.occluded = t - fr.occludedAt < OCCLUDED_HOLD_MS;
    fr.covered = info && Array.isArray(info.covered) ? info.covered : [];
    const cv = ctx && ctx.canvas;
    if (cv && cv.width > 0 && cv.height > 0) fr.aspect = cv.width / cv.height;
    if (!ctx) return;
    const cache = markerCacheRef.current;
    if (cache.src !== hudRef.current) {
      cache.src = hudRef.current;
      cache.markers = markersFrom(hudRef.current);
    }
    const active = Boolean(modeRef.current);
    const o = overlayRef.current;
    const now = performance.now();
    const hs = hudRef.current;
    // Framing: the steadied state, published on change.
    const fs = framingRef.current;
    // A frame without anyone keeps the last state (the pose model drops single frames;
    // nobody for longer is WorkoutView's "no person" state).
    let shown = fs.shown;
    if (!active) shown = fs.filter.push(null, now);
    else if (landmarks) shown = fs.filter.push(framingOf(modeRef.current, landmarks, fr.aspect), now);
    const keyOf = v => (v ? (v.ok ? 'ok' : v.reason) : null);
    if (keyOf(shown) !== keyOf(fs.shown)) {
      fs.shown = shown;
      setFraming(shown);
    }
    // Sat too close ('chest'), BlazePose guesses the rest of the body: no skeleton either.
    const closeUp = fs.shown && fs.shown.reason === 'chest';
    const skeleton = landmarks && !closeUp && seenBodyJoints(landmarks) >= MIN_SKELETON_JOINTS ? landmarks : null;
    drawPose(ctx, skeleton, {
      side: sideRef.current,
      markers: active ? cache.markers : [],
      trail: active ? o.trail : false,
      refLine: active ? refLineFor(o.refLine, refAnchorRef.current, landmarks, hs, sideRef.current, now) : null,
      segmentTones: active ? segmentTonesFor(segRef.current, segMapRef.current, hs, now) : null,
      segmentSides: hs && hs.viewLabel && hs.viewLabel !== 'side view' ? 'both' : 'read',
      mirrored: true,
    }, drawStateRef.current);
  }, []);

  /**
   * The landmarks to send to the engine for this frame (call after drawOverlay). While someone
   * else overlaps the user (personLock occluded, held OCCLUDED_HOLD_MS), the user's landmarks
   * inside the other person's box (info.covered) go with visibility 0: the engine's own
   * hidden-joint gate then neither counts nor learns from them (sent as they were, they are pulled
   * toward the other person and count phantom reps), while a rep the user does with the joints
   * the engine reads still in the clear is counted.
   */
  const engineLandmarks = useCallback((landmarks) => {
    const fr = frameRef.current;
    if (!landmarks || !fr.occluded || !fr.covered || !fr.covered.length) return landmarks;
    const hidden = new Set(fr.covered);
    return landmarks.map((p, i) => (hidden.has(i) ? { ...p, visibility: 0 } : p));
  }, []);

  /**
   * Call once per camera frame that sends nothing to the engine (no pose: the user is hidden).
   * While the lock says someone else covers the user it feeds the HUD a paused frame, so the HUD
   * shows "someone's in front of you" rather than freezing. Returns whether it did.
   */
  const pauseFrame = useCallback(() => {
    const fr = frameRef.current;
    if (!fr.occluded) return false;
    const cur = trackerRef.current;
    if (!cur) return true;
    try {
      hudRef.current = cur.tracker.push({ mode: cur.mode, metrics: {}, feedback: '', paused: true }, performance.now(),
        landmarksRef.current, { aspect: fr.aspect, occluded: true });
    } catch (err) {
      console.error('Rep tracker failed on a paused frame', err);
      return true;
    }
    const wait = HUD_UPDATE_MS - (performance.now() - lastPushRef.current);
    if (wait <= 0) publish(hudRef.current);
    else if (timerRef.current == null) timerRef.current = setTimeout(() => publish(hudRef.current), wait);
    return true;
  }, [publish]);

  /** Start the current exercise's tracker over (e.g. a "new set" button). */
  const reset = useCallback(() => {
    trackerRef.current?.tracker.reset?.();
    hudRef.current = null;
    resetPoseState(drawStateRef.current);
    resetOverlayExtras(segRef.current, refAnchorRef.current);
    publish(null);
  }, [publish]);

  return {
    hud,
    hudRef,
    sideRef,
    landmarksRef,
    onServerMessage,
    drawOverlay,
    pauseFrame,
    // Framing check of the latest camera frames: { ok, reason, message } or null (framing.js).
    framing,
    tooClose,
    engineLandmarks,
    reset,
    params: meta.params,
    repTransitions: meta.repTransitions,
    metaLoaded: meta.loaded,
  };
}
