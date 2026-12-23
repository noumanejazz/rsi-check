import { h, clear, copyText } from '../dom.js';
import { coinIcon } from '../coin-icon.js';
import { chartLinks, copyChartLink } from '../tradingview.js';
import { ago, change, price, rsi, trendMark } from '../format.js';
import { staleBadge } from '../freshness.js';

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

function gainCell(value) {
  const gain = change(value);
  return cell('7d gain', h('b', { class: `num ${gain.cls}` }, gain.arrow ? `${gain.arrow} ${gain.text}` : gain.text));
}

// SMC: the 1h RSI is in its band and the latest 1h candle made a real lower low while the RSI is higher than at the previous low
// and rising. READY on those; a green BUY SIGNAL when the 30m RSI is above the 1h RSI as well.
function smcCard(coin, strategy, copySymbol, copyLink, meta) {
  const buy = coin.status === 'buy';
  return h('article', { class: `scard ${buy ? 'buy' : 'ready'}` },
    head(coin, copySymbol),
    h('div', { class: 's-top' },
      h('div', { class: 's-badges' },
        buy
          ? h('span', { class: 'status-badge buy-badge', title: 'Lower low with a rising RSI, and the 30m RSI is above the 1h RSI' }, '✅ BUY SIGNAL')
          : h('span', { class: 'status-badge ready-badge', title: 'Lower low with a rising RSI; the 30m RSI is not above the 1h RSI yet' }, '⏳ READY'),
        staleBadge(coin.updatedAt, meta)),
      chartLinks(coin.symbol, 'spot', copyLink)),
    h('div', { class: 's-cells' },
      cell('1h RSI', h('b', { class: 'num' }, rsi(coin.rsi1h))),
      cell('30m RSI', h('b', { class: 'num' }, rsi(coin.rsi30m))),
      cell('Previous low', h('b', null, `${coin.prevAgo} candles ago`)),
      cell('RSI low', h('b', { class: 'num', title: 'RSI at the previous low, then now' }, `${rsi(coin.prevRsi, 1)} → ${rsi(coin.rsi1h, 1)}`)),
      cell('Price low', h('b', { class: 'num', title: 'Candle low at the previous low, then now' }, `${price(coin.prevLow)} → ${price(coin.low)}`)),
      gainCell(coin.gain7d)),
    pushes(coin, strategy));
}

function coinCard(coin, strategy, copySymbol, copyLink, meta) {
  if (strategy.id === 'smc') return smcCard(coin, strategy, copySymbol, copyLink, meta);
  const buy = coin.status === 'buy';
  return h('article', { class: `scard ${buy ? 'buy' : 'ready'}` },
    head(coin, copySymbol),
    h('div', { class: 's-top' },
      h('div', { class: 's-badges' },
        buy
          ? h('span', { class: 'status-badge buy-badge', title: 'All five conditions hold, Heiken Ashi included' }, '✅ BUY SIGNAL')
          : h('span', { class: 'status-badge ready-badge', title: 'The four rules hold; the Heiken Ashi candle is not green on both 1h and 30m yet' }, '⏳ READY'),
        staleBadge(coin.updatedAt, meta)),
      chartLinks(coin.symbol, 'spot', copyLink)),
    h('div', { class: 's-cells' },
      cell('1h RSI', h('b', { class: 'num' }, rsi(coin.rsi1h))),
      cell('30m RSI', h('b', { class: 'num' }, rsi(coin.rsi30m))),
      cell('1h trend', trendText(coin.trend1h)),
      cell('1d trend', trendText(coin.trend1d)),
      gainCell(coin.gain7d)),
    haBlock(coin),
    pushes(coin, strategy));
}

export const strategiesView = {
  id: 'strategies',
  label: 'Strategies',
  mount(root, ctx) {
    const body = h('div');
    root.append(
      h('p', { class: 'muted intro' }, 'Each strategy lists the coins that follow its rules right now. V1 Scalping shows READY when its main rules hold and a green BUY SIGNAL when every condition does; SMC shows READY on the candle that makes the lower low and a green BUY SIGNAL when the 30m RSI is above the 1h RSI too. Turn on a strategy\'s phone push in Settings.'),
      body);

    const copyLink = (symbol, url) => copyChartLink(ctx.toast, symbol, url);

    async function copySymbol(symbol) {
      ctx.toast((await copyText(symbol)) ? `Copied ${symbol}` : `Could not copy ${symbol}`);
    }

    function section(strategy, data) {
      const { meta } = data;
      const state = pushState(strategy, meta);
      const n = strategy.coins.length;
      const buys = strategy.coins.filter((c) => c.status === 'buy').length;
      const tally = n && strategy.coins[0].status !== undefined ? ` (${buys} buy, ${n - buys} ready)` : '';
      const age = meta.updatedAt == null ? null : meta.now - meta.updatedAt;
      const empty = data.rows.length
        ? `No coin follows ${strategy.name} right now. The list is checked every time the table refreshes${meta.refreshMinutes ? ` (every ${meta.refreshMinutes} min)` : ''}.`
        : 'The coins are still being read.';
      return h('section', { class: 'card strat' },
        h('header', { class: 'strat-head' },
          h('div', null,
            h('h2', null, strategy.name),
            h('p', { class: 'muted s-count' }, `${n} coin${n === 1 ? '' : 's'}${tally} · table updated ${ago(age)}`)),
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
        if (!list.length) body.append(h('p', { class: 'empty' }, 'No strategies to show yet.'));
        for (const strategy of list) body.append(section(strategy, data));
      },
      destroy() {},
    };
  },
};
