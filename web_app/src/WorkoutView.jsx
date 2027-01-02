import React, { useCallback, useEffect, useRef, useState } from 'react';
import SummaryScreen from './SummaryScreen';
// Camera + pose tracking: the MediaPipe Tasks API (@mediapipe/tasks-vision), bundled by Vite.
import { startPoseTracking } from './workout/pose';
import useWorkoutHud, { toneFromColor } from './workout/useWorkoutHud';
import CameraStage from './workout/CameraStage';
import OccludedChip from './workout/components/OccludedChip';
import HudPanel, { RepStrip } from './workout/components/HudPanel';
import CoachBanner from './workout/components/CoachBanner';
import { isNum, scoreTone } from './workout/components/tones';

// The exercise list and which of them count reps are fetched from the backend
// (GET /exercises), which derives both from the exercise specs themselves - so
// this UI cannot drift out of sync with what the engine actually supports.
// These constants are only a fallback for when that fetch fails (server not up
// yet, offline reload), so the picker is never empty.
const DEFAULT_EXERCISES = [
  { id: "SQUAT", name: "Squats" },
  { id: "PLANK", name: "Planks" },
  { id: "DIP", name: "Tricep Dips" },
  { id: "PUSHUP", name: "Pushups" },
  { id: "PULLUP", name: "Pullups" },
  { id: "TWIST", name: "Russian Twists" },
  { id: "BICEP", name: "Bicep Curls" },
  { id: "HAMMER", name: "Hammer Curls" },
  { id: "LATERAL", name: "Lateral Raises" },
  { id: "PRESS", name: "Shoulder Press" },
  { id: "RDL", name: "Romanian Deadlift" },
  { id: "HIPTHRUST", name: "Hip Thrust" },
  { id: "PULLDOWN", name: "Lat Pulldown" },
  { id: "LEGEXT", name: "Leg Extension" },
  { id: "LEGRAISE", name: "Leg Raises" },
  { id: "BENCH", name: "Bench Press" },
  { id: "INCLINE", name: "Incline Bench Press" },
  { id: "DECLINE", name: "Decline Bench Press" },
  { id: "FLY", name: "Chest Fly Machine" },
  { id: "DEADLIFT", name: "Deadlift" },
  { id: "TBAR", name: "T-Bar Row" },
  { id: "PUSHDOWN", name: "Tricep Pushdown" },
];

// Everything except the hold-based exercise (Planks). Russian Twists count one
// rep per full side-to-side twist. The server's repBasedModes replaces this on connect.
const DEFAULT_REP_BASED = DEFAULT_EXERCISES
  .map(ex => ex.id)
  .filter(id => id !== "PLANK");

// Voice coaching. Calm trainer, not an announcer: slightly slower than normal
// speech and below full volume.
const SPEECH_RATE = 0.95;
const SPEECH_VOLUME = 0.8;
// Pause after one sentence ends before the next may start.
const SPEECH_GAP_MS = 1000;
// How long a waiting line may wait if the server did not say (cue.ttl).
const SPEECH_DEFAULT_TTL_S = 3;
// How often to re-check whether the current sentence has finished.
const SPEECH_POLL_MS = 150;
// speak() is asynchronous: for this long after calling it, treat the engine as
// busy even if it has not reported that it started yet.
const SPEECH_START_GRACE_MS = 500;

// Speaks the cues chosen by the server's VoiceCoach (voice_coach.py). The
// server decides WHAT to say and roughly when; this makes sure it is said well,
// against what the speech engine is REALLY doing (the server can only estimate
// how long a sentence takes):
//   - a sentence that is playing is never cut off, except by an urgent
//     (injury) cue - the only place speechSynthesis.cancel() is used
//   - after a sentence ends there is a ~1 s pause before the next one
//   - at most ONE line waits; a newer line replaces it, and a line that has
//     waited past its ttl (~3 s) is dropped rather than played late
// Same rules as SpeechQueue in voice_coach.py.
function createCoachSpeaker(getVoice, isEnabled) {
  const synth = window.speechSynthesis;
  const s = { pending: null, timer: null, current: null, startedAt: 0, endedAt: -1e9 };

  function start(cue) {
    const utterance = new SpeechSynthesisUtterance(cue.text);
    const voice = getVoice();
    if (voice) utterance.voice = voice;
    utterance.rate = SPEECH_RATE;
    utterance.volume = SPEECH_VOLUME;
    utterance.pitch = 1.0;
    const done = () => {
      // A cancelled utterance reports its end late; ignore it once a newer
      // one has taken over.
      if (s.current !== utterance) return;
      s.current = null;
      s.endedAt = performance.now();
      pump();
    };
    utterance.onend = done;
    utterance.onerror = done;
    s.current = utterance;
    s.startedAt = performance.now();
    synth.speak(utterance);
  }

  function pump() {
    clearTimeout(s.timer);
    s.timer = null;
    if (!s.pending) return;
    const now = performance.now();
    if (!isEnabled() || now > s.pending.expiresAt) {
      s.pending = null;
      return;
    }
    // The engine's own flags are the authority. `current` covers the instant
    // between speak() and the engine reporting that it has started, and is
    // not trusted for long in case an end event never arrives.
    const busy = synth.speaking || synth.pending
      || (s.current !== null && now - s.startedAt < SPEECH_START_GRACE_MS);
    if (!busy && s.current !== null) {
      s.current = null;
      s.endedAt = now;
    }
    const wait = busy ? SPEECH_POLL_MS : s.endedAt + SPEECH_GAP_MS - now;
    if (wait <= 0) {
      const { cue } = s.pending;
      s.pending = null;
      start(cue);
      return;
    }
    s.timer = setTimeout(pump, Math.min(wait, SPEECH_POLL_MS));
  }

  function speak(cue) {
    if (!synth || !isEnabled() || !cue?.text) return;
    if (cue.urgent) {
      // Injury risk: say it now, even mid-sentence.
      s.pending = null;
      synth.cancel();
      start(cue);
      return;
    }
    const ttlMs = (typeof cue.ttl === 'number' ? cue.ttl : SPEECH_DEFAULT_TTL_S) * 1000;
    s.pending = { cue, expiresAt: performance.now() + ttlMs };
    pump();
  }

  function dispose() {
    clearTimeout(s.timer);
    s.pending = null;
  }

  return { speak, dispose };
}

function formatDuration(totalSeconds) {
  const m = Math.floor(totalSeconds / 60);
  const s = totalSeconds % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function downloadPdfFromBase64(filename, base64) {
  const byteChars = atob(base64);
  const byteNumbers = new Array(byteChars.length);
  for (let i = 0; i < byteChars.length; i++) byteNumbers[i] = byteChars.charCodeAt(i);
  const blob = new Blob([new Uint8Array(byteNumbers)], { type: 'application/pdf' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

// "KNEES CAVING IN! (PUSH OUT)" -> "Knees caving in! (push out)" - the engine
// shouts in capitals; sentence case reads friendlier and is easier to scan.
function friendlyFeedback(text) {
  const t = String(text || '');
  if (t !== t.toUpperCase()) return t;
  const lower = t.toLowerCase();
  return lower.charAt(0).toUpperCase() + lower.slice(1);
}

// How to stand for each exercise, so the camera can read it. Side-on moves are
// judged from the side, the standing shoulder lifts from the front. Used for the
// "pick up where you left off" hints; the tracker's own hud.viewHint wins if it has one.
const VIEW_HINTS = {
  SQUAT: 'Stand side-on, whole body in view',
  BICEP: 'Stand side-on, whole body in view',
  HAMMER: 'Stand side-on, whole body in view',
  LATERAL: 'Face the camera, arms in view',
  PRESS: 'Face the camera, arms in view',
};
const viewHintFor = (mode, hud) => hud?.viewHint || VIEW_HINTS[mode] || 'Get your whole body in view';

// Screen-reader announcements (the one polite live region): at most one every
// ANNOUNCE_GAP_MS; a newer one replaces a waiting one.
const ANNOUNCE_GAP_MS = 1500;
// A rep's score is still being revised for a moment after it is counted
// (repTracker's grace period), so its announcement waits this long.
const REP_ANNOUNCE_DELAY_MS = 900;
// "Paused" is only announced once the pause has lasted this long, so a
// one-frame dropout doesn't make the screen reader chatter.
const PAUSE_ANNOUNCE_MS = 1000;
// No person in the frame for this long -> the camera card asks them back in.
const NO_PERSON_MS = 1000;

// Person-lock chip. A new status must hold this long before it shows, and the
// "someone's behind you" state stays up at least OTHER_PERSON_HOLD_MS.
const TRACKING_SETTLE_MS = 400;
const OTHER_PERSON_HOLD_MS = 2000;

// Reads pose.js's person-lock info for one frame: { people, locked, lost, switched }
// (or a plain { lock: 'locked' | 'reacquiring' | 'lost' }). Returns
//   'locked'        following the user
//   'other-person'  following the user while someone else is in view
//   'lost'          the locked user is out of view (pose.js reports no pose then,
//                   rather than jumping onto someone else)
//   'searching'     nobody followed yet (WorkoutView turns it into 'lost' once
//                   the user has been locked)
//   null            no lock info (older pose.js, or the lock is off): no chip.
// `switched` (the lock moved to a new person after the user was gone for a few
// seconds) needs no chip of its own: it reads as 'locked' on the new person.
function lockStatusOf(landmarks, info) {
  if (!info) return null;
  if (typeof info.lock === 'string') {
    if (info.lock === 'reacquiring') return 'other-person';
    return info.lock === 'locked' || info.lock === 'lost' ? info.lock : null;
  }
  if (typeof info.locked !== 'boolean' && typeof info.lost !== 'boolean') return null;
  const people = Number.isFinite(info.people) ? info.people : null;
  if (!landmarks) return info.lost ? 'lost' : 'searching';
  if (!info.locked) return null;
  return people != null && people > 1 ? 'other-person' : 'locked';
}

// Second line of the rep counter on the video, so both numbers you check
// mid-set are readable from across the room: the rep in progress and its live
// score ("Rep 3 · 86"), the rep just finished while you reset, or the set score
// between sets. Same numbers and tones as the HUD's big score.
function counterLine(hud, reps, noPerson) {
  if (!hud || hud.gated || noPerson) return null;
  const cur = hud.current || {};
  const unit = hud.hold ? 'Hold' : 'Rep'; // PLANK: each hold is a card
  if (cur.active) {
    if (isNum(cur.review)) {
      const r = reps.find(x => x?.index === cur.review);
      if (r && isNum(r.score)) return { text: `${unit} ${cur.review} \u00b7 ${Math.round(r.score)}`, tone: scoreTone(r.score) };
    }
    if (isNum(cur.liveScore) && isNum(cur.index)) {
      const checks = Array.isArray(cur.checks) ? cur.checks : [];
      const scored = checks.some(c => c?.status && c.status !== 'waiting');
      // Nothing scored yet: no green "100" before the rep has earned it.
      return scored
        ? { text: `${unit} ${cur.index} \u00b7 ${Math.round(cur.liveScore)}`, tone: scoreTone(cur.liveScore) }
        : { text: `${unit} ${cur.index} \u00b7 starting`, tone: null };
    }
  }
  if (reps.length && isNum(hud.setScore)) return { text: `Set score ${Math.round(hud.setScore)}`, tone: scoreTone(hud.setScore) };
  return null;
}

function WorkoutView({ onExit }) {
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const wsRef = useRef(null);

  // No exercise is selected until the user starts a session and picks one from
  // the sidebar - the picker itself is disabled until then (see exercises.map below).
  const [mode, setMode] = useState(null);
  // The engine's latest line and the exercise it was for (null: not about one).
  const [feedback, setFeedback] = useState({ text: 'Loading the AI engine\u2026', mode: null });
  const [color, setColor] = useState("rgb(255, 255, 255)");
  const [isVoiceEnabled, setIsVoiceEnabled] = useState(true);

  const [wsStatus, setWsStatus] = useState('connecting'); // 'connecting' | 'open' | 'reconnecting'

  const [sessionActive, setSessionActive] = useState(false);
  const [showSummary, setShowSummary] = useState(false);
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [repCounts, setRepCounts] = useState({});
  const [plankHoldSeconds, setPlankHoldSeconds] = useState(0);
  const [reportStatus, setReportStatus] = useState('idle'); // 'idle' | 'generating' | 'error'
  const [reportError, setReportError] = useState('');
  // Camera + pose model state for the camera card; bump cameraRetry to restart it.
  const [camera, setCamera] = useState({ status: 'loading', message: '' });
  const [cameraRetry, setCameraRetry] = useState(0);

  // Coaching HUD: rep tracker, per-rep scores, overlay markers (see workout/useWorkoutHud.js).
  const { hud, hudRef, onServerMessage, drawOverlay, pauseFrame, engineLandmarks, framing, tooClose } = useWorkoutHud({ mode, sessionActive });

  // Camera stream shape (video.videoWidth / videoHeight): the camera card hugs
  // it. A phone held upright sends a portrait stream.
  const [aspect, setAspect] = useState(16 / 9);
  const aspectRef = useRef(16 / 9);
  // Nobody in the frame for a moment (landmarks null): the HUD freezes, since
  // no frames go to the engine, so the camera card asks the user back in.
  const [noPerson, setNoPerson] = useState(false);
  // Person lock from pose.js (who the skeleton follows): null until pose.js reports it.
  const [tracking, setTracking] = useState(null);
  const lockRef = useRef({ shown: null, cand: null, candSince: 0, otherUntil: 0, everLocked: false, noneSince: null, noPerson: false });

  // Desktop sidebar: folds into a narrow rail while a set is under way, so the
  // camera gets the width; "Exercises" on the rail opens it again until the
  // next exercise is picked.
  const [sidebarOpen, setSidebarOpen] = useState(false);
  // The toggle that was pressed unmounts; focus moves to its counterpart.
  const railBtnRef = useRef(null);
  const hideBtnRef = useRef(null);
  const sidebarFocusRef = useRef(null); // 'rail' | 'hide' | null

  // The one polite live region for screen readers (see the announce effects below).
  const [announcement, setAnnouncement] = useState('');
  const announceRef = useRef({ last: -1e9, timer: null, reps: 0, paused: false, pausedMode: null });
  const announce = useCallback((text) => {
    const a = announceRef.current;
    clearTimeout(a.timer);
    const wait = Math.max(0, a.last + ANNOUNCE_GAP_MS - performance.now());
    a.timer = setTimeout(() => {
      a.last = performance.now();
      // Same words twice in a row still get read: clear, then set.
      setAnnouncement('');
      a.timer = setTimeout(() => setAnnouncement(text), 50);
    }, wait);
  }, []);
  useEffect(() => () => clearTimeout(announceRef.current.timer), []);

  const sessionStartRef = useRef(null);
  const sessionActiveRef = useRef(false);
  const modeRef = useRef(mode);
  const voiceEnabledRef = useRef(isVoiceEnabled);
  const preferredVoiceRef = useRef(null);
  // Durable per-workout id (survives a WS reconnect / page reload) - the backend's
  // mishap log is keyed by this, not by any one TCP connection.
  const sessionIdRef = useRef(typeof window !== 'undefined' ? localStorage.getItem('fitness_session_id') : null);

  const [exercises, setExercises] = useState(DEFAULT_EXERCISES);
  const [repBasedModes, setRepBasedModes] = useState(() => new Set(DEFAULT_REP_BASED));

  // Ask the engine what it actually supports. Failure is non-fatal - the
  // fallback list above stays in place.
  useEffect(() => {
    let cancelled = false;
    fetch('http://localhost:8000/exercises')
      .then(res => res.json())
      .then(data => {
        if (cancelled || !data?.exercises?.length) return;
        setExercises(data.exercises);
        setRepBasedModes(new Set(data.repBasedModes || []));
      })
      .catch(() => { /* server not up yet; fallback list is fine */ });
    return () => { cancelled = true; };
  }, []);

  // Correct-form guide + MuscleWiki demo video per exercise (GET /form-guide),
  // keyed here by engine mode id so the picker can link each exercise.
  const [formGuide, setFormGuide] = useState({});
  useEffect(() => {
    let cancelled = false;
    fetch('http://localhost:8000/form-guide')
      .then(res => res.json())
      .then(data => {
        if (cancelled || !data) return;
        const byMode = {};
        Object.values(data).forEach(entry => { if (entry.mode) byMode[entry.mode] = entry; });
        setFormGuide(byMode);
      })
      .catch(() => { /* optional - the checker works without it */ });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => { modeRef.current = mode; }, [mode]);
  useEffect(() => { voiceEnabledRef.current = isVoiceEnabled; }, [isVoiceEnabled]);
  useEffect(() => { sessionActiveRef.current = sessionActive; }, [sessionActive]);

  // Voices load asynchronously and vary by OS; pick the best installed English
  // voice once they are available, instead of whatever the browser defaults to.
  // Order: the high-quality downloadable voices ("Natural" on Edge, "Premium" /
  // "Enhanced" on macOS and iOS), then Google's US voice, then any English one.
  useEffect(() => {
    const synth = window.speechSynthesis;
    if (!synth) return;
    const isEnglish = (v) => /^en([-_]|$)/i.test(v.lang || '');
    const pickVoice = () => {
      const english = synth.getVoices().filter(isEnglish);
      if (english.length === 0) return;
      const byName = (pattern) => english.find(v => pattern.test(v.name));
      preferredVoiceRef.current =
        byName(/natural/i) ||
        byName(/premium/i) ||
        byName(/enhanced/i) ||
        byName(/Google US English/i) ||
        english.find(v => /^en[-_]US$/i.test(v.lang)) ||
        english[0];
    };
    pickVoice();
    synth.addEventListener('voiceschanged', pickVoice);
    return () => synth.removeEventListener('voiceschanged', pickVoice);
  }, []);

  // Speaks the cues chosen by the server's VoiceCoach - see createCoachSpeaker.
  const speakerRef = useRef(null);
  useEffect(() => {
    const speaker = createCoachSpeaker(
      () => preferredVoiceRef.current,
      () => voiceEnabledRef.current,
    );
    speakerRef.current = speaker;
    return () => speaker.dispose();
  }, []);

  const startWorkout = () => {
    const newSessionId = crypto.randomUUID();
    sessionIdRef.current = newSessionId;
    localStorage.setItem('fitness_session_id', newSessionId);

    setMode(null); // always re-enter the "choose an exercise" state for a fresh session
    setRepCounts({});
    setPlankHoldSeconds(0);
    setElapsedSeconds(0);
    setShowSummary(false);
    setReportStatus('idle');
    setReportError('');
    setSessionActive(true);
  };

  const endWorkout = () => {
    setSessionActive(false);
    setShowSummary(true);
  };

  const dismissSummary = () => {
    setShowSummary(false);
  };

  const generateReport = () => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
      setReportStatus('error');
      setReportError('Not connected to the AI Engine');
      return;
    }

    // Same 'fitness_profile' localStorage key the Dashboard reads/writes - lets the
    // report include a BMI/goal-aware health summary without prop-drilling it in.
    let profile = null;
    try {
      const raw = localStorage.getItem('fitness_profile');
      profile = raw ? JSON.parse(raw) : null;
    } catch {
      profile = null;
    }

    setReportStatus('generating');
    setReportError('');
    wsRef.current.send(JSON.stringify({
      action: 'generate_report',
      session_id: sessionIdRef.current,
      duration_seconds: elapsedSeconds,
      rep_counts: repCounts,
      plank_hold_seconds: plankHoldSeconds,
      profile,
    }));
  };

  // Workout duration timer
  useEffect(() => {
    if (!sessionActive) return;
    sessionStartRef.current = Date.now();
    const id = setInterval(() => {
      setElapsedSeconds(Math.floor((Date.now() - sessionStartRef.current) / 1000));
    }, 1000);
    return () => clearInterval(id);
  }, [sessionActive]);

  // Effect A: WebSocket lifecycle (mount-once, independent of mode/voice/session state)
  useEffect(() => {
    let shouldReconnect = true;
    let socket;
    let reconnectTimer;

    const connect = () => {
      socket = new WebSocket('ws://localhost:8000');
      wsRef.current = socket;

      socket.onopen = () => {
        console.log('Connected to Python Fitness Engine');
        setWsStatus('open');
        setFeedback({ text: 'Ready! Start a workout, then choose an exercise.', mode: null });
      };

      socket.onmessage = (event) => {
        const data = JSON.parse(event.data);

        if (data.action === 'report_ready') {
          downloadPdfFromBase64(data.filename, data.pdf_base64);
          setReportStatus('idle');
          return;
        }
        if (data.action === 'report_error') {
          setReportStatus('error');
          setReportError(data.message || 'Failed to generate report');
          return;
        }
        if (data.error) return;
        // Drop stale responses for an exercise the user has already switched away from
        if (data.mode !== undefined && data.mode !== modeRef.current) return;

        // On-screen text stays live per frame; the VOICE only speaks the
        // coach's occasional cue (silent on almost every frame).
        if (data.feedback) {
          const fm = data.mode ?? null;
          setFeedback(prev => (prev.text === data.feedback && prev.mode === fm ? prev : { text: data.feedback, mode: fm }));
        }
        if (data.voiceCue && sessionActiveRef.current) speakerRef.current?.speak(data.voiceCue);
        if (data.color) setColor(data.color);
        // The HUD reads every frame (metrics, stage, side); it re-renders at most ~12x/s.
        onServerMessage(data);

        if (sessionActiveRef.current) {
          if (data.repCompleted) {
            setRepCounts(prev => ({ ...prev, [data.mode]: (prev[data.mode] || 0) + 1 }));
          }
          if (data.plankHoldDelta) {
            setPlankHoldSeconds(prev => prev + data.plankHoldDelta);
          }
        }
      };

      socket.onerror = () => {
        // onclose fires right after in browsers; let it drive the reconnect
      };

      socket.onclose = () => {
        wsRef.current = null;
        if (shouldReconnect) {
          setWsStatus('reconnecting');
          reconnectTimer = setTimeout(connect, 2000);
        }
      };
    };

    connect();

    return () => {
      shouldReconnect = false;
      clearTimeout(reconnectTimer);
      if (socket) socket.close();
    };
  }, [onServerMessage]); // stable - never reconnects

  // Effect B: camera + MediaPipe PoseLandmarker (workout/pose.js). Mount-once
  // (re-runs only on "Try again"). Draws the HUD overlay and sends each frame's
  // landmarks to the engine - same payload as before.
  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    const lock = lockRef.current;
    Object.assign(lock, { shown: null, cand: null, candSince: 0, otherUntil: 0, everLocked: false, noneSince: null, noPerson: false });
    setTracking(null);
    setNoPerson(false);

    // Debounced person-lock chip: setState only when what is shown changes.
    const updateLock = (landmarks, info, now) => {
      let s = lockStatusOf(landmarks, info);
      if (s === 'locked') lock.everLocked = true;
      if (s === 'lost' && !lock.everLocked) s = 'searching';
      if (s === 'other-person') lock.otherUntil = now + OTHER_PERSON_HOLD_MS;
      else if (s === 'locked' && now < lock.otherUntil) s = 'other-person';
      if (s !== lock.cand) { lock.cand = s; lock.candSince = now; }
      if (s !== lock.shown && (s == null || now - lock.candSince >= TRACKING_SETTLE_MS)) {
        lock.shown = s;
        setTracking(s ? { status: s } : null);
      }
    };

    const tracker = startPoseTracking({
      video,
      onStatus: (status, message) => setCamera({ status, message: status === 'ready' ? '' : message }),
      onPose: (landmarks, info) => {
        const { width, height } = info;
        const canvas = canvasRef.current;
        if (!canvas) return;
        // Assigning width/height clears the canvas, so only do it when the size changes.
        if (canvas.width !== width) canvas.width = width;
        if (canvas.height !== height) canvas.height = height;
        // info.occluded (someone else overlaps the user) pauses the scoring.
        drawOverlay(canvas.getContext('2d'), landmarks, info);

        if (width > 0 && height > 0 && Math.abs(width / height - aspectRef.current) > 0.01) {
          aspectRef.current = width / height;
          setAspect(width / height);
        }
        const now = performance.now();
        if (landmarks) lock.noneSince = null;
        else if (lock.noneSince == null) lock.noneSince = now;
        const none = lock.noneSince != null && now - lock.noneSince >= NO_PERSON_MS;
        if (none !== lock.noPerson) { lock.noPerson = none; setNoPerson(none); }
        updateLock(landmarks, info, now);
        // No point sending frames before an exercise is chosen - the backend has no
        // analyzer to route a null mode to, and it'd just be wasted bandwidth.
        // While someone else overlaps the user, the joints they cover go to the engine
        // as hidden (engineLandmarks); while they hide the user completely nothing is
        // sent and pauseFrame() keeps the HUD's pause up.
        // Sat so close that only the chest is in view (framing check): the pose model guesses
        // the rest of the body, so nothing is sent (no phantom reps) until the user steps back.
        if (!landmarks) pauseFrame();
        else if (modeRef.current && !tooClose() && wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
          wsRef.current.send(JSON.stringify({
            mode: modeRef.current,
            landmarks: engineLandmarks(landmarks),
            session_id: sessionIdRef.current
          }));
        }
      },
    });
    tracker.ready.catch(() => { /* reported through onStatus('error') */ });
    return () => tracker.stop();
  }, [drawOverlay, pauseFrame, engineLandmarks, tooClose, cameraRetry]);

  const working = sessionActive && Boolean(mode);
  const currentName = exercises.find(ex => ex.id === mode)?.name ?? mode;
  const railOnly = working && !sidebarOpen;
  useEffect(() => {
    const want = sidebarFocusRef.current;
    sidebarFocusRef.current = null;
    if (want === 'rail') railBtnRef.current?.focus();
    else if (want === 'hide') hideBtnRef.current?.focus();
  }, [railOnly]);
  // One name per exercise everywhere on this screen: the tracker's title
  // ("Bicep curl", same as the HUD heading), else the picker's name.
  const displayName = hud?.title || currentName;
  const viewHint = viewHintFor(mode, hud);
  const reps = repCounts[mode] || 0;
  const hudReps = Array.isArray(hud?.reps) ? hud.reps : [];
  const counter = !working ? null
    : mode === 'PLANK' ? { label: displayName, value: Math.round(plankHoldSeconds), unit: 'sec' }
    : repBasedModes.has(mode) ? { label: displayName, value: reps, unit: reps === 1 ? 'rep' : 'reps', line: counterLine(hud, hudReps, noPerson) }
    : { label: displayName, text: 'Hold the position' };
  const prompt = {
    title: sessionActive ? 'Pick an exercise to begin' : 'Press Start workout to begin',
    text: 'Side-on for squats and curls, facing the camera for raises and presses.',
  };
  // Nobody in view: how to stand for this exercise (the HUD is frozen, so its
  // line would be stale). Else the tracker's coaching line once it has one, the
  // engine's feedback for this exercise, or, before either, the same hint.
  const engineLine = feedback.text && (!working || feedback.mode === mode) ? feedback : null;
  // Someone else overlaps the user (or hides them): scoring paused (repTracker),
  // chip top right. One state: the lock chip ("I lost you") is not shown then.
  const occluded = working && Boolean(hud?.occluded);
  // Framing check (useWorkoutHud / framing.js): the joints this exercise needs are not all
  // in the picture - say what to change ("Step back, I can only see your chest") and show
  // the framing guide on the camera until they are.
  const misframed = working && !noPerson && !occluded && camera.status === 'ready' && framing && !framing.ok;
  const banner = working && noPerson && !occluded ? { text: viewHint, tone: 'warn' }
    : misframed ? { text: framing.message, tone: 'warn' }
    : hud?.banner?.text ? hud.banner
    : engineLine ? { text: friendlyFeedback(engineLine.text), tone: toneFromColor(color) }
    : { text: viewHint, tone: 'neutral' };
  const showBanner = camera.status === 'ready' && Boolean(banner?.text);

  // Screen-reader announcements: rep done, paused, tracking again. Nothing else
  // (the banner changes many times a rep and the voice coach already speaks).
  const started = Boolean(hud && (hudReps.length > 0 || (Array.isArray(hud.series) && hud.series.length > 0)));
  const paused = working && started && (noPerson || Boolean(hud?.gated));
  const lost = tracking?.status === 'lost' && !occluded;
  // Rep tiles under the camera on md+ (see the camera column below).
  const repStrip = sessionActive && Boolean(mode) && repBasedModes.has(mode);
  const repsDone = hudReps.length;

  useEffect(() => {
    const a = announceRef.current;
    if (!working) { a.reps = repsDone; return undefined; }
    if (repsDone <= a.reps) { a.reps = repsDone; return undefined; }
    a.reps = repsDone;
    // Read the rep once its score has settled.
    const id = setTimeout(() => {
      const list = hudRef.current?.reps;
      const rep = Array.isArray(list) && list.length ? list[list.length - 1] : null;
      const n = rep?.index ?? repsDone;
      const score = typeof rep?.score === 'number' && Number.isFinite(rep.score) ? Math.round(rep.score) : null;
      announce(score == null ? `Rep ${n} done.` : `Rep ${n} done, ${score} out of 100.`);
    }, REP_ANNOUNCE_DELAY_MS);
    return () => clearTimeout(id);
  }, [repsDone, working, hudRef, announce]);

  useEffect(() => {
    const a = announceRef.current;
    if (!paused) {
      // Only "tracking again" for the same exercise; ending the set or
      // switching exercise clears the pause silently.
      if (a.paused) { if (a.pausedMode === mode && working) announce('Tracking again.'); a.paused = false; }
      return undefined;
    }
    if (a.paused) return undefined;
    const id = setTimeout(() => {
      a.paused = true;
      a.pausedMode = mode;
      announce(lost ? 'I lost you. Step back into view.'
        : occluded ? 'Paused while someone is in front of you.'
        : 'Paused. Step back so I can see you.');
    }, PAUSE_ANNOUNCE_MS);
    return () => clearTimeout(id);
  }, [paused, lost, occluded, mode, working, announce]);

  return (
    <div className="min-h-screen md:h-screen md:overflow-hidden bg-canvas text-ink font-sans flex flex-col md:flex-row">
      {/* The one screen-reader live region: rep done, paused, tracking again. */}
      <p className="sr-only" aria-live="polite" aria-atomic="true">{announcement}</p>

      {/* Reconnect / connecting overlay */}
      {wsStatus !== 'open' && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-canvas/90 backdrop-blur-sm">
          <div className="bg-surface border border-line rounded-3xl px-8 py-6 flex flex-col items-center gap-3 shadow-xl">
            <div className="h-8 w-8 rounded-full border-[3px] border-primary border-t-transparent animate-spin" />
            <p className="text-ink font-medium">
              {wsStatus === 'reconnecting' ? 'Reconnecting to the AI engine\u2026' : 'Connecting to the AI engine\u2026'}
            </p>
            <p className="text-sm text-muted">Make sure server.py is running.</p>
          </div>
        </div>
      )}

      {/* Workout summary screen */}
      {showSummary && (
        <SummaryScreen
          repCounts={repCounts}
          plankHoldSeconds={plankHoldSeconds}
          elapsedSeconds={elapsedSeconds}
          exercises={exercises}
          repBasedModes={repBasedModes}
          onDismiss={dismissSummary}
          onBackToDashboard={onExit}
          onGenerateReport={generateReport}
          reportStatus={reportStatus}
          reportError={reportError}
        />
      )}

      {/* Mobile top bar */}
      <div className="flex md:hidden items-center justify-between px-4 py-2.5 bg-surface/95 backdrop-blur border-b border-line fixed top-0 inset-x-0 z-30">
        <div className="flex items-center gap-2">
          {!sessionActive && (
            <button
              onClick={onExit}
              aria-label="Back to dashboard"
              className="w-9 h-9 rounded-full bg-tint border border-line flex items-center justify-center text-sm"
            >
              ←
            </button>
          )}
          <span className="text-sm font-semibold tracking-tight">
            {sessionActive && mode ? displayName : 'Workout'}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={sessionActive ? endWorkout : startWorkout}
            className={`px-4 py-2 rounded-full text-xs font-semibold transition-colors tabular-nums ${sessionActive ? 'bg-bad text-white' : 'bg-sun text-ink'}`}
          >
            {sessionActive ? `End · ${formatDuration(elapsedSeconds)}` : 'Start workout'}
          </button>
          <button
            onClick={() => setIsVoiceEnabled(v => !v)}
            aria-label={isVoiceEnabled ? 'Turn voice coaching off' : 'Turn voice coaching on'}
            className="w-9 h-9 rounded-full bg-tint border border-line flex items-center justify-center text-sm"
          >
            {isVoiceEnabled ? '🔊' : '🔇'}
          </button>
        </div>
      </div>

      {/* Sidebar (desktop) */}
      <aside
        id="workout-sidebar"
        aria-label="Workout controls"
        className={`hidden md:flex md:flex-col shrink-0 bg-surface border-r border-line z-10 ${railOnly ? 'md:w-20' : 'md:w-80'}`}
      >
        {railOnly ? (
          <div className="flex flex-col items-center gap-5 py-6">
            <button
              type="button"
              ref={railBtnRef}
              onClick={() => { sidebarFocusRef.current = 'hide'; setSidebarOpen(true); }}
              aria-expanded={false}
              aria-controls="workout-sidebar"
              className="flex flex-col items-center gap-1 text-[11px] font-medium text-muted hover:text-ink"
            >
              <span aria-hidden="true" className="w-11 h-11 rounded-full bg-tint border border-line hover:bg-primary-soft flex items-center justify-center text-ink transition-colors">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M4 6h16M4 12h16M4 18h16" /></svg>
              </span>
              Exercises
            </button>
            <button
              type="button"
              onClick={endWorkout}
              title="End workout"
              className="w-14 py-2 rounded-2xl bg-bad hover:bg-bad/90 text-white text-xs font-semibold flex flex-col items-center transition-colors"
            >
              End
              <span className="tabular-nums font-normal">{formatDuration(elapsedSeconds)}</span>
            </button>
            <button
              type="button"
              onClick={() => setIsVoiceEnabled(v => !v)}
              role="switch"
              aria-checked={isVoiceEnabled}
              aria-label="Voice coaching"
              className="flex flex-col items-center gap-1 text-[11px] font-medium text-muted hover:text-ink"
            >
              <span aria-hidden="true" className="w-11 h-11 rounded-full bg-tint border border-line hover:bg-primary-soft flex items-center justify-center text-sm transition-colors">
                {isVoiceEnabled ? '🔊' : '🔇'}
              </span>
              {isVoiceEnabled ? 'Voice on' : 'Voice off'}
            </button>
          </div>
        ) : (<>
        <div className="p-6 border-b border-line">
          <div className="flex items-center gap-3">
            {!sessionActive && (
              <button
                onClick={onExit}
                aria-label="Back to dashboard"
                className="w-9 h-9 shrink-0 rounded-full bg-tint border border-line hover:bg-primary-soft flex items-center justify-center text-sm transition-colors"
              >
                ←
              </button>
            )}
            <h1 className="text-xl font-semibold tracking-tight">
              {sessionActive ? 'Workout in progress' : 'Ready to train?'}
            </h1>
            {working && (
              <button
                type="button"
                ref={hideBtnRef}
                onClick={() => { sidebarFocusRef.current = 'rail'; setSidebarOpen(false); }}
                aria-expanded={true}
                aria-controls="workout-sidebar"
                aria-label="Hide the exercise list"
                title="Hide the exercise list"
                className="ml-auto w-9 h-9 shrink-0 rounded-full bg-tint border border-line hover:bg-primary-soft flex items-center justify-center text-ink transition-colors"
              >
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M15 6l-6 6 6 6" /></svg>
              </button>
            )}
          </div>

          <button
            onClick={sessionActive ? endWorkout : startWorkout}
            className={`mt-5 w-full py-3 rounded-full font-semibold transition-colors ${
              sessionActive ? 'bg-bad hover:bg-bad/90 text-white' : 'bg-sun hover:bg-sun-deep text-ink'
            }`}
          >
            {sessionActive
              ? <>End workout <span className="tabular-nums font-normal ml-1">{formatDuration(elapsedSeconds)}</span></>
              : 'Start workout'}
          </button>
        </div>

        <div className="flex-1 p-6 overflow-y-auto">
          <h2 className="text-base font-semibold text-ink mb-1">Choose an exercise</h2>
          <p className="text-sm text-muted mb-4">
            {sessionActive ? 'Tap ▶ to watch how it should look.' : 'Start a workout first. You can watch the videos any time.'}
          </p>
          <div className="space-y-2">
            {exercises.map(ex => (
              <div key={ex.id} className="flex items-center gap-2">
                <button
                  onClick={() => { setMode(ex.id); setSidebarOpen(false); }}
                  disabled={!sessionActive}
                  aria-pressed={mode === ex.id}
                  className={`flex-1 min-w-0 text-left px-4 py-2.5 rounded-2xl transition-colors border disabled:opacity-50 disabled:cursor-not-allowed ${
                    mode === ex.id
                      ? 'bg-primary border-primary text-white font-medium'
                      : 'bg-surface border-line hover:enabled:bg-primary-soft hover:enabled:border-primary/30 text-ink'
                  }`}
                >
                  {ex.name}
                </button>
                {/* Always clickable - you can watch the correct form before starting. */}
                {formGuide[ex.id]?.video && (
                  <a
                    href={formGuide[ex.id].video}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={`Watch correct ${ex.name} form on MuscleWiki`}
                    aria-label={`Watch correct ${ex.name} form`}
                    className="shrink-0 w-10 h-10 rounded-full bg-sun/40 hover:bg-sun text-ink flex items-center justify-center transition-colors"
                  >
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z" /></svg>
                  </a>
                )}
              </div>
            ))}
          </div>

          {/* Quick reminder of good form for the exercise being tracked */}
          {mode && formGuide[mode] && (
            <div className="mt-6 bg-primary-soft rounded-2xl p-4 space-y-2">
              <h3 className="text-base font-semibold text-ink">How to do {currentName.toLowerCase()}</h3>
              <ol className="space-y-1.5">
                {formGuide[mode].execution.map((step, i) => (
                  <li key={i} className="flex gap-2 text-sm text-ink leading-snug">
                    <span className="shrink-0 w-5 h-5 rounded-full bg-surface text-primary text-[11px] font-semibold flex items-center justify-center">{i + 1}</span>
                    <span>{step}</span>
                  </li>
                ))}
              </ol>
              {formGuide[mode].video && (
                <a
                  href={formGuide[mode].video}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-block text-sm font-semibold text-primary underline underline-offset-4 hover:text-primary-deep pt-1"
                >
                  Watch the video on MuscleWiki {'↗'}
                </a>
              )}
            </div>
          )}

          <div className="mt-8 pt-6 border-t border-line">
            <div className="flex items-center justify-between">
              <div>
                <span className="text-sm font-medium text-ink">Voice coaching</span>
                <p className="text-xs text-muted">Speaks up only when your form needs it</p>
              </div>
              <button
                onClick={() => setIsVoiceEnabled(!isVoiceEnabled)}
                role="switch"
                aria-checked={isVoiceEnabled}
                aria-label="Voice coaching"
                className={`w-12 h-7 rounded-full transition-colors ${isVoiceEnabled ? 'bg-primary' : 'bg-line-strong'} relative shrink-0`}
              >
                <div className={`absolute top-1 w-5 h-5 rounded-full bg-white shadow transition-transform ${isVoiceEnabled ? 'left-6' : 'left-1'}`} />
              </button>
            </div>
          </div>
        </div>
        </>)}
      </aside>

      {/* Main: camera card + coaching HUD (right column on md+, stacked below on mobile) */}
      <main className="flex-1 min-w-0 flex flex-col md:flex-row gap-4 md:gap-6 pt-14 pb-20 md:p-6 min-h-screen md:min-h-0">
        {/* Camera column. The card hugs the video's shape (--ar = videoWidth /
            videoHeight, portrait on an upright phone), capped by the screen
            height, and the coaching line sits right under it, so it never
            covers the body. On md+ the line takes the card's width and its text
            grows with it (@container) to stay readable from 2-3 m. On md+ the
            rep tiles sit under the line (RepStrip, large), in the room a
            landscape card leaves below it; the card's height cap leaves them
            room (19.5rem = padding + coaching line + tiles) for upright streams. */}
        <div className="flex flex-col md:flex-1 md:min-w-0">
          <div
            style={{ '--ar': aspect }}
            className={`@container flex flex-col gap-3 w-full md:mx-auto ${repStrip
              ? 'md:w-[min(100%,calc((100svh_-_19.5rem)*var(--ar)))]'
              : 'md:w-[min(100%,calc((100svh_-_13rem)*var(--ar)))]'}`}
          >
            <CameraStage
              videoRef={videoRef}
              canvasRef={canvasRef}
              status={camera.status}
              message={camera.message}
              onRetry={() => setCameraRetry(n => n + 1)}
              aspect={aspect}
              counter={counter}
              prompt={prompt}
              tracking={working && !occluded ? tracking : null}
              topRight={occluded && camera.status === 'ready' ? <OccludedChip /> : null}
              guide={Boolean(misframed)}
              className={`shrink-0 mx-auto w-[min(100%,calc(62svh*var(--ar)))] md:w-full ${aspect < 0.95 ? 'rounded-3xl' : ''}`}
            />
            {showBanner && (
              <CoachBanner text={banner.text} tone={banner.tone} size="lg" className="mx-4 md:mx-0" />
            )}
            {repStrip && <RepStrip hud={hud} repCount={reps} away={working && noPerson} className="hidden md:block" />}
          </div>
        </div>
        {sessionActive && mode && (
          <HudPanel
            hud={misframed && hud ? { ...hud, gated: true, viewHint: framing.message } : hud}
            repCount={reps}
            mode={mode}
            name={currentName}
            away={working && noPerson}
            showBanner={false}
            tilesOnDesktop={!repStrip}
            className="px-4 md:px-0 md:w-[380px] md:shrink-0 md:overflow-y-auto md:pb-2"
          />
        )}
      </main>

      {/* Mobile bottom bar: exercise picker */}
      <div className="flex md:hidden fixed bottom-0 inset-x-0 z-30 bg-surface/95 backdrop-blur border-t border-line overflow-x-auto whitespace-nowrap px-3 py-2.5 gap-2">
        {!sessionActive && (
          <span className="inline-flex items-center px-2 text-xs text-muted shrink-0">Start a workout first</span>
        )}
        {exercises.map(ex => (
          <button
            key={ex.id}
            onClick={() => setMode(ex.id)}
            disabled={!sessionActive}
            className={`inline-block px-4 py-2 rounded-full text-xs font-semibold border disabled:opacity-50 disabled:cursor-not-allowed shrink-0 ${
              mode === ex.id ? 'bg-primary border-primary text-white' : 'bg-surface border-line text-ink'
            }`}
          >
            {ex.name}
          </button>
        ))}
      </div>
    </div>
  );
}

export default WorkoutView;
