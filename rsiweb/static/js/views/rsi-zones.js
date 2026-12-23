import { h } from '../dom.js';

// The RSI heatmap bar: one chip per RSI zone with how many coins sit in it. A chip is a filter.
// The zone comes from the coin's own RSI (the number on its card), so chip and card never disagree.
// Each zone starts at `from` and runs up to, but not including, the next one: 30 is Hidden Bullish, not Oversold.

export const ZONES = [
  { id: 'extreme-oversold', name: 'Extreme oversold', from: 0 },
  { id: 'oversold', name: 'Oversold (Price Action)', from: 20 },
  { id: 'hidden-bullish', name: 'Hidden Bullish zone', from: 30 },
  { id: 'neutral', name: 'Neutral', from: 40 },
  { id: 'v1', name: 'V1 zone', from: 50 },
  { id: 'strong', name: 'Strong', from: 60 },
  { id: 'overbought', name: 'Overbought', from: 70 },
].map((zone, i, all) => ({ ...zone, index: i, to: i + 1 < all.length ? all[i + 1].from : null }));

export const ALL_ZONES = 'all';

export function zoneRange(zone) {
  return zone.to == null ? `${zone.from}+` : `${zone.from}–${zone.to}`;
}

// The zone an RSI value falls in, or null when there is no RSI. The card shows two decimals, so the zone is
// decided on that same rounded number (29.996 shows as 30.00 and counts as 30).
export function zoneOf(rsi) {
  if (rsi == null || Number.isNaN(rsi) || rsi < 0) return null;
  const shown = Math.round(rsi * 100) / 100;
  return ZONES.find((z) => shown >= z.from && (z.to == null || shown < z.to)) || null;
}

export function zoneLabel(id) {
  const zone = ZONES.find((z) => z.id === id);
  return zone ? `${zone.name} ${zoneRange(zone)}` : 'All coins';
}

// The chips are built once and only their numbers and pressed state change, so a keyboard user keeps focus
// on the chip they just pressed. `onPick(id)` is called with a zone id or ALL_ZONES.
export function makeZoneBar(onPick) {
  const counts = new Map();
  const buttons = new Map();

  function chip(id, name, range, dot, title) {
    const n = h('b', { class: 'num' }, '0');
    const button = h('button', {
      class: 'zone', type: 'button', 'aria-pressed': 'false', title, onclick: () => onPick(id),
    }, dot, h('span', { class: 'zone-name' }, name), range ? h('span', { class: 'zone-range' }, range) : null, n);
    counts.set(id, n);
    buttons.set(id, button);
    return button;
  }

  const el = h('div', { class: 'zones', role: 'group', 'aria-label': 'Filter the coins by RSI zone' },
    chip(ALL_ZONES, 'All coins', null, null, 'Every coin, whatever its RSI'),
    ZONES.map((z) => chip(
      z.id, z.name, zoneRange(z), h('span', { class: `zone-dot z${z.index}`, 'aria-hidden': 'true' }),
      `RSI ${zoneRange(z).replace('–', ' to ')} on each coin's own chart timeframe`)));

  return {
    el,
    // `rows` = the coins that pass the other filters; `selected` = the zone id (or ALL_ZONES) that is on.
    update(rows, selected) {
      const tally = new Map(ZONES.map((z) => [z.id, 0]));
      for (const row of rows) {
        const zone = zoneOf(row.rsi);
        if (zone) tally.set(zone.id, tally.get(zone.id) + 1);
      }
      counts.get(ALL_ZONES).textContent = String(rows.length);
      for (const z of ZONES) counts.get(z.id).textContent = String(tally.get(z.id));
      for (const [id, button] of buttons) {
        button.setAttribute('aria-pressed', String(id === selected));
        const none = id !== ALL_ZONES && tally.get(id) === 0;
        button.classList.toggle('none', none);
      }
    },
  };
}
