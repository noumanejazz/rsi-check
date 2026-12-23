import { h } from './dom.js';

// A coin's icon: a round badge that always shows the coin's first letters on a colour taken from its name, and the real icon
// (the server serves it from its own folder, see icons.py) on top as soon as it has loaded. A coin the server has no icon for
// keeps the letters. The page rebuilds its cards on every refresh, so what already loaded is remembered here: the badge then
// starts with the icon showing instead of flashing the letters, and a coin that had none is not asked about again for a while.

const known = new Set();      // coins whose icon loaded once
const failed = new Map();     // coin -> when it had no icon
const ASK_AGAIN_MS = 120000;

export const baseOf = (symbol) => symbol.replace(/USDT$/, '');

function hue(text) {
  let n = 0;
  for (const ch of text) n = (n * 31 + ch.charCodeAt(0)) % 360;
  return n;
}

export function coinIcon(symbol, size = 22) {
  const base = baseOf(symbol);
  const letters = ((base.match(/[A-Z]+/) || [base])[0] || '?').slice(0, 2);
  const el = h('span', { class: 'coin-icon', 'aria-hidden': 'true' }, h('span', { class: 'ci-letters' }, letters));
  el.style.setProperty('--ci-size', `${size}px`);
  el.style.setProperty('--ci-bg', `hsl(${hue(base)}, 45%, 38%)`);
  const missed = failed.get(base);
  if (missed && Date.now() - missed < ASK_AGAIN_MS) return el;
  const img = h('img', {
    src: `/api/coin-icon?s=${encodeURIComponent(base)}`, alt: '', width: size, height: size, decoding: 'async',
    loading: known.has(base) ? 'eager' : 'lazy',
  });
  if (known.has(base)) el.classList.add('has-img');
  img.addEventListener('load', () => { known.add(base); failed.delete(base); el.classList.add('has-img'); });
  img.addEventListener('error', () => { failed.set(base, Date.now()); known.delete(base); el.classList.remove('has-img'); img.remove(); });
  el.append(img);
  return el;
}
