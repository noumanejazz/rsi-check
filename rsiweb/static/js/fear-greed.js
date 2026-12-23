import { h } from './dom.js';
import { fearClass } from './format.js';

// The Fear & Greed meter in the top bar: the number, its name, and a 0 to 100 bar in five bands with a marker.
// The band the index is in is lit, the others are dimmed. The band edges are the ones `fearClass()` uses
// (under 25, 45, 55, 75), so the number's colour and the lit band always agree. The words say the same as the colour.

const BANDS = [
  { cls: 'fg-1', from: 0, to: 25 },
  { cls: 'fg-2', from: 25, to: 45 },
  { cls: 'fg-3', from: 45, to: 55 },
  { cls: 'fg-4', from: 55, to: 75 },
  { cls: 'fg-5', from: 75, to: 100 },
];

const clamp = (n) => Math.min(100, Math.max(0, n));

export function makeFearGreed() {
  const number = h('b', { class: 'fgm-n num' });
  const label = h('span', { class: 'fgm-label' });
  const history = h('span', { class: 'fgm-hist' });
  const mark = h('span', { class: 'fgm-mark' });
  const segments = BANDS.map((band) => {
    const seg = h('i', { class: `fgm-seg ${band.cls}` });
    seg.style.flexGrow = String(band.to - band.from);
    return seg;
  });
  const bar = h('div', { class: 'fgm-bar' }, segments, mark);
  const el = h('div', {
    class: 'fgm', role: 'img', hidden: true,
    title: 'Crypto Fear & Greed Index (alternative.me). 0 = extreme fear, 100 = extreme greed.',
  }, number, h('div', { class: 'fgm-body' }, h('div', { class: 'fgm-top' }, label, history), bar));

  return {
    el,
    // `fg` is the dashboard's fearGreed ({ value, label, yesterday, weekAgo }) or null when there is none yet.
    update(fg) {
      el.hidden = !fg;
      if (!fg) return;
      const cls = fearClass(fg.value);
      el.className = `fgm ${cls}`;
      number.textContent = String(fg.value);
      label.textContent = fg.label;
      const past = [];
      if (fg.yesterday != null) past.push(`yesterday ${fg.yesterday}`);
      if (fg.weekAgo != null) past.push(`last week ${fg.weekAgo}`);
      history.textContent = past.join(' · ');
      segments.forEach((seg, i) => seg.classList.toggle('on', BANDS[i].cls === cls));
      mark.style.left = `${clamp(fg.value)}%`;
      el.setAttribute('aria-label', `Fear and Greed index ${fg.value} out of 100, ${fg.label}` + (past.length ? `. ${past.join(', ')}.` : '.'));
    },
  };
}
