// Number and time formatting shared by the views.

export const DASH = '–';

export function price(value) {
  if (value == null) return DASH;
  const abs = Math.abs(value);
  if (abs >= 1000) return value.toLocaleString('en-US', { maximumFractionDigits: 2 });
  if (abs >= 1) return value.toLocaleString('en-US', { maximumFractionDigits: 4 });
  return String(Number(value.toPrecision(4)));
}

export function rsi(value, digits = 2) {
  return value == null ? DASH : value.toFixed(digits);
}

// +0.4% / -12% (no decimals from 10 %, like the phone push)
export function pct(value) {
  if (value == null) return DASH;
  const text = Math.abs(value) >= 10 ? value.toFixed(0) : value.toFixed(1);
  return (value > 0 ? '+' : '') + text + '%';
}

export function signClass(value) {
  if (value == null || value === 0) return '';
  return value > 0 ? 'up' : 'down';
}

export function trendMark(trend) {
  if (trend === 'up') return { text: '▲', cls: 'up', label: 'uptrend' };
  if (trend === 'down') return { text: '▼', cls: 'down', label: 'downtrend' };
  return { text: '?', cls: 'muted', label: 'unknown' };
}

export function ago(seconds) {
  if (seconds == null) return 'never';
  const s = Math.max(0, Math.round(seconds));
  if (s < 45) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

// Fear & Greed 0..100 -> the CSS class that colours it
export function fearClass(value) {
  if (value < 25) return 'fg-1';
  if (value < 45) return 'fg-2';
  if (value < 55) return 'fg-3';
  if (value < 75) return 'fg-4';
  return 'fg-5';
}

// A price change as { arrow, text, cls }: the arrow repeats what the colour says (up / down / flat), so the
// meaning never depends on colour alone. Under 0.05 % counts as flat.
export function change(value) {
  if (value == null) return { arrow: '', text: DASH, cls: 'muted' };
  const abs = Math.abs(value);
  if (abs < 0.05) return { arrow: '•', text: '0.0%', cls: 'flat' };
  const text = (abs >= 10 ? abs.toFixed(0) : abs.toFixed(1)) + '%';
  return value > 0 ? { arrow: '▲', text, cls: 'up' } : { arrow: '▼', text, cls: 'down' };
}
