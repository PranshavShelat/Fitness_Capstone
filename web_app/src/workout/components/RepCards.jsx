import React from 'react';
import useCountUp from './useCountUp';
import { isNum, scoreTone, statusTone, toneOf } from './tones';

const SLOTS = 4;

// One tiny segment per check, coloured by how that check went.
function CheckBar({ checks, onTint = false }) {
  const list = Array.isArray(checks) ? checks : [];
  const empty = onTint ? 'bg-surface' : 'bg-line';
  if (!list.length) return <span className={`block h-1.5 md:h-2 rounded-full ${empty}`} />;
  return (
    <span className="flex gap-0.5" aria-hidden="true">
      {list.map((c, i) => (
        <span
          key={c?.id ?? i}
          className={`h-1.5 md:h-2 flex-1 rounded-full transition-colors duration-300 ${
            !c?.status || c.status === 'waiting' ? empty : statusTone(c.status).solid
          }`}
        />
      ))}
    </span>
  );
}

function summary(checks) {
  const list = Array.isArray(checks) ? checks : [];
  const passed = list.filter(c => c?.status === 'good').length;
  return list.length ? `${passed} of ${list.length} checks passed` : '';
}

const scoredCount = checks => (Array.isArray(checks) ? checks : [])
  .filter(c => c?.status && c.status !== 'waiting').length;

// The number on a tile. Rendered at the same spot for the current and the
// finished tile, so when a rep ends its live score counts to the final score
// instead of jumping (the tile keeps its key, see below).
function TileScore({ value, className }) {
  const shown = useCountUp(value, { ms: 250 });
  return <span className={className}>{shown}</span>;
}

// Rep tiles: the last finished reps, the rep in progress (highlighted), and
// empty future slots, always 4 wide so the row never jumps around. Older reps
// drop off the left (they are all on the chart; screen readers are told how
// many).
// Props: reps [{index, score, checks}], current {index, checks, liveScore}, dimmed,
// size 'md' (the HUD column) | 'lg' (the wide strip under the camera on desktop:
// same tiles, bigger numbers, readable from across the room)
// The current tile shows the live score of the rep in progress: ink until a
// check has been scored (so no green 100 before anything is judged), then the
// score's tone. Before tracking has a score it says "now"; while the camera is
// gated it says "paused" with no pulse.
// Every tile keeps the key rep-N whatever its state, so a tile is the same
// element as it goes future -> current -> done, and its ring and tint fade.
const SIZES = {
  md: { tile: 'px-2.5 py-1.5', label: 'text-xs', row: 'h-7', num: 'text-2xl', word: 'text-sm', gap: 'gap-2' },
  lg: { tile: 'px-4 py-2.5', label: 'text-sm', row: 'h-11', num: 'text-4xl', word: 'text-base', gap: 'gap-3' },
};

// unit: the tile word, 'Rep' (default) or 'Hold' (PLANK: each hold is a card).
export default function RepCards({ reps, current, dimmed = false, size = 'md', unit = 'Rep' }) {
  const z = SIZES[size] || SIZES.md;
  const finished = (Array.isArray(reps) ? reps : []).filter(Boolean);
  const curIndex = isNum(current?.index) ? current.index : finished.length + 1;
  const shown = finished.slice(-(SLOTS - 1));
  const earlier = finished.length - shown.length;

  const tiles = shown.map(r => ({ kind: 'done', rep: r }));
  tiles.push({ kind: 'current', rep: { index: curIndex, checks: current?.checks, liveScore: current?.liveScore } });
  while (tiles.length < SLOTS) {
    tiles.push({ kind: 'future', rep: { index: curIndex + (tiles.length - shown.length) } });
  }

  const base = `rounded-2xl border ${z.tile} transition-[background-color,border-color,box-shadow] duration-300 ease-out`;
  const label = earlier > 0
    ? `${unit} scores, ${earlier} earlier ${unit.toLowerCase()}${earlier === 1 ? '' : 's'} on the chart`
    : `${unit} scores`;

  return (
    <div>
      <ol aria-label={label} className={`grid grid-cols-4 ${z.gap}`}>
        {tiles.map(({ kind, rep }) => {
          const idx = isNum(rep.index) ? rep.index : '';
          const key = `rep-${idx}`;
          if (kind === 'future') {
            return (
              <li key={key} className={`${base} border-dashed border-line-strong`}>
                <span className={`block ${z.label} font-medium text-muted`}>{unit} {idx}</span>
                <span className={`flex ${z.row} items-center ${size === 'lg' ? 'text-3xl' : 'text-xl'} font-semibold text-line-strong`} aria-label="not started">&mdash;</span>
                <span className="block h-1.5 md:h-2 rounded-full bg-line/60" />
              </li>
            );
          }
          if (kind === 'current') {
            const live = !dimmed && isNum(rep.liveScore);
            const scored = scoredCount(rep.checks) > 0;
            const tone = scored ? toneOf(scoreTone(rep.liveScore)).text : 'text-ink';
            return (
              <li
                key={key}
                aria-current="step"
                className={`${base} border-transparent bg-primary-soft ring-2 ring-primary`}
              >
                <span className={`flex items-center gap-1.5 ${z.label} font-semibold text-primary`}>
                  {unit} {idx}
                  {live && <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-primary motion-safe:animate-pulse" />}
                </span>
                {live ? (
                  <span className={`flex ${z.row} items-center gap-1.5 ${z.num} font-semibold tabular-nums transition-colors duration-300 ${tone}`}>
                    <TileScore value={Math.round(rep.liveScore)} />
                    <span className="sr-only">{scored ? ' out of 100 so far' : ', starting'}</span>
                  </span>
                ) : dimmed ? (
                  <span className={`flex ${z.row} items-center ${z.word} font-medium text-muted`}>paused</span>
                ) : (
                  <span className={`flex ${z.row} items-center gap-1.5 ${z.word} font-semibold text-primary`}>
                    <span aria-hidden="true" className="h-2 w-2 rounded-full bg-primary motion-safe:animate-pulse" />
                    now
                  </span>
                )}
                <CheckBar checks={rep.checks} onTint />
              </li>
            );
          }
          const tone = scoreTone(rep.score);
          return (
            <li key={key} className={`${base} border-transparent bg-tint`} title={summary(rep.checks)}>
              <span className={`block ${z.label} font-medium text-muted`}>{unit} {idx}</span>
              <span
                className={`flex ${z.row} items-center gap-1.5 ${z.num} font-semibold tabular-nums transition-colors duration-300 ${tone ? toneOf(tone).text : 'text-ink'}`}
              >
                {isNum(rep.score) ? <TileScore value={Math.round(rep.score)} /> : '\u2013'}
                <span className="sr-only"> out of 100, {summary(rep.checks)}</span>
              </span>
              <CheckBar checks={rep.checks} />
            </li>
          );
        })}
      </ol>
    </div>
  );
}
