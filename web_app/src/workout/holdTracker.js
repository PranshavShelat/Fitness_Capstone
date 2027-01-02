// HUD state for HOLD exercises (PLANK): no reps, so instead of per-rep checks
// the trainer checks run live over the last few seconds of the hold, and each
// uninterrupted hold ("bout") becomes a card scored by the share of its time
// spent in good form. Same hudState shape as repTracker.js (see CONTRACT.md),
// plus `hold: { seconds, goodPct, holding }` (goodPct = share of the
// current hold with every check passing). Pure JS (no React / DOM).
//
//   const tracker = createHoldTracker('PLANK', params.PLANK);
//   const hud = tracker.push(msg, performance.now() /*, landmarks (optional) */);
//
// The hold timer is the server's own plankHoldDelta (it only runs while the
// body is flat and settled and the camera can see it), so the HUD's seconds
// match what the session records.

import { HUD_EXTRA } from './hudConfigExtra.js';
import { friendlyCue, isGatedMsg, landmarkYaw, toneOfColor, viewOfYaw } from './repTracker.js';

const SERIES_WINDOW_S = 8;
export const HOLD_WINDOW_S = 3;   // live checks look at this much of the hold
const WARN_SHARE = 0.15;          // > 15 % of the window off = warn
const BAD_SHARE = 0.5;            // > half of the window off = bad
const MIN_BOUT_S = 1;             // shorter holds are not carded
const SETUP_CUE = 'GET INTO PLANK POSITION';
// Shown while someone else overlaps the user (as repTracker).
const OCCLUDED_TEXT = 'Paused while someone is in front of you';
const OCCLUDED_HINT = 'Someone\u2019s in front of you';
// Head-on (engine judged 0) form isn't checked: shown instead of the green default.
const NOT_JUDGED_TEXT = 'Turn side-on so I can check your form';

const fin = Number.isFinite;

function passes(c, P, M) {
  const v = M[c.metric];
  if (!fin(v)) return null;
  // c.when(M, P) false: this frame can't be judged (e.g. plank filmed head-on).
  if (c.when && !c.when(M, P)) return null;
  return c.dir === 'max' ? v <= c.good(P) : v >= c.good(P);
}

function statusOfShare(offShare) {
  return offShare > BAD_SHARE ? 'bad' : offShare > WARN_SHARE ? 'warn' : 'good';
}

export function createHoldTracker(mode, params) {
  const cfg = HUD_EXTRA[mode];
  if (!cfg || !cfg.hold) throw new Error(`createHoldTracker: ${mode} is not a hold exercise`);
  const P = {};
  for (const [k, v] of Object.entries(params || {})) if (typeof v === 'number') P[k] = v;
  const formChecks = cfg.checks.filter(c => c.kind === 'holdLimit');
  const prompts = new Set((Array.isArray(cfg.prompts) ? cfg.prompts : []).map(x => String(x).trim().toUpperCase()));

  let S;
  function reset() {
    S = {
      t0: null, lastT: null, holdS: 0, holding: false, everHeld: false,
      series: [], repMarkers: [], reps: [],
      bout: null,                    // { start, holdS, frames: [{t, dt, ok:{id:bool}}] }
      lastReadings: [], lastPrimary: null, viewRatio: null, viewYaw: null,
      occluded: false,
    };
  }
  reset();

  const primaryOf = M => (fin(M[cfg.primary.key]) ? M[cfg.primary.key] * (cfg.primary.scale || 1) : null);

  // Checks over a list of hold frames. `live` = judge the recent window only.
  function evalChecks(frames, holdS, live) {
    return cfg.checks.map(c => {
      const out = { id: c.id, label: c.label, status: 'waiting', valueText: '' };
      if (c.kind === 'holdTime') {
        if (holdS > 0) Object.assign(out, { status: 'good', valueText: c.fmt ? c.fmt(holdS) : `${holdS}` });
        return out;
      }
      let total = 0, off = 0;
      const vals = [];
      for (const f of frames) {
        const ok = f.ok[c.id];
        if (ok == null) continue;
        total += f.dt; if (!ok) off += f.dt;
        vals.push(f.M[c.metric]);
      }
      if (total <= 0) return out;
      out.status = statusOfShare(off / total);
      // Live: the latest value. A finished hold: its typical (median) value -
      // its extremes are mostly getting into and out of position.
      const shown = live ? vals[vals.length - 1] : vals.sort((a, b) => a - b)[vals.length >> 1];
      out.valueText = c.fmt ? c.fmt(shown) : String(Math.round(shown));
      if (!live) out.valueText += ` · ${Math.round(100 * (1 - off / total))}% of the hold`;
      return out;
    });
  }

  // Over a bout's frames (time-weighted): `score` 0-100 = the checks' weighted
  // pass rate (a piked hold - coaching - costs less than a sag - injury, as in
  // repTracker's weights); `allGood` = share of the time every check passed.
  function formOf(frames) {
    let total = 0, num = 0, good = 0;
    for (const f of frames) {
      let w = 0, p = 0, all = true;
      for (const c of formChecks) {
        const ok = f.ok[c.id];
        if (ok == null) continue;
        const cw = c.weight ?? 1;
        w += cw; if (ok) p += cw; else all = false;
      }
      if (!w) continue;
      total += f.dt; num += f.dt * (p / w); if (all) good += f.dt;
    }
    return total > 0
      ? { score: Math.round((100 * num) / total), allGood: Math.round((100 * good) / total) }
      : { score: null, allGood: null };
  }

  function closeBout(t) {
    const b = S.bout;
    S.bout = null;
    if (!b || b.holdS < MIN_BOUT_S) return;
    const checks = evalChecks(b.frames, b.holdS, false);
    S.reps.push({
      index: S.reps.length + 1, score: formOf(b.frames).score, checks,
      tempo: { upS: null, downS: null, holdS: Math.round(b.holdS * 10) / 10 },
      peakSpeed: null,
    });
    S.repMarkers.push(Math.round(t * 1000) / 1000);
  }

  function updateView(landmarks) {
    if (!Array.isArray(landmarks) || landmarks.length < 25) return;
    const [ls, rs, lh, rh] = [landmarks[11], landmarks[12], landmarks[23], landmarks[24]];
    if (!ls || !rs || !lh || !rh) return;
    const sw = Math.hypot(ls.x - rs.x, ls.y - rs.y);
    const torso = Math.hypot((ls.x + rs.x) / 2 - (lh.x + rh.x) / 2, (ls.y + rs.y) / 2 - (lh.y + rh.y) / 2);
    if (torso > 1e-3) S.viewRatio = S.viewRatio == null ? sw / torso : S.viewRatio * 0.9 + (sw / torso) * 0.1;
    // Lying flat the torso runs across the picture, so the width ratio reads side-on as
    // front: the shoulder line's yaw labels the view instead (as repTracker's floor exercises).
    const y = landmarkYaw(landmarks);
    if (y != null) S.viewYaw = S.viewYaw == null ? y : S.viewYaw + (y - S.viewYaw) * 0.2;
  }

  // opts.occluded: someone else overlaps the user (personLock, as repTracker): the hold is
  // paused, not broken - no frames are judged, the bout stays open, and the server's hold
  // seconds still add up (they are what the session records).
  function push(msg, tMs, landmarks, opts) {
    if (S.t0 == null) S.t0 = tMs;
    const t = (tMs - S.t0) / 1000;
    const M = (msg && msg.metrics) || {};
    const tone = toneOfColor(msg && msg.color);
    const dt = Math.max(0, Number(msg && msg.plankHoldDelta) || 0);
    S.occluded = Boolean(opts && opts.occluded);
    if (S.occluded) {
      S.holdS += dt;
      if (S.bout) S.bout.holdS += dt;
      S.lastReadings = S.lastReadings.map(r => (r.joint ? { ...r, value: null, tone: 'neutral' } : r));
      S.lastT = t;
      return snapshot(msg, true, tone, t);
    }
    const gated = isGatedMsg(msg);
    const setup = !gated && msg && msg.feedback === SETUP_CUE;
    const holding = !gated && !setup && (dt > 0 || S.holding);

    if (!gated) {
      updateView(landmarks);
      const v = primaryOf(M);
      if (fin(v)) {
        S.lastPrimary = v;
        S.series.push({ t: Math.round(t * 1000) / 1000, v: Math.round(v * 10) / 10 });
      }
      let n = 0;
      S.lastReadings = cfg.readings.map(r => {
        let val = r.key === 'holdS' ? S.holdS + dt : r.value ? r.value(M, P) : M[r.key];
        if (!fin(val)) val = null;
        const rt = val == null ? 'neutral' : r.tone ? r.tone(val, P, M) : 'neutral';
        // r.note: why there is no value (Readings shows it muted instead of a dash).
        const note = val == null && r.note ? r.note : undefined;
        return { n: r.joint ? (n += 1) : null, label: r.label, value: val == null ? null : Math.round(val), unit: r.unit, tone: rt, joint: r.joint, note };
      });
    } else {
      S.lastReadings = S.lastReadings.map(r => (r.joint ? { ...r, value: null, tone: 'neutral' } : r));
    }

    if (holding) {
      if (!S.bout) S.bout = { start: t, holdS: 0, frames: [] };
      S.holdS += dt;
      S.bout.holdS += dt;
      const ok = {};
      for (const c of formChecks) ok[c.id] = passes(c, P, M);
      // Each frame weighs the time it covers; the first frame of a bout (no
      // delta yet) still counts a little so a 1-frame bout is not empty.
      S.bout.frames.push({ t, dt: dt || 1 / 30, M, ok });
      if (S.bout.frames.length > 3000) S.bout.frames.splice(0, S.bout.frames.length - 3000);
      S.everHeld = true;
    } else if (S.bout && (setup || gated)) {
      closeBout(t);
    }
    S.holding = holding;
    S.lastT = t;

    const tMin = t - SERIES_WINDOW_S;
    while (S.series.length && S.series[0].t < tMin) S.series.shift();
    while (S.repMarkers.length && S.repMarkers[0] < tMin) S.repMarkers.shift();

    return snapshot(msg, gated, tone, t);
  }

  function snapshot(msg, gated, tone, t) {
    const pc = cfg.primary;
    const rest = pc.rest ? pc.rest(P) : null;
    const work = pc.work ? pc.work(P) : null;
    let [lo, hi] = pc.axis || [-40, 40];
    for (const s of S.series) { if (s.v < lo) lo = s.v; if (s.v > hi) hi = s.v; }

    const recent = S.bout ? S.bout.frames.filter(f => f.t >= t - HOLD_WINDOW_S) : [];
    const liveChecks = S.bout
      ? evalChecks(recent, S.bout.holdS, true)
      : cfg.checks.map(c => ({ id: c.id, label: c.label, status: 'waiting', valueText: '' }));

    const pcts = S.reps.map(r => ({ s: r.score, w: r.tempo.holdS }));
    const cur = S.bout ? formOf(S.bout.frames) : { score: null, allGood: null };
    if (cur.score != null) pcts.push({ s: cur.score, w: S.bout.holdS || 1 / 30 });
    const wsum = pcts.reduce((a, p) => a + (p.s == null ? 0 : p.w), 0);
    const setScore = wsum > 0 ? Math.round(pcts.reduce((a, p) => a + (p.s == null ? 0 : p.s * p.w), 0) / wsum) : null;

    let banner;
    if (S.occluded) {
      banner = { text: OCCLUDED_TEXT, tone: 'warn' };
    } else if (gated) {
      banner = { text: msg && msg.feedback ? friendlyCue(msg.feedback) : 'Step back so the camera can see you', tone: 'warn' };
    } else {
      // The config's phase prompts (cfg.prompts) read in the coach's neutral tone.
      const raw = String((msg && msg.feedback) || '').trim().toUpperCase();
      banner = { text: friendlyCue(msg && msg.feedback), tone: tone !== 'bad' && prompts.has(raw) ? 'neutral' : tone };
      // Not side-on (judged 0) the engine skips the form cues and sends its green
      // default ("PERFECT PLANK"): nothing was checked, so ask for the side view.
      const M = (msg && msg.metrics) || {};
      if (M.judged === 0 && tone === 'good') banner = { text: NOT_JUDGED_TEXT, tone: 'neutral' };
    }

    const phaseId = S.holding ? 'hold' : S.everHeld ? 'break' : 'setup';
    const vr = S.viewRatio;
    return {
      title: cfg.title,
      viewHint: cfg.viewHint || 'Whole body in view',
      viewLabel: S.viewYaw != null ? viewOfYaw(S.viewYaw)
        : vr == null ? null : vr < 0.3 ? 'side view' : vr < 0.65 ? 'angled view' : 'front view',
      phases: cfg.phases,
      phaseId,
      primary: {
        label: pc.label, unit: pc.unit,
        value: S.lastPrimary == null ? null : Math.round(S.lastPrimary),
        rest: rest == null ? null : Math.round(rest),
        work: work == null ? null : Math.round(work),
        restLabel: pc.restLabel, workLabel: pc.workLabel,
        min: Math.floor(lo), max: Math.ceil(hi), adaptive: false, ready: true,
      },
      series: S.series.slice(),
      repMarkers: S.repMarkers.slice(),
      readings: S.lastReadings,
      // liveScore = form score of the hold in progress (null between holds).
      current: { index: S.reps.length + 1, checks: liveChecks, liveScore: cur.score, active: S.holding },
      motion: null,
      reps: S.reps.map(r => ({ ...r, checks: r.checks.slice() })),
      setScore,
      banner,
      gated,
      // As repTracker: why scoring is paused, and what to show.
      occluded: S.occluded,
      pause: S.occluded ? 'occluded' : gated ? 'camera' : null,
      pauseHint: S.occluded ? OCCLUDED_HINT : null,
      hold: { seconds: Math.round(S.holdS * 10) / 10, goodPct: cur.allGood, holding: S.holding },
    };
  }

  return { push, reset, get config() { return cfg; }, get primaryKey() { return cfg.primary.key; } };
}
