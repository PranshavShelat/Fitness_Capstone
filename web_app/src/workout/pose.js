// Camera + pose tracking with the current MediaPipe Tasks API (@mediapipe/tasks-vision).
// Replaces the legacy @mediapipe/pose + camera_utils globals loaded from the CDN.
import { FilesetResolver, PoseLandmarker } from '@mediapipe/tasks-vision';
import { createPersonLock, sampleAppearance } from './personLock';

// Keep this in step with the exact version pinned in package.json: the JS bundle and
// the wasm runtime it loads must come from the same release.
export const TASKS_VISION_VERSION = '1.5.0';
const WASM_BASE = `https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@${TASKS_VISION_VERSION}/wasm`;
const MODEL_URL =
  'https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/latest/pose_landmarker_full.task';

// Same confidence settings as the legacy Pose setup the engine was tuned on.
const LANDMARKER_OPTIONS = {
  runningMode: 'VIDEO',
  numPoses: 1,
  minPoseDetectionConfidence: 0.5,
  minPosePresenceConfidence: 0.5,
  minTrackingConfidence: 0.5,
  outputSegmentationMasks: false,
};

// The multi-person scan that finds everyone in view (person lock, see personLock.js). It runs
// in IMAGE mode a few times a second; the user's own skeleton comes from the single-person
// VIDEO-mode tracker above, which tracks better than multi-person mode.
const SCAN_OPTIONS = { ...LANDMARKER_OPTIONS, runningMode: 'IMAGE', numPoses: 3 };
// Frames between scans while the user is locked / while acquiring or lost / once acquiring or
// lost has lasted EAGER_SCAN_MS, per delegate. The scan costs about twice the main tracker, so
// scanning every frame is kept to the first second of a search (re-locking is fastest then);
// a search that goes on longer (nobody in view, the user gone) scans a few times a second.
const SCAN_EVERY = { GPU: [6, 1, 4], CPU: [15, 3, 8] };
const EAGER_SCAN_MS = 1000;
// Size of the frame copy used to read clothing colours (only when several people are in view).
const SAMPLE_HEIGHT = 90;
// The scan reads a copy of the frame at most this tall (it only has to find people; its
// detector works at 224 px anyway).
const SCAN_HEIGHT = 720;

// Skeleton edges as [from, to] index pairs (the 33-point BlazePose topology).
export const POSE_CONNECTIONS = PoseLandmarker.POSE_CONNECTIONS.map(({ start, end }) => [start, end]);

// The wasm fileset is the same for every session, so fetch it once per page.
let filesetPromise = null;
function loadFileset() {
  if (!filesetPromise) {
    filesetPromise = FilesetResolver.forVisionTasks(WASM_BASE).catch((err) => {
      filesetPromise = null; // let a later attempt retry after a network failure
      throw err;
    });
  }
  return filesetPromise;
}

async function createLandmarker(delegate, options = LANDMARKER_OPTIONS) {
  const fileset = await loadFileset();
  return PoseLandmarker.createFromOptions(fileset, {
    ...options,
    baseOptions: { modelAssetPath: MODEL_URL, delegate },
  });
}

// The scan is optional: without it the lock still guards the single-person tracker, it just
// can't count people or spot the user elsewhere in the frame.
async function createScan(delegate) {
  try {
    return await createLandmarker(delegate, SCAN_OPTIONS);
  } catch (err) {
    console.warn('Person scan unavailable, tracking without it', err);
    return null;
  }
}

function closeQuietly(landmarker) {
  try {
    landmarker?.close();
  } catch {
    // already closed or unusable
  }
}

// A software WebGL renderer (SwiftShader/llvmpipe, e.g. no GPU or GPU blocklisted) runs the
// GPU delegate ~10x slower than the wasm CPU delegate, so prefer CPU there.
function hasSoftwareWebGL() {
  try {
    const gl = document.createElement('canvas').getContext('webgl2');
    if (!gl) return true;
    const info = gl.getExtension('WEBGL_debug_renderer_info');
    const renderer = info ? String(gl.getParameter(info.UNMASKED_RENDERER_WEBGL)) : '';
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return /swiftshader|llvmpipe|software/i.test(renderer);
  } catch {
    return false;
  }
}

// Tasks-vision fills `visibility` for the pose model, but older builds left it at 0, and
// the engine's visibility gates depend on it. If a whole frame has no usable visibility,
// use `presence` instead, or failing that whether the point lies inside the image.
function toLandmarks(points) {
  const hasVisibility = points.some((p) => p.visibility > 0);
  return points.map((p) => {
    let visibility = p.visibility;
    if (!hasVisibility) {
      if (typeof p.presence === 'number') visibility = p.presence;
      else visibility = p.x >= 0 && p.x <= 1 && p.y >= 0 && p.y <= 1 ? 0.9 : 0.1;
    }
    return { x: p.x, y: p.y, z: p.z, visibility };
  });
}


function makeCanvas(width, height) {
  if (typeof OffscreenCanvas === 'function') return new OffscreenCanvas(width, height);
  const c = document.createElement('canvas');
  c.width = width;
  c.height = height;
  return c;
}

/**
 * The per-frame core of startPoseTracking, also used by tests on recorded frames.
 *
 * createUserTracker({ main, scan, lock, lockOptions, scanEvery, scanEveryLost, deferScan })
 *   main: PoseLandmarker in VIDEO mode with numPoses 1; scan: PoseLandmarker in IMAGE mode
 *   with numPoses > 1, or null; lock: false = plain single-person tracking (old behaviour).
 *   scanEvery / scanEveryLost: frames between scans while locked / otherwise (after the first
 *   EAGER_SCAN_MS of a search, every[2]: 2/3 of scanEvery). deferScan: run
 *   each scan in a task after the frame (its poses reach the lock with the next frame).
 * process(source, width, height, timestamp) -> { landmarks | null, info }
 *   source: the video element (or any image source) holding the frame; timestamp in ms,
 *   strictly increasing. info = { people, locked, lost, switched, occluded, occlusion, covered, source, view, scanned }.
 * Throws whatever detectForVideo throws (startPoseTracking falls back to CPU on that).
 */
export function createUserTracker({ main, scan = null, lock = true, lockOptions, scanEvery = 6, scanEveryLost = 1, deferScan = false }) {
  const personLock = createPersonLock(lockOptions);
  let landmarkers = { main, scan };
  let every = [scanEvery, scanEveryLost, Math.max(scanEveryLost, Math.round(scanEvery * 2 / 3))];
  let eagerSince = null; // the lock has wanted frequent scans since this timestamp
  let frame = 0;
  let lastScan = -Infinity;
  let mask = null;
  let maskCtx = null;
  let samp = null;
  let sampCtx = null;
  let small = null;
  let smallCtx = null;
  let scanTimer = null;
  let pendingScan = null;

  // A copy of the frame for the scan to read later (the video moves on meanwhile).
  function scanImage(source, width, height) {
    const h = Math.min(height, SCAN_HEIGHT);
    const w = Math.max(1, Math.round((h * width) / height));
    if (!small || small.width !== w || small.height !== h) {
      small = makeCanvas(w, h);
      smallCtx = small.getContext('2d', { alpha: false });
    }
    smallCtx.drawImage(source, 0, 0, w, h);
    return small;
  }

  // Runs one scan, returning its poses (or null if the scan failed and was turned off).
  function runScan(scanner, image) {
    try {
      const found = scanner.detect(image);
      return (found?.landmarks ?? []).filter((p) => p.length === 33).map(toLandmarks);
    } catch (err) {
      console.warn('Person scan failed, tracking without it', err);
      if (landmarkers.scan === scanner) landmarkers = { ...landmarkers, scan: null };
      return null;
    }
  }

  // Deferred scans run in their own task right after the frame, so the frame's own result
  // (and the app's work on it) isn't held up; the lock gets the poses with the next frame.
  function scheduleScan(image) {
    const scanner = landmarkers.scan;
    scanTimer = setTimeout(() => {
      scanTimer = null;
      if (landmarkers.scan !== scanner) return;
      pendingScan = runScan(scanner, image);
    }, 0);
  }

  function cancelScan() {
    if (scanTimer != null) clearTimeout(scanTimer);
    scanTimer = null;
    pendingScan = null;
  }

  // The frame as the single-person tracker should see it (personLock view()): only the
  // spotlight region around the user, with other people blacked out, so they can't pull the
  // tracker away from the user. The user's own box is always left visible.
  function trackerImage(source, width, height, view) {
    if (!view) return source;
    if (!mask || mask.width !== width || mask.height !== height) {
      mask = makeCanvas(width, height);
      maskCtx = mask.getContext('2d', { alpha: false });
    }
    const px = (b) => {
      const x0 = Math.max(0, Math.floor(b[0] * width));
      const y0 = Math.max(0, Math.floor(b[1] * height));
      const x1 = Math.min(width, Math.ceil(b[2] * width));
      const y1 = Math.min(height, Math.ceil(b[3] * height));
      return x1 > x0 && y1 > y0 ? [x0, y0, x1 - x0, y1 - y0] : null;
    };
    const copy = (b) => {
      const r = b && px(b);
      if (r) maskCtx.drawImage(source, r[0], r[1], r[2], r[3], r[0], r[1], r[2], r[3]);
    };
    maskCtx.fillStyle = '#000';
    if (view.region) {
      maskCtx.fillRect(0, 0, width, height);
      copy(view.region);
    } else {
      maskCtx.drawImage(source, 0, 0, width, height);
    }
    if (view.hide.length) {
      for (const b of view.hide) {
        const r = px(b);
        if (r) maskCtx.fillRect(r[0], r[1], r[2], r[3]);
      }
      const r = view.region;
      const k = view.keep;
      copy(r ? [Math.max(r[0], k[0]), Math.max(r[1], k[1]), Math.min(r[2], k[2]), Math.min(r[3], k[3])] : k);
    }
    return mask;
  }

  // Lazily reads a small copy of the frame (once per frame, only if the lock asks for colours).
  function sampler(source, width, height) {
    let img = null;
    return (lm) => {
      if (!img) {
        const h = SAMPLE_HEIGHT;
        const w = Math.max(1, Math.round((h * width) / height));
        if (!samp || samp.width !== w) {
          samp = makeCanvas(w, h);
          sampCtx = samp.getContext('2d', { willReadFrequently: true });
        }
        sampCtx.drawImage(source, 0, 0, w, h);
        img = sampCtx.getImageData(0, 0, w, h);
      }
      return sampleAppearance(lm, img);
    };
  }

  function process(source, width, height, timestamp) {
    frame += 1;
    const view = lock ? personLock.view(timestamp) : null;
    const result = landmarkers.main.detectForVideo(trackerImage(source, width, height, view), timestamp);
    const points = result?.landmarks?.[0];
    const mainPose = points && points.length === 33 ? toLandmarks(points) : null;
    if (!lock) {
      return { landmarks: mainPose, info: { people: mainPose ? 1 : 0, locked: false, lost: false, switched: false, occluded: false, occlusion: 0, covered: [], source: 'main', view: null, scanned: false } };
    }
    const due = () => {
      if (!landmarkers.scan) return false;
      const eager = personLock.wantsScan();
      if (!eager) eagerSince = null;
      else if (eagerSince == null) eagerSince = timestamp;
      const k = !eager ? 0 : timestamp - eagerSince < EAGER_SCAN_MS ? 1 : 2;
      return frame - lastScan >= (every[k] ?? every[1]);
    };
    let scanPoses = null;
    if (deferScan) {
      scanPoses = pendingScan;
      pendingScan = null;
    } else if (due()) {
      lastScan = frame;
      scanPoses = runScan(landmarkers.scan, source);
    }
    const r = personLock.update({ main: mainPose, scan: scanPoses }, timestamp, {
      aspect: width / height,
      sample: sampler(source, width, height),
    });
    if (deferScan && scanTimer == null && due()) {
      lastScan = frame;
      scheduleScan(scanImage(source, width, height));
    }
    return {
      landmarks: r.landmarks,
      info: {
        people: r.people, locked: r.locked, lost: r.lost, switched: r.switched, occluded: r.occluded, occlusion: r.occlusion,
        covered: r.covered, source: r.source, view, scanned: !!scanPoses,
      },
    };
  }

  return {
    process,
    // Swap in new landmarkers (e.g. after falling back to CPU), keeping the lock.
    setLandmarkers(next, scanRates) {
      cancelScan();
      landmarkers = next;
      if (scanRates) every = scanRates;
    },
    // Drops a scan that hasn't run yet (call before closing the landmarkers).
    cancelScan,
    lock: personLock,
  };
}

/**
 * Starts the webcam into `video` and runs PoseLandmarker on each new video frame.
 *
 * onPose(landmarks | null, info) is called once per processed frame; landmarks is an array
 * of 33 { x, y, z, visibility } in normalised image coordinates, or null when the user is
 * not found. info = { width, height, timestamp, people, locked, lost, switched, occluded, occlusion }:
 *   people   - how many people are in view (from the multi-person scan, a few times a second)
 *   locked   - the landmarks belong to the user the tracker is locked onto
 *   lost     - the locked user is out of view or hidden, so landmarks are null even if
 *              someone else is visible (tracking never jumps to another person)
 *   switched - true on the frame the lock moved to a new person (the user was gone for
 *              several seconds and someone else is the most prominent person now)
 *   occluded - someone else overlaps the user: the landmarks are still the user's, but limbs
 *              near the other person may be off, so form scoring should pause (see personLock.js)
 *   occlusion - this frame's overlap score, 0-1 (0 while the user is alone)
 *   covered  - indices of the user's landmarks inside another person's box this frame
 * onStatus(status, message) receives 'loading' | 'ready' | 'error'.
 *
 * lockUser (default true) turns the person lock on; false = plain single-person tracking.
 * preferDelegate ('GPU' default, or 'CPU') picks the first delegate to try; GPU falls back
 * to CPU automatically if it cannot start, if WebGL is software-rendered, or if it fails
 * mid-session.
 *
 * Returns { stop(), ready, delegate() }: `ready` resolves with { delegate: 'GPU' | 'CPU' }
 * once the camera and model are running (or with null if stop() came first) and rejects
 * on a start-up error (also reported through onStatus('error', ...)).
 */
export function startPoseTracking({ video, onPose, onStatus = () => {}, preferDelegate = 'GPU', lockUser = true }) {
  let stopped = false;
  let stream = null;
  let main = null;
  let scan = null;
  let tracker = null;
  let delegate = null;
  let loopHandle = null;
  let loopKind = null; // 'rvfc' | 'raf'
  let lastTimestamp = -1;
  let lastMediaTime = -1;
  let busy = false;

  function stopStream(s) {
    if (s) s.getTracks().forEach((t) => t.stop());
  }

  function cancelLoop() {
    if (loopHandle == null) return;
    if (loopKind === 'rvfc') video.cancelVideoFrameCallback?.(loopHandle);
    else cancelAnimationFrame(loopHandle);
    loopHandle = null;
  }

  function scheduleNext() {
    if (stopped) return;
    if (typeof video.requestVideoFrameCallback === 'function') {
      loopKind = 'rvfc';
      // The frame's key is its presentedFrames count: Safari / WebKit report mediaTime 0 on
      // every frame of a camera MediaStream, so keyed on mediaTime only the first frame was
      // ever processed there (measured: WebKit 27.2, rVFC meta { mediaTime: 0, presentedFrames: 48, 49, ... }).
      loopHandle = video.requestVideoFrameCallback((now, meta) => onFrame(
        Number.isFinite(meta?.presentedFrames) && meta.presentedFrames > 0 ? `f${meta.presentedFrames}` : meta?.mediaTime));
    } else {
      loopKind = 'raf';
      loopHandle = requestAnimationFrame(() => onFrame(video.currentTime));
    }
  }

  function closeModels() {
    tracker?.cancelScan();
    closeQuietly(main);
    closeQuietly(scan);
    main = null;
    scan = null;
  }

  // Creates both landmarkers on `d` and hands them to the tracker. Returns false if stop()
  // was called meanwhile.
  async function loadModels(d) {
    const m = await createLandmarker(d);
    const sc = lockUser ? await createScan(d) : null;
    if (stopped) {
      closeQuietly(m);
      closeQuietly(sc);
      return false;
    }
    main = m;
    scan = sc;
    delegate = d;
    if (tracker) tracker.setLandmarkers({ main, scan }, SCAN_EVERY[d]);
    else tracker = createUserTracker({
      main, scan, lock: lockUser, scanEvery: SCAN_EVERY[d][0], scanEveryLost: SCAN_EVERY[d][1], deferScan: true,
    });
    return true;
  }

  async function switchToCpu() {
    closeModels();
    await loadModels('CPU');
  }

  async function onFrame(mediaTime) {
    loopHandle = null;
    if (stopped || !main) return;
    // Skip frames already seen (rAF fires faster than the camera) and frames with no data.
    if (busy || mediaTime === lastMediaTime || video.readyState < 2 || !video.videoWidth) {
      scheduleNext();
      return;
    }
    lastMediaTime = mediaTime;
    // detectForVideo needs strictly increasing timestamps in ms.
    const timestamp = Math.max(Math.round(performance.now()), lastTimestamp + 1);
    lastTimestamp = timestamp;
    const width = video.videoWidth;
    const height = video.videoHeight;
    let out;
    try {
      out = tracker.process(video, width, height, timestamp);
    } catch (err) {
      if (delegate === 'GPU') {
        // GPU inference can fail after start-up (e.g. lost WebGL context): retry on CPU once.
        busy = true;
        try {
          await switchToCpu();
        } catch (cpuErr) {
          stopped = true;
          onStatus('error', `Pose tracking stopped: ${cpuErr?.message ?? cpuErr}`);
          return;
        } finally {
          busy = false;
        }
        scheduleNext();
        return;
      }
      stopped = true;
      onStatus('error', `Pose tracking stopped: ${err?.message ?? err}`);
      return;
    }
    const { people, locked, lost, switched, occluded, occlusion, covered } = out.info;
    try {
      onPose(out.landmarks, { width, height, timestamp, people, locked, lost, switched, occluded, occlusion, covered });
    } catch (err) {
      console.error('onPose handler failed', err);
    }
    scheduleNext();
  }

  async function startCamera() {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error('This browser cannot open the camera.');
    }
    const s = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: 'user' },
    });
    if (stopped) {
      stopStream(s);
      return;
    }
    stream = s;
    video.srcObject = s;
    video.muted = true;
    video.playsInline = true;
    await video.play();
  }

  async function startModel() {
    try {
      if (preferDelegate === 'CPU') throw new Error('CPU delegate requested');
      if (hasSoftwareWebGL()) throw new Error('WebGL is software-rendered');
      await loadModels('GPU');
    } catch (gpuErr) {
      if (preferDelegate !== 'CPU') console.warn('PoseLandmarker GPU delegate unavailable, using CPU', gpuErr);
      if (stopped) return;
      closeModels();
      await loadModels('CPU');
    }
  }

  onStatus('loading', 'Starting camera and pose model…');
  const ready = Promise.all([startCamera(), startModel()]).then(
    () => {
      if (stopped) return null;
      onStatus('ready', `Pose tracking on ${delegate}`);
      scheduleNext();
      return { delegate };
    },
    (err) => {
      const message =
        err?.name === 'NotAllowedError'
          ? 'Camera permission was denied.'
          : err?.name === 'NotFoundError'
            ? 'No camera was found.'
            : `Could not start pose tracking: ${err?.message ?? err}`;
      if (!stopped) onStatus('error', message);
      stop();
      throw new Error(message, { cause: err });
    },
  );
  // Callers may rely on onStatus alone; don't surface an unhandled rejection for them.
  ready.catch(() => {});

  function stop() {
    stopped = true;
    cancelLoop();
    stopStream(stream);
    stream = null;
    if (video && video.srcObject) video.srcObject = null;
    closeModels();
  }

  return { stop, ready, delegate: () => delegate };
}
