import { h, clear } from '../dom.js';
import { coinIcon } from '../coin-icon.js';
import { fieldRow } from './settings-fields.js';

// "Your coins" (one box) and the per-coin overrides (one line per coin: its own timeframe / RSI band / length).

function overridesControl(field, intervals, id) {
  const box = h('div', { id });
  const header = h('div', { class: 'ovr head', 'aria-hidden': 'true' },
    h('span', null, 'Coin'), h('span', null, 'Timeframe'), h('span', null, 'RSI from'), h('span', null, 'RSI to'), h('span', null, 'Length'), h('span'));
  const lines = h('div');
  const add = h('button', { class: 'btn', type: 'button' }, 'Add a coin');
  box.append(header, lines, add);

  function line(symbol, o) {
    const number = (name, value, min, max) => h('input', {
      type: 'number', step: 'any', min, max, value: value == null ? '' : String(value), 'aria-label': name, placeholder: '–',
    });
    const interval = h('select', { 'aria-label': 'Timeframe', value: o.interval || '' },
      h('option', { value: '' }, 'default'), intervals.map((i) => h('option', { value: i }, i)));
    const sym = h('input', { type: 'text', value: symbol, placeholder: 'ETHUSDT', 'aria-label': 'Coin', autocapitalize: 'characters', spellcheck: 'false' });
    const low = number('RSI from', o.rsi_low, 0, 100);
    const high = number('RSI to', o.rsi_high, 0, 100);
    const period = number('RSI length', o.period, 2, 200);
    const remove = h('button', { class: 'link', type: 'button', 'aria-label': 'Remove this coin' }, 'Remove');
    // the coin's icon beside its name, redrawn when the name is changed
    const symCell = h('div', { class: 'sym-cell' }, sym);
    let badge = null;
    const showIcon = () => {
      const name = sym.value.trim().toUpperCase();
      if (badge) badge.remove();
      badge = /^[A-Z0-9]{2,20}$/.test(name) ? coinIcon(name, 22) : null;
      if (badge) symCell.prepend(badge);
    };
    sym.addEventListener('change', showIcon);
    showIcon();
    const el = h('div', { class: 'ovr' }, symCell, interval, low, high, period, remove);
    el.read = () => {
      const o2 = {};
      if (interval.value) o2.interval = interval.value;
      if (low.value !== '') o2.rsi_low = Number(low.value);
      if (high.value !== '') o2.rsi_high = Number(high.value);
      if (period.value !== '') o2.period = Number(period.value);
      return [sym.value.trim().toUpperCase(), o2];
    };
    remove.addEventListener('click', () => {
      el.remove();
      box.dispatchEvent(new Event('input', { bubbles: true }));
    });
    return el;
  }

  function write(value) {
    clear(lines);
    for (const [symbol, o] of Object.entries(value || {})) lines.append(line(symbol, o));
  }
  add.addEventListener('click', () => lines.append(line('', {})));
  write(field.value);
  return {
    el: box,
    write,
    read() {
      const out = {};
      for (const el of lines.children) {
        const [symbol, o] = el.read();
        if (symbol && Object.keys(o).length) out[symbol] = o;
      }
      return out;
    },
  };
}

export function coinsCard(data, ctx) {
  const coins = { key: 'coins', kind: 'symbols', label: 'Coins to watch', help: 'Binance spot pairs such as BTCUSDT, separated by commas or spaces.', ...data.coins };
  const overrides = { key: 'coin_overrides', kind: 'overrides', label: 'Different settings for one coin', help: 'Leave a box empty to use the general setting. Applies to a coin that is also in the list above (or added by top coins).', ...data.overrides };
  return h('section', { class: 'card' },
    h('h2', null, 'Coins'),
    fieldRow(coins, ctx),
    fieldRow(overrides, ctx, overridesControl(overrides, data.intervals, 'f-coin_overrides')));
}
