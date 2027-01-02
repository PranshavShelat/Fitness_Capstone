import React, { useEffect, useRef, useState } from 'react';
import CoachBanner from './CoachBanner';
import LiveChart from './LiveChart';
import PhasePills from './PhasePills';
import RepCards from './RepCards';
import Readings from './Readings';
import RepChecks from './RepChecks';
import useCountUp from './useCountUp';
import { MIN_SECONDS, capFirst, fmtSeconds, fmtValue, isNum, prettyMode, scoreTone, toneOf } from './tones';

// Shortest up / hold / down time shown in the numbers strip; same floor as
// the tracker's MIN_TEMPO_TEXT_S (it doesn't coach on faster transits either).
const PLAUSIBLE_S = 0.15;

const CARD = 'bg-surface border border-line rounded-3xl px-4 py-3 shadow-[0_1px_2px_rgba(30,27,58,0.04),0_8px_24px_-12px_rgba(30,27,58,0.10)]';

function SectionTitle({ children, aside }) {
  return (
    <div className="mb-1.5 flex items-baseline justify-between gap-2">
      <h3 className="text-sm font-semibold text-ink">{children}</h3>
      {aside && <span className="text-xs text-muted">{aside}</span>}
    </div>
  );
}

function Stat({ label, value, tone, title }) {
  return (
    <div className="min-w-0" title={title}>
      <p className="truncate text-[11px] font-medium text-muted">{label}</p>
      <p className={`truncate text-base font-semibold leading-tight tabular-nums ${tone ? toneOf(tone).text : 'text-ink'}`}>{value}</p>
    </div>
  );
}

// Peak speed of a rep against rep 1's: a fatigue / consistency signal.
// Rep 1 itself shows its own peak (unit/s) as the baseline.
function speedStat(rep, first, unit) {
  if (!isNum(rep?.peakSpeed)) return null;
  if (!first || first === rep || !isNum(first.peakSpeed) || first.peakSpeed <= 0) {
    return { label: 'Top speed', value: `${Math.round(rep.peakSpeed)}${unit || '\u00b0'}/s`, title: 'Fastest point of the rep' };
  }
  const pct = Math.round((100 * (rep.peakSpeed - first.peakSpeed)) / first.peakSpeed);
  const sign = pct > 0 ? '+' : pct < 0 ? '\u2212' : '\u00b1';
  return { label: 'vs rep 1', value: `${sign}${Math.abs(pct)}%`, title: 'Peak speed compared with rep 1' };
}

// The rep tiles' props for a hudState: shared by the panel and RepStrip, so
// both show the same thing. While the finished rep's checks are listed
// (current.review) the next rep has scored nothing yet.
function tileProps(h, repCount, away) {
  const reps = Array.isArray(h.reps) ? h.reps : [];
  const done = isNum(repCount) ? repCount : reps.length;
  const checks = Array.isArray(h.current?.checks) ? h.current.checks : [];
  const gated = Boolean(h.gated) || Boolean(away);
  const liveScore = isNum(h.current?.liveScore) ? Math.round(h.current.liveScore) : null;
  return {
    reps,
    current: {
      index: isNum(h.current?.index) ? h.current.index : done + 1,
      checks: isNum(h.current?.review) ? checks.map(c => ({ id: c?.id, status: 'waiting' })) : checks,
      liveScore: gated ? null : liveScore,
    },
    dimmed: gated,
    unit: h.hold ? 'Hold' : 'Rep',
  };
}

// The rep tiles on their own, large, for the space under the camera on
// desktop (WorkoutView): the set's scores readable from where you train.
// The panel then hides its own copy on md+ (HudPanel tilesOnDesktop={false}).
export function RepStrip({ hud, repCount, away = false, className = '' }) {
  const h = hud || {};
  const setScore = isNum(h.setScore) ? Math.round(h.setScore) : null;
  const unit = h.hold ? 'Hold' : 'Rep';
  return (
    <div className={`${CARD} ${className}`}>
      <SectionTitle aside={setScore != null ? `set ${setScore}` : null}>{unit} scores</SectionTitle>
      <RepCards {...tileProps(h, repCount, away)} size="lg" />
    </div>
  );
}

// Shown over the (dimmed) chart while the camera can't see the body. It sits
// on top of the chart instead of replacing it, so the column never jumps
// when tracking flickers in and out. One short line: the banner on the video
// already says what is wrong, this only says how to set up (per exercise:
// side-on, or facing the camera) and that the set carries on. Not a live
// region: the page's single live region announces the pause.
// hint: how to get back in view; occluded = someone else covers the user
// (they need to move away, not the user to step back).
function GatedNotice({ hint, occluded = false }) {
  return (
    <div className="absolute inset-0 z-10 flex items-center justify-center rounded-2xl bg-surface/80 p-3">
      <div className="flex items-center gap-3 rounded-2xl bg-warn-soft px-4 py-2.5 ring-1 ring-warn/25">
        <span aria-hidden="true" className="shrink-0 w-9 h-9 rounded-full bg-surface flex items-center justify-center">
          {/* person inside frame corners */}
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" className="stroke-warn" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
            <path d="M3 7V4h3M21 7V4h-3M3 17v3h3M21 17v3h-3" />
            <circle cx="12" cy="7.5" r="2" />
            <path d="M12 9.5v5M9 11.5l3-1.5 3 1.5M10 19l2-4.5 2 4.5" />
          </svg>
        </span>
        <div className="min-w-0">
          <p className="text-sm font-semibold text-ink">Paused</p>
          <p className="text-xs text-muted leading-snug">
            {occluded ? `${hint || 'Someone\u2019s in front of you'} \u00b7 I\u2019ll carry on once they\u2019ve moved` : <>{hint || 'Whole body in view'} &middot; I&rsquo;ll pick up where you left off</>}
          </p>
        </div>
      </div>
    </div>
  );
}

// The big number, counting from its previous value to the new one (instant
// with prefers-reduced-motion). Its own component, so the count-up re-renders
// only this span.
function BigNumber({ value, className }) {
  const shown = useCountUp(value, { ms: 250 });
  return <span className={className}>{shown}</span>;
}

// The column is a keyboard stop (to scroll it) only when it actually scrolls.
// `layoutKey` changes when a card appears or goes, so the new card is observed.
function useScrolls(ref, layoutKey) {
  const [scrolls, setScrolls] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const check = () => setScrolls(el.scrollHeight > el.clientHeight + 1);
    const ro = new ResizeObserver(check);
    ro.observe(el);
    for (const child of el.children) ro.observe(child);
    check();
    return () => ro.disconnect();
  }, [ref, layoutKey]);
  return scrolls;
}

// The coaching HUD shown beside the camera during a set. Purely presentational:
// everything comes from `hud` (the repTracker's hudState). Every field is
// optional so a partial state, a generic exercise or no state at all renders.
//
// Props:
//   hud        hudState (see CONTRACT.md) or null before tracking starts
//   repCount   reps counted by the app for this exercise (falls back to hud.reps)
//   mode       engine mode id, used for the title until hud.title arrives
//   name       the exercise's display name, used before hud.title arrives
//   away       true while nobody is in view (hud frozen); shown as paused
//   showBanner render the coaching line inside the panel (default true; turn
//              off if the lead shows <CoachBanner variant="overlay"> on the video)
//   tilesOnDesktop  false = the rep tiles are shown elsewhere on md+ (RepStrip
//              under the camera); the panel keeps them on phones only
//   className  extra classes for the column (width / scroll)
export default function HudPanel({ hud, repCount, mode, name, away = false, showBanner = true, tilesOnDesktop = true, className = '' }) {
  const sectionRef = useRef(null);
  const h = hud || {};
  const reps = Array.isArray(h.reps) ? h.reps : [];
  const done = isNum(repCount) ? repCount : reps.length;
  const curIndex = isNum(h.current?.index) ? h.current.index : done + 1;
  const checks = Array.isArray(h.current?.checks) ? h.current.checks : [];
  const readings = Array.isArray(h.readings) ? h.readings : [];
  // `away`: nobody in the camera, so the hud is frozen on its last frame. Treat it like a gate.
  const gated = Boolean(h.gated) || Boolean(away);
  const primary = h.primary || null;
  const hasChart = Boolean(primary) || (Array.isArray(h.series) && h.series.length > 0);
  const lastRep = reps.length ? reps[reps.length - 1] : null;
  const setScore = isNum(h.setScore) ? Math.round(h.setScore) : null;
  const liveScore = isNum(h.current?.liveScore) ? Math.round(h.current.liveScore) : null;
  const reviewIndex = isNum(h.current?.review) ? h.current.review : null;
  const reviewRep = reviewIndex != null ? reps.find(r => r?.index === reviewIndex) || null : null;
  const title = h.title || name || prettyMode(mode);
  // PLANK (hud.hold) is a hold: its cards, chart band and checks say "Hold", not "Rep".
  const unit = h.hold ? 'Hold' : 'Rep';
  const scrolls = useScrolls(sectionRef, `${hasChart}-${readings.length > 0}-${checks.length > 0}-${Boolean(lastRep)}`);
  // No green 100 before anything is judged: the live score stays ink until
  // the rep in progress has a scored check.
  const scored = checks.filter(c => c?.status && c.status !== 'waiting').length;

  // The big number: the live score of the rep in progress while the athlete
  // is working (the reel's 100 -> 96 -> 92), the score of the rep just
  // finished while they reset for the next one, and the set score before the
  // first rep / between sets (no rep under way for a couple of seconds).
  let big = { value: setScore, caption: 'Set score', sub: null, neutral: false };
  if (!gated && h.current?.active) {
    if (reviewRep && isNum(reviewRep.score)) {
      big = { value: Math.round(reviewRep.score), caption: `${unit} ${reviewIndex} score`, sub: setScore, neutral: false };
    } else if (liveScore != null) {
      big = {
        value: liveScore,
        caption: scored ? `${unit} ${curIndex} so far` : `${unit} ${curIndex} \u00b7 starting`,
        sub: done > 0 ? setScore : null,
        neutral: !scored,
      };
    }
  }
  const bigCls = big.neutral ? 'text-ink' : toneOf(scoreTone(big.value)).text;
  const shownChecksIndex = reviewIndex ?? curIndex;

  // Numbers of the last finished rep, under the chart.
  const lastStats = [];
  if (lastRep) {
    // The rep's score is already on its tile; only plausible tempos are shown
    // (a transit under PLAUSIBLE_S is a held or jumping metric, not "0.0 s").
    const secs = v => isNum(v) && v >= Math.max(MIN_SECONDS, PLAUSIBLE_S);
    if (secs(lastRep.tempo?.upS)) lastStats.push({ label: 'Up \u2191', value: fmtSeconds(lastRep.tempo.upS), title: 'Time going up' });
    if (secs(lastRep.tempo?.holdS)) lastStats.push({ label: 'Hold', value: fmtSeconds(lastRep.tempo.holdS), title: 'Time held in the worked position' });
    if (secs(lastRep.tempo?.downS)) lastStats.push({ label: 'Down \u2193', value: fmtSeconds(lastRep.tempo.downS), title: 'Time going down' });
    const sp = speedStat(lastRep, reps[0], primary?.unit);
    if (sp) lastStats.push(sp);
  }

  // The rep count is on the video and the tiles, so the subtitle is just the
  // rep in progress, plus the camera view as a chip.
  const subtitle = done > 0 || (h.current?.active && !gated) ? `${unit} ${curIndex}` : h.hold ? 'Ready to hold' : 'Ready for rep 1';
  const viewChip = h.viewLabel ? capFirst(h.viewLabel) : null;

  const banner = h.banner?.text
    ? h.banner
    : gated
      ? { text: 'Step back so I can see you', tone: 'warn' }
      : { text: hud ? (h.hold ? 'Get in position, then start your hold' : 'Get in position, then start your first rep') : 'Getting the coach ready\u2026', tone: 'neutral' };

  return (
    <section
      ref={sectionRef}
      aria-label={`${title} coaching`}
      tabIndex={scrolls ? 0 : undefined}
      className={`flex w-full flex-col gap-2.5 rounded-2xl focus:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 focus-visible:ring-offset-4 focus-visible:ring-offset-canvas ${className}`}
    >
      {/* Header: exercise, set score, phase, rep tiles */}
      <div className={CARD}>
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 pt-0.5">
            {/* Long names ("Decline bench press") a size or two down so they fit beside the
                score on one line (380 px panel, 390 px phone); they wrap, never cut off. */}
            <h2 className={`text-balance break-words font-semibold leading-tight tracking-tight text-ink ${title.length > 18 ? 'text-lg' : title.length > 14 ? 'text-xl' : 'text-2xl'}`}>{title}</h2>
            <p className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-sm text-muted tabular-nums">
              <span>{subtitle}</span>
              {viewChip && <span className="rounded-full bg-tint px-2 py-0.5 text-xs font-medium text-muted">{viewChip}</span>}
            </p>
          </div>
          <div className="shrink-0 text-right" aria-live="off">
            {big.value == null ? (
              // Empty state before rep 1: words, not a lone dash.
              <p className="flex h-[2.75rem] items-center text-sm font-medium text-muted">{h.hold ? 'Score after the first hold' : 'Score after rep 1'}</p>
            ) : (
              <>
                <p className="leading-none">
                  <BigNumber
                    value={big.value}
                    className={`text-[2.75rem] font-semibold tabular-nums tracking-tight transition-colors duration-300 ${bigCls}`}
                  />
                  <span className="ml-0.5 text-sm font-medium text-muted">/100</span>
                </p>
                <p className="mt-0.5 text-[11px] font-medium text-muted tabular-nums">
                  {big.caption}
                  {isNum(big.sub) && <> &middot; set <span className="font-semibold text-ink">{big.sub}</span></>}
                </p>
              </>
            )}
          </div>
        </div>

        {Array.isArray(h.phases) && h.phases.length > 0 && (
          <div className="mt-2">
            <PhasePills phases={h.phases} phaseId={h.phaseId} dimmed={gated} />
          </div>
        )}

        <div className={`mt-2 ${tilesOnDesktop ? '' : 'md:hidden'}`}>
          <RepCards {...tileProps(h, repCount, away)} />
        </div>
      </div>

      {/* While gated the "step back" message lives on the chart card instead. */}
      {showBanner && !(gated && hasChart) && <CoachBanner text={banner.text} tone={banner.tone} live={false} />}

      {/* Live chart of the main joint angle, one hump per rep */}
      {hasChart && (
        <div className={CARD}>
          <div className="mb-1 flex items-end justify-between gap-3">
            <p className="min-w-0 truncate text-sm">
              <span className="font-semibold text-ink">{primary?.label || 'Movement'}</span>
              {done < 2 && !h.hold && <span className="text-xs text-muted"> &middot; each hump is one rep</span>}
            </p>
            <p className={`shrink-0 text-2xl font-semibold leading-none tabular-nums ${gated ? 'text-muted' : 'text-primary'}`}>
              {gated ? '\u2013' : fmtValue(primary?.value, primary?.unit)}
            </p>
          </div>
          <div className="relative">
            <LiveChart
              series={h.series}
              repMarkers={h.repMarkers}
              primary={primary}
              repsDone={done}
              currentIndex={curIndex}
              motion={h.motion}
              reps={reps}
              dimmed={gated}
              bandWord={unit}
            />
            {gated && <GatedNotice hint={h.pause === 'occluded' ? h.pauseHint : h.viewHint} occluded={h.pause === 'occluded'} />}
          </div>
          {lastRep && lastStats.length > 0 && (
            <div className="mt-2 grid grid-cols-4 gap-2 rounded-2xl bg-tint px-3 py-1.5" aria-label={`${unit} ${lastRep.index ?? reps.length} numbers`}>
              {lastStats.map(st => <Stat key={st.label} {...st} />)}
            </div>
          )}
        </div>
      )}

      {/* Live readings + this rep's checks */}
      {(readings.length > 0 || checks.length > 0) && (
        <div className={`${CARD} ${checks.length ? '' : 'hidden md:block'}`}>
          {/* On phones the numbered markers on the body already show these. */}
          {readings.length > 0 && (
            <div className="hidden md:block">
              <SectionTitle aside={gated ? 'paused' : 'live'}>Live readings</SectionTitle>
              <Readings readings={readings} dimmed={gated} />
              {checks.length > 0 && <div className="my-2 border-t border-line" />}
            </div>
          )}
          {checks.length > 0 && (
            <>
              <SectionTitle aside={reviewIndex != null ? 'scored' : h.hold ? 'this hold' : 'this rep'}>{unit} {shownChecksIndex} checks</SectionTitle>
              <RepChecks checks={checks} />
            </>
          )}
        </div>
      )}
    </section>
  );
}
