import { h } from '../dom.js';

// "How to read these cards": remembers whether you opened or closed it.
const KEY = 'rsi-legend';

// First visit: open on a wide screen, closed on a phone (where it would push the coins far down the page).
function wasOpen() {
  const wide = window.matchMedia('(min-width: 820px)').matches;
  try {
    const saved = localStorage.getItem(KEY);
    return saved === null ? wide : saved === 'open';
  } catch (err) {
    return wide;
  }
}
function remember(open) {
  try { localStorage.setItem(KEY, open ? 'open' : 'closed'); } catch (err) { /* storage blocked: fine */ }
}

export function makeLegend() {
  const ema = h('b', null, 'EMA 200');
  const trendTf = h('b', null, '4h');
  const demo = (cls, text) => h('span', { class: cls }, text);
  const bar = h('div', { class: 'gauge demo' },
    h('div', { class: 'gauge-track' }, h('div', { class: 'gauge-band' }), h('div', { class: 'gauge-dot in' })));
  bar.querySelector('.gauge-band').style.left = '27%';
  bar.querySelector('.gauge-band').style.width = '15%';
  bar.querySelector('.gauge-dot').style.left = '34%';

  const details = h('details', { class: 'legend', open: wasOpen() },
    h('summary', null, 'How to read these cards'),
    h('div', { class: 'legend-grid' },
      h('div', { class: 'lg' },
        h('h4', null, 'RSI bar'), bar,
        h('p', null, 'The shaded part is this coin\'s ', h('b', null, 'alert range'), ' and the dot is its current RSI. Dot inside the shade = ',
          demo('pill in', 'In alert range'), ' = you get a push.')),
      h('div', { class: 'lg' },
        h('h4', null, 'Trend arrows'),
        h('p', null, demo('tdir up', '▲ Up'), ' price is above its ', ema, ' on that timeframe.'),
        h('p', null, demo('tdir down', '▼ Down'), ' price is below it.'),
        h('p', { class: 'muted' }, 'The outlined box is the coin\'s own chart timeframe. The ', trendTf, ' box is the trend filter the level alert uses.')),
      h('div', { class: 'lg' },
        h('h4', null, 'Price change'),
        h('p', null, demo('cval up', '▲ 2.4%'), ' the price rose over that period.'),
        h('p', null, demo('cval down', '▼ 2.4%'), ' the price fell.'),
        h('p', { class: 'muted' }, 'Green and red are used for nothing else.')),
      h('div', { class: 'lg' },
        h('h4', null, 'Alert colours'),
        h('p', null, demo('swatch alert', ''), ' blue: RSI inside the alert range'),
        h('p', null, demo('swatch level', ''), ' orange: RSI at your level (uptrend coins)'),
        h('p', null, demo('swatch signal', ''), ' purple: bullish divergence'))));
  details.addEventListener('toggle', () => remember(details.open));
  return {
    el: details,
    update(meta) {
      ema.textContent = `EMA ${meta.trendEma || 200}`;
      trendTf.textContent = meta.trendInterval || '4h';
    },
  };
}
