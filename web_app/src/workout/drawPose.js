// Camera-overlay renderer for the workout HUD.
//
// drawPose(ctx, landmarks, opts, state) draws one frame of the coaching overlay on a 2D
// canvas whose pixel size matches the camera image:
//   - skeleton: the side the engine reads (opts.side) bold violet with white joints, the far
//     side faint, joints with visibility < 0.5 faint and < 0.2 left out
//   - numbered reading markers: a white pill (tone-coloured number + reading text) joined to
//     its joint by a short leader line, e.g. "1  45°" at the elbow
//   - optional sun trail of the read-side wrist (or any joint) over the last ~1.5 s
//   - optional highlight ring on the tracked joint
//   - optional faulty-segment highlight: body segments named in opts.segmentTones
//     (torso, upperArm, forearm, thigh, shin, shoulders, hips) redrawn thick in the
//     warn/bad colour with a soft glow
//   - optional dotted reference line with a small label: horizontal through the hips or
//     shoulders, or vertical through the working elbow ('elbow-vertical') or the body
//     centre between the shoulders ('centre'), or along the body from the shoulder through
//     the ankle ('body-line', push-ups / planks); the label is kept off the marker pills
//     and the rep-counter card / tracking chip drawn over the camera (data-hud-keepout)
//
// Geometry is drawn in raw image coordinates. The canvas is CSS-mirrored (selfie view), so
// with opts.mirrored every piece of text is drawn flipped around its own centre and reads
// correctly on screen.
//
// Runs at camera frame rate: no per-frame arrays/objects except what the canvas API needs;
// trail, smoothing and size caches live in the caller's `state` object.

const VIOLET = '#A99BFF';
const VIOLET_DEEP = '#5B4BDB';
const SUN = '#FFD15C';
const WHITE = '#FFFFFF';
const INK = '#1E1B3A';
const SHADOW = 'rgba(30, 27, 58, 0.45)';
const TONE = { good: '#138A5E', warn: '#B86E00', bad: '#D23B50', neutral: VIOLET_DEEP };
// Same tones as rgba() for the highlight glow.
const TONE_GLOW = { good: 'rgba(19, 138, 94, 0.38)', warn: 'rgba(184, 110, 0, 0.38)', bad: 'rgba(210, 59, 80, 0.38)' };
const FONT_STACK = 'Lexend, ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

const VIS_FAINT = 0.5; // below this a joint/segment is drawn faint
const VIS_HIDE = 0.2; // below this it is not drawn at all
const TRAIL_MS = 1500;
const TRAIL_CAP = 128; // ring-buffer size (1.5 s even at 60+ fps)
const MAX_MARKERS = 8;

// Semantic joint -> [left index, right index] (person's own sides, BlazePose numbering).
const JOINTS = {
  shoulder: [11, 12],
  elbow: [13, 14],
  wrist: [15, 16],
  hip: [23, 24],
  knee: [25, 26],
  ankle: [27, 28],
  heel: [29, 30],
  foot: [31, 32],
  index: [19, 20],
  ear: [7, 8],
};

// For badge placement: the two neighbours whose angle the joint sits in.
const NEIGHBOURS = {
  shoulder: ['hip', 'elbow'],
  elbow: ['shoulder', 'wrist'],
  wrist: ['elbow', 'index'],
  hip: ['shoulder', 'knee'],
  knee: ['hip', 'ankle'],
  ankle: ['knee', 'foot'],
};

// Index -> neighbour indices (-1 = none), built once.
const NB_A = new Int8Array(33).fill(-1);
const NB_B = new Int8Array(33).fill(-1);
for (const name of Object.keys(NEIGHBOURS)) {
  const [a, b] = NEIGHBOURS[name];
  for (let s = 0; s < 2; s++) {
    NB_A[JOINTS[name][s]] = JOINTS[a][s];
    NB_B[JOINTS[name][s]] = JOINTS[b][s];
  }
}

// Body segments: [a, b, group] with group 0 = left, 1 = right, 2 = centre.
const SEGMENTS = [
  [11, 13, 0], [13, 15, 0], [11, 23, 0], [23, 25, 0], [25, 27, 0], [27, 29, 0], [29, 31, 0], [27, 31, 0],
  [12, 14, 1], [14, 16, 1], [12, 24, 1], [24, 26, 1], [26, 28, 1], [28, 30, 1], [30, 32, 1], [28, 32, 1],
  [11, 12, 2], [23, 24, 2],
];
// Named segments for opts.segmentTones: [left a, left b, right a, right b]
// (shoulders/hips are the centre bars, the same on both sides).
const SEG_KEYS = ['torso', 'upperArm', 'forearm', 'thigh', 'shin', 'shoulders', 'hips'];
const SEG_IDX = {
  torso: [11, 23, 12, 24],
  upperArm: [11, 13, 12, 14],
  forearm: [13, 15, 14, 16],
  thigh: [23, 25, 24, 26],
  shin: [25, 27, 26, 28],
  shoulders: [11, 12, 11, 12],
  hips: [23, 24, 23, 24],
};
// Joints that get a dot: [index, group].
const DOTS = [
  [11, 0], [13, 0], [15, 0], [23, 0], [25, 0], [27, 0], [31, 0],
  [12, 1], [14, 1], [16, 1], [24, 1], [26, 1], [28, 1], [32, 1],
];

/** Resolve a joint spec ('elbow', 'l_knee', 'r_wrist', 14) to a landmark index, or -1. */
export function jointIndex(joint, side) {
  if (typeof joint === 'number') return joint >= 0 && joint < 33 ? joint : -1;
  if (typeof joint !== 'string') return -1;
  let s = side === 'l' ? 0 : 1;
  let name = joint;
  if (joint.length > 2 && joint[1] === '_' && (joint[0] === 'l' || joint[0] === 'r')) {
    s = joint[0] === 'l' ? 0 : 1;
    name = joint.slice(2);
  }
  const pair = JOINTS[name];
  return pair ? pair[s] : -1;
}

/** Forget trails and smoothing (call when the exercise or camera changes). */
export function resetPoseState(state) {
  if (!state) return;
  if (state.trail) state.trail.count = 0;
  if (state.markerDir) state.markerDir.fill(0);
}

const fallbackState = {};

function vis(p) {
  return p == null ? 0 : p.visibility == null ? 1 : p.visibility;
}

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

function initState(state) {
  if (!state.refLabel) {
    state.refLabel = { text: null, cx: 0, cy: 0, pw: 0, ph: 0, alt: new Float32Array(8), nAlt: 0, px: 0, py: 0 };
    state.placed = 0;
    // Screen areas the overlay's DOM cards cover (rep counter top-left, tracking chip
    // top-right), in raw canvas px [x0, y0, x1, y1]; refreshed with the display scale.
    state.keepout = new Float32Array(4 * 4);
    state.nKeepout = 0;
  }
  if (!state.trail) {
    state.trail = { xs: new Float32Array(TRAIL_CAP), ys: new Float32Array(TRAIL_CAP), ts: new Float64Array(TRAIL_CAP), head: 0, count: 0 };
    state.markerDir = new Float32Array(MAX_MARKERS * 3); // per marker slot: dx, dy, joint+1
    state.rects = new Float32Array(MAX_MARKERS * 4); // placed pill rects this frame
    state.sizeKey = -1;
    state.dispScale = 0;
    state.dispFrame = 0;
  }
}

// Unit size u in canvas px. Based on the image size, then kept within a readable range of
// on-screen CSS pixels when the canvas is displayed (object-contain) much smaller/larger.
function unitFor(state, canvas, w, h, scale) {
  if (state.dispFrame-- <= 0) {
    state.dispFrame = 15;
    const cw = canvas.clientWidth || 0;
    const ch = canvas.clientHeight || 0;
    state.dispScale = cw > 0 && ch > 0 ? Math.min(cw / w, ch / h) : 0;
    measureKeepout(state, canvas, w, h);
  }
  let u = Math.sqrt(w * h) / 900;
  const d = state.dispScale;
  if (d > 0) u = clamp(u, 0.75 / d, 1.5 / d);
  u *= scale > 0 ? scale : 1;
  return Math.round(u * 100) / 100; // quantised so the size cache below rarely rebuilds
}

// The cards drawn over the camera (CameraStage's corner row, marked data-hud-keepout): the
// reference-line label is kept off them. Container px -> canvas px (object-contain), kept
// in screen orientation (x from the screen's left; labelHits flips raw x when mirrored).
function measureKeepout(state, canvas, w, h) {
  state.nKeepout = 0;
  const d = state.dispScale;
  const host = canvas.parentElement;
  if (!(d > 0) || !host || typeof host.querySelector !== 'function') return;
  const row = host.querySelector('[data-hud-keepout]');
  if (!row) return;
  const cr = canvas.getBoundingClientRect();
  const ox = (cr.width - w * d) / 2;
  const oy = (cr.height - h * d) / 2;
  const ko = state.keepout;
  for (let i = 0; i < row.children.length && state.nKeepout < 4; i++) {
    const r = row.children[i].getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const k = state.nKeepout * 4;
    ko[k] = (r.left - cr.left - ox) / d;
    ko[k + 1] = (r.top - cr.top - oy) / d;
    ko[k + 2] = (r.right - cr.left - ox) / d;
    ko[k + 3] = (r.bottom - cr.top - oy) / d;
    state.nKeepout += 1;
  }
}

function sizesFor(state, u) {
  if (state.sizeKey === u) return state.sizes;
  const px = (n) => Math.max(8, Math.round(n * u));
  state.sizes = {
    chipFont: `600 ${px(17)}px ${FONT_STACK}`,
    badgeFont: `700 ${px(14)}px ${FONT_STACK}`,
    labelFont: `500 ${px(13)}px ${FONT_STACK}`,
    dotDash: [0.01, 11 * u],
    noDash: [],
  };
  state.sizeKey = u;
  return state.sizes;
}

function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

// Enter a text frame centred at raw (cx, cy) that reads correctly on the (mirrored) screen.
function textFrame(ctx, cx, cy, mirrored) {
  ctx.save();
  ctx.translate(cx, cy);
  if (mirrored) ctx.scale(-1, 1);
}

/**
 * Draw one overlay frame.
 * @param {CanvasRenderingContext2D} ctx  canvas sized to the camera image
 * @param {Array<{x:number,y:number,z?:number,visibility?:number}>|null} landmarks  33 BlazePose points
 * @param {object} [opts]
 * @param {'l'|'r'} [opts.side='r']  side the engine reads (bold); the other is faint
 * @param {Array<{n:number, joint:string|number, text?:string, tone?:'good'|'warn'|'bad'|'neutral'}>} [opts.markers]
 * @param {boolean|string} [opts.trail]  true = read-side wrist, or a joint spec ('hip', 'l_wrist', ...)
 * @param {boolean|string} [opts.ring]  highlight ring joint; defaults to the trail joint, false = none
 * @param {{kind:'hip'|'shoulder'|'elbow-vertical'|'centre'|'body-line', label?:string, x?:number, y?:number, tilt?:boolean}|null} [opts.refLine]
 *   hip/shoulder: horizontal line at that height (or at y, 0-1 of the image height);
 *   elbow-vertical: vertical line at the read-side elbow, centre: vertical line between
 *   the shoulders; either at x (0-1 of the image width, raw image coordinates) when
 *   given, e.g. a position frozen at the start of the rep
 * @param {Object<string,'warn'|'bad'>} [opts.segmentTones]  faulty segments to highlight,
 *   e.g. { torso: 'warn', upperArm: 'bad' }; keys torso, upperArm, forearm, thigh, shin,
 *   shoulders, hips
 * @param {'read'|'both'} [opts.segmentSides='read']  highlight on the read side only, or
 *   on both sides (front view)
 * @param {boolean} [opts.mirrored=true]  canvas is CSS-mirrored: counter-mirror text
 * @param {number} [opts.now]  timestamp in ms for the trail (default performance.now())
 * @param {number} [opts.scale=1]  extra size multiplier
 * @param {boolean} [opts.clear=true]  clear the canvas first
 * @param {object} [state]  persistent object (e.g. useRef({}).current) for trail + smoothing
 */
export function drawPose(ctx, landmarks, opts, state) {
  const o = opts || {};
  const st = state || fallbackState;
  initState(st);
  const canvas = ctx.canvas;
  const w = canvas.width;
  const h = canvas.height;
  if (o.clear !== false) ctx.clearRect(0, 0, w, h);
  if (!landmarks || landmarks.length < 33 || w === 0 || h === 0) return;

  const mirrored = o.mirrored !== false;
  const readGroup = o.side === 'l' ? 0 : 1;
  const side = readGroup === 0 ? 'l' : 'r';
  const u = unitFor(st, canvas, w, h, o.scale);
  const S = sizesFor(st, u);
  const lm = landmarks;

  ctx.save();
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  ctx.setLineDash(S.noDash);

  // ---- far side + low-visibility segments (faint) ----
  ctx.beginPath();
  let any = false;
  for (let i = 0; i < SEGMENTS.length; i++) {
    const seg = SEGMENTS[i];
    const a = lm[seg[0]];
    const b = lm[seg[1]];
    const v = Math.min(vis(a), vis(b));
    if (v < VIS_HIDE) continue;
    if (seg[2] === readGroup && v >= VIS_FAINT) continue;
    if (seg[2] === 2 && v >= VIS_FAINT) continue;
    ctx.moveTo(a.x * w, a.y * h);
    ctx.lineTo(b.x * w, b.y * h);
    any = true;
  }
  if (any) {
    ctx.globalAlpha = 0.55;
    ctx.strokeStyle = VIOLET;
    ctx.lineWidth = 3 * u;
    ctx.stroke();
  }
  ctx.globalAlpha = 0.6;
  ctx.fillStyle = WHITE;
  ctx.beginPath();
  for (let i = 0; i < DOTS.length; i++) {
    const p = lm[DOTS[i][0]];
    const v = vis(p);
    if (v < VIS_HIDE || (DOTS[i][1] === readGroup && v >= VIS_FAINT)) continue;
    ctx.moveTo(p.x * w + 3 * u, p.y * h);
    ctx.arc(p.x * w, p.y * h, 3 * u, 0, Math.PI * 2);
  }
  ctx.fill();

  // ---- centre segments (shoulder and hip bars) ----
  ctx.beginPath();
  any = false;
  for (let i = SEGMENTS.length - 2; i < SEGMENTS.length; i++) {
    const a = lm[SEGMENTS[i][0]];
    const b = lm[SEGMENTS[i][1]];
    if (Math.min(vis(a), vis(b)) < VIS_FAINT) continue;
    ctx.moveTo(a.x * w, a.y * h);
    ctx.lineTo(b.x * w, b.y * h);
    any = true;
  }
  if (any) {
    ctx.globalAlpha = 0.85;
    ctx.strokeStyle = VIOLET_DEEP;
    ctx.lineWidth = 6 * u;
    ctx.stroke();
    ctx.strokeStyle = VIOLET;
    ctx.lineWidth = 3.5 * u;
    ctx.stroke();
  }
  ctx.globalAlpha = 1;

  // ---- reference line ----
  st.refLabel.text = null;
  if (o.refLine) drawRefLine(ctx, lm, o.refLine, w, h, u, S, mirrored, side, st);

  // ---- trail ----
  let trailJoint = -1;
  if (o.trail) {
    trailJoint = jointIndex(o.trail === true ? 'wrist' : o.trail, side);
    const now = o.now != null ? o.now : performance.now();
    pushTrail(st.trail, lm[trailJoint], now, w, h);
    drawTrail(ctx, st.trail, now, u);
  }

  // ---- read side (bold) ----
  ctx.beginPath();
  any = false;
  for (let i = 0; i < SEGMENTS.length; i++) {
    const seg = SEGMENTS[i];
    if (seg[2] !== readGroup) continue;
    const a = lm[seg[0]];
    const b = lm[seg[1]];
    if (Math.min(vis(a), vis(b)) < VIS_FAINT) continue;
    ctx.moveTo(a.x * w, a.y * h);
    ctx.lineTo(b.x * w, b.y * h);
    any = true;
  }
  if (any) {
    ctx.strokeStyle = 'rgba(169, 155, 255, 0.28)';
    ctx.lineWidth = 18 * u;
    ctx.stroke();
    ctx.strokeStyle = VIOLET_DEEP;
    ctx.lineWidth = 8 * u;
    ctx.stroke();
    ctx.strokeStyle = VIOLET;
    ctx.lineWidth = 4.5 * u;
    ctx.stroke();
  }
  ctx.beginPath();
  for (let i = 0; i < DOTS.length; i++) {
    if (DOTS[i][1] !== readGroup) continue;
    const p = lm[DOTS[i][0]];
    if (vis(p) < VIS_FAINT) continue;
    const r = 5.5 * u;
    ctx.moveTo(p.x * w + r, p.y * h);
    ctx.arc(p.x * w, p.y * h, r, 0, Math.PI * 2);
  }
  ctx.fillStyle = WHITE;
  ctx.fill();
  ctx.strokeStyle = VIOLET_DEEP;
  ctx.lineWidth = 2.5 * u;
  ctx.stroke();

  // ---- faulty segments (warn/bad) ----
  if (o.segmentTones) drawSegmentTones(ctx, lm, o.segmentTones, o.segmentSides === 'both', readGroup, w, h, u);

  // ---- highlight ring ----
  const ringJoint = o.ring === false ? -1 : o.ring != null && o.ring !== true ? jointIndex(o.ring, side) : trailJoint;
  if (ringJoint >= 0 && vis(lm[ringJoint]) >= VIS_FAINT) {
    const x = lm[ringJoint].x * w;
    const y = lm[ringJoint].y * h;
    ctx.beginPath();
    ctx.arc(x, y, 16 * u, 0, Math.PI * 2);
    ctx.strokeStyle = SHADOW;
    ctx.lineWidth = 6.5 * u;
    ctx.stroke();
    ctx.strokeStyle = SUN;
    ctx.lineWidth = 3.5 * u;
    ctx.stroke();
  }

  // ---- numbered markers ----
  const markers = o.markers;
  st.placed = 0;
  if (markers && markers.length) drawMarkers(ctx, lm, markers, side, w, h, u, S, mirrored, st);

  // ---- reference line label (after the markers, clear of their pills) ----
  if (st.refLabel.text) drawRefLabel(ctx, st, h, u, S, mirrored, w);

  ctx.restore();
}

function pushTrail(tr, p, now, w, h) {
  if (tr.count > 0) {
    const last = tr.ts[(tr.head - 1 + TRAIL_CAP) % TRAIL_CAP];
    if (now < last || now - last > 1000) tr.count = 0; // clock reset or long gap
    else if (now - last < 10) return; // same camera frame drawn again
  }
  if (!p || vis(p) < VIS_FAINT) return;
  tr.xs[tr.head] = p.x * w;
  tr.ys[tr.head] = p.y * h;
  tr.ts[tr.head] = now;
  tr.head = (tr.head + 1) % TRAIL_CAP;
  if (tr.count < TRAIL_CAP) tr.count++;
}

function drawTrail(ctx, tr, now, u) {
  if (tr.count < 2) return;
  const spacing = 14 * u;
  const r = 5 * u;
  let lastX = -1e9;
  let lastY = -1e9;
  const start = (tr.head - tr.count + TRAIL_CAP) % TRAIL_CAP;
  ctx.lineWidth = 2 * u;
  ctx.strokeStyle = SHADOW;
  ctx.fillStyle = SUN;
  for (let k = 0; k < tr.count - 1; k++) { // newest point sits under the ring/joint
    const i = (start + k) % TRAIL_CAP;
    const age = now - tr.ts[i];
    if (age > TRAIL_MS) continue;
    const x = tr.xs[i];
    const y = tr.ys[i];
    const dx = x - lastX;
    const dy = y - lastY;
    if (dx * dx + dy * dy < spacing * spacing) continue;
    lastX = x;
    lastY = y;
    const f = 1 - age / TRAIL_MS;
    ctx.globalAlpha = 0.2 + 0.8 * f;
    const rr = r * (0.6 + 0.4 * f);
    ctx.beginPath();
    ctx.arc(x, y, rr, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

// Redraw the named segments over the skeleton in their tone: soft glow, white edge,
// tone core, then the end joints as white dots ringed in the tone.
function drawSegmentTones(ctx, lm, tones, both, readGroup, w, h, u) {
  for (let pass = 0; pass < 2; pass++) { // warn first, bad on top
    const tone = pass === 0 ? 'warn' : 'bad';
    ctx.beginPath();
    let any = false;
    for (let k = 0; k < SEG_KEYS.length; k++) {
      const key = SEG_KEYS[k];
      if (tones[key] !== tone) continue;
      const idx = SEG_IDX[key];
      const centre = idx[0] === idx[2];
      for (let s = 0; s < 2; s++) {
        if (s === 1 && centre) break;
        if (!centre && !both && s !== readGroup) continue;
        const a = lm[idx[s * 2]];
        const b = lm[idx[s * 2 + 1]];
        if (Math.min(vis(a), vis(b)) < VIS_FAINT) continue;
        ctx.moveTo(a.x * w, a.y * h);
        ctx.lineTo(b.x * w, b.y * h);
        any = true;
      }
    }
    if (!any) continue;
    ctx.strokeStyle = TONE_GLOW[tone];
    ctx.lineWidth = 24 * u;
    ctx.stroke();
    ctx.strokeStyle = WHITE;
    ctx.lineWidth = 11.5 * u;
    ctx.stroke();
    ctx.strokeStyle = TONE[tone];
    ctx.lineWidth = 7.5 * u;
    ctx.stroke();
    // End joints.
    ctx.beginPath();
    for (let k = 0; k < SEG_KEYS.length; k++) {
      const key = SEG_KEYS[k];
      if (tones[key] !== tone) continue;
      const idx = SEG_IDX[key];
      const centre = idx[0] === idx[2];
      for (let s = 0; s < 2; s++) {
        if (s === 1 && centre) break;
        if (!centre && !both && s !== readGroup) continue;
        const a = lm[idx[s * 2]];
        const b = lm[idx[s * 2 + 1]];
        if (Math.min(vis(a), vis(b)) < VIS_FAINT) continue;
        const r = 5.5 * u;
        ctx.moveTo(a.x * w + r, a.y * h);
        ctx.arc(a.x * w, a.y * h, r, 0, Math.PI * 2);
        ctx.moveTo(b.x * w + r, b.y * h);
        ctx.arc(b.x * w, b.y * h, r, 0, Math.PI * 2);
      }
    }
    ctx.fillStyle = WHITE;
    ctx.fill();
    ctx.strokeStyle = TONE[tone];
    ctx.lineWidth = 2.5 * u;
    ctx.stroke();
  }
}

/**
 * Raw image x (0-1) of a vertical reference line from the landmarks: the read-side elbow
 * ('elbow-vertical') or the middle of the shoulders ('centre', falling back to the hips,
 * then to one shoulder). null when the joints are not visible.
 */
export function refLineX(landmarks, kind, side) {
  const lm = landmarks;
  if (!lm || lm.length < 33) return null;
  if (kind === 'elbow-vertical') {
    const p = lm[jointIndex('elbow', side)];
    return vis(p) >= VIS_FAINT ? p.x : null;
  }
  if (kind === 'centre') {
    for (let k = 0; k < 2; k++) {
      const a = lm[k === 0 ? 11 : 23];
      const b = lm[k === 0 ? 12 : 24];
      if (vis(a) >= VIS_FAINT && vis(b) >= VIS_FAINT) return (a.x + b.x) / 2;
    }
    const a = lm[11];
    const b = lm[12];
    if (vis(a) >= VIS_FAINT || vis(b) >= VIS_FAINT) return vis(a) >= vis(b) ? a.x : b.x;
  }
  return null;
}

// Vertical dotted line, full image height, labelled just above the head (or below the
// feet when the head is at the top of the frame).
function drawVerticalRefLine(ctx, lm, ref, w, h, u, S, mirrored, side, st) {
  const xn = typeof ref.x === 'number' && Number.isFinite(ref.x) ? ref.x : refLineX(lm, ref.kind, side);
  if (xn == null) return;
  const x = xn * w;
  ctx.save();
  ctx.setLineDash(S.dotDash);
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(x, 0);
  ctx.lineTo(x, h);
  ctx.strokeStyle = SHADOW;
  ctx.lineWidth = 6 * u;
  ctx.stroke();
  ctx.strokeStyle = WHITE;
  ctx.lineWidth = 3.5 * u;
  ctx.stroke();
  ctx.restore();

  const label = ref.label;
  if (!label) return;
  ctx.font = S.labelFont;
  const tw = ctx.measureText(label).width;
  const ph = 24 * u;
  const pw = tw + 20 * u;
  // Top of the body: nose, ears, shoulders; bottom: ankles, heels, feet.
  let top = Infinity;
  let bottom = -Infinity;
  for (let i = 0; i < 33; i++) {
    const p = lm[i];
    if (vis(p) < VIS_FAINT) continue;
    if ((i === 0 || i === 7 || i === 8 || i === 11 || i === 12) && p.y * h < top) top = p.y * h;
    if (i >= 27 && p.y * h > bottom) bottom = p.y * h;
  }
  const gap = 34 * u;
  const cx = clamp(x, pw / 2 + 4 * u, w - pw / 2 - 4 * u);
  const aboveOk = top !== Infinity && top - gap - ph / 2 >= ph / 2 + 4 * u;
  const belowOk = bottom !== -Infinity && bottom + gap + ph / 2 <= h - ph / 2 - 4 * u;
  // Above the head, else below the feet, else the top edge; the others are the fallbacks
  // drawRefLabel tries when the first spot is under a marker pill or an overlay card.
  if (aboveOk) queueLabel(st, label, cx, top - gap, pw, ph);
  else if (belowOk) queueLabel(st, label, cx, bottom + gap, pw, ph);
  else queueLabel(st, label, cx, ph / 2 + 8 * u, pw, ph);
  if (aboveOk && belowOk) queueAlt(st, cx, bottom + gap);
  if (top !== Infinity && bottom !== -Infinity) queueAlt(st, cx, clamp((top + bottom) / 2, ph, h - ph));
  queueAlt(st, cx, h - ph / 2 - 8 * u);
}

// Dashed line from the shoulder through the ankle (read side, else the other side),
// run on past both ends: a straight push-up / plank body lies on it, sagging hips
// dip below it and piked hips rise above it. Labelled beside its middle.
function drawBodyLine(ctx, lm, ref, w, h, u, S, side, st) {
  let a = null;
  let b = null;
  for (let k = 0; k < 2 && !a; k++) {
    const sd = (k === 0) === (side === 'l') ? 0 : 1;
    const sh = lm[JOINTS.shoulder[sd]];
    const an = lm[JOINTS.ankle[sd]];
    if (vis(sh) >= VIS_FAINT && vis(an) >= VIS_FAINT) { a = sh; b = an; }
  }
  if (!a) return;
  const ax = a.x * w;
  const ay = a.y * h;
  const dx = b.x * w - ax;
  const dy = b.y * h - ay;
  const len = Math.hypot(dx, dy);
  if (len < 20 * u) return;
  const ext = 0.12;
  ctx.save();
  ctx.setLineDash(S.dotDash);
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(ax - dx * ext, ay - dy * ext);
  ctx.lineTo(ax + dx * (1 + ext), ay + dy * (1 + ext));
  ctx.strokeStyle = SHADOW;
  ctx.lineWidth = 6 * u;
  ctx.stroke();
  ctx.strokeStyle = WHITE;
  ctx.lineWidth = 3.5 * u;
  ctx.stroke();
  ctx.restore();

  const label = ref.label;
  if (!label) return;
  ctx.font = S.labelFont;
  const pw = ctx.measureText(label).width + 20 * u;
  const ph = 24 * u;
  // Normal to the line, pointing up the picture (the floor side is usually below).
  let nx = -dy / len;
  let ny = dx / len;
  if (ny > 0) { nx = -nx; ny = -ny; }
  const off = ph / 2 + Math.abs(nx) * pw / 2 + 12 * u;
  const at = (t, sgn) => [
    clamp(ax + dx * t + nx * off * sgn, pw / 2 + 4 * u, w - pw / 2 - 4 * u),
    clamp(ay + dy * t + ny * off * sgn, ph / 2 + 4 * u, h - ph / 2 - 4 * u),
  ];
  const [c0x, c0y] = at(0.5, 1);
  queueLabel(st, label, c0x, c0y, pw, ph);
  for (const [t, sgn] of [[0.5, -1], [0.8, 1], [0.2, 1]]) {
    const [cx, cy] = at(t, sgn);
    queueAlt(st, cx, cy);
  }
}

function drawRefLine(ctx, lm, ref, w, h, u, S, mirrored, side, st) {
  if (ref.kind === 'elbow-vertical' || ref.kind === 'centre') {
    drawVerticalRefLine(ctx, lm, ref, w, h, u, S, mirrored, side, st);
    return;
  }
  if (ref.kind === 'body-line') {
    drawBodyLine(ctx, lm, ref, w, h, u, S, side, st);
    return;
  }
  const pair = JOINTS[ref.kind === 'shoulder' ? 'shoulder' : 'hip'];
  const a = lm[pair[0]];
  const b = lm[pair[1]];
  const va = vis(a) >= VIS_FAINT;
  const vb = vis(b) >= VIS_FAINT;
  let y0;
  let slope = 0;
  let xMid = w / 2;
  if (typeof ref.y === 'number') {
    y0 = ref.y * h;
  } else if (va && vb) {
    y0 = ((a.y + b.y) / 2) * h;
    xMid = ((a.x + b.x) / 2) * w;
    const dx = (b.x - a.x) * w;
    if (ref.tilt && Math.abs(dx) > 0.06 * w) slope = clamp(((b.y - a.y) * h) / dx, -0.3, 0.3);
  } else if (va || vb) {
    y0 = (va ? a.y : b.y) * h;
  } else {
    return;
  }
  const yAt = (x) => y0 + (x - xMid) * slope;

  ctx.save();
  ctx.setLineDash(S.dotDash);
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(0, yAt(0));
  ctx.lineTo(w, yAt(w));
  ctx.strokeStyle = SHADOW;
  ctx.lineWidth = 6 * u;
  ctx.stroke();
  ctx.strokeStyle = WHITE;
  ctx.lineWidth = 3.5 * u;
  ctx.stroke();
  ctx.restore();

  const label = ref.label;
  if (!label) return;
  ctx.font = S.labelFont;
  const tw = ctx.measureText(label).width;
  const ph = 24 * u;
  const pw = tw + 20 * u;
  const m = 14 * u;
  const cyAt = (cx) => clamp(yAt(cx) - 8 * u - ph / 2, ph / 2 + 2, h - ph / 2 - 2);
  // On the line just past the body's screen-right side (clear of the rep counter card
  // at the top left), else past its screen-left side, else the line's right / left end.
  // Screen x = raw x flipped when mirrored.
  let lo = Infinity;
  let hi = -Infinity;
  for (let i = 0; i < 33; i++) {
    const p = lm[i];
    if (vis(p) < VIS_FAINT) continue;
    const sx = (mirrored ? 1 - p.x : p.x) * w;
    if (sx < lo) lo = sx;
    if (sx > hi) hi = sx;
  }
  const raw = (sx) => (mirrored ? w - sx : sx);
  const spots = [];
  if (hi !== -Infinity && hi + m + pw <= w - m) spots.push(hi + m + pw / 2);
  if (lo !== Infinity && lo - m - pw >= m) spots.push(lo - m - pw / 2);
  spots.push(w - m - pw / 2, m + pw / 2);
  queueLabel(st, label, raw(spots[0]), cyAt(raw(spots[0])), pw, ph);
  for (let k = 1; k < spots.length; k++) queueAlt(st, raw(spots[k]), cyAt(raw(spots[k])));
}

// The reference line's label is drawn after the markers (queueLabel keeps it), moved
// up or down past any marker pill it would overlap.
function queueLabel(st, text, cx, cy, pw, ph) {
  const L = st.refLabel;
  L.text = text;
  L.cx = cx;
  L.cy = cy;
  L.pw = pw;
  L.ph = ph;
  L.nAlt = 0;
}

// A fallback spot for the queued label (up to 4), tried in order when the first one is
// covered by a marker pill or an overlay card.
function queueAlt(st, cx, cy) {
  const L = st.refLabel;
  if (L.nAlt >= 4) return;
  L.alt[L.nAlt * 2] = cx;
  L.alt[L.nAlt * 2 + 1] = cy;
  L.nAlt += 1;
}

// Does a label pill at raw (cx, cy) overlap a marker pill (markers = true) or an overlay card?
function labelHits(st, cx, cy, pw, ph, pad, w, mirrored, markers = true) {
  const rects = st.rects;
  if (markers) {
    for (let k = 0; k < st.placed; k++) {
      const r = k * 4;
      if (Math.abs(cx - rects[r]) < (pw + rects[r + 2]) / 2 + pad && Math.abs(cy - rects[r + 1]) < (ph + rects[r + 3]) / 2 + pad) return true;
    }
  }
  const sx = mirrored ? w - cx : cx;
  const ko = st.keepout;
  for (let k = 0; k < st.nKeepout; k++) {
    const r = k * 4;
    if (sx + pw / 2 + pad > ko[r] && sx - pw / 2 - pad < ko[r + 2] && cy + ph / 2 + pad > ko[r + 1] && cy - ph / 2 - pad < ko[r + 3]) return true;
  }
  return false;
}

// First free spot: each candidate (queued spot, then its fallbacks) as given, then moved up
// or down in steps; clear of marker pills and the overlay cards, else of the cards alone.
function placeRefLabel(st, h, u, w, mirrored) {
  const L = st.refLabel;
  const { pw, ph } = L;
  const pad = 4 * u;
  const step = ph + 6 * u;
  for (let pass = 0; pass < 2; pass++) {
    const markers = pass === 0;
    for (let c = 0; c <= L.nAlt; c++) {
      const cx = c === 0 ? L.cx : L.alt[(c - 1) * 2];
      const cy0 = c === 0 ? L.cy : L.alt[(c - 1) * 2 + 1];
      for (let k = 0; k <= 8; k++) {
        const y = cy0 - Math.ceil(k / 2) * step * (k % 2 ? 1 : -1);
        if (y < ph / 2 + 2 || y > h - ph / 2 - 2) continue;
        if (!labelHits(st, cx, y, pw, ph, pad, w, mirrored, markers)) { L.px = cx; L.py = y; return; }
      }
    }
  }
  L.px = L.cx;
  L.py = L.cy;
}

function drawRefLabel(ctx, st, h, u, S, mirrored, w) {
  const L = st.refLabel;
  const { pw, ph } = L;
  placeRefLabel(st, h, u, w, mirrored);
  const cx = L.px;
  const cy = L.py;
  ctx.font = S.labelFont;
  textFrame(ctx, cx, cy, mirrored);
  ctx.globalAlpha = 0.92;
  roundRect(ctx, -pw / 2, -ph / 2, pw, ph, ph / 2);
  ctx.fillStyle = WHITE;
  ctx.fill();
  ctx.globalAlpha = 1;
  ctx.fillStyle = INK;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(L.text, 0, 1 * u);
  ctx.restore();
}

function drawMarkers(ctx, lm, markers, side, w, h, u, S, mirrored, st) {
  // Torso centre: badges point away from it when a limb is straight.
  let cxs = 0;
  let cys = 0;
  let cn = 0;
  for (let k = 0; k < 4; k++) {
    const p = lm[k < 2 ? 11 + k : 21 + k];
    if (vis(p) >= VIS_HIDE) {
      cxs += p.x * w;
      cys += p.y * h;
      cn++;
    }
  }
  const tcx = cn ? cxs / cn : w / 2;
  const tcy = cn ? cys / cn : h / 2;

  const rects = st.rects;
  const dirs = st.markerDir;
  let placed = 0;
  const ph = 34 * u; // pill height
  const br = 12.5 * u; // badge radius
  const pad = (ph - 2 * br) / 2;
  const gap = 8 * u;
  const padR = 13 * u;
  const lead = 50 * u; // joint -> badge distance

  const n = Math.min(markers.length, MAX_MARKERS);
  for (let mi = 0; mi < n; mi++) {
    const mk = markers[mi];
    const j = jointIndex(mk.joint, side);
    if (j < 0) continue;
    const p = lm[j];
    if (vis(p) < VIS_HIDE) continue;
    const jx = p.x * w;
    const jy = p.y * h;

    // Direction: outside of the joint's angle; perpendicular to the limb when it is straight.
    let dx = jx - tcx;
    let dy = jy - tcy;
    const ia = NB_A[j];
    const ib = NB_B[j];
    if (ia >= 0 && ib >= 0 && vis(lm[ia]) >= VIS_HIDE && vis(lm[ib]) >= VIS_HIDE) {
      let ax = lm[ia].x * w - jx;
      let ay = lm[ia].y * h - jy;
      let bx = lm[ib].x * w - jx;
      let by = lm[ib].y * h - jy;
      const la = Math.hypot(ax, ay) || 1;
      const lb = Math.hypot(bx, by) || 1;
      ax /= la; ay /= la; bx /= lb; by /= lb;
      const ox = -(ax + bx);
      const oy = -(ay + by);
      const ol = Math.hypot(ox, oy);
      if (ol > 0.35) {
        dx = ox / ol;
        dy = oy / ol;
      } else {
        let px = -(by - ay);
        let py = bx - ax;
        if (px * (jx - tcx) + py * (jy - tcy) < 0) { px = -px; py = -py; }
        dx = px;
        dy = py;
      }
    }
    let dl = Math.hypot(dx, dy) || 1;
    dx /= dl;
    dy /= dl;
    // Temporal smoothing per marker slot (reset when the slot's joint changes).
    const di = mi * 3;
    if (dirs[di + 2] === j + 1) {
      dx = dirs[di] * 0.7 + dx * 0.3;
      dy = dirs[di + 1] * 0.7 + dy * 0.3;
      dl = Math.hypot(dx, dy) || 1;
      dx /= dl;
      dy /= dl;
    }
    dirs[di] = dx;
    dirs[di + 1] = dy;
    dirs[di + 2] = j + 1;

    const text = mk.text == null ? '' : String(mk.text);
    ctx.font = S.chipFont;
    const tw = text ? ctx.measureText(text).width : 0;
    const pw = text ? pad + 2 * br + gap + tw + padR : ph;

    // Pill grows away from the body; in raw coordinates that is the sign of dx either way.
    const rawSign = dx >= 0 ? 1 : -1;
    let bxr = jx + dx * lead;
    let byr = jy + dy * lead;
    let pcx = bxr + rawSign * (pw / 2 - pad - br);
    let pcy = byr;
    pcx = clamp(pcx, pw / 2 + 4 * u, w - pw / 2 - 4 * u);
    pcy = clamp(pcy, ph / 2 + 4 * u, h - ph / 2 - 4 * u);
    // Nudge down/up past pills already placed this frame.
    for (let tries = 0; tries < 4; tries++) {
      let hit = -1;
      for (let k = 0; k < placed; k++) {
        const r = k * 4;
        if (Math.abs(pcx - rects[r]) < (pw + rects[r + 2]) / 2 + 4 * u && Math.abs(pcy - rects[r + 1]) < (ph + rects[r + 3]) / 2 + 4 * u) { hit = k; break; }
      }
      if (hit < 0) break;
      const ry = rects[hit * 4 + 1];
      const step = (ph + rects[hit * 4 + 3]) / 2 + 6 * u;
      const dirY = pcy >= ry ? 1 : -1;
      pcy = ry + dirY * step;
      if (pcy < ph / 2 || pcy > h - ph / 2) pcy = ry - dirY * step;
    }
    rects[placed * 4] = pcx;
    rects[placed * 4 + 1] = pcy;
    rects[placed * 4 + 2] = pw;
    rects[placed * 4 + 3] = ph;
    placed++;
    st.placed = placed;
    bxr = pcx - rawSign * (pw / 2 - pad - br);
    byr = pcy;

    const tone = TONE[mk.tone] || TONE.neutral;

    // Leader line + joint ring in the marker's tone.
    ctx.beginPath();
    ctx.moveTo(jx, jy);
    ctx.lineTo(bxr, byr);
    ctx.strokeStyle = SHADOW;
    ctx.lineWidth = 4.5 * u;
    ctx.stroke();
    ctx.strokeStyle = WHITE;
    ctx.lineWidth = 2.5 * u;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(jx, jy, 9 * u, 0, Math.PI * 2);
    ctx.strokeStyle = WHITE;
    ctx.lineWidth = 5.5 * u;
    ctx.stroke();
    ctx.strokeStyle = tone;
    ctx.lineWidth = 3 * u;
    ctx.stroke();

    // Pill, drawn in a screen-oriented frame so its text is never mirrored.
    const screenSign = mirrored ? -rawSign : rawSign;
    const badgeLocal = -screenSign * (pw / 2 - pad - br);
    textFrame(ctx, pcx, pcy, mirrored);
    roundRect(ctx, -pw / 2, -ph / 2 + 1.5 * u, pw, ph, ph / 2); // soft drop shadow
    ctx.fillStyle = 'rgba(30, 27, 58, 0.22)';
    ctx.fill();
    roundRect(ctx, -pw / 2, -ph / 2, pw, ph, ph / 2);
    ctx.fillStyle = WHITE;
    ctx.fill();
    ctx.beginPath();
    ctx.arc(badgeLocal, 0, br, 0, Math.PI * 2);
    ctx.fillStyle = tone;
    ctx.fill();
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'center';
    ctx.font = S.badgeFont;
    ctx.fillStyle = WHITE;
    ctx.fillText(String(mk.n), badgeLocal, 1 * u);
    if (text) {
      ctx.font = S.chipFont;
      ctx.fillStyle = INK;
      ctx.textAlign = 'left';
      const tx = screenSign > 0 ? badgeLocal + br + gap : -pw / 2 + padR;
      ctx.fillText(text, tx, 1 * u);
    }
    ctx.restore();
  }
}
