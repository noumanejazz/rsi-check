import { h } from '../dom.js';

// "How to read these cards": a small (i) button that opens the explanation in a dialog (the RSI bar, trend and price change it explains are on the full card).
// `button` goes next to the coin count, `dialog` anywhere on the page. A native <dialog> closes on Esc,
// keeps the keyboard inside while open and gives focus back to the button; a click on the dark area closes it too.

export function makeLegend() {
  const ema = h('b', null, 'EMA 200');
  const trendTf = h('b', null, '4h');
  const demo = (cls, text) => h('span', { class: cls }, text);
  const bar = h('div', { class: 'gauge demo' },
    h('div', { class: 'gauge-track' }, h('div', { class: 'gauge-band' }), h('div', { class: 'gauge-dot in' })));
  bar.querySelector('.gauge-band').style.left = '27%';
  bar.querySelector('.gauge-band').style.width = '15%';
  bar.querySelector('.gauge-dot').style.left = '34%';

  const dialog = h('dialog', { class: 'legend-dialog', 'aria-labelledby': 'legend-title' },
    h('div', { class: 'legend-body' },
      h('div', { class: 'legend-head' },
        h('h2', { id: 'legend-title' }, 'How to read these cards'),
        h('button', { class: 'close-btn', type: 'button', 'aria-label': 'Close', onclick: () => dialog.close() }, '×')),
      h('p', { class: 'muted legend-intro' },
        'Each card shows the coin, its price, and its RSI and trend on its own chart timeframe. Use the small expand icon on a card for the rest. ',
        'A card is filled with colour when something is going on (see Alert colours below). If both are true the card takes ',
        'orange over blue; hover it to see both. An orange (at RSI level) card also says ▲ Rising or ▼ Falling: the RSI against the ',
        'previous candle of that chart.'),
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
          h('p', { class: 'muted' }, 'On the cards, green and red mean nothing else.')),
        h('div', { class: 'lg' },
          h('h4', null, 'Alert colours'),
          h('p', null, demo('swatch alert', ''), ' blue: RSI inside the alert range'),
          h('p', null, demo('swatch level', ''), ' orange: RSI at your level (uptrend coins)')))));
  dialog.addEventListener('click', (event) => { if (event.target === dialog) dialog.close(); });

  const button = h('button', {
    class: 'info-btn', type: 'button', title: 'How to read these cards', 'aria-label': 'How to read these cards',
    'aria-haspopup': 'dialog', onclick: () => dialog.showModal(),
  }, 'i');

  return {
    button,
    dialog,
    update(meta) {
      ema.textContent = `EMA ${meta.trendEma || 200}`;
      trendTf.textContent = meta.trendInterval || '4h';
    },
  };
}
