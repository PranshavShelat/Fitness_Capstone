// Framing check: are the joints this exercise needs inside the picture?
//
//   framingOf(mode, landmarks, aspect?) -> null (nobody in view) | { ok: true } |
//                                          { ok: false, reason, message }
// aspect = image width / height (default 16:9).
//
// A joint is out of the picture when its x/y lie outside 0-1: for a joint out
// of frame BlazePose still returns a guess, there. (Seen = also rated visible,
// >= 0.5: used for the head / hips of the "too close" check.) The joints needed per exercise are the ones
// the rep is measured on (the core of exercise_specs reads: the arm for arm
// exercises, hip-knee-ankle for squats, shoulder-hip-knee for hinges and floor
// work), on one body side (the engine picks the better-visible side). Joints the
// engine reads only for form rules (a seated press's hips behind the bench, a
// head-on push-up's feet behind the body) are left out: their clips count fine.
// Pure JS (no React / DOM).

const JOINT = {
  shoulder: [11, 12], elbow: [13, 14], wrist: [15, 16],
  hip: [23, 24], knee: [25, 26], ankle: [27, 28],
};
const HEAD = [0, 2, 5, 7, 8];   // nose, eyes, ears
const VIS_MIN = 0.5;
const EDGE = 0.01;              // a joint this far past the image edge still counts as in it

const ARMS = ['shoulder', 'elbow', 'wrist'];
const HINGE = ['shoulder', 'hip', 'knee'];
const LEGS = ['hip', 'knee', 'ankle'];
export const FRAMING_READS = {
  SQUAT: LEGS, LEGEXT: LEGS,
  DEADLIFT: HINGE, RDL: HINGE, HIPTHRUST: HINGE, LEGRAISE: HINGE, PLANK: HINGE, TWIST: HINGE,
  PUSHUP: ['shoulder', 'elbow', 'wrist', 'hip'],
  LATERAL: ['shoulder', 'elbow', 'wrist', 'hip'],
  BICEP: ARMS, HAMMER: ARMS, PRESS: ARMS, PULLDOWN: ARMS, PUSHDOWN: ARMS, DIP: ARMS, PULLUP: ARMS,
  BENCH: ARMS, INCLINE: ARMS, DECLINE: ARMS, FLY: ARMS, TBAR: ARMS,
};
const LEG_JOINTS = new Set(['knee', 'ankle']);

export const FRAMING_TEXT = {
  chest: 'Step back, I can only see your chest',
  middle: 'Move into the middle',
  hands: 'Move back so your hands fit in the frame',
  feet: 'Step back so your feet are in view',
  legs: 'Step back so your legs are in view',
  hips: 'Step back so your hips are in view',
  body: 'Step back so I can see all of you',
};

const inside = p => p.x >= -EDGE && p.x <= 1 + EDGE && p.y >= -EDGE && p.y <= 1 + EDGE;
export const seenJoint = p => Boolean(p) && (p.visibility ?? 1) >= VIS_MIN && inside(p);

// The head is in the picture, above the shoulders. Sat too close, BlazePose
// still "finds" a face with visibility 0.99 - on the chest, just above the
// shoulder line (0.07 shoulder widths above it on a chest-only webcam crop,
// against 0.45 on the same athlete's full frame), so a face less than
// HEAD_RISE_MIN shoulder widths above the shoulders does not count.
const HEAD_RISE_MIN = 0.2;
const WIDE_SHOULDERS = 0.45;
function headSeen(L, a) {
  const ls = L[11], rs = L[12];
  const shoulders = seenJoint(ls) && seenJoint(rs);
  const sw = shoulders ? Math.hypot((ls.x - rs.x) * a, ls.y - rs.y) : 0;
  const sy = shoulders ? (ls.y + rs.y) / 2 : null;
  return HEAD.some(i => {
    const p = L[i];
    if (!seenJoint(p)) return false;
    return sy == null || sy - p.y >= HEAD_RISE_MIN * sw;
  });
}

export function framingOf(mode, L, aspect) {
  const a = Number.isFinite(aspect) && aspect > 0 ? aspect : 16 / 9;
  if (!Array.isArray(L) || L.length < 29) return null;
  const reads = FRAMING_READS[mode] || ['shoulder', 'hip', 'knee'];
  // The side the engine would read (more of the needed joints seen, then fewer out of
  // the picture), and its needed joints that are out of the picture. One inside it but
  // rated hidden (a wrist behind the plates) is not a framing problem: the engine's own
  // visibility gate asks to adjust the camera then.
  let missing = null;
  let best = -1;
  for (let s = 0; s < 2; s++) {
    const pts = reads.map(j => L[JOINT[j][s]]);
    const seen = pts.filter(seenJoint).length;
    const m = reads.filter((j, k) => !pts[k] || !inside(pts[k]));
    if (seen > best || (seen === best && m.length < missing.length)) { best = seen; missing = m; }
  }
  const no = reason => ({ ok: false, reason, message: FRAMING_TEXT[reason] });
  const any = idx => idx.some(i => seenJoint(L[i]));
  const head = headSeen(L, a);
  const hips = any(JOINT.hip);
  const chestSeen = any([...JOINT.shoulder, ...JOINT.elbow]);
  // Cut at one side: most of the needed joints out of the picture are past its left or
  // right edge (not the top or bottom). Checked first: a sideways cut loses the head and
  // hips too, which would read as "too close".
  const off = missing.flatMap(j => JOINT[j].map(i => L[i])).filter(p => p && !inside(p));
  const sideways = off.filter(p => (p.x < -EDGE || p.x > 1 + EDGE) && p.y >= -EDGE && p.y <= 1 + EDGE);
  if (off.length && sideways.length * 2 > off.length) return no('middle');
  // Too close: the shoulders / arms fill the picture and the head and hips are cut off, or
  // the shoulders alone span more than WIDE_SHOULDERS of the picture's width with no hips
  // in it (0.57 on the chest-only crop; 0.1-0.36 with the upper body in view on the clips).
  // Checked before the needed joints: this close, the arm is still in the picture at the
  // top of a curl.
  const wide = seenJoint(L[11]) && seenJoint(L[12]) && Math.abs(L[11].x - L[12].x) > WIDE_SHOULDERS;
  if (!hips && chestSeen && (!head || wide)) return no('chest');
  if (!missing.length) return { ok: true };
  if (missing.includes('wrist')) return no('hands');
  if (missing.includes('ankle')) return no('feet');
  if (missing.some(j => LEG_JOINTS.has(j))) return no('legs');
  if (missing.includes('hip')) return no('hips');
  return no('body');
}

// How many of the 12 limb / torso joints are in view (the overlay hides the
// skeleton below a few, rather than drawing one or two stray segments).
const BODY = [11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28];
export function seenBodyJoints(L) {
  if (!Array.isArray(L)) return 0;
  let n = 0;
  for (const i of BODY) if (seenJoint(L[i])) n++;
  return n;
}

// Steadies framingOf over time, so the guide and its message don't flicker with
// single frames (BlazePose's guesses for joints at the picture's edge come and go):
// a problem shows once most (BAD_SHARE) of the last WINDOW_MS of frames had one -
// the most common reason then - and clears once OK_SHARE of the last OK_MS were
// fine. push(framingOf result, t ms) -> the state to show (null = nobody in view).
const WINDOW_MS = 1000;
const BAD_SHARE = 0.7;
const OK_MS = 500;
const OK_SHARE = 0.9;
export function createFramingFilter() {
  let hist = [];
  let shown = null;
  return {
    push(raw, t) {
      if (!raw) { hist = []; shown = null; return shown; }
      hist.push({ t, raw });
      while (hist.length && hist[0].t < t - WINDOW_MS) hist.shift();
      // Judge only a full window (a fresh start shows nothing for its first WINDOW_MS).
      if (t - hist[0].t < WINDOW_MS * 0.8) return shown;
      if (!shown || shown.ok) {
        const bad = hist.filter(h => !h.raw.ok);
        if (bad.length >= BAD_SHARE * hist.length) {
          const n = {};
          for (const h of bad) n[h.raw.reason] = (n[h.raw.reason] || 0) + 1;
          const reason = Object.keys(n).sort((a, b) => n[b] - n[a])[0];
          shown = bad.filter(h => h.raw.reason === reason).at(-1).raw;
        } else if (!shown) {
          shown = { ok: true };
        }
      } else {
        const recent = hist.filter(h => h.t >= t - OK_MS);
        if (recent.filter(h => h.raw.ok).length >= OK_SHARE * recent.length) shown = { ok: true };
        else {
          // Still misframed: follow the most common reason of the window.
          const n = {};
          for (const h of hist) if (!h.raw.ok) n[h.raw.reason] = (n[h.raw.reason] || 0) + 1;
          const reason = Object.keys(n).sort((a, b) => n[b] - n[a])[0];
          if (reason && reason !== shown.reason) shown = hist.filter(h => h.raw.reason === reason).at(-1).raw;
        }
      }
      return shown;
    },
    reset() { hist = []; shown = null; },
  };
}
