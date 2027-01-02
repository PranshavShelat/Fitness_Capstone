import React from 'react';
import { statusTone } from './tones';

// Small rounded square for a check: filled + icon when scored, outlined when
// still waiting. Carries a screen-reader word so it is not colour-only.
// A waiting square sits at 90 % and springs to full size (slight overshoot)
// when its check gets scored, so the list visibly fills in; the global
// prefers-reduced-motion rule in index.css turns the transition off.
export default function StatusMark({ status, size = 'md' }) {
  const t = statusTone(status);
  const waiting = !status || status === 'waiting';
  const dim = size === 'sm' ? 'w-4 h-4 text-[9px] rounded-[5px]' : 'w-5 h-5 text-[11px] rounded-md';
  return (
    <span
      className={`shrink-0 inline-flex items-center justify-center font-bold leading-none transition-[transform,background-color,border-color] duration-200 ease-[cubic-bezier(0.34,1.56,0.64,1)] ${dim} ${
        waiting ? 'scale-90 border-2 border-line-strong bg-surface' : `scale-100 border-2 border-transparent ${t.solid} text-white`
      }`}
    >
      <span aria-hidden="true">{waiting ? '' : t.icon}</span>
      <span className="sr-only">{t.word}</span>
    </span>
  );
}
