import { h } from '../dom.js';
import { ago, change, price, rsi, trendMark } from '../format.js';

// One coin as a card. Colour roles (see the legend): green / red are ONLY price direction (up / down);
// blue = RSI inside the alert range, orange = at the RSI level, purple = bullish divergence.

const clamp = (n) => Math.min(100, Math.max(0, n));

// Where the coin's RSI sits against its own alert range: { kind, text }.
export function rsiState(row) {
  if (row.rsi == null) return { kind: 'unknown', text: 'RSI unavailable' };
  if (row.inRange) return { kind: 'in', text: 'In alert range' };
  return row.rsi < row.low ? { kind: 'below', text: 'Below alert range' } : { kind: 'above', text: 'Above alert range' };
}

// 0..100 scale: the shaded part is the alert range, the dot is the current RSI.
function gauge(row, state) {
  const band = h('div', { class: 'gauge-band' });
  band.style.left = `${clamp(row.low)}%`;
  band.style.width = `${clamp(row.high) - clamp(row.low)}%`;
  const track = h('div', { class: 'gauge-track' }, band);
  if (row.rsi != null) {
    const dot = h('div', { class: `gauge-dot ${state.kind}` });
    dot.style.left = `${clamp(row.rsi)}%`;
    track.append(dot);
  }
  const label = row.rsi == null
    ? 'RSI unavailable'
    : `RSI ${rsi(row.rsi, 1)} on a 0 to 100 scale. Alert range ${row.low} to ${row.high}. ${state.text}.`;
  return h('div', { class: 'gauge', role: 'img', 'aria-label': label },
    track,
    h('div', { class: 'gauge-scale' },
      h('span', null, '0'), h('span', { class: 'band-name' }, `alert range ${row.low}–${row.high}`), h('span', null, '100')));
}

function trendCells(row, meta) {
  return row.frames.map((f) => {
    const t = trendMark(f.trend);
    const word = f.trend === 'up' ? 'Up' : 'Down';
    const roles = [];
    if (f.interval === row.interval) roles.push("this coin's chart timeframe");
    if (f.interval === meta.trendInterval) roles.push('the trend filter used by the level alert');
    if (f.interval === meta.leadingInterval) roles.push('the leading RSI');
    const above = f.trend === 'up' ? 'above' : 'below';
    const tip = `${f.interval}: ` + (f.trend ? `price is ${above} its EMA ${meta.trendEma}` : 'trend unknown')
      + (f.rsi != null ? `, RSI ${rsi(f.rsi)}` : '') + (roles.length ? ` (${roles.join(', ')})` : '');
    return h('div', { class: f.interval === row.interval ? 'tcell own' : 'tcell', title: tip },
      h('span', { class: 'tf' }, f.interval),
      h('span', { class: `tdir ${t.cls}` }, f.trend ? `${t.text} ${word}` : 'No data'),
      h('span', { class: 'trsi num' }, `RSI ${rsi(f.rsi, 1)}`));
  });
}

function changeCells(row) {
  const names = { '1h': '1 hour', '4h': '4 hours', '1d': '1 day', '7d': '7 days' };
  return Object.entries(row.changes).map(([label, value]) => {
    const c = change(value);
    return h('div', { class: 'ccell', title: `Price now compared with ${names[label] || label} ago, from this coin's candles` },
      h('span', { class: 'tf' }, label),
      h('span', { class: `cval num ${c.cls}` }, c.arrow ? `${c.arrow} ${c.text}` : c.text));
  });
}

function flags(row, meta) {
  const out = [];
  const lvl = row.level;
  if (lvl && lvl.atLevel) {
    out.push(h('div', { class: lvl.ok ? 'flag level on' : 'flag level' },
      h('b', null, lvl.ok ? 'At RSI level, passes every rule' : `At RSI level ${meta.level}`),
      lvl.ok ? null : h('span', null, `Not alerted: ${lvl.reason}`)));
  }
  if (row.divergence) {
    const d = row.divergence;
    out.push(h('div', { class: 'flag signal on' },
      h('b', null, 'Bullish divergence'),
      h('span', null, `Price made a lower low, RSI a higher low (${rsi(d.prevRsi, 1)} → ${rsi(d.rsi, 1)}), ${d.candlesAgo} candle${d.candlesAgo === 1 ? '' : 's'} ago`)));
  }
  const sent = row.alerts || {};
  const limit = meta.alertLimit ? String(meta.alertLimit) : '∞';
  const parts = [['range', 'range'], ['level', 'level'], ['divergence', 'divergence']]
    .filter(([key]) => sent[key] > 0).map(([key, name]) => `${name} ${sent[key]}/${limit}`);
  if (parts.length) {
    out.push(h('div', { class: 'flag sent', title: 'Pushes already sent to your phone for this coin while the condition holds' },
      `Pushes sent: ${parts.join(' · ')}`));
  }
  // Only a coin the latest finished refresh could not read is flagged. A slow refresh, or one still running, is not.
  if (meta.lastPassStartedAt != null && row.updatedAt < meta.lastPassStartedAt) {
    out.push(h('div', { class: 'flag stale' }, `Not read in the latest refresh. Showing data from ${ago(meta.now - row.updatedAt)}.`));
  }
  return out;
}

export function coinCard(row, meta) {
  const state = rsiState(row);
  const extra = flags(row, meta);
  return h('article', { class: `coin-card${state.kind === 'in' ? ' in-range' : ''}` },
    h('header', { class: 'cc-head' },
      h('div', null,
        h('h3', { class: 'cc-name' }, row.symbol.replace(/USDT$/, ''),
          row.source === 'top' ? h('span', { class: 'tag', title: 'Added automatically from the most traded coins' }, 'TOP') : null,
          row.source === 'override' ? h('span', { class: 'tag', title: 'This coin has its own settings' }, 'CUSTOM') : null),
        h('div', { class: 'cc-sub' }, `${row.interval} chart · RSI length ${row.period}`)),
      h('div', { class: 'cc-price num', title: 'Last price' }, price(row.price))),
    h('section', { class: 'cc-rsi' },
      h('div', { class: 'cc-rsi-top' },
        h('div', { class: 'rsi-val num' }, rsi(row.rsi), h('small', null, 'RSI')),
        h('span', { class: `pill ${state.kind}` }, state.text)),
      gauge(row, state)),
    h('section', { class: 'cc-block' },
      h('h4', { class: 'cc-label' }, `Trend · price vs EMA ${meta.trendEma || 200}`),
      h('div', { class: 'tcells' }, trendCells(row, meta))),
    h('section', { class: 'cc-block' },
      h('h4', { class: 'cc-label' }, 'Price change'),
      h('div', { class: 'ccells' }, changeCells(row))),
    extra.length ? h('footer', { class: 'cc-flags' }, extra) : null);
}
