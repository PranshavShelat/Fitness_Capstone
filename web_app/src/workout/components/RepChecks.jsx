import React from 'react';
import StatusMark from './StatusMark';
import { statusTone } from './tones';

// What a trainer checks on the rep: status square, check, value. Rows that are
// not scored yet are muted (outlined square, muted label, "waiting"), then
// darken and fill in (with the measured value) as the rep goes, so the list
// visibly fills in. Muted text stays at full opacity so it keeps 4.5:1. A check
// that can't be judged from this view (na) says why instead. The injury row's
// full cue (e.g. "Uneven press, balance arms") sits in its tooltip; the
// coaching line already says it out loud.
// Props: checks [{id, label, status, valueText, na, cue}]
export default function RepChecks({ checks }) {
  const list = (Array.isArray(checks) ? checks : []).filter(Boolean);
  if (!list.length) return null;
  return (
    <ul className="space-y-1">
      {list.map((c, i) => {
        const waiting = !c.status || c.status === 'waiting';
        const t = statusTone(c.status);
        const value = waiting ? (c.na && c.valueText ? c.valueText : 'waiting') : c.valueText || t.word;
        return (
          <li key={c.id ?? i} className="flex items-center gap-2.5" title={c.cue || undefined}>
            <StatusMark status={c.status} size="sm" />
            <span className={`flex-1 min-w-0 truncate text-sm transition-colors duration-300 ${waiting ? 'text-muted' : 'text-ink'}`}>
              {c.label}
            </span>
            <span
              className={`shrink-0 text-right text-sm tabular-nums transition-colors duration-300 ${waiting ? 'text-muted' : `font-semibold ${t.text}`}`}
            >
              {value}
            </span>
          </li>
        );
      })}
    </ul>
  );
}
