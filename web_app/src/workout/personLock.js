// Person lock: keeps pose tracking on the user when other people are in the camera view.
//
// pose.js runs two PoseLandmarkers: a single-person tracker ("main", numPoses 1, VIDEO mode)
// that only sees a spotlight region around the user (the rest of the frame is blacked out),
// and a multi-person scan ("scan", numPoses 3, IMAGE mode) over the whole frame a few times a
// second. Multi-person mode alone tracks the user worse (it drops them for whole seconds when
// arms go overhead or someone overlaps them), so the main tracker stays single-person.
// This module decides, every frame, which skeleton is the user:
//   - acquire: lock onto the most prominent person (big torso, near the centre, clearly
//     visible) once they have been the most prominent for a few frames in a row;
//   - locked: follow the candidate that best continues the user's track (torso centre with a
//     motion prediction, torso size, box overlap and, while someone else is in view, the
//     colours of their clothes), behind a max-jump gate;
//   - lost: nobody matches (the user left or is hidden), so report no pose rather than
//     switching to someone else; re-lock when the user shows up again (immediately where they
//     were, after a few consistent frames elsewhere) or, after `lostResetMs`, go back to
//     acquiring the most prominent person.
// It also tells pose.js what the single-person tracker may see (view()): a spotlight region
// around the user with a margin, minus the boxes of other people the scan found, so other
// people never reach that tracker unless they overlap the user.
// Pure JS (no DOM): tests run it in node and in the browser on recorded frames.

const DEFAULTS = {
  acquireFrames: 3, // frames the same person must be the most prominent before locking
  relockFrames: 3, // consistent frames needed to re-lock a user who reappears elsewhere
  lostResetMs: 4000, // after this long without the user, lock onto the most prominent person...
  reacquireMinScale: 0.6, // ...who is at least this big relative to the user (when 2+ are in view)
  // One person in view is always tracked: a lone candidate that fails the motion gate is taken
  // at once if it matches the user (aloneMatch), or after aloneSwitchMs as a new person if not. Only a lone
  // candidate continuing the track of someone seen beside the user waits for lostResetMs.
  aloneSwitchMs: 250,
  aloneMaxScale: 1.35, // size ratio to the user for taking a lone candidate as the user at once
  // After the lock moved to a new person, switch back if the previous user shows up again
  // (similar size and clothes, for priorFrames scans in a row) within priorKeepMs.
  priorKeepMs: 60000,
  priorFrames: 2,
  priorMaxScale: 1.35,
  maxJump: 0.25, // torso lengths the torso centre may move between consecutive frames...
  jumpPerSec: 3, // ...plus this many per second since the user was last seen (up to 0.3 s)
  maxScale: 1.6, // max torso size ratio against the track's average size
  maxScaleStep: 1.3, // max torso size ratio between consecutive frames
  // Clothing colours. Distances are compared with the user's own spread (how far their samples
  // usually are from their model: lighting and pose move it, a lot for some people/exercises).
  appearanceReject: 0.24, // a candidate is someone else above max(this, usual + 5 deviations)
  appearanceRelock: 0.3, // re-locking needs at most min(this, usual + 4 deviations)...
  appearanceRelockMin: 0.08, // ...but never less than this
  appearanceLearn: 0.15, // max colour distance to keep learning the user's colours when crowded
  appearanceWeight: 3, // weight of the colour distance in the match cost
  appearanceEvery: 15, // frames between colour refreshes while the user is alone
  // While alone, a sudden change in the user's size (or a jump) is checked against their
  // colours at once and asks for a scan, so a slow slide onto someone the scan hasn't seen
  // yet is still caught.
  suspectScale: 1.2,
  suspectJump: 0.15,
  mainBonus: 0.3, // cost bonus for the main tracker's skeleton (better quality than the scan's)
  peopleHoldMs: 1500, // how long a scan's head count stays valid
  othersHoldMs: 800, // how long other people are remembered (and hidden from the main tracker)
  spotHoldMs: 3000, // the main tracker sees the whole frame unless someone else was seen this recently
  spotPad: 1.2, // spotlight margin around the user, in torso lengths (plus 25% of their size)
  spotGrowPerSec: 1.5, // extra margin per second while the user is lost
  spotMaxArea: 0.8, // a bigger spotlight than this share of the frame means "whole frame"
  // Occlusion: someone else overlaps the user (see occlusionOf). The score is the share of the
  // user's limb points (arms count double) that lie inside another person's box; `occluded`
  // turns on at occludeOn and off once the score has stayed under occludeOff for occludeReleaseMs
  // (the landmarks need a moment to settle after the other person has gone).
  occludeOn: 0.3,
  occludeOff: 0.15,
  occludeReleaseMs: 400,
  occludeSeenMs: 400, // other people's boxes from a scan this recent count (they move between scans)
  occludeSameJoints: 0.3, // a scan skeleton whose limb points are this close (torso lengths) is the user...
  occludeOtherJoints: 0.6, // ...one this far off is someone else; in between, colours decide
  occludeSameColours: 0.12, // (dressed like the user = at most max(this, the re-lock colour gate))
  // While occluded, a scan that suddenly finds one person fewer means the other person has merged
  // into the user's skeleton (in front of them): stay occluded until a scan sees them apart
  // again, for at most occludeMergedMs.
  occludeMergedMs: 1500,
  // Only someone the scan has seen apart from the user (their boxes' overlap, as a share of the
  // smaller box, under occludeApart) in the last occludeApartMs can be overlapping them.
  occludeApart: 0.2,
  occludeApartMs: 4000,


  // A scan skeleton this many times smaller than the user (torso length) with its box at least
  // occludeInsideShare inside the user's box is behind the user, or a stray second skeleton
  // read off the user's own body (a lone presser's arms and plates): it covers nothing.
  occludeBehindScale: 1.4,
  occludeInsideShare: 0.7,
  // A second person in a scan must be a real one, not a phantom skeleton read off equipment
  // (rack, barbell, plates) or a second read of the user's own body (see plausiblePerson and
  // sameBody): both shoulders and at least personMinJoints of the 13 key joints at personMinVis
  // (6, not more: a bystander seen from the waist up, legs out of view, has 6-7), a torso of at least
  // personMinTorso image heights and human limb proportions. A scan skeleton whose torso centre
  // lies within sameBodyDist torso lengths of the main tracker's (sizes within maxScale) is the
  // same body read twice.
  personMinJoints: 6,
  personMinVis: 0.6,
  personMinTorso: 0.04,
  sameBodyDist: 0.35,
  // The head count reported to the app (the "someone's behind you" chip) only goes above one
  // once a second person has been in peopleConfirmScans scans in a row.
  peopleConfirmScans: 2,
};

const L_SH = 11;
const R_SH = 12;
const L_HIP = 23;
const R_HIP = 24;

const mid = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

// Key joints for plausiblePerson: nose, shoulders, elbows, wrists, hips, knees, ankles.
const KEY_JOINTS = [0, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28];

// The user's limb points checked for occlusion, by weight: arms count double (most checks read
// them), then shoulders, hips and legs.
const LIMB_WEIGHTS = [[13, 2], [14, 2], [15, 2], [16, 2], [11, 1], [12, 1], [23, 1], [24, 1], [25, 1], [26, 1], [27, 1], [28, 1]];

// Geometry of one skeleton, distances in image-height units (x scaled by the aspect ratio).
export function describePose(lm, aspect = 16 / 9) {
  const sh = mid(lm[L_SH], lm[R_SH]);
  const hp = mid(lm[L_HIP], lm[R_HIP]);
  const torsoLen = Math.hypot((sh.x - hp.x) * aspect, sh.y - hp.y);
  const shoulderW = Math.hypot((lm[L_SH].x - lm[R_SH].x) * aspect, lm[L_SH].y - lm[R_SH].y);
  const scale = Math.max(torsoLen, shoulderW * 1.2, 1e-3);
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  let visSum = 0;
  for (const p of lm) {
    visSum += p.visibility ?? 0;
    if ((p.visibility ?? 0) < 0.3) continue;
    const x = Math.min(1, Math.max(0, p.x));
    const y = Math.min(1, Math.max(0, p.y));
    if (x < x0) x0 = x;
    if (x > x1) x1 = x;
    if (y < y0) y0 = y;
    if (y > y1) y1 = y;
  }
  if (!(x1 > x0)) {
    x0 = Math.min(sh.x, hp.x) - 0.05;
    x1 = Math.max(sh.x, hp.x) + 0.05;
    y0 = Math.min(sh.y, hp.y);
    y1 = Math.max(sh.y, hp.y);
  }
  const torsoVis =
    ((lm[L_SH].visibility ?? 0) + (lm[R_SH].visibility ?? 0) + (lm[L_HIP].visibility ?? 0) + (lm[R_HIP].visibility ?? 0)) / 4;
  // Box of the whole skeleton (all points, clamped to the image) for the spotlight.
  let f0 = 1;
  let g0 = 1;
  let f1 = 0;
  let g1 = 0;
  for (const p of lm) {
    const x = Math.min(1, Math.max(0, p.x));
    const y = Math.min(1, Math.max(0, p.y));
    if (x < f0) f0 = x;
    if (x > f1) f1 = x;
    if (y < g0) g0 = y;
    if (y > g1) g1 = y;
  }
  return {
    cx: ((sh.x + hp.x) / 2) * aspect,
    cy: (sh.y + hp.y) / 2,
    scale,
    box: [x0, y0, x1, y1],
    full: [f0, g0, f1, g1],
    vis: visSum / lm.length,
    torsoVis,
  };
}

// Whether a scan skeleton looks like a real person (see DEFAULTS personMinJoints): enough
// confident key joints, a torso of a plausible size, and upper arms / thighs no longer than a
// human's relative to the torso. Phantom skeletons read off gym equipment fail this.
export function plausiblePerson(lm, d, cfg = DEFAULTS, aspect = 16 / 9) {
  let seen = 0;
  for (const k of KEY_JOINTS) if ((lm[k]?.visibility ?? 0) >= cfg.personMinVis) seen += 1;
  if (seen < cfg.personMinJoints) return false;
  if ((lm[L_SH].visibility ?? 0) < cfg.personMinVis || (lm[R_SH].visibility ?? 0) < cfg.personMinVis) return false;
  const sh = mid(lm[L_SH], lm[R_SH]);
  const hp = mid(lm[L_HIP], lm[R_HIP]);
  const torso = Math.hypot((sh.x - hp.x) * aspect, sh.y - hp.y);
  if (torso < cfg.personMinTorso) return false;
  const len = (a, b) => Math.hypot((lm[a].x - lm[b].x) * aspect, lm[a].y - lm[b].y);
  for (const [a, b, max] of [[11, 13, 1.2], [12, 14, 1.2], [23, 25, 1.6], [24, 26, 1.6]]) {
    if ((lm[a].visibility ?? 0) < cfg.personMinVis || (lm[b].visibility ?? 0) < cfg.personMinVis) continue;
    if (len(a, b) > max * torso) return false;
  }
  return d.box[2] - d.box[0] > 0 && d.box[3] - d.box[1] > 0;
}

// Overlap of two boxes as a share of the smaller one (1 = one lies inside the other).
export function boxOverlapMin(a, b) {
  const ix = Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0]));
  const iy = Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
  const small = Math.min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]));
  return small > 0 ? (ix * iy) / small : 0;
}

export function boxIoU(a, b) {
  const ix = Math.max(0, Math.min(a[2], b[2]) - Math.max(a[0], b[0]));
  const iy = Math.max(0, Math.min(a[3], b[3]) - Math.max(a[1], b[1]));
  const inter = ix * iy;
  const union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter;
  return union > 0 ? inter / union : 0;
}

// How much this skeleton looks like "the person using the app" when nobody is locked yet:
// big, central and clearly visible.
function prominence(d, aspect) {
  const centreX = d.cx / aspect;
  const centrality = Math.max(0.2, 1 - Math.abs(centreX - 0.5) * 1.2);
  return d.scale * centrality * (0.4 + 0.6 * d.torsoVis);
}

// Mean colours (0..1 RGB) of the torso, upper arms and thighs, sampled from an RGBA image
// (e.g. a downscaled copy of the video frame). Returns null if no part is in the image.
export function sampleAppearance(lm, img) {
  if (!img || !img.data || !img.width || !img.height) return null;
  const { data, width, height } = img;
  const parts = { torso: [0, 0, 0, 0], arms: [0, 0, 0, 0], legs: [0, 0, 0, 0] };
  const add = (part, x, y) => {
    const px = Math.round(x * (width - 1));
    const py = Math.round(y * (height - 1));
    if (px < 0 || py < 0 || px >= width || py >= height) return;
    const i = (py * width + px) * 4;
    const acc = parts[part];
    acc[0] += data[i];
    acc[1] += data[i + 1];
    acc[2] += data[i + 2];
    acc[3] += 1;
  };
  const lerp = (a, b, t) => ({ x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t });
  const ls = lm[L_SH];
  const rs = lm[R_SH];
  const lh = lm[L_HIP];
  const rh = lm[R_HIP];
  for (const u of [0.3, 0.5, 0.7]) {
    const top = lerp(ls, rs, u);
    const bottom = lerp(lh, rh, u);
    for (const v of [0.15, 0.35, 0.55, 0.75]) {
      const p = lerp(top, bottom, v);
      add('torso', p.x, p.y);
    }
  }
  for (const [s, e] of [[11, 13], [12, 14]]) {
    if ((lm[e].visibility ?? 0) < 0.5) continue;
    for (const t of [0.3, 0.5, 0.7]) {
      const p = lerp(lm[s], lm[e], t);
      add('arms', p.x, p.y);
    }
  }
  for (const [s, e] of [[23, 25], [24, 26]]) {
    if ((lm[s].visibility ?? 0) < 0.5 || (lm[e].visibility ?? 0) < 0.5) continue;
    for (const t of [0.3, 0.6]) {
      const p = lerp(lm[s], lm[e], t);
      add('legs', p.x, p.y);
    }
  }
  const out = {};
  let any = false;
  for (const [k, acc] of Object.entries(parts)) {
    if (acc[3] >= 2) {
      out[k] = [acc[0] / acc[3] / 255, acc[1] / acc[3] / 255, acc[2] / acc[3] / 255];
      any = true;
    }
  }
  return any ? out : null;
}

const PART_WEIGHT = { torso: 2, arms: 1, legs: 1 };

// Colour distance between two appearance samples (0 = same colours), or null if they share no part.
export function appearanceDistance(a, b) {
  if (!a || !b) return null;
  let sum = 0;
  let w = 0;
  for (const k of Object.keys(PART_WEIGHT)) {
    if (!a[k] || !b[k]) continue;
    const d = Math.hypot(a[k][0] - b[k][0], a[k][1] - b[k][1], a[k][2] - b[k][2]);
    sum += d * PART_WEIGHT[k];
    w += PART_WEIGHT[k];
  }
  return w ? sum / w : null;
}

function blendAppearance(model, sample, alpha) {
  if (!model) return sample;
  if (!sample) return model;
  const out = { ...model };
  for (const [k, v] of Object.entries(sample)) {
    out[k] = model[k] ? model[k].map((m, i) => m + (v[i] - m) * alpha) : v;
  }
  return out;
}

/**
 * createPersonLock(options) -> { update, view, wantsScan, reset, snapshot }
 *
 * update({ main, scan }, tMs, { aspect, sample }) -> result
 *   main:   the single-person tracker's skeleton (33 {x, y, z, visibility}) or null
 *   scan:   the multi-person scan's skeletons this frame, or null when no scan ran
 *   tMs:    frame time in ms (increasing)
 *   aspect: image width / height (distances are measured in image-height units)
 *   sample: optional (landmarks) => appearance (see sampleAppearance); called only when
 *           clothing colours are needed (several people in view, re-locking, refreshes)
 * result = { landmarks, source: 'main'|'scan'|null, people, locked, lost, switched, occluded, occlusion }
 *   landmarks: the user's skeleton or null; people: distinct people in view (latest scan);
 *   locked: landmarks are the locked user; lost: the locked user is not in view (null);
 *   switched: this frame locked onto a different person (dressed unlike the user) after the
 *             user was gone lostResetMs; only people at least reacquireMinScale of the user's
 *             size qualify, so someone far behind is never picked up.
 *   occluded: someone else overlaps the locked user (occlusion >= occludeOn, released once it
 *             stayed under occludeOff for occludeReleaseMs): the skeleton is still the user's,
 *             but limbs near the other person may be misplaced, so form scoring should pause.
 *             Also true while the user is lost right after such an overlap (hidden behind them).
 *   occlusion: this frame's overlap score (0-1, see occlusionOf); 0 when the user is alone.
 *   covered: indices of the user's landmarks inside another person's box this frame ([] when
 *             nobody overlaps): the app hides them from the engine while occluded.
 * view(tMs) -> null (main tracker sees the whole frame) or { region, hide, keep }: show only
 *   `region` ([x0, y0, x1, y1] normalised, null = whole frame), black out the `hide` boxes
 *   (other people), but never the `keep` box (the user).
 * wantsScan() -> true while acquiring, lost, when the main tracker is off the user, or when
 *   the user's skeleton changed suddenly while alone, or the previous user may be back.
 */
export function createPersonLock(options = {}) {
  const cfg = { ...DEFAULTS, ...options };
  const maxLogScale = Math.log(cfg.maxScale);
  const maxLogStep = Math.log(cfg.maxScaleStep);
  const debug = typeof cfg.onDebug === 'function' ? cfg.onDebug : null; // (event) => void, for tests
  let mode = 'acquire'; // 'acquire' | 'locked' | 'lost'
  let track = null; // { cx, cy, vx, vy, scale, lastScale, box, full, app, appN, tSeen }
  let env = null; // spotlight envelope [x0, y0, x1, y1] around the user's full skeleton
  let acq = null; // { d, count }
  let relock = null; // { d, count }
  let others = []; // [{ cx, cy, scale, full, t, confirmed }] other people seen recently
  let mainOff = false; // the main tracker's skeleton was not the user last frame
  let suspect = false; // the user's skeleton changed suddenly while alone (wants a scan)
  let lostAt = 0;
  let hadLock = false;
  let prior = null; // the user the lock moved away from: { track, at, count }
  let frame = 0;
  let people = 0;
  let peopleAt = -Infinity;
  let otherAt = -Infinity; // last time anyone besides the user was in view
  let lastAspect = 16 / 9;
  let occluded = false;
  let clearSince = null; // occlusion score under occludeOff since this time
  let lastScan = null; // { t, ds: [{ d, lm }] each scan skeleton } for the occlusion check
  let overlapScanAt = -Infinity; // last scan that counted 2+ people with someone overlapping the user
  let mergedAt = null; // the other person merged into the user's skeleton at this time (see occludeMergedMs)
  let apartAt = -Infinity; // last scan that saw someone else apart from the user (see occludeApartMs)
  let lostOccluded = false; // the user was lost while someone overlapped them
  let extraScans = 0; // scans in a row that saw a second (real) person: see peopleConfirmScans
  let shownPeople = 0; // head count reported to the app

  function reset() {
    mode = 'acquire';
    track = null;
    env = null;
    acq = null;
    relock = null;
    others = [];
    mainOff = false;
    suspect = false;
    hadLock = false;
    prior = null;
    frame = 0;
    people = 0;
    peopleAt = -Infinity;
    otherAt = -Infinity;
    occluded = false;
    clearSince = null;
    lastScan = null;
    overlapScanAt = -Infinity;
    mergedAt = null;
    apartAt = -Infinity;
    lostOccluded = false;
    extraScans = 0;
    shownPeople = 0;
  }

  function startTrack(d, tMs) {
    track = {
      cx: d.cx, cy: d.cy, vx: 0, vy: 0, scale: d.scale, lastScale: d.scale, box: d.box, full: d.full,
      app: null, appN: 0, selfMu: 0.05, selfVar: 0.0025, tSeen: tMs,
    };
    env = d.full.slice();
  }

  function follow(d, tMs) {
    const dt = Math.max(1e-3, (tMs - track.tSeen) / 1000);
    if (dt < 0.5) {
      track.vx = track.vx * 0.5 + ((d.cx - track.cx) / dt) * 0.5;
      track.vy = track.vy * 0.5 + ((d.cy - track.cy) / dt) * 0.5;
    } else {
      track.vx = 0;
      track.vy = 0;
    }
    track.cx = d.cx;
    track.cy = d.cy;
    // While someone overlaps the user their skeleton can slide onto the other person a little at
    // a time; keeping the size learnt before the overlap lets the size gate catch that.
    if (!occluded) track.scale = track.scale * 0.9 + d.scale * 0.1;
    track.lastScale = d.scale;
    track.box = d.box;
    track.full = d.full;
    track.tSeen = tMs;
    // Envelope: grows at once to cover the skeleton, shrinks back slowly.
    const b = d.full;
    if (!env) env = b.slice();
    else {
      const k = 0.05;
      env = [
        b[0] < env[0] ? b[0] : env[0] + (b[0] - env[0]) * k,
        b[1] < env[1] ? b[1] : env[1] + (b[1] - env[1]) * k,
        b[2] > env[2] ? b[2] : env[2] + (b[2] - env[2]) * k,
        b[3] > env[3] ? b[3] : env[3] + (b[3] - env[3]) * k,
      ];
    }
  }

  // Move the track to a skeleton that is not a continuation of it (no velocity from the jump).
  function jumpTo(d, tMs) {
    Object.assign(track, { cx: d.cx, cy: d.cy, vx: 0, vy: 0, scale: d.scale, lastScale: d.scale, tSeen: tMs });
    env = d.full.slice();
    follow(d, tMs);
  }

  // Distance of a candidate from the track (torso lengths), size changes, and the gates.
  // tight: frame-to-frame continuity; loose: a user reappearing after being lost.
  function geometry(d, tMs, loose) {
    const dt = Math.min(0.3, Math.max(0, (tMs - track.tSeen) / 1000));
    const px = track.cx + track.vx * Math.min(dt, 0.2);
    const py = track.cy + track.vy * Math.min(dt, 0.2);
    const unit = Math.max(track.scale, track.lastScale);
    const dPos = Math.hypot(d.cx - px, d.cy - py) / unit;
    const dScale = Math.abs(Math.log(d.scale / track.scale));
    const dStep = Math.abs(Math.log(d.scale / track.lastScale));
    const lostS = (tMs - track.tSeen) / 1000;
    const gated = loose
      ? dPos < Math.min(5, 1.5 + 1.5 * lostS) && dScale < maxLogScale
      : dPos < cfg.maxJump + cfg.jumpPerSec * dt && dScale < maxLogScale && dStep < maxLogStep + dt;
    return { dPos, dScale, gated, iou: boxIoU(d.box, track.box) };
  }

  function appearanceOf(c, sample) {
    if (c.app === undefined) c.app = sample ? sample(c.lm) : null;
    return c.app;
  }

  // Colour distance to the user's model, or null when unknown.
  function appDist(c, sample) {
    if (!track || !track.app || track.appN < 2) return null;
    return appearanceDistance(appearanceOf(c, sample), track.app);
  }

  function learnAppearance(c, sample) {
    const app = appearanceOf(c, sample);
    if (!app) return;
    // How far the user's own samples usually are from their model (sets the re-lock gate).
    const a = track.app ? appearanceDistance(app, track.app) : null;
    if (a != null) {
      const dev = a - track.selfMu;
      track.selfMu += dev * 0.1;
      track.selfVar = track.selfVar * 0.9 + dev * dev * 0.1;
    }
    track.app = blendAppearance(track.app, app, track.appN ? 0.1 : 1);
    track.appN += 1;
  }

  // Colour distance gates from the user's own spread (see DEFAULTS).
  const spread = () => Math.sqrt(track.selfVar);
  function relockAppGate() {
    return Math.min(cfg.appearanceRelock, Math.max(cfg.appearanceRelockMin, track.selfMu + 4 * spread()));
  }
  function rejectAppGate() {
    return Math.max(cfg.appearanceReject, track.selfMu + 5 * spread());
  }

  // A lone candidate that is the user although it failed the motion gate (a camera cut, a
  // fast move, back from behind something): about the user's size and dressed like them, as
  // strictly as a re-lock. Returns the colour distance (null if unknown), or false.
  function aloneMatch(c, sample) {
    if (Math.abs(Math.log(c.d.scale / track.scale)) > Math.log(cfg.aloneMaxScale)) return false;
    const a = appDist(c, sample);
    return a == null || a <= relockAppGate() ? a : false;
  }

  // The remembered other person a candidate continues, if it fits them better than the user.
  function otherFor(d, tMs, userDPos) {
    let best = null;
    let bestD = Infinity;
    for (const o of others) {
      const dt = Math.min(0.8, (tMs - o.t) / 1000);
      const dPos = Math.hypot(d.cx - o.cx, d.cy - o.cy) / Math.max(o.scale, d.scale);
      if (dPos > 0.5 + 3 * dt || Math.abs(Math.log(d.scale / o.scale)) > maxLogScale) continue;
      if (dPos < bestD) {
        bestD = dPos;
        best = o;
      }
    }
    return best && bestD < userDPos ? best : null;
  }

  function sameSpot(a, b) {
    return Math.hypot(a.cx - b.cx, a.cy - b.cy) / b.scale < 0.5 && Math.abs(Math.log(a.scale / b.scale)) < maxLogStep;
  }

  // Keep the user being switched away from, to switch back if they return.
  function rememberPrior(tMs) {
    relock = null;
    if (track && track.app && track.appN >= 2) prior = { track: { ...track }, at: tMs, count: 0 };
  }

  // A candidate that looks like the previous user (size and clothes), better than `current`.
  function priorMatch(c, current, sample) {
    if (!prior) return false;
    const pt = prior.track;
    if (Math.abs(Math.log(c.d.scale / pt.scale)) > Math.log(cfg.priorMaxScale)) return false;
    const a = appearanceDistance(appearanceOf(c, sample), pt.app);
    const gate = Math.min(cfg.appearanceRelock, Math.max(cfg.appearanceRelockMin, pt.selfMu + 4 * Math.sqrt(pt.selfVar)));
    if (a == null || a > gate) return false;
    if (!current) return true;
    const ac = appearanceDistance(appearanceOf(current, sample), pt.app);
    const sc = Math.abs(Math.log(current.d.scale / pt.scale));
    return (ac == null || a < ac) && Math.abs(Math.log(c.d.scale / pt.scale)) <= sc + 0.05;
  }

  // A scan skeleton that is the main tracker's body read a second time (the scan reads a body a
  // little differently: smaller or larger, limbs elsewhere): torso centre on the main skeleton's.
  // Nobody else can stand exactly there and still be seen.
  const sameBody = (d, m) =>
    Math.hypot(d.cx - m.cx, d.cy - m.cy) < cfg.sameBodyDist * m.scale && Math.abs(Math.log(d.scale / m.scale)) < maxLogScale;

  const intersects = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];

  // A scan skeleton that is the user's own (same torso place and size as the user's skeleton).
  // Someone standing in front of the user often shows up in the scan as the only skeleton there,
  // overlapping the user's box (so the head count folds them into the user): torso centre or
  // size tell them apart.
  const isUser = (d, u) =>
    Math.hypot(d.cx - u.cx, d.cy - u.cy) < 0.35 * u.scale && Math.abs(Math.log(d.scale / u.scale)) < Math.log(1.33);

  // Median distance between the same limb points of two skeletons, in units of `scale`.
  function jointGap(a, b, scale) {
    const ds = [];
    for (const [k] of LIMB_WEIGHTS) {
      const p = a[k];
      const q = b[k];
      if (!p || !q) continue;
      ds.push(Math.hypot((p.x - q.x) * lastAspect, p.y - q.y) / scale);
    }
    ds.sort((x, y) => x - y);
    return ds.length ? ds[ds.length >> 1] : Infinity;
  }

  // Whether a scan skeleton is (a copy of) the user's own: same torso place and size, or the same
  // limb points (median gap under occludeSameJoints torso lengths); one far off (occludeOtherJoints)
  // in another place is someone else; one overlapping the user is the user unless it is clearly
  // dressed differently. The scan reads a user alone a little differently from the main tracker
  // (arms overhead, deep in a squat), so only clearly different skeletons count as someone else.
  // own: the scan ran on this frame (its colours can be read from this frame's image).
  function scanIsUser(e, user, own, sample) {
    if (isUser(e.d, user.d)) return true;
    // Small and inside the user's box: behind them or read off their own body (see occludeBehindScale).
    if (e.d.scale * cfg.occludeBehindScale <= user.d.scale && boxOverlapMin(e.d.box, user.d.box) >= cfg.occludeInsideShare) return true;
    const gap = jointGap(e.lm, user.lm, user.d.scale);
    if (gap < cfg.occludeSameJoints) return true;
    // Somewhere else in the frame: someone else, however they are dressed.
    if (gap >= cfg.occludeOtherJoints && boxOverlapMin(e.d.box, user.d.box) < cfg.occludeApart) return false;
    // Overlapping the user: someone else only if clearly dressed differently.
    const a = own || e.app !== undefined ? appDist(e, own ? sample : null) : null;
    return a == null || a <= Math.max(cfg.occludeSameColours, relockAppGate());
  }

  // How much other people overlap the user this frame: the largest share, over the other people
  // (skeletons of a scan in the last occludeSeenMs that are not the user, and this frame's other
  // candidates), of the user's limb points (weighted, arms first) inside their box (the user's
  // own box is not used: one stray point stretches it). Someone standing in front of the user often shows up in the
  // scan as the only skeleton there (the head count folds them into the user), so the scan's
  // skeletons are checked one by one. Only while someone else has been in view in the last
  // occludeApartMs, so a user alone in view never pauses (the scan now and then returns a stray
  // second skeleton of a user alone; it overlaps them, so it never counts as "seen apart").
  // Returns { score }, or null when nobody else is around.
  function occlusionOf(user, cands, tMs, sample) {
    const own = !!lastScan && lastScan.t === tMs;
    const recent = !!lastScan && tMs - lastScan.t <= cfg.occludeSeenMs;
    // Phantom skeletons (no plausible person, see plausiblePerson) never cover the user.
    const others = recent ? lastScan.ds.filter((e) => e.real && !scanIsUser(e, user, own, sample)) : [];
    if (own) {
      for (const e of others) if (boxOverlapMin(e.d.box, user.d.box) < cfg.occludeApart) apartAt = tMs;
      if (debug) for (const e of lastScan.ds) debug({ t: tMs, why: 'occl-cand', other: others.includes(e), joint: jointGap(e.lm, user.lm, user.d.scale), a: appDist(e, null), iou: boxIoU(e.d.box, user.d.box) });
    }
    if (tMs - apartAt > cfg.occludeApartMs) return null;
    const boxes = others.map((e) => e.d.box);
    for (const c of cands) if (c !== user && !scanIsUser(c, user, true, sample)) boxes.push(c.d.box);
    if (!boxes.length) return null;
    const u = user.d.box;
    let score = 0;
    // The user's landmarks inside another person's box this frame (see result.covered).
    const covered = [];
    for (let k = 0; k < user.lm.length; k++) {
      const p = user.lm[k];
      if (p && boxes.some((b) => intersects(u, b) && p.x > b[0] && p.x < b[2] && p.y > b[1] && p.y < b[3])) covered.push(k);
    }
    for (const b of boxes) {
      if (!intersects(u, b)) continue;
      let inside = 0;
      let total = 0;
      for (const [k, w] of LIMB_WEIGHTS) {
        const p = user.lm[k];
        if (!p || p.x < 0 || p.x > 1 || p.y < 0 || p.y > 1) continue;
        total += w;
        if (p.x > b[0] && p.x < b[2] && p.y > b[1] && p.y < b[3]) inside += w;
      }
      score = Math.max(score, total ? inside / total : 0);
    }
    debug?.({ t: tMs, why: 'occl', u: u.map((v) => +v.toFixed(2)), boxes: boxes.map((v) => v.map((x) => +x.toFixed(2))), score: +score.toFixed(2),
      us: +user.d.scale.toFixed(3), os: others.map((e) => +e.d.scale.toFixed(3)) });
    return { score, covered };
  }

  // scanPeople: this frame's scan head count, or null when no scan ran.
  function updateOccluded(occ, tMs, scanPeople) {
    const raw = occ ? occ.score : 0;
    // A scan with one person fewer right after one that saw someone overlapping the user: the
    // other person merged into the user's skeleton (see occludeMergedMs). A scan that sees two
    // people again ends it.
    if (scanPeople != null) {
      if (scanPeople > 1) {
        mergedAt = null;
        // The latest scan that saw the other person decides: overlapping the user, or apart from
        // them (then a later scan missing them means they left or were missed, not merged).
        overlapScanAt = raw >= cfg.occludeOff ? tMs : -Infinity;
      } else if (occluded && mergedAt == null && tMs - overlapScanAt <= cfg.occludeSeenMs * 2) mergedAt = tMs;
    }
    if (mergedAt != null && tMs - mergedAt > cfg.occludeMergedMs) mergedAt = null;
    const score = Math.max(raw, mergedAt != null ? cfg.occludeOn : 0);
    if (score >= cfg.occludeOn) {
      occluded = true;
      clearSince = null;
    } else if (occluded) {
      if (score >= cfg.occludeOff) clearSince = null;
      else if (clearSince == null) clearSince = tMs;
      else if (tMs - clearSince >= cfg.occludeReleaseMs) {
        occluded = false;
        clearSince = null;
      }
    }
  }

  function update({ main = null, scan = null } = {}, tMs, { aspect = 16 / 9, sample = null } = {}) {
    frame += 1;
    lastAspect = aspect;
    others = others.filter((o) => tMs - o.t <= cfg.othersHoldMs);
    const cands = [];
    if (main && main.length === 33) cands.push({ lm: main, src: 'main', d: describePose(main, aspect) });
    if (scan) {
      lastScan = { t: tMs, ds: [] };
      // Head count from the scan (folding near-duplicate skeletons of one body together). A
      // second read of the main tracker's body (sameBody) is not someone else, and with the main
      // tracker on someone, a skeleton that is no plausible person (equipment) is dropped.
      const boxes = [];
      const m0 = cands[0] && cands[0].src === 'main' ? cands[0] : null;
      let mainMatched = false;
      for (const lm of scan) {
        if (!lm || lm.length !== 33) continue;
        const d = describePose(lm, aspect);
        const real = plausiblePerson(lm, d, cfg, aspect);
        lastScan.ds.push({ d, lm, real });
        if (boxes.some((b) => boxIoU(b, d.box) > 0.5)) continue;
        if (m0 && (boxIoU(m0.d.box, d.box) > 0.4 || sameBody(d, m0.d))) {
          mainMatched = true;
          boxes.push(d.box);
          continue;
        }
        if (m0 && !real) {
          debug?.({ t: tMs, why: 'phantom', cx: d.cx, cy: d.cy, scale: d.scale, vis: KEY_JOINTS.map((k) => +(lm[k].visibility ?? 0).toFixed(2)).join(',') });
          continue;
        }
        boxes.push(d.box);
        cands.push({ lm, src: 'scan', d });
      }
      if (m0 && !mainMatched) boxes.push(m0.d.box);
      people = boxes.length;
      peopleAt = tMs;
      extraScans = people > 1 ? extraScans + 1 : 0;
    } else if (tMs - peopleAt > cfg.peopleHoldMs) {
      people = cands.length;
    }
    people = Math.max(people, cands.length ? 1 : 0);
    // Reported head count: a second person shows once seen in peopleConfirmScans scans in a row.
    shownPeople = people <= 1 || extraScans >= cfg.peopleConfirmScans ? people : 1;
    const crowded = people > 1 || cands.length > 1;
    if (crowded) otherAt = tMs;
    // Everyone who is not the user this frame is remembered as "other" (hidden from main).
    // An other is "confirmed" (may veto re-locking onto them) once seen at the same time as the
    // user, or dressed clearly differently.
    // Skeletons dressed like the user are not remembered (they may be the user, mis-tracked).
    // seenWithUser: the user was lost this very frame with 2+ people in the scan (someone
    // stepped in front of them), so whoever is left was beside the user.
    const noteOthers = (user, seenWithUser = false) => {
      for (const c of cands) {
        if (c === user) continue;
        const a = crowded || !user ? appDist(c, sample) : null;
        if (a != null && a < relockAppGate()) continue;
        const prev = otherFor(c.d, tMs, Infinity);
        const far = a != null && a > rejectAppGate();
        const o = {
          cx: c.d.cx, cy: c.d.cy, scale: c.d.scale, full: c.d.full, box: c.d.box, t: tMs,
          confirmed: !!user || far || !!prev?.confirmed,
          withUser: !!user || seenWithUser || !!prev?.withUser, // seen at the same time as the user
        };
        if (prev) Object.assign(prev, o);
        else others.push(o);
      }
      mainOff = !!cands.find((c) => c.src === 'main' && c !== user);
    };
    // The only person in view (no scan says otherwise), and whether they are someone who was
    // seen beside the user (then they are not taken as the user without a reset).
    const single = cands.length === 1 && people <= 1 ? cands[0] : null;
    const singleOther = single && !!otherFor(single.d, tMs, Infinity)?.withUser;
    const result = (c, extra = {}) => {
      // Occlusion is only reported for the locked user; nobody followed = nothing to pause.
      const occ = extra.locked && c ? occlusionOf(c, cands, tMs, sample) : null;
      updateOccluded(occ, tMs, scan ? people : null);
      return {
        landmarks: c ? c.lm : null,
        source: c ? c.src : null,
        people: shownPeople,
        locked: false,
        lost: false,
        switched: false,
        // Lost while someone overlapped them: still "someone's in front of you" (one state for
        // the app, not "I lost you"), until the user is back or the lock resets.
        occluded: extra.locked && c ? occluded : mode === 'lost' && lostOccluded && !!extra.lost,
        occlusion: occ ? occ.score : 0,
        covered: occ ? occ.covered : [],
        ...extra,
      };
    };

    if (mode === 'locked') {
      let best = null;
      let bestCost = Infinity;
      let bestApp = null;
      let bestG = null;
      for (const c of cands) {
        const g = geometry(c.d, tMs, false);
        if (!g.gated) {
          debug?.({ t: tMs, src: c.src, why: 'jump', dPos: g.dPos, dScale: g.dScale });
          continue;
        }
        const a = crowded ? appDist(c, sample) : null;
        // Continues someone else's track (and isn't clearly dressed like the user): skip.
        if (otherFor(c.d, tMs, g.dPos)?.confirmed && !(a != null && a < relockAppGate() / 2)) {
          debug?.({ t: tMs, src: c.src, why: 'other', a });
          continue;
        }
        let cost = g.dPos + 1.5 * g.dScale + 0.8 * (1 - g.iou) - (c.src === 'main' ? cfg.mainBonus : 0);
        if (a != null) {
          if (a > rejectAppGate()) {
            debug?.({ t: tMs, src: c.src, why: 'colours', a });
            continue; // dressed differently: someone else
          }
          cost += cfg.appearanceWeight * a;
        }
        if (cost < bestCost) {
          bestCost = cost;
          best = c;
          bestApp = a;
          bestG = g;
        }
      }
      suspect = false;
      if (best && bestApp == null) {
        suspect = bestG.dScale > Math.log(cfg.suspectScale) || bestG.dPos > cfg.suspectJump;
        const a = suspect ? appDist(best, sample) : null;
        if (a != null && a > rejectAppGate()) {
          debug?.({ t: tMs, src: best.src, why: 'colours-alone', a, dPos: bestG.dPos, dScale: bestG.dScale });
          best = null;
        } else if (suspect) {
          debug?.({ t: tMs, src: best.src, why: 'suspect', a, gate: relockAppGate(), reject: rejectAppGate(), dPos: bestG.dPos, dScale: bestG.dScale });
        }
      }
      if (!best && single && !singleOther) {
        // Alone in view: a jump (camera cut, dropped frames, fast move) is still the user unless
        // they are clearly dressed differently.
        const a = aloneMatch(single, sample);
        if (a !== false) {
          debug?.({ t: tMs, src: single.src, why: 'alone-accept', a, gate: relockAppGate() });
          jumpTo(single.d, tMs);
          noteOthers(single);
          return result(single, { locked: true });
        }
      }
      if (best) {
        // Learn the user's colours while they are alone, or clearly apart from everyone else.
        if (!crowded) {
          if (track.appN < 3 || frame % cfg.appearanceEvery === 0) learnAppearance(best, sample);
        } else {
          const apart = !others.some((o) => intersects(o.full, best.d.full)) && cands.every((o) => o === best || !intersects(o.d.full, best.d.full));
          if (apart && (bestApp == null ? track.appN < 2 : bestApp < cfg.appearanceLearn)) learnAppearance(best, sample);
        }
        if (prior && tMs - prior.at > cfg.priorKeepMs) prior = null;
        if (prior && scan) {
          const back = cands.find((c) => c !== best && priorMatch(c, best, sample));
          prior.count = back ? prior.count + 1 : 0;
          if (back && prior.count >= cfg.priorFrames) {
            // The previous user is back: lock onto them again.
            const old = prior.track;
            prior = null; // switching back is one way: never bounce to the stand-in again
            track = { ...old };
            jumpTo(back.d, tMs);
            relock = null;
            noteOthers(back);
            debug?.({ t: tMs, src: back.src, why: 'prior-back' });
            return result(back, { locked: true, switched: true });
          }
        }
        follow(best.d, tMs);
        noteOthers(best);
        return result(best, { locked: true });
      }
      mode = 'lost';
      lostAt = tMs;
      // Lost while someone overlapped them: whoever is left in view is most likely that person.
      lostOccluded = occluded;
      relock = null;
      noteOthers(null, !!scan && people > 1);
      return result(null, { lost: true });
    }

    if (mode === 'lost') {
      if (tMs - lostAt > cfg.lostResetMs) {
        mode = 'acquire';
        acq = null;
      } else if (single && !singleOther) {
        // Alone in view: re-lock now if dressed compatibly, else take them as a new person
        // once they have been the only one in view for aloneSwitchMs.
        // Lost while someone overlapped them, and now alone in view right where the user was (same
        // torso place and size) and not clearly dressed differently: that is the user, at once.
        const a = lostOccluded && sameBody(single.d, track) && Math.abs(Math.log(single.d.scale / track.scale)) < Math.log(cfg.aloneMaxScale)
          ? appDist(single, sample) : undefined;
        const backInPlace = a !== undefined && (a == null || a <= rejectAppGate());
        if (backInPlace || aloneMatch(single, sample) !== false) {
          mode = 'locked';
          jumpTo(single.d, tMs);
          relock = null;
          return result(single, { locked: true });
        }
        if (!relock || !relock.aloneSince) relock = { d: single.d, count: 0, aloneSince: tMs };
        // Not when the user was lost behind someone: the one in view is that someone (wait for
        // the user, or lostResetMs).
        if (!lostOccluded && tMs - relock.aloneSince >= cfg.aloneSwitchMs) {
          rememberPrior(tMs);
          startTrack(single.d, tMs);
          const app = appearanceOf(single, sample);
          if (app) {
            track.app = app;
            track.appN = 1;
          }
          mode = 'locked';
          relock = null;
          return result(single, { locked: true, switched: true });
        }
        return result(null, { lost: true });
      } else {
        if (relock?.aloneSince) relock = null;
        let best = null;
        let bestCost = Infinity;
        let bestTight = false;
        for (const c of cands) {
          const g = geometry(c.d, tMs, true);
          if (!g.gated) {
            debug?.({ t: tMs, src: c.src, why: 'relock-far', dPos: g.dPos, dScale: g.dScale });
            continue;
          }
          const a = appDist(c, sample);
          if (a != null && a > relockAppGate()) {
            debug?.({ t: tMs, src: c.src, why: 'relock-colours', a, gate: relockAppGate() });
            continue;
          }
          // Someone else seen next to the user, not clearly dressed like them: skip.
          if (otherFor(c.d, tMs, g.dPos)?.confirmed && !(a != null && a < relockAppGate() / 2)) {
            debug?.({ t: tMs, src: c.src, why: 'relock-other', a, gate: relockAppGate() });
            continue;
          }
          const cost = g.dPos + 1.5 * g.dScale + cfg.appearanceWeight * (a ?? 0.1);
          if (cost < bestCost) {
            bestCost = cost;
            best = c;
            bestTight = geometry(c.d, tMs, false).gated;
          }
        }
        if (!best) {
          relock = null;
          noteOthers(null);
          return result(null, { lost: true });
        }
        const consistent = relock && sameSpot(best.d, relock.d);
        relock = { d: best.d, count: consistent ? relock.count + 1 : 1 };
        if (bestTight || relock.count >= cfg.relockFrames) {
          mode = 'locked';
          if (bestTight) {
            track.lastScale = best.d.scale;
            follow(best.d, tMs);
          } else jumpTo(best.d, tMs);
          relock = null;
          noteOthers(best);
          return result(best, { locked: true });
        }
        noteOthers(best);
        return result(null, { lost: true });
      }
    }

    // acquire
    mainOff = false;
    if (!cands.length) {
      acq = null;
      return result(null);
    }
    let best = null;
    let bestScore = -Infinity;
    for (const c of cands) {
      if (hadLock && track && !single && c.d.scale < cfg.reacquireMinScale * track.scale) continue;
      let score = prominence(c.d, aspect);
      // After losing the user, prefer someone dressed like them.
      if (hadLock && track && track.app && crowded) {
        const a = appearanceDistance(appearanceOf(c, sample), track.app);
        if (a != null && a < cfg.appearanceRelock) score *= 2;
      }
      if (score > bestScore) {
        bestScore = score;
        best = c;
      }
    }
    if (!best) {
      acq = null;
      return result(null, { lost: hadLock });
    }
    const same = acq && sameSpot(best.d, acq.d);
    acq = { d: best.d, count: same ? acq.count + 1 : 1 };
    const alone = people <= 1 && tMs - peopleAt <= cfg.peopleHoldMs;
    if (acq.count >= cfg.acquireFrames || (alone && acq.count >= 2)) {
      // A new person, unless they are dressed like the user we lost (then it's them back).
      const app = appearanceOf(best, sample);
      let switched = hadLock;
      if (hadLock && track && track.app && app) {
        const a = appearanceDistance(app, track.app);
        if (a != null && a < relockAppGate()) switched = false;
      }
      if (switched) rememberPrior(tMs);
      startTrack(best.d, tMs);
      if (app) {
        track.app = app;
        track.appN = 1;
      }
      mode = 'locked';
      hadLock = true;
      acq = null;
      noteOthers(best);
      return result(best, { locked: true, switched });
    }
    return result(best);
  }

  // What the single-person tracker should see next frame (see the doc comment above).
  // Alone in view (nobody else for spotHoldMs): the whole frame, so masking can never cost the
  // user's own tracking anything.
  function view(tMs) {
    if (mode === 'acquire' || !env || !track || tMs - otherAt > cfg.spotHoldMs) return null;
    const lostS = mode === 'lost' ? Math.max(0, (tMs - lostAt) / 1000) : 0;
    const pad = track.scale * (cfg.spotPad + cfg.spotGrowPerSec * lostS) + (env[3] - env[1]) * 0.25; // height units
    const padX = pad / lastAspect + (env[2] - env[0]) * 0.25;
    let region = [Math.max(0, env[0] - padX), Math.max(0, env[1] - pad), Math.min(1, env[2] + padX), Math.min(1, env[3] + pad)];
    if ((region[2] - region[0]) * (region[3] - region[1]) > cfg.spotMaxArea) region = null;
    // Other people's boxes, grown by how far a person can move before the next scan.
    const m = 0.15;
    const hide = others.map(({ full: b }) => {
      const w = (b[2] - b[0]) * m + 0.02;
      const h = (b[3] - b[1]) * m + 0.02;
      return [b[0] - w, b[1] - h, b[2] + w, b[3] + h];
    });
    const k = track.scale * 0.3;
    const f = mode === 'lost' ? env : track.full;
    const keep = [f[0] - k / lastAspect, f[1] - k, f[2] + k / lastAspect, f[3] + k];
    if (!region && !hide.length) return null;
    return { region, hide, keep };
  }

  return {
    update,
    view,
    wantsScan: () => mode !== 'locked' || mainOff || suspect || (prior?.count ?? 0) > 0,
    reset,
    snapshot: () => ({ mode, track: track && { ...track }, env: env && env.slice(), others: others.slice(), people, frame }),
  };
}
