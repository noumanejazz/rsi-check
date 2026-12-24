import { h, clear, copyText } from '../dom.js';
import { coinIcon } from '../coin-icon.js';
import { chartLinks, copyChartLink } from '../tradingview.js';
import { ago, change, pct, price, rsi, trendMark } from '../format.js';
import { staleBadge } from '../freshness.js';
import { EXTERNAL, icon } from '../icons.js';

// The Strategies page: each strategy with its rules, and the coins that follow every rule right now. A coin on the
// list is a buy signal (all rules hold). The server decides which coins; this page only draws them (`data.strategies`).

function pushState(strategy, meta) {
  const p = strategy.push;
  if (p.on) return { on: true, text: meta.paused ? 'Phone push on, but notifications are paused' : 'Phone push on' };
  if (!p.strategies) return { on: false, text: 'Phone push off: turn on Strategy pushes in Settings' };
  return { on: false, text: `Phone push off: turn on ${strategy.name} in Settings` };
}

function trendText(trend) {
  const t = trendMark(trend);
  return h('b', { class: t.cls }, trend ? `${t.text} ${trend === 'up' ? 'Up' : 'Down'}` : 'No data');
}

// The smoothed Heiken Ashi candle of one timeframe, as the indicator colours it: lime = green, red = red.
function haWord(green) {
  if (green === true) return h('b', { class: 'up' }, '▲ Green');
  if (green === false) return h('b', { class: 'down' }, '▼ Red');
  return h('b', { class: 'muted' }, 'n/a');
}

function haBlock(coin) {
  return h('div', { class: 'ha' },
    h('div', { class: 'ha-title' }, 'Smoothed Heiken Ashi'),
    h('div', { class: 's-cells' }, cell('1h candle', haWord(coin.ha1h)), cell('30m candle', haWord(coin.ha30m))));
}

function cell(label, ...value) {
  return h('div', { class: 's-cell' }, h('span', { class: 'tf' }, label), ...value);
}

function head(coin, copySymbol) {
  return h('header', { class: 'cc-head' },
    h('h3', { class: 'cc-name' }, coinIcon(coin.symbol, 26), h('button', {
      class: 'cc-copy', type: 'button', title: `Click to copy ${coin.symbol}`, 'aria-label': `Copy ${coin.symbol}`,
      onclick: () => copySymbol(coin.symbol),
    }, coin.symbol.replace(/USDT$/, ''))),
    h('div', { class: 'cc-price num', title: 'Last price' }, price(coin.price)));
}

function pushes(coin, strategy) {
  const limit = strategy.limit ? String(strategy.limit) : '∞';
  return coin.pushes > 0 ? h('p', { class: 'muted s-pushes', title: 'Pushes already sent to your phone for this coin while the signal holds' },
    `Pushes sent: ${coin.pushes}/${limit}`) : null;
}

// Is the 1h RSI rising? A BUY needs it to be: a coin whose RSI is in the band but turning down stays READY. Arrow and word,
// no colour (green / red stay price direction).
function rsiMoveCell(coin) {
  if (coin.rsiRising == null) return cell('1h RSI move', h('b', { class: 'muted' }, 'n/a'));
  const was = coin.rsiPrev1h == null ? null : h('small', { class: 'muted' }, ` was ${rsi(coin.rsiPrev1h, 1)}`);
  return cell('1h RSI move', h('b', { title: "The latest 1h RSI against the previous 1h candle's RSI" },
    coin.rsiRising ? '▲ Rising' : '▼ Falling'), was);
}

function gainCell(value) {
  const gain = change(value);
  return cell('7d gain', h('b', { class: `num ${gain.cls}` }, gain.arrow ? `${gain.arrow} ${gain.text}` : gain.text));
}

// SMC: the 1h RSI is in its band, the latest 1h candle made a real lower low and the RSI is higher than at the previous low = READY.
// A green BUY SIGNAL when the RSI is also rising on this candle (coin.rising) AND the 30m RSI is above the 1h RSI.
function smcCard(coin, strategy, copySymbol, copyLink, meta) {
  const buy = coin.status === 'buy';
  return h('article', { class: `scard ${buy ? 'buy' : 'ready'}` },
    head(coin, copySymbol),
    h('div', { class: 's-top' },
      h('div', { class: 's-badges' },
        buy
          ? h('span', { class: 'status-badge buy-badge', title: 'Lower low with a higher RSI, the RSI is rising on this candle, and the 30m RSI is above the 1h RSI' }, '✅ BUY SIGNAL')
          : h('span', { class: 'status-badge ready-badge', title: 'Lower low with a higher RSI than at the previous low. Not a BUY yet: it needs the RSI rising on this candle and the 30m RSI above the 1h RSI' }, '⏳ READY'),
        staleBadge(coin.updatedAt, meta)),
      chartLinks(coin.symbol, 'spot', copyLink)),
    h('div', { class: 's-cells' },
      cell('1h RSI', h('b', { class: 'num' }, rsi(coin.rsi1h))),
      cell('30m RSI', h('b', { class: 'num' }, rsi(coin.rsi30m))),
      cell('Previous low', h('b', null, `${coin.prevAgo} candles ago`)),
      cell('RSI low', h('b', { class: 'num', title: 'RSI at the previous low, then now' }, `${rsi(coin.prevRsi, 1)} → ${rsi(coin.rsi1h, 1)}`)),
      cell('RSI on this candle', h('b', { title: 'Needed for BUY: the 1h RSI is higher than on the candle before' },
        coin.rising ? '▲ Rising' : '▼ Not rising')),
      cell('Price low', h('b', { class: 'num', title: 'Candle low at the previous low, then now' }, `${price(coin.prevLow)} → ${price(coin.low)}`)),
      gainCell(coin.gain7d)),
    pushes(coin, strategy));
}

// Order Block: price is back in a fresh strong 1h order block (first retest, no close under the zone) = READY. A green BUY SIGNAL when
// this candle is the confirmation (green, in the zone, closing at or above its bottom), the 1h RSI is rising and the 30m RSI is above it.
function obCard(coin, strategy, copySymbol, copyLink, meta) {
  const buy = coin.status === 'buy';
  const fromTop = coin.price != null && coin.top ? (coin.price / coin.top - 1) * 100 : null;
  return h('article', { class: `scard ${buy ? 'buy' : 'ready'}` },
    head(coin, copySymbol),
    h('div', { class: 's-top' },
      h('div', { class: 's-badges' },
        buy
          ? h('span', { class: 'status-badge buy-badge', title: 'Back in a strong order block, this candle is the green confirmation in the zone, the 1h RSI is rising and the 30m RSI is above it' }, '✅ BUY SIGNAL')
          : h('span', { class: 'status-badge ready-badge', title: 'Back in a strong order block. Not a BUY yet: it needs a green candle in the zone, the 1h RSI rising and the 30m RSI above the 1h RSI' }, '⏳ READY'),
        staleBadge(coin.updatedAt, meta)),
      chartLinks(coin.symbol, 'spot', copyLink)),
    h('div', { class: 's-cells' },
      cell('Zone', h('b', { class: 'num', title: "The block candle's body (only its top part when the body is very big)" }, `${price(coin.bottom)} – ${price(coin.top)}`)),
      cell('Stop', h('b', { class: 'num', title: 'A low under the zone breaks the block' }, `under ${price(coin.bottom)}`)),
      cell('Price vs zone top', h('b', { class: 'num' }, pct(fromTop))),
      cell('Touched', h('b', null, coin.touchAgo ? `${coin.touchAgo} candle${coin.touchAgo === 1 ? '' : 's'} ago` : 'This candle')),
      cell('Block', h('b', null, `${coin.blockAgo} candles ago`)),
      cell('Move', h('b', { class: 'num', title: 'How far above the zone the break of structure closed' }, pct(coin.movePct))),
      cell('1h RSI', h('b', { class: 'num' }, rsi(coin.rsi1h))),
      cell('30m RSI', h('b', { class: 'num' }, rsi(coin.rsi30m))),
      cell('This candle', h('b', { title: 'Needed for BUY: green, trading in the zone, closing at or above its bottom' },
        coin.reclaim ? '▲ Green in the zone' : 'Not yet')),
      cell('RSI on this candle', h('b', { title: 'Needed for BUY: the 1h RSI is higher than on the candle before' },
        coin.rising ? '▲ Rising' : '▼ Not rising'))),
    pushes(coin, strategy));
}

// The coin's liquidation heatmap on Coinglass, in a new tab: the owner checks liquidation by hand (the strategy does not).
function liquidationLink(symbol) {
  const coin = symbol.replace(/USDT$/, '');
  return h('a', {
    class: 'btn liq-link', href: `https://www.coinglass.com/pro/futures/LiquidationHeatMap?coin=${encodeURIComponent(coin)}`,
    target: '_blank', rel: 'noopener noreferrer', title: 'Open the liquidation heatmap on Coinglass (new tab)',
  }, icon(EXTERNAL, 14), 'Liquidation map');
}

const PA_BADGES = {
  strong: ['status-badge buy-badge strong-badge', '💪 STRONG BUY', 'At the support, the 1d / 4h / 1h levels line up and the 4h market is sideways (ADX)'],
  buy: ['status-badge buy-badge', '✅ BUY SIGNAL', 'At the support and the 1d / 4h / 1h levels line up. STRONG BUY also needs a sideways 4h market (ADX)'],
  ready: ['status-badge ready-badge', '⏳ READY', 'At the support with the 1h RSI in its band, but the 1d / 4h / 1h levels do not line up'],
};

function zoneText(zone) {
  if (!zone) return h('b', { class: 'muted' }, 'None near');
  return h('b', { class: 'num', title: zone.kind === 'engulfing' ? 'A bullish engulfing candle' : 'A swing low' },
    `${price(zone.bottom)} – ${price(zone.top)}`, h('small', { class: 'muted' }, zone.kind === 'engulfing' ? ' engulfing' : ' swing'));
}

// Price Action: price at a 1d support (engulfing first) refined on 4h and 1h, 1h RSI in its band = READY; the three levels line up = BUY;
// the 4h market sideways too (ADX) = STRONG BUY.
function paCard(coin, strategy, copySymbol, copyLink, meta) {
  const [cls, text, title] = PA_BADGES[coin.status] || PA_BADGES.ready;
  const target = coin.resistance && coin.price ? (coin.resistance.bottom / coin.price - 1) * 100 : null;
  const levels = coin.aligned
    ? h('b', null, `▲ Line up (${pct(coin.spreadPct)})`)
    : h('b', null, coin.spreadPct == null ? 'A level is missing' : `Apart (${pct(coin.spreadPct)})`);
  const band = coin.band ? h('small', { class: 'muted' }, ` band ${coin.band[0]}–${coin.band[1]}`) : null;
  return h('article', { class: `scard ${coin.status === 'ready' ? 'ready' : 'buy'}${coin.status === 'strong' ? ' strong' : ''}` },
    head(coin, copySymbol),
    h('div', { class: 's-top' },
      h('div', { class: 's-badges' }, h('span', { class: cls, title }, text), staleBadge(coin.updatedAt, meta)),
      chartLinks(coin.symbol, 'spot', copyLink)),
    h('div', { class: 's-cells' },
      ...(coin.zones || []).map((z) => cell(`${z.interval} support`, zoneText(z.zone))),
      cell('Levels', levels),
      cell('4h ADX', h('b', { class: 'num', title: 'Under the setting = consolidation (sideways)' },
        coin.adx == null ? 'n/a' : `${coin.adx.toFixed(0)} · ${coin.consolidating ? 'Sideways' : 'Trending'}`)),
      cell('1h RSI', h('b', { class: 'num' }, rsi(coin.rsi1h)), band),
      cell('1d trend', trendText(coin.trends && coin.trends['1d'])),
      cell('4h trend', trendText(coin.trends && coin.trends['4h'])),
      cell('1h trend', trendText(coin.trends && coin.trends['1h'])),
      cell('Target', h('b', { class: 'num', title: 'The nearest 1d resistance above price' },
        coin.resistance ? `${price(coin.resistance.bottom)} (${pct(target)})` : 'None found')),
      cell('Stop', h('b', { class: 'num', title: 'A low under the support' }, coin.zone ? `under ${price(coin.zone.bottom)}` : '–'))),
    h('p', { class: 's-liq' }, liquidationLink(coin.symbol)),
    pushes(coin, strategy));
}

function coinCard(coin, strategy, copySymbol, copyLink, meta) {
  if (strategy.id === 'smc') return smcCard(coin, strategy, copySymbol, copyLink, meta);
  if (strategy.id === 'price_action') return paCard(coin, strategy, copySymbol, copyLink, meta);
  if (strategy.id === 'order_block') return obCard(coin, strategy, copySymbol, copyLink, meta);
  const buy = coin.status === 'buy';
  return h('article', { class: `scard ${buy ? 'buy' : 'ready'}` },
    head(coin, copySymbol),
    h('div', { class: 's-top' },
      h('div', { class: 's-badges' },
        buy
          ? h('span', { class: 'status-badge buy-badge', title: 'All six conditions hold: the 1h RSI is rising and the Heiken Ashi candle is green on 1h and 30m' }, '✅ BUY SIGNAL')
          : h('span', { class: 'status-badge ready-badge', title: 'The four rules hold; BUY also needs the 1h RSI rising and the Heiken Ashi candle green on both 1h and 30m' }, '⏳ READY'),
        staleBadge(coin.updatedAt, meta)),
      chartLinks(coin.symbol, 'spot', copyLink)),
    h('div', { class: 's-cells' },
      cell('1h RSI', h('b', { class: 'num' }, rsi(coin.rsi1h))),
      cell('30m RSI', h('b', { class: 'num' }, rsi(coin.rsi30m))),
      rsiMoveCell(coin),
      cell('1h trend', trendText(coin.trend1h)),
      cell('1d trend', trendText(coin.trend1d)),
      gainCell(coin.gain7d)),
    haBlock(coin),
    pushes(coin, strategy));
}

// One tile per strategy: its name, how many coins follow it (BUY / READY) and whether its phone push is on. Clicking it opens
// that strategy's page (#strategies/<id>): its rules and its coins.
function tally(strategy) {
  const n = strategy.coins.length;
  const buys = strategy.coins.filter((c) => c.status === 'buy' || c.status === 'strong').length;   // a STRONG BUY is a BUY too
  return { n, buys, ready: n - buys };
}

function tile(strategy, meta) {
  const { n, buys, ready } = tally(strategy);
  const state = pushState(strategy, meta);
  return h('a', { class: 'strat-tile', href: `#strategies/${strategy.id}`, 'aria-label': `${strategy.name}: ${n} coin${n === 1 ? '' : 's'}. Show them` },
    h('div', { class: 'tile-top' },
      h('h2', null, strategy.name),
      h('span', { class: state.on ? 'push-state on' : 'push-state', title: state.text }, state.on ? 'Push on' : 'Push off')),
    h('div', { class: 'tile-big num' }, String(n), h('small', { class: 'muted' }, n === 1 ? ' coin' : ' coins')),
    h('div', { class: 's-badges' },
      h('span', { class: 'status-badge buy-badge' }, `\u2705 ${buys} BUY`),
      h('span', { class: 'status-badge ready-badge' }, `\u23F3 ${ready} READY`)),
    h('span', { class: 'tile-go' }, 'Show the coins \u2192'));
}

export const strategiesView = {
  id: 'strategies',
  label: 'Strategies',
  mount(root, ctx) {
    const body = h('div');
    root.append(body);
    const picked = decodeURIComponent(location.hash.split('/')[1] || '');   // "#strategies/smc" -> "smc"

    const copyLink = (symbol, url) => copyChartLink(ctx.toast, symbol, url);

    async function copySymbol(symbol) {
      ctx.toast((await copyText(symbol)) ? `Copied ${symbol}` : `Could not copy ${symbol}`);
    }

    function section(strategy, data) {
      const { meta } = data;
      const state = pushState(strategy, meta);
      const { n, buys } = tally(strategy);
      const counts = n && strategy.coins[0].status !== undefined ? ` (${buys} buy, ${n - buys} ready)` : '';
      const age = meta.updatedAt == null ? null : meta.now - meta.updatedAt;
      const empty = data.rows.length
        ? `No coin follows ${strategy.name} right now. The list is checked every time the table refreshes${meta.refreshMinutes ? ` (every ${meta.refreshMinutes} min)` : ''}.`
        : 'The coins are still being read.';
      return h('section', { class: 'card strat' },
        h('header', { class: 'strat-head' },
          h('div', null,
            h('h2', null, strategy.name),
            h('p', { class: 'muted s-count' }, `${n} coin${n === 1 ? '' : 's'}${counts} \u00B7 table updated ${ago(age)}`)),
          h('a', { class: state.on ? 'push-state on' : 'push-state', href: '#settings', title: 'Open Settings' }, state.text)),
        h('ul', { class: 'rules', 'aria-label': `${strategy.name} rules, all must hold` }, strategy.rules.map((r) => h('li', null, r))),
        strategy.note ? h('p', { class: 'muted s-note' }, strategy.note) : null,
        n ? h('div', { class: 'strat-grid' }, strategy.coins.map((c) => coinCard(c, strategy, copySymbol, copyLink, meta)))
          : h('p', { class: 'empty' }, empty));
    }

    return {
      update(data) {
        clear(body);
        const list = data.strategies || [];
        if (!list.length) { body.append(h('p', { class: 'empty' }, 'No strategies to show yet.')); return; }
        const chosen = list.find((st) => st.id === picked);
        if (chosen) {   // one strategy: a way back, its rules and its coins
          body.append(h('a', { class: 'back-link', href: '#strategies' }, '\u2190 All strategies'), section(chosen, data));
          return;
        }
        body.append(
          h('p', { class: 'muted intro' }, 'Pick a strategy to see the coins that follow its rules right now. READY means its main rules hold; a green BUY means every condition does. Turn on a strategy\'s phone push in Settings.'),
          h('div', { class: 'strat-tiles' }, list.map((st) => tile(st, data.meta))));
      },
      destroy() {},
    };
  },
};
