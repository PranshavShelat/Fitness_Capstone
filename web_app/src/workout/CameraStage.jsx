import React, { useEffect, useRef, useState } from 'react';
import CoachBanner from './components/CoachBanner';
import { TONES } from './components/tones';

// The camera card of the workout screen: mirrored video + overlay canvas in the
// dark rounded frame, the rep counter (top left), the "tracking you" chip (top
// right), the coaching line (bottom centre) and a loading / camera-error state.
// Same look as the original <main> block of WorkoutView.
//
// The card is a size container (@container): the counter and the overlay
// banner grow with the card, not the window, so they are readable from 2-3 m on
// a laptop and still fit a narrow card.
//
// Props:
//   videoRef, canvasRef  refs for the <video> and the overlay <canvas>. Both are
//                        mirrored for display only (selfie view); the raw frame is
//                        what pose tracking reads, so left/right stay correct.
//   status     'loading' | 'ready' | 'error' (camera + pose model)
//   message    text for the loading / error state
//   onRetry    optional; shows a "Try again" button in the error state
//   aspect     optional width / height of the camera stream (video.videoWidth /
//              videoHeight; a phone held upright sends a portrait stream). Sets the
//              card's aspect-ratio and the CSS variable --ar, so the caller's
//              className can size the card to hug the video, e.g.
//              w-[min(100%,calc(62svh*var(--ar)))]. Without it the card fills its parent.
//   counter    { label, value, unit, line? } -> big number card, e.g. {label:'Bicep curl', value:4, unit:'reps'}
//                line: optional { text, tone } second line, e.g. { text:'Rep 5 · 86', tone:'good' }
//              { label, text }        -> text card, e.g. "Hold the position"
//              null                   -> the `prompt` card instead
//   prompt     { title, text } shown when there is no counter (before an exercise is picked)
//   banner     { text, tone: 'good'|'warn'|'bad'|'neutral' } or null; hidden unless status is 'ready'
//   bannerClassName  extra classes for the overlay banner's row (e.g. 'hidden md:flex'
//              when the caller shows the line under the video on phones instead)
//   tracking   optional { status: 'locked' | 'other-person' | 'lost' | 'searching' }:
//              who pose tracking is following; shows a chip top right. null shows nothing.
//   topRight   optional node for the top-right corner (replaces the tracking chip)
//   guide      true = show the dashed framing guide (the body is not all in view)
//   children   extra absolutely-positioned overlays, drawn above the canvas
//   className  sizing of the card (default fills its flex parent)
export default function CameraStage({
  videoRef,
  canvasRef,
  status = 'ready',
  message = '',
  onRetry,
  aspect = null,
  counter = null,
  prompt = null,
  banner = null,
  bannerClassName = 'flex',
  tracking = null,
  topRight = null,
  guide = false,
  children,
  className = 'flex-1',
}) {
  const ar = typeof aspect === 'number' && aspect > 0 ? aspect : null;
  const style = ar ? { aspectRatio: ar, '--ar': ar } : undefined;
  const corner = topRight ?? (status === 'ready' && tracking ? <TrackingChip status={tracking.status} /> : null);
  return (
    <div className={`@container relative bg-[#2A2745] md:rounded-[28px] overflow-hidden ${className}`} style={style}>
      <video
        ref={videoRef}
        className="absolute inset-0 w-full h-full object-contain -scale-x-100"
        playsInline
        muted
      />
      <canvas
        ref={canvasRef}
        className="absolute inset-0 w-full h-full object-contain -scale-x-100"
      />

      {children}

      {/* Framing guide: where the body should fit, shown while the joints the exercise
          needs are out of the picture (see framing.js), then faded out. */}
      <div
        aria-hidden="true"
        className={`absolute inset-x-[12%] inset-y-[7%] rounded-[28px] border-[3px] border-dashed border-white/85 shadow-[0_0_0_1px_rgba(30,27,58,0.25)] pointer-events-none motion-safe:transition-opacity duration-500 ${status === 'ready' && guide ? 'opacity-100' : 'opacity-0'}`}
      />

      <div className="absolute inset-0 p-3 @sm:p-4 @xl:p-6 pointer-events-none flex flex-col justify-between">
        {/* data-hud-keepout: drawPose keeps the reference-line label off these cards */}
        <div data-hud-keepout="" className="flex justify-between items-start gap-3">
          {counter ? <CounterCard counter={counter} /> : prompt ? <PromptCard prompt={prompt} /> : <span />}
          {corner}
        </div>

        {banner && status === 'ready' && (
          <div className={`justify-center mb-2 @xl:mb-3 ${bannerClassName}`}>
            <CoachBanner text={banner.text} tone={banner.tone} variant="overlay" live={false} />
          </div>
        )}
      </div>

      {status !== 'ready' && <StageStatus status={status} message={message} onRetry={onRetry} />}
    </div>
  );
}

// Brief scale bump when the count goes up (motion-safe only).
function useBump(value, ms = 220) {
  const [bump, setBump] = useState(false);
  const prev = useRef(value);
  useEffect(() => {
    if (prev.current === value) return undefined;
    const up = typeof value === 'number' && typeof prev.current === 'number' && value > prev.current;
    prev.current = value;
    if (!up) return undefined;
    setBump(true);
    const id = setTimeout(() => setBump(false), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return bump;
}

function CounterCard({ counter }) {
  const hasValue = typeof counter.value === 'number';
  const bump = useBump(hasValue ? counter.value : null);
  const line = counter.line && counter.line.text ? counter.line : null;
  const lineCls = line ? (TONES[line.tone]?.text || 'text-muted') : '';
  return (
    <div className="bg-surface rounded-2xl @md:rounded-3xl px-4 py-3 @md:px-5 @md:py-4 min-w-[110px] @md:min-w-[150px] shadow-lg">
      <p className="text-xs @md:text-sm @xl:text-base font-medium text-muted">{counter.label}</p>
      {hasValue ? (
        <p className="mt-0.5">
          <span
            data-rep-count=""
            className={`inline-block origin-bottom-left text-4xl @md:text-6xl @xl:text-7xl font-semibold tabular-nums leading-none text-primary motion-safe:transition-transform motion-safe:duration-200 ease-out ${bump ? 'scale-110' : 'scale-100'}`}
          >
            {counter.value}
          </span>
          {counter.unit && <span className="text-base @xl:text-lg text-muted ml-1.5">{counter.unit}</span>}
        </p>
      ) : (
        <p className="text-base font-medium text-ink mt-1">{counter.text}</p>
      )}
      {line && (
        <p className={`mt-1 @xl:mt-1.5 text-sm @xl:text-base font-semibold tabular-nums whitespace-nowrap ${lineCls}`}>{line.text}</p>
      )}
    </div>
  );
}

// Who pose tracking is following. Violet = following you; amber = someone else
// is in the frame (the lock stays on you); outlined = nobody followed right now.
// Colour is never the only signal: every state has its own words.
const TRACKING = {
  locked: { cls: 'bg-surface/90 text-ink', dot: 'bg-primary', full: 'Tracking you', short: 'Tracking you' },
  'other-person': { cls: 'bg-warn-soft text-ink', dot: 'bg-warn', full: 'Someone\u2019s behind you \u00b7 staying on you', short: 'Staying on you' },
  lost: { cls: 'bg-surface/90 text-ink', dot: 'bg-transparent ring-2 ring-inset ring-muted', full: 'I lost you \u00b7 step back into view', short: 'I lost you' },
  searching: { cls: 'bg-surface/90 text-ink', dot: 'bg-transparent ring-2 ring-inset ring-muted', full: 'Looking for you', short: 'Looking for you' },
};

function TrackingChip({ status }) {
  const s = TRACKING[status];
  if (!s) return null;
  return (
    <p
      className={`inline-flex shrink-0 items-center gap-2 rounded-full px-3 py-1.5 @xl:px-4 @xl:py-2 text-xs @xl:text-sm font-semibold shadow-lg transition-colors duration-300 ${s.cls}`}
    >
      <span aria-hidden="true" className={`h-2 w-2 @xl:h-2.5 @xl:w-2.5 shrink-0 rounded-full ${s.dot}`} />
      <span className="hidden @md:inline">{s.full}</span>
      <span className="@md:hidden">{s.short}</span>
    </p>
  );
}

function PromptCard({ prompt }) {
  return (
    <div className="bg-surface/95 rounded-3xl px-5 py-4 max-w-xs shadow-lg">
      <p className="text-base font-semibold text-ink">{prompt.title}</p>
      {prompt.text && <p className="text-sm text-muted mt-0.5">{prompt.text}</p>}
    </div>
  );
}

function StageStatus({ status, message, onRetry }) {
  const error = status === 'error';
  return (
    <div className="absolute inset-0 z-20 flex items-center justify-center p-6 bg-[#2A2745]/60">
      <div
        role={error ? 'alert' : 'status'}
        className="bg-surface border border-line rounded-3xl px-8 py-6 max-w-sm flex flex-col items-center gap-3 text-center shadow-xl"
      >
        {error ? (
          <span aria-hidden="true" className="w-10 h-10 rounded-full bg-bad text-white text-lg font-bold flex items-center justify-center">!</span>
        ) : (
          <div aria-hidden="true" className="h-8 w-8 rounded-full border-[3px] border-primary border-t-transparent animate-spin" />
        )}
        <p className="text-ink font-medium">
          {error ? 'The camera could not start' : 'Starting the camera\u2026'}
        </p>
        <p className="text-sm text-muted text-balance">
          {message || (error ? 'Allow camera access in your browser, then try again.' : 'Loading the pose model. This takes a few seconds the first time.')}
        </p>
        {error && onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="mt-1 px-5 py-2.5 rounded-full bg-sun hover:bg-sun-deep text-ink font-semibold transition-colors"
          >
            Try again
          </button>
        )}
      </div>
    </div>
  );
}
