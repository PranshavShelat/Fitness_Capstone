import { useEffect, useRef, useState } from 'react';

const easeOutCubic = x => 1 - (1 - x) ** 3;

function reducedMotion() {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

// Animates a number from its previous value to the new one (rAF, easeOutCubic)
// and returns the value to show, rounded. Returns `value` straight away when the
// user prefers reduced motion, when there was no previous number, or when the
// value isn't a number (null / '–' stay as they are).
//
//   const shown = useCountUp(score, { ms: 250 });   // short, so it never visibly disagrees with the video counter
export default function useCountUp(value, { ms = 250 } = {}) {
  const num = typeof value === 'number' && Number.isFinite(value);
  const [shown, setShown] = useState(value);
  const fromRef = useRef(num ? value : null);
  const rafRef = useRef(0);

  useEffect(() => {
    cancelAnimationFrame(rafRef.current);
    const from = fromRef.current;
    if (!num || from == null || from === value || ms <= 0 || reducedMotion()) {
      fromRef.current = num ? value : null;
      setShown(value);
      return undefined;
    }
    const t0 = performance.now();
    const step = now => {
      const f = Math.min(1, (now - t0) / ms);
      const v = from + (value - from) * easeOutCubic(f);
      fromRef.current = v;
      setShown(f >= 1 ? value : v);
      if (f < 1) rafRef.current = requestAnimationFrame(step);
    };
    rafRef.current = requestAnimationFrame(step);
    return () => cancelAnimationFrame(rafRef.current);
  }, [value, num, ms]);

  if (!num || typeof shown !== 'number' || !Number.isFinite(shown)) return value;
  return Math.round(shown);
}
