import React, { useId, useLayoutEffect, useRef, useState } from 'react';
import { fmtNum, fmtValue, isNum } from './tones';

// Vertical layout (px): rep numbers, plot, speed strip, bottom readout row.
const TOP = 16;
const GAP = 3;
const STRIP = 10;
const BOTTOM = 15;
const PAD_X = { left: 6, right: 10 };
// "now" sits at this share of the width; the rest is room for the next-rep ghost.
const NOW_AT = 0.74;
// Same dead band the rep tracker uses to call the movement still (unit/s).
const DIR_DEADBAND = 30;
// Room the dashed-line chips take at the right edge (5.5rem) while the line is
// still filling the window: the next-rep ghost is clipped short of it.
const CHIP_GUTTER = 88;
// Smallest distance (px) between the two threshold chips' centres: a chip is ~16 px tall.
const CHIP_GAP = 19;

// Live line chart of the primary metric (plain SVG, no chart library).
//
// Props:
//   series        [{t, v}] - t in seconds, oldest first (last ~8 s)
//   repMarkers    [t]      - times reps were counted, inside the window
//   primary       { label, unit, value, rest, work, min, max, ready }
//                 (+ optional restLabel / workLabel for the dashed-line chips).
//                 ready === false hides the dashed lines ("learning your range").
//   motion        optional { velocity, dir } from the tracker (unit/s, + = toward
//                 the work end). Without it the speed is derived from `series`.
//   reps          optional hud.reps (only tempo is used, to size the first ghost)
//   repsDone      how many reps have been counted (numbers the rep bands)
//   currentIndex  the rep in progress (labels the band after the last marker)
//   windowS       seconds shown across the full width (default 8; the past
//                 takes NOW_AT of it, the next-rep preview the rest)
//   height        px, everything included (default 116)
//   dimmed        fade the line (e.g. camera gated)
//
// The axis is flipped when the "work" end of the movement is a smaller number
// than the "rest" end (curl, squat, press: the angle closes as you work), so
// every rep is drawn as a hump going UP. The dashed lines are labelled with
// their real values, so the flip never hides what the numbers mean.
//
// Next-rep ghost: the last finished rep's curve, drawn faintly from the
// playhead forward. Once the new rep leaves the start position the ghost pins
// to the moment it left, so the live line traces over last rep's shape.
//
// Speed strip: how fast the primary metric moves, in one hue: solid violet
// while moving toward the work end, light violet on the way back, empty while
// still. (Green / amber / red only ever mean form quality.)
export default function LiveChart({
  series,
  repMarkers,
  primary,
  motion,
  reps,
  repsDone,
  currentIndex,
  windowS = 8,
  height = 116,
  dimmed = false,
  bandWord = 'Rep', // the current band's label word: 'Hold' for PLANK
}) {
  const wrapRef = useRef(null);
  const readoutRef = useRef(null);
  const [readoutW, setReadoutW] = useState(150);
  const ghostRef = useRef({ key: null, ghost: null });
  const [width, setWidth] = useState(340);
  const uid = useId().replace(/:/g, '');
  const gradId = `g${uid}`;
  const clipId = `c${uid}`;

  useLayoutEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.round(entry.contentRect.width);
      if (w > 0) setWidth(w);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const p = primary || {};
  const unit = p.unit || '';
  const ready = p.ready !== false; // undefined (older tracker) = lines as before
  const pts = (Array.isArray(series) ? series : []).filter(d => d && isNum(d.t) && isNum(d.v));
  const tEnd = pts.length ? pts[pts.length - 1].t : 0;
  const pastS = windowS * NOW_AT;
  // Until the past part of the window is full the line grows from the left
  // edge (like a recording); after that it scrolls with "now" at NOW_AT.
  const tFirst = pts.length ? pts[0].t : 0;
  const tStart = tEnd - tFirst < pastS ? tFirst : tEnd - pastS;
  const visible = pts.filter(d => d.t >= tStart);

  // Value domain: configured min/max if given, else the data and thresholds.
  const candidates = visible.map(d => d.v);
  if (isNum(p.rest)) candidates.push(p.rest);
  if (isNum(p.work)) candidates.push(p.work);
  let lo = isNum(p.min) ? p.min : (candidates.length ? Math.min(...candidates) : 0);
  let hi = isNum(p.max) ? p.max : (candidates.length ? Math.max(...candidates) : 1);
  if (!isNum(p.min) || !isNum(p.max)) {
    const pad = (hi - lo) * 0.1 || 1;
    if (!isNum(p.min)) lo -= pad;
    if (!isNum(p.max)) hi += pad;
  }
  if (hi - lo < 1e-6) hi = lo + 1;
  const invert = isNum(p.work) && isNum(p.rest) && p.work < p.rest;
  // +1 = toward the work end of the movement (the hump rises).
  const toward = v => (invert ? -v : v);

  const innerW = Math.max(10, width - PAD_X.left - PAD_X.right);
  const plotH = Math.max(24, height - TOP - GAP - STRIP - BOTTOM);
  const plotTop = TOP;
  const bottom = plotTop + plotH;
  const stripTop = bottom + GAP;
  const right = PAD_X.left + innerW;
  const x = t => PAD_X.left + ((t - tStart) / windowS) * innerW;
  const y = v => {
    const c = Math.min(hi, Math.max(lo, v));
    const f = (c - lo) / (hi - lo);
    return plotTop + (invert ? f : 1 - f) * plotH;
  };

  const line = visible.map((d, i) => `${i ? 'L' : 'M'}${x(d.t).toFixed(1)} ${y(d.v).toFixed(1)}`).join(' ');
  const area = visible.length > 1
    ? `${line} L${x(visible[visible.length - 1].t).toFixed(1)} ${bottom} L${x(visible[0].t).toFixed(1)} ${bottom} Z`
    : '';

  // Rep bands: one per counted rep inside the window, plus the rep in progress.
  const allMarkers = (Array.isArray(repMarkers) ? repMarkers : [])
    .filter(t => isNum(t) && t <= tEnd)
    .sort((a, b) => a - b);
  const markers = allMarkers.filter(t => t >= tStart);
  const done = isNum(repsDone) ? repsDone : allMarkers.length;
  const bands = markers.map((t, i) => ({
    from: i ? markers[i - 1] : tStart,
    to: t,
    n: done - (markers.length - 1 - i),
    current: false,
  }));
  const lastMarker = allMarkers.length ? allMarkers[allMarkers.length - 1] : null;
  const curFrom = markers.length ? markers[markers.length - 1] : tStart;
  if (visible.length) {
    bands.push({ from: curFrom, to: tEnd, n: isNum(currentIndex) ? currentIndex : done + 1, current: true });
  }

  // ---- next-rep ghost ------------------------------------------------------
  // Cut once per counted rep, while that rep is still inside the series.
  if (lastMarker == null) {
    ghostRef.current = { key: null, ghost: null };
  } else if (ghostRef.current.key !== lastMarker) {
    const prev = allMarkers.length > 1 ? allMarkers[allMarkers.length - 2] : null;
    const lastRep = Array.isArray(reps) && reps.length ? reps[reps.length - 1] : null;
    ghostRef.current = { key: lastMarker, ghost: cutGhost(pts, prev, lastMarker, toward, lastRep) };
  }
  const ghost = ghostRef.current.ghost;
  let ghostPath = '';
  if (ghost && visible.length && !dimmed) {
    // Pin to the moment the new rep left the start position, else ride the playhead.
    let anchor = tEnd;
    let seenBase = false;
    let baseT = null;
    for (const d of pts) {
      if (d.t <= lastMarker) continue;
      if (toward(d.v) <= toward(ghost.th)) {
        seenBase = true;
        baseT = d.t;
      } else if (seenBase) {
        anchor = baseT;
        break;
      }
    }
    if (anchor + ghost.dur >= tEnd - 0.05) {
      ghostPath = ghost.pts
        .map((d, i) => `${i ? 'L' : 'M'}${x(anchor + d.dt).toFixed(1)} ${y(d.v).toFixed(1)}`)
        .join(' ');
    }
  }

  // ---- speed --------------------------------------------------------------
  // Same smoothing as the tracker: frame-to-frame rate, EMA 0.6 / 0.4, reset
  // after a gap. Signed toward the work end.
  const speeds = [];
  {
    let vel = 0;
    for (let i = 0; i < pts.length; i += 1) {
      if (i === 0) { speeds.push(0); continue; }
      const dt = pts[i].t - pts[i - 1].t;
      if (dt <= 0 || dt > 0.4) { vel = 0; speeds.push(0); continue; }
      vel = vel * 0.6 + ((pts[i].v - pts[i - 1].v) / dt) * 0.4;
      speeds.push(toward(vel));
    }
  }
  const deadband = Math.min(DIR_DEADBAND, (hi - lo) * 0.25);
  const dirOf = s => (s > deadband ? 1 : s < -deadband ? -1 : 0);
  const firstVis = pts.length - visible.length;
  const visSpeeds = speeds.slice(firstVis);
  const peak = Math.max(deadband * 3, ...visSpeeds.map(Math.abs));
  const stripRuns = [];
  {
    let run = null;
    for (let i = 1; i < visible.length; i += 1) {
      const s = visSpeeds[i];
      const dir = dirOf(s);
      if (!dir || (run && run.dir !== dir)) {
        if (run) stripRuns.push(run);
        run = null;
        if (!dir) continue;
      }
      if (!run) run = { dir, pts: [{ t: visible[i - 1].t, s: 0 }] };
      run.pts.push({ t: visible[i].t, s: Math.abs(s) });
    }
    if (run) stripRuns.push(run);
  }
  const sy = s => stripTop + STRIP - Math.max(2, Math.min(1, s / peak) * STRIP);
  const runPath = r => {
    const top = r.pts.map((d, i) => `${i ? 'L' : 'M'}${x(d.t).toFixed(1)} ${sy(d.s).toFixed(1)}`).join(' ');
    const a = r.pts[0];
    const b = r.pts[r.pts.length - 1];
    return {
      top,
      fill: `M${x(a.t).toFixed(1)} ${stripTop + STRIP} ${top.replace(/^M/, 'L')} L${x(b.t).toFixed(1)} ${stripTop + STRIP} Z`,
    };
  };

  // Readout: the tracker's motion if it sent one, else the derived speed.
  const hasMotion = motion && isNum(motion.velocity);
  const nowSpeed = hasMotion ? motion.velocity : (visSpeeds.length ? visSpeeds[visSpeeds.length - 1] : null);
  const nowDir = hasMotion && isNum(motion.dir) ? motion.dir : isNum(nowSpeed) ? dirOf(nowSpeed) : 0;
  const workWord = (p.workLabel || 'target').toLowerCase();
  const restWord = (p.restLabel || 'start').toLowerCase();
  const speedUnit = `${unit || ''}/s`;
  const speedText = isNum(nowSpeed) && nowDir !== 0 ? `${fmtNum(Math.abs(nowSpeed))}${speedUnit}` : null;
  const dirText = nowDir > 0 ? `\u25B2 to ${workWord}` : nowDir < 0 ? `\u25BC to ${restWord}` : 'Holding still';
  const dirCls = nowDir !== 0 ? 'text-primary' : 'text-muted';

  const last = visible[visible.length - 1];
  // Chips sit right while the line is still filling the left part; once it
  // scrolls they move left, over the oldest data, leaving the ghost clear.
  const chipsRight = tEnd - tFirst < pastS;
  const thresholds = ready ? [
    isNum(p.rest) && { key: 'rest', v: p.rest, name: p.restLabel || 'Start', cls: 'stroke-line-strong', chip: 'bg-surface text-muted ring-1 ring-line-strong' },
    isNum(p.work) && { key: 'work', v: p.work, name: p.workLabel || 'Target', cls: 'stroke-sun-deep', chip: 'bg-surface text-ink ring-1 ring-sun-deep' },
  ].filter(Boolean) : [];
  const learning = !ready && (isNum(p.rest) || isNum(p.work));
  // Chip centres: at their lines, but pushed apart (about a chip height) when the two
  // lines sit close, e.g. decline press depth 115° and arms up 137°.
  const chipTop = thresholds.map(th => y(th.v));
  if (chipTop.length === 2 && Math.abs(chipTop[0] - chipTop[1]) < CHIP_GAP) {
    const mid = (chipTop[0] + chipTop[1]) / 2;
    const up = chipTop[0] <= chipTop[1] ? 0 : 1;
    chipTop[up] = mid - CHIP_GAP / 2;
    chipTop[1 - up] = mid + CHIP_GAP / 2;
  }

  const label = p.label || 'Movement';
  const summary = last
    ? `${label} over the last ${Math.round(pastS)} seconds, now ${fmtValue(last.v, unit)}${speedText ? `, moving ${speedText} ${dirText.slice(2)}` : nowDir === 0 ? ', holding still' : ''}`
    : `${label} chart, waiting for movement`;
  const showMotion = Boolean(last) && !dimmed;

  // Width of the speed readout (bottom left), so "now" can stay clear of it.
  useLayoutEffect(() => {
    const el = readoutRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(([entry]) => {
      const w = Math.ceil(entry.contentRect.width);
      if (w > 0) setReadoutW(prev => (Math.abs(prev - w) > 2 ? w : prev));
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [showMotion]);

  return (
    <div ref={wrapRef} className="relative w-full select-none" style={{ height }}>
      <svg width={width} height={height} role="img" aria-label={summary} className="block overflow-visible">
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" style={{ stopColor: 'var(--color-primary)', stopOpacity: 0.28 }} />
            <stop offset="100%" style={{ stopColor: 'var(--color-primary)', stopOpacity: 0 }} />
          </linearGradient>
          <clipPath id={clipId}>
            <rect x={PAD_X.left} y={plotTop - 4} width={innerW} height={plotH + 8} />
          </clipPath>
          <clipPath id={`${clipId}g`}>
            <rect x={PAD_X.left} y={plotTop - 4} width={Math.max(0, innerW - (chipsRight && thresholds.length ? CHIP_GUTTER : 0))} height={plotH + 8} />
          </clipPath>
        </defs>

        {/* plot floor */}
        <rect x={PAD_X.left} y={plotTop} width={innerW} height={plotH} rx="10" className="fill-tint" />

        {/* rep bands: the rep in progress is softly highlighted */}
        {bands.map(b => {
          const x0 = Math.max(PAD_X.left, x(b.from));
          const x1 = Math.min(right, x(b.to));
          if (x1 - x0 < 2) return null;
          return (
            <g key={`band-${b.n}-${b.current}`}>
              {b.current && (
                <rect x={x0} y={plotTop} width={x1 - x0} height={plotH} rx="10" className="fill-primary-soft" />
              )}
              {x1 - x0 > (b.current ? 40 : 14) && (
                <text
                  x={(x0 + x1) / 2}
                  textAnchor="middle"
                  y={plotTop - 5}
                  className={`text-[11px] font-semibold tabular-nums ${b.current ? 'fill-primary' : 'fill-muted'}`}
                >
                  {b.current ? `${bandWord} ${b.n}` : b.n}
                </text>
              )}
            </g>
          );
        })}

        {/* rep separators */}
        {markers.map(t => (
          <line
            key={`m-${t}`}
            x1={x(t)} x2={x(t)} y1={plotTop - 2} y2={bottom}
            className="stroke-line-strong" strokeWidth="1.5"
          />
        ))}

        {/* threshold lines (only once the counter's range is known) */}
        {thresholds.map(th => (
          <line
            key={th.key}
            x1={PAD_X.left} x2={right} y1={y(th.v)} y2={y(th.v)}
            className={th.cls} strokeWidth="1.5" strokeDasharray="5 5"
          />
        ))}

        <g clipPath={`url(#${clipId})`}>
          {/* next-rep ghost: last rep's shape, behind the live line */}
          {ghostPath && (
            <path
              clipPath={`url(#${clipId}g)`}
              d={ghostPath}
              fill="none"
              strokeWidth="2"
              strokeLinejoin="round"
              strokeLinecap="round"
              strokeDasharray="1 4"
              className="stroke-muted/60"
            />
          )}

          {/* the movement */}
          {area && <path d={area} fill={`url(#${gradId})`} className={`transition-opacity duration-300 ${dimmed ? 'opacity-30' : ''}`} />}
          {visible.length > 1 && (
            <path
              d={line}
              fill="none"
              strokeWidth="2.5"
              strokeLinejoin="round"
              strokeLinecap="round"
              className={`stroke-primary transition-opacity duration-300 ${dimmed ? 'opacity-30' : ''}`}
            />
          )}
        </g>

        {/* speed strip */}
        <line x1={PAD_X.left} x2={right} y1={stripTop + STRIP + 0.5} y2={stripTop + STRIP + 0.5} className="stroke-line" strokeWidth="1" />
        {!dimmed && stripRuns.map(r => {
          const { top, fill } = runPath(r);
          return (
            <g key={`s-${r.pts[0].t}`}>
              <path d={fill} className={r.dir > 0 ? 'fill-primary/70' : 'fill-primary/20'} />
              <path d={top} fill="none" strokeWidth="1.25" strokeLinejoin="round" className={r.dir > 0 ? 'stroke-primary' : 'stroke-primary/45'} />
            </g>
          );
        })}

        {/* playhead (through the strip, so speed lines up with the curve) */}
        {last && !dimmed && (
          <g>
            <line x1={x(last.t)} x2={x(last.t)} y1={plotTop} y2={stripTop + STRIP} className="stroke-primary/30" strokeWidth="1" />
            <circle cx={x(last.t)} cy={y(last.v)} r="7" className="fill-primary/15" />
            <circle cx={x(last.t)} cy={y(last.v)} r="4.5" strokeWidth="2.5" className="fill-surface stroke-primary" />
          </g>
        )}

        {/* "now" under the playhead, unless it would sit on the speed readout (bottom left) */}
        {last && !(showMotion && x(last.t) - 14 < 6 + readoutW + 8) && (
          <text
            x={Math.min(right, Math.max(PAD_X.left + 12, x(last.t)))}
            y={height - 3}
            textAnchor={x(last.t) > right - 12 ? 'end' : 'middle'}
            className="fill-muted text-[11px]"
          >
            now
          </text>
        )}
      </svg>

      {/* speed readout, bottom left under the strip */}
      {showMotion && (
        <p
          ref={readoutRef}
          className="pointer-events-none absolute left-1.5 flex items-baseline gap-1.5 text-[11px] leading-none tabular-nums"
          style={{ top: height - BOTTOM + 3 }}
        >
          {nowDir !== 0 && <span className="text-muted">Speed</span>}
          {speedText && <span className="font-semibold text-ink">{speedText}</span>}
          <span className={`font-semibold ${dirCls}`}>{dirText}</span>
        </p>
      )}

      {/* threshold labels (HTML so they get the app's pill style) */}
      {thresholds.map((th, i) => (
        <span
          key={`lbl-${th.key}`}
          className={`absolute ${chipsRight ? 'right-3' : 'left-2.5'} -translate-y-1/2 rounded-full px-1.5 py-px text-[11px] font-semibold tabular-nums leading-tight ${th.chip}`}
          style={{ top: chipTop[i] }}
        >
          {th.name} {fmtValue(th.v, unit)}
        </span>
      ))}

      {learning && (
        <span className="absolute right-2.5 top-0 text-[11px] font-medium leading-tight text-muted">
          Learning your range&hellip;
        </span>
      )}

      {!visible.length && (
        <p className="absolute inset-x-0 text-center text-sm text-muted" style={{ top: plotTop + plotH / 2 - 10 }}>
          Your movement will draw here
        </p>
      )}
    </div>
  );
}

// The last finished rep as { pts: [{dt, v}], dur, th }: from the moment it left
// the start position (last sample within 15 % of the start side before its
// peak) to the moment it was counted. th = that 15 % level, used to spot the
// same moment in the next rep. null if the rep isn't usable.
function cutGhost(pts, prevMarker, marker, toward, lastRep) {
  let seg = pts.filter(d => d.t <= marker && (prevMarker == null || d.t > prevMarker));
  // First rep: no earlier marker, so trim the lead-in using its tempo if known.
  if (prevMarker == null && lastRep && lastRep.tempo) {
    const { upS, downS, holdS } = lastRep.tempo;
    const dur = [upS, downS, holdS].filter(isNum).reduce((a, b) => a + b, 0);
    if (dur > 0) {
      const from = marker - dur - 0.6;
      const cut = seg.filter(d => d.t >= from);
      if (cut.length >= 5) seg = cut;
    }
  }
  if (seg.length < 5) return null;
  let peakI = 0;
  seg.forEach((d, i) => { if (toward(d.v) > toward(seg[peakI].v)) peakI = i; });
  let base = seg[0].v;
  for (let i = 0; i <= peakI; i += 1) if (toward(seg[i].v) < toward(base)) base = seg[i].v;
  const range = toward(seg[peakI].v) - toward(base);
  if (!(range > 1)) return null;
  const th = base + (seg[peakI].v - base) * 0.15;
  let startI = 0;
  for (let i = peakI; i >= 0; i -= 1) {
    if (toward(seg[i].v) <= toward(th)) { startI = i; break; }
  }
  const out = seg.slice(startI);
  const t0 = out[0].t;
  const dur = out[out.length - 1].t - t0;
  if (out.length < 4 || dur < 0.3 || dur > 10) return null;
  return { pts: out.map(d => ({ dt: d.t - t0, v: d.v })), dur, th };
}
