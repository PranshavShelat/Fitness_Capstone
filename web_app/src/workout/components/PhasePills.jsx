import React from 'react';

// Where you are in the rep: a row of pills with one violet highlight that
// slides to the active phase (the global prefers-reduced-motion rule in
// index.css turns the slide off). While dimmed (camera gated) the highlight is
// hidden (no fade: muted labels must keep 4.5:1 on tint).
// Props: phases [{id, label}], phaseId, dimmed
export default function PhasePills({ phases, phaseId, dimmed = false }) {
  const list = (Array.isArray(phases) ? phases : []).filter(p => p && p.id != null);
  if (!list.length) return null;
  const n = list.length;
  const i = dimmed ? -1 : list.findIndex(p => p.id === phaseId);
  return (
    <ol
      aria-label="Rep phase"
      className="relative flex gap-1 rounded-full bg-tint p-1"
    >
      {i >= 0 && (
        <span
          aria-hidden="true"
          className="absolute inset-y-1 rounded-full bg-primary shadow-sm transition-[left] duration-200 ease-out"
          style={{ width: `calc((100% - 8px - ${(n - 1) * 4}px) / ${n})`, left: `calc(4px + (100% - 8px + 4px) * ${i} / ${n})` }}
        />
      )}
      {list.map((p, k) => {
        const active = k === i;
        return (
          <li
            key={p.id}
            aria-current={active ? 'step' : undefined}
            title={p.label ?? p.id}
            className={`relative z-10 flex-1 min-w-0 truncate rounded-full px-1 py-1.5 text-center text-[11px] sm:px-1.5 sm:text-xs font-semibold transition-colors duration-200 ${
              active ? 'text-white' : 'text-muted'
            }`}
          >
            {p.label ?? p.id}
          </li>
        );
      })}
    </ol>
  );
}
