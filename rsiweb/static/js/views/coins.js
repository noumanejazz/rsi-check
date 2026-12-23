import { h, clear } from '../dom.js';
import { api } from '../api.js';
import { ago, fearClass, price, pct, rsi, signClass, trendMark } from '../format.js';

// What the user picked survives switching to Settings and back.
const ui = { filter: 'all', sort: 'rsi-asc', query: '' };

const FILTERS = [
  { id: 'all', label: 'All', test: () => true },
  { id: 'range', label: 'In range', test: (r) => r.inRange === true },
  { id: 'level', label: 'At level', test: (r) => !!(r.level && r.level.atLevel) },
  { id: 'div', label: 'Divergence', test: (r) => !!r.divergence },
  { id: 'up', label: 'Uptrend', test: (r) => r.trend === 'up' },
];

const bySymbol = (a, b) => a.symbol.localeCompare(b.symbol);
const nullsLast = (get, dir) => (a, b) => {
  const x = get(a), y = get(b);
  if (x == null && y == null) return bySymbol(a, b);
  if (x == null) return 1;
  if (y == null) return -1;
  return (x - y) * dir || bySymbol(a, b);
};
const SORTS = [
  { id: 'rsi-asc', label: 'RSI, lowest first', cmp: nullsLast((r) => r.rsi, 1) },
  { id: 'rsi-desc', label: 'RSI, highest first', cmp: nullsLast((r) => r.rsi, -1) },
  { id: 'd1', label: '1 day change', cmp: nullsLast((r) => r.changes['1d'], -1) },
  { id: 'd7', label: '7 day change', cmp: nullsLast((r) => r.changes['7d'], -1) },
  { id: 'symbol', label: 'Name', cmp: bySymbol },
];

function coinCard(row, meta) {
  const limit = meta.alertLimit ? String(meta.alertLimit) : '∞';
  const flags = [];
  if (row.inRange) flags.push(h('span', { class: 'flag on' }, 'In range'));
  if (row.level && row.level.atLevel) {
    flags.push(row.level.ok
      ? h('span', { class: 'flag on' }, 'At level, passes every rule')
      : h('span', { class: 'flag skip' }, `At level, skipped: ${row.level.reason}`));
  }
  if (row.divergence) {
    const d = row.divergence;
    flags.push(h('span', { class: 'flag div' },
      `Bullish divergence · RSI ${rsi(d.prevRsi, 1)} → ${rsi(d.rsi, 1)} · ${d.candlesAgo} candle${d.candlesAgo === 1 ? '' : 's'} ago`));
  }
  const sent = row.alerts || {};
  for (const [key, label] of [['range', 'Range'], ['level', 'Level'], ['divergence', 'Divergence']]) {
    if (sent[key] > 0) flags.push(h('span', { class: 'flag' }, `${label} pushes ${sent[key]}/${limit}`));
  }

  const frames = row.frames.map((f) => {
    const t = trendMark(f.trend);
    return h('span', { class: f.interval === row.interval ? 'num own' : 'num' },
      `${f.interval} ${rsi(f.rsi, 1)} `, h('span', { class: t.cls, title: t.label }, t.text));
  });
  const moves = Object.entries(row.changes).map(([label, value]) =>
    h('span', { class: `num ${signClass(value)}` }, `${label} ${pct(value)}`));

  return h('article', { class: row.inRange ? 'coin in-range' : 'coin' },
    h('div', { class: 'name' }, row.symbol.replace(/USDT$/, ''),
      h('small', null, `${row.interval} · RSI ${row.period} · ${row.low}–${row.high}`),
      row.source === 'top' ? h('span', { class: 'tag' }, 'TOP') : null,
      row.source === 'override' ? h('span', { class: 'tag' }, 'CUSTOM') : null),
    h('div', { class: 'price num' }, price(row.price)),
    h('div', { class: 'rsi num' }, rsi(row.rsi), h('small', null, 'RSI')),
    h('div', { class: 'frames' }, frames),
    h('div', { class: 'moves' }, moves),
    flags.length ? h('div', { class: 'flags' }, flags) : null);
}

export const coinsView = {
  id: 'coins',
  label: 'Coins',
  mount(root, ctx) {
    const banner = h('div');
    const status = h('div', { class: 'status' });
    const search = h('input', {
      type: 'search', placeholder: 'Search a coin', 'aria-label': 'Search a coin', value: ui.query,
      oninput: () => { ui.query = search.value.trim().toUpperCase(); draw(); },
    });
    const sort = h('select', {
      'aria-label': 'Sort', value: ui.sort,
      onchange: () => { ui.sort = sort.value; draw(); },
    }, SORTS.map((s) => h('option', { value: s.id }, s.label)));
    const filters = h('div', { class: 'filters', role: 'group', 'aria-label': 'Filter' });
    const list = h('div', { class: 'list' });
    root.append(banner, status, h('div', { class: 'controls' }, search, sort), filters, list);

    let data = null;

    function drawStatus() {
      const { meta, fearGreed } = data;
      clear(status);
      if (fearGreed) {
        const bits = [`${fearGreed.label}`];
        if (fearGreed.yesterday != null) bits.push(`yesterday ${fearGreed.yesterday}`);
        if (fearGreed.weekAgo != null) bits.push(`last week ${fearGreed.weekAgo}`);
        status.append(h('span', { class: `fg ${fearClass(fearGreed.value)}`, title: 'Crypto Fear & Greed Index' },
          h('b', { class: 'num' }, fearGreed.value), bits.join(' · ')));
      }
      const age = meta.updatedAt == null ? null : meta.now - meta.updatedAt;
      const progress = meta.refreshing ? ` · refreshing ${meta.progress[0]}/${meta.progress[1]}` : '';
      status.append(h('span', null, `Table updated ${ago(age)}${progress}`));
      status.append(h('span', { class: meta.engineStale ? 'down' : '' },
        `Alerts last checked ${ago(meta.engineLastRun == null ? null : meta.now - meta.engineLastRun)}`));
      if (meta.failed) status.append(h('span', null, `${meta.failed} coin${meta.failed === 1 ? '' : 's'} could not be read`));
      status.append(h('button', { class: 'link', onclick: refreshNow }, 'Refresh now'));

      clear(banner);
      if (meta.paused) banner.append(h('p', { class: 'warn' }, 'Notifications are paused. Coins are still checked, nothing is pushed.'));
      if (meta.error) banner.append(h('p', { class: 'warn err' }, meta.error));
    }

    async function refreshNow() {
      try {
        await api('/api/refresh', { method: 'POST' });
        ctx.pollSoon();
      } catch (err) {
        ctx.toast(err.message);
      }
    }

    function drawFilters() {
      clear(filters);
      for (const f of FILTERS) {
        const n = data.rows.filter(f.test).length;
        filters.append(h('button', {
          class: 'filter', 'aria-pressed': String(ui.filter === f.id),
          onclick: () => { ui.filter = f.id; draw(); },
        }, f.label, h('span', { class: 'n num' }, n)));
      }
    }

    function drawList() {
      const test = FILTERS.find((f) => f.id === ui.filter).test;
      const cmp = SORTS.find((s) => s.id === ui.sort).cmp;
      const rows = data.rows
        .filter((r) => test(r) && (!ui.query || r.symbol.includes(ui.query)))
        .sort(cmp);
      clear(list);
      if (!rows.length) {
        list.append(h('p', { class: 'empty' },
          data.rows.length ? 'No coin matches.' : 'The first table is being built. This takes a few minutes.'));
        return;
      }
      for (const row of rows) list.append(coinCard(row, data.meta));
    }

    function draw() {
      if (!data) return;
      drawStatus();
      drawFilters();
      drawList();
    }

    return {
      update(next) { data = next; draw(); },
      destroy() {},
    };
  },
};
