// Shared look-up tables for the workout HUD. Green / amber / red only ever mean
// form quality (same rule as the rest of the app); violet is "coach / neutral".
// Every tone also carries an icon + a word so status never relies on colour alone.

export const TONES = {
  good: {
    label: 'Good form',
    word: 'passed',
    icon: '\u2713', // ✓
    text: 'text-[#0F7A52]', // text shade of good, 4.5:1 on every HUD background
    soft: 'bg-good-soft',
    solid: 'bg-good',
    ring: 'ring-good/25',
  },
  warn: {
    label: 'Careful',
    word: 'close',
    icon: '!',
    text: 'text-[#955900]', // text shade of warn
    soft: 'bg-warn-soft',
    solid: 'bg-warn',
    ring: 'ring-warn/25',
  },
  bad: {
    label: 'Fix this now',
    word: 'missed',
    icon: '\u2715', // ✕
    text: 'text-[#B42A3F]', // text shade of bad
    soft: 'bg-bad-soft',
    solid: 'bg-bad',
    ring: 'ring-bad/30',
  },
  neutral: {
    label: 'Coach',
    word: '',
    icon: '\u2726', // ✦
    text: 'text-primary',
    soft: 'bg-primary-soft',
    solid: 'bg-primary',
    ring: 'ring-primary/20',
  },
  waiting: {
    label: 'Waiting',
    word: 'waiting',
    icon: '',
    text: 'text-muted',
    soft: 'bg-tint',
    solid: 'bg-line-strong',
    ring: 'ring-line',
  },
};

export function toneOf(tone) {
  return TONES[tone] || TONES.neutral;
}

// Check status -> tone ('waiting' keeps its own grey look).
export function statusTone(status) {
  return TONES[status] || TONES.waiting;
}

// Score bands: 80+ is good form, 60-79 needs care, below 60 needs fixing.
export function scoreTone(score) {
  if (!isNum(score)) return null;
  if (score >= 80) return 'good';
  if (score >= 60) return 'warn';
  return 'bad';
}

export function isNum(v) {
  return typeof v === 'number' && Number.isFinite(v);
}

// 45.2 -> "45", 3.42 -> "3.4", -0.04 -> "0". Strings pass through.
export function fmtNum(v) {
  if (typeof v === 'string') return v;
  if (!isNum(v)) return '\u2013'; // –
  const abs = Math.abs(v);
  const out = abs < 10 && !Number.isInteger(v) ? v.toFixed(1) : String(Math.round(v));
  return out === '-0' || out === '-0.0' ? '0' : out;
}

// Unit suffix: degrees hug the number, other units get a narrow no-break
// space (U+202F), so "1.2 s" never wraps with a lone unit on the next line.
export function fmtValue(v, unit) {
  const n = fmtNum(v);
  if (!unit || n === '\u2013') return n;
  return unit === '\u00b0' || unit === '%' ? `${n}${unit}` : `${n}\u202f${unit}`;
}

// Shortest time worth showing: a transit "faster" than this is a held or
// jumping metric, and "0.0 s" reads as a bug.
export const MIN_SECONDS = 0.05;

export function fmtSeconds(s) {
  return isNum(s) && s >= MIN_SECONDS ? `${s.toFixed(1)}\u202fs` : '\u2013';
}

// "side view" -> "Side view" (the tracker sends lower case).
export function capFirst(s) {
  return s ? String(s).charAt(0).toUpperCase() + String(s).slice(1) : '';
}

// "LEGEXT" -> "Legext" when the tracker has no title yet.
export function prettyMode(mode) {
  if (!mode) return 'Workout';
  const t = String(mode).replace(/_/g, ' ').toLowerCase();
  return t.charAt(0).toUpperCase() + t.slice(1);
}
