import React from 'react';
import { toneOf } from './tones';

// The coaching line, coloured by how the form looks. Same visual language as
// the app's existing feedback pill (soft tone background, solid icon disc,
// small tone label above the message) so it reads as part of the app.
//
// Props:
//   text     the coaching line (already sentence case)
//   tone     'good' | 'warn' | 'bad' | 'neutral'
//   variant  'panel'   - full-width card (HUD column, or under the video on phones) (default)
//            'overlay' - floating pill over the camera (adds a strong shadow,
//                        neutral tone sits on white so it reads on dark video).
//                        Its text scales with the camera card (container queries
//                        on CameraStage), so it stays readable from 2-3 m on a
//                        laptop without swamping a narrow card.
//   size     'md' (default) | 'lg' - the line under the video: text grows with
//            the nearest @container (the camera column), up to text-3xl when it
//            is >= 36rem wide, so it reads from 2-3 m on a laptop
//   live     announce changes to screen readers (default false: the line
//            changes many times a rep and the voice coach already speaks the
//            cues; WorkoutView owns the one polite live region)
//   className extra classes for positioning
export default function CoachBanner({ text, tone = 'neutral', variant = 'panel', size = 'md', live = false, className = '' }) {
  const t = toneOf(tone);
  const message = text || 'Get in position, then start your first rep';
  const overlay = variant === 'overlay';
  const bg = tone === 'neutral' && overlay ? 'bg-surface' : t.soft;
  const urgent = tone === 'bad';
  const lg = !overlay && size === 'lg';

  return (
    <div
      role={live ? 'status' : undefined}
      aria-live={live ? 'polite' : undefined}
      className={`flex items-center gap-3 transition-colors duration-300 ${bg} ${
        overlay
          ? 'max-w-[min(92%,44rem)] rounded-full pl-2 pr-4 py-2 @md:pl-3 @md:pr-6 @md:py-3 @xl:gap-4 @xl:pr-7 shadow-xl'
          : `rounded-2xl px-4 py-3 ring-1 ${urgent ? 'ring-2' : ''} ${t.ring} ${lg ? '@md:px-5 @md:py-4 @xl:gap-4' : ''}`
      } ${className}`}
    >
      <span
        aria-hidden="true"
        className={`shrink-0 rounded-full flex items-center justify-center text-white font-bold ${t.solid} ${
          overlay ? 'w-8 h-8 text-base @md:w-10 @md:h-10 @md:text-lg @xl:w-12 @xl:h-12 @xl:text-xl'
            : lg ? 'w-9 h-9 text-base @md:w-11 @md:h-11 @md:text-lg @xl:w-12 @xl:h-12 @xl:text-xl' : 'w-9 h-9 text-base'
        }`}
      >
        {t.icon}
      </span>
      <span className="min-w-0">
        <span className={`block text-xs font-semibold ${overlay || lg ? '@xl:text-sm' : ''} ${t.text}`}>{t.label}</span>
        <span
          className={`block text-balance font-semibold tracking-tight text-ink leading-snug ${
            overlay ? 'text-base @md:text-2xl @xl:text-3xl @xl:leading-tight'
              : lg ? 'text-lg @md:text-2xl @xl:text-3xl @xl:leading-tight' : 'text-lg'
          }`}
        >
          {message}
        </span>
      </span>
    </div>
  );
}
