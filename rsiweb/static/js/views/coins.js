import { h, clear, copyText } from '../dom.js';
import { api } from '../api.js';
import { ago } from '../format.js';
import { compactCard, detailCard } from './coin-card.js';
import { copyChartLink } from '../tradingview.js';
import { makeLegend } from './coins-legend.js';
import { ALL_ZONES, makeZoneBar, zoneLabel, zoneOf } from './rsi-zones.js';

// What the user picked survives switching to Settings and back.
const ui = { filter: 'all', zone: ALL_ZONES, sort: 'rsi-asc', query: '' };

// The summary tiles double as filters. `accent` ties a tile to the colour its cards use.
const FILTERS = [
  { id: 'all', label: 'All coins', accent: 'all', sub: () => 'being watched', test: () => true },
  { id: 'range', label: 'In alert range', accent: 'alert', sub: () => 'RSI inside its range', test: (r) => r.inRange === true },
  {
    id: 'level', label: 'At RSI level', accent: 'level',
    sub: (m) => (m.levelAlert === false ? 'level alert is off' : `RSI ${m.level} ± ${m.tolerance}`),
    test: (r) => !!(r.level && r.level.atLevel),
  },
  { id: 'div', label: 'Bullish divergence', accent: 'signal', sub: () => 'lower low, higher RSI low', test: (r) => !!r.divergence },
  { id: 'up', label: 'Uptrend', accent: 'up', sub: (m) => `price above EMA ${m.trendEma || 200} on ${m.trendInterval || '4h'}`, test: (r) => r.trend === 'up' },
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
  { id: 'd1', label: '1 day change, biggest rise', cmp: nullsLast((r) => r.changes['1d'], -1) },
  { id: 'd1-down', label: '1 day change, biggest fall', cmp: nullsLast((r) => r.changes['1d'], 1) },
  { id: 'd7', label: '7 day change, biggest rise', cmp: nullsLast((r) => r.changes['7d'], -1) },
  { id: 'symbol', label: 'Name A to Z', cmp: bySymbol },
];

export const coinsView = {
  id: 'coins',
  label: 'Coins',
  mount(root, ctx) {
    const banner = h('div');
    const status = h('div', { class: 'status' });
    const tiles = h('div', { class: 'tiles', role: 'group', 'aria-label': 'Filter the coins' });
    const legend = makeLegend();
    const search = h('input', {
      type: 'search', placeholder: 'Search a coin', 'aria-label': 'Search a coin', value: ui.query,
      oninput: () => { ui.query = search.value.trim().toUpperCase(); drawZones(); drawList(); drawCount(); },
    });
    const sort = h('select', {
      'aria-label': 'Sort', value: ui.sort,
      onchange: () => { ui.sort = sort.value; drawList(); },
    }, SORTS.map((s) => h('option', { value: s.id }, s.label)));
    const zones = makeZoneBar((id) => { ui.zone = id; drawZones(); drawList(); drawCount(); });
    const count = h('p', { class: 'count muted', role: 'status' });
    const list = h('div', { class: 'coin-grid compact' });

    // The cards are small (name, price, trend). The full card only opens, in this dialog, from the icon on a card.
    // The close button stays put; only the card inside is redrawn when a refresh brings new numbers.
    let openSymbol = null;
    const holder = h('div');
    const detail = h('dialog', { class: 'detail-dialog', 'aria-label': 'Coin details' },
      h('div', { class: 'detail-bar' },
        h('button', { class: 'close-btn', type: 'button', 'aria-label': 'Close', onclick: closeDetail }, '×')),
      holder);
    detail.addEventListener('click', (event) => { if (event.target === detail) closeDetail(); });
    detail.addEventListener('close', () => { openSymbol = null; });
    root.append(banner, tiles, zones.el, status, h('div', { class: 'controls' }, search, sort),
      h('div', { class: 'count-row' }, count, legend.button), list, legend.dialog, detail);

    let data = null;

    function drawStatus() {
      const { meta } = data;
      clear(status);
      const age = meta.updatedAt == null ? null : meta.now - meta.updatedAt;
      if (meta.refreshing) {
        const [done, total] = meta.progress;
        const elapsed = meta.passStartedAt == null ? 0 : meta.now - meta.passStartedAt;
        const left = done >= 5 && elapsed > 0 ? (elapsed / done) * (total - done) : null;
        const eta = left == null ? '' : left < 60 ? ', under a minute left' : `, about ${Math.round(left / 60)} min left`;
        status.append(h('span', { class: 'refreshing' },
          h('progress', { max: total, value: done, 'aria-label': 'Reading the coins' }),
          age == null ? `Reading the coins for the first time: ${done} of ${total}${eta}`
            : `Table updated ${ago(age)} · refreshing ${done} of ${total}${eta}`));
      } else {
        status.append(h('span', null, `Table updated ${ago(age)}`));
      }
      const every = meta.refreshMinutes ? ` · every ${meta.refreshMinutes} min` : '';
      const took = meta.cycleSeconds != null ? ` (took ${Math.round(meta.cycleSeconds)} s)` : '';
      status.append(h('span', { class: meta.engineStale ? 'down' : '',
        title: 'One run reads every coin, sends the phone alerts and refreshes this page. Red = it missed three runs in a row.' },
      `Alerts last checked ${ago(meta.engineLastRun == null ? null : meta.now - meta.engineLastRun)}${took}${every}`));
      if (meta.failed) status.append(h('span', null, `${meta.failed} coin${meta.failed === 1 ? '' : 's'} could not be read`));
      status.append(h('button', { class: 'link', onclick: refreshNow }, 'Refresh now'));

      clear(banner);
      if (meta.error) banner.append(h('p', { class: 'warn err' }, meta.error));
    }

    // Clicking a coin's name copies its pair, like BTCUSDT.
    const copyLink = (symbol, url) => copyChartLink(ctx.toast, symbol, url);

    async function copySymbol(symbol) {
      ctx.toast((await copyText(symbol)) ? `Copied ${symbol}` : `Could not copy ${symbol}`);
    }

    async function refreshNow() {
      try {
        await api('/api/refresh', { method: 'POST' });
        ctx.pollSoon();
      } catch (err) {
        ctx.toast(err.message);
      }
    }

    function drawTiles() {
      clear(tiles);
      for (const f of FILTERS) {
        const n = data.rows.filter(f.test).length;
        tiles.append(h('button', {
          class: `tile acc-${f.accent}`, type: 'button', 'aria-pressed': String(ui.filter === f.id),
          onclick: () => { ui.filter = f.id; drawTiles(); drawZones(); drawList(); drawCount(); },
        }, h('span', { class: 'tile-n num' }, n), h('span', { class: 'tile-l' }, f.label), h('span', { class: 'tile-s' }, f.sub(data.meta))));
      }
    }

    // The coins that pass the tile and the search. The zone chips count these, so a chip's number is what you get.
    function beforeZone() {
      const test = FILTERS.find((f) => f.id === ui.filter).test;
      return data.rows.filter((r) => test(r) && (!ui.query || r.symbol.includes(ui.query)));
    }

    function drawZones() {
      zones.update(beforeZone(), ui.zone);
    }

    function visible() {
      const cmp = SORTS.find((s) => s.id === ui.sort).cmp;
      const rows = beforeZone();
      const inZone = ui.zone === ALL_ZONES ? rows : rows.filter((r) => { const z = zoneOf(r.rsi); return z && z.id === ui.zone; });
      return inZone.sort(cmp);
    }

    function drawCount() {
      const shown = visible().length;
      const filter = FILTERS.find((f) => f.id === ui.filter);
      count.textContent = `Showing ${shown} of ${data.rows.length} coins` + (ui.filter === 'all' ? '' : ` · ${filter.label}`)
        + (ui.zone === ALL_ZONES ? '' : ` · RSI ${zoneLabel(ui.zone)}`);
    }

    function openDetail(symbol) {
      openSymbol = symbol;
      drawDetail();
      if (openSymbol && !detail.open) detail.showModal();
    }

    function closeDetail() {
      openSymbol = null;
      detail.close();
    }

    function drawDetail() {
      clear(holder);
      const row = openSymbol && data.rows.find((r) => r.symbol === openSymbol);
      if (!row) {
        openSymbol = null;
        if (detail.open) detail.close();
        return;
      }
      holder.append(detailCard(row, data.meta, copySymbol, copyLink));
    }

    function drawList() {
      const rows = visible();
      clear(list);
      if (!rows.length) {
        list.append(h('p', { class: 'empty' },
          data.rows.length ? 'No coin matches.' : 'The coins are being read. They appear here as each one is done.'));
        return;
      }
      for (const row of rows) list.append(compactCard(row, data.meta, copySymbol, openDetail, copyLink));
    }

    return {
      update(next) {
        data = next;
        legend.update(data.meta);
        drawStatus();
        drawTiles();
        drawZones();
        drawCount();
        drawList();
        if (openSymbol) drawDetail();
      },
      destroy() {},
    };
  },
};
