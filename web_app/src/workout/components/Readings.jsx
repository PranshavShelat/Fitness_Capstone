import React from 'react';
import { fmtValue, toneOf } from './tones';

// Numbered live readings. The badge has the same number and the same colour
// as the marker drawn at the joint on the camera overlay (green / amber / red
// by status, violet when neutral), so you can glance from the list to your
// body. A reading with no joint (e.g. left vs right) has no marker, so it gets
// a small dot instead of a number. A reading with no value in this view (e.g.
// knee width from the side) is muted and says why (`note`, e.g. "front view
// only") instead of a lone dash. Muted rows use the muted text colour at full
// opacity, so they keep 4.5:1.
// Props: readings [{n, label, value, unit, tone, note, joint}], dimmed
export default function Readings({ readings, dimmed = false }) {
  const list = (Array.isArray(readings) ? readings : []).filter(Boolean);
  if (!list.length) return null;
  return (
    <ul className="space-y-1">
      {list.map((r, i) => {
        const missing = !dimmed && (r.value == null || r.value === '');
        const quiet = missing || dimmed;
        const tone = !quiet && r.tone && r.tone !== 'neutral' ? toneOf(r.tone) : null;
        const numbered = r.n != null && r.joint !== null;
        const badge = quiet
          ? 'bg-tint text-muted ring-1 ring-line-strong'
          : tone ? `${tone.solid} text-white` : 'bg-primary text-white';
        return (
          <li key={r.label ?? i} className="flex items-center gap-2.5">
            {numbered ? (
              <span
                aria-hidden="true"
                className={`shrink-0 w-5 h-5 rounded-full text-[11px] font-semibold tabular-nums flex items-center justify-center transition-colors duration-300 ${badge}`}
              >
                {r.n}
              </span>
            ) : (
              <span aria-hidden="true" className="shrink-0 w-5 h-5 flex items-center justify-center">
                <span
                  className={`w-2 h-2 rounded-full bg-current ${quiet ? 'text-line-strong' : tone ? tone.text : 'text-primary'}`}
                />
              </span>
            )}
            <span className={`flex-1 min-w-0 truncate text-sm ${quiet ? 'text-muted' : 'text-ink'}`}>{r.label}</span>
            {missing ? (
              <span className="shrink-0 text-right text-xs text-muted">{r.note || 'not seen'}</span>
            ) : (
              <span
                className={`shrink-0 min-w-[3.5rem] text-right text-base font-semibold leading-tight tabular-nums ${
                  dimmed ? 'text-muted' : tone ? tone.text : 'text-ink'
                }`}
              >
                {dimmed ? '\u2013' : fmtValue(r.value, r.unit)}
                {tone && <span className="sr-only"> ({tone.label.toLowerCase()})</span>}
              </span>
            )}
          </li>
        );
      })}
    </ul>
  );
}
