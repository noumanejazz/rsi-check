import { h, clear, copyText } from '../dom.js';
import { ago, change, price, rsi, trendMark } from '../format.js';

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

function cell(label, ...value) {
  return h('div', { class: 's-cell' }, h('span', { class: 'tf' }, label), ...value);
}

function coinCard(coin, strategy, copySymbol) {
  const gain = change(coin.gain7d);
  const limit = strategy.limit ? String(strategy.limit) : '∞';
  return h('article', { class: 'scard' },
    h('header', { class: 'cc-head' },
      h('h3', { class: 'cc-name' }, h('button', {
        class: 'cc-copy', type: 'button', title: `Click to copy ${coin.symbol}`, 'aria-label': `Copy ${coin.symbol}`,
        onclick: () => copySymbol(coin.symbol),
      }, coin.symbol.replace(/USDT$/, ''))),
      h('div', { class: 'cc-price num', title: 'Last price' }, price(coin.price))),
    h('span', { class: 'buy-badge', title: 'Every rule of this strategy holds right now' }, '✅ READY · BUY SIGNAL'),
    h('div', { class: 's-cells' },
      cell('1h RSI', h('b', { class: 'num' }, rsi(coin.rsi1h))),
      cell('30m RSI', h('b', { class: 'num' }, rsi(coin.rsi30m))),
      cell('1h trend', trendText(coin.trend1h)),
      cell('1d trend', trendText(coin.trend1d)),
      cell('7d gain', h('b', { class: `num ${gain.cls}` }, gain.arrow ? `${gain.arrow} ${gain.text}` : gain.text))),
    coin.pushes > 0 ? h('p', { class: 'muted s-pushes', title: 'Pushes already sent to your phone for this coin while the signal holds' },
      `Pushes sent: ${coin.pushes}/${limit}`) : null);
}

export const strategiesView = {
  id: 'strategies',
  label: 'Strategies',
  mount(root, ctx) {
    const body = h('div');
    root.append(
      h('p', { class: 'muted intro' }, 'Each strategy lists the coins that follow all of its rules right now. A coin on a list is a buy signal. Turn on its phone push in Settings.'),
      body);

    async function copySymbol(symbol) {
      ctx.toast((await copyText(symbol)) ? `Copied ${symbol}` : `Could not copy ${symbol}`);
    }

    function section(strategy, data) {
      const { meta } = data;
      const state = pushState(strategy, meta);
      const n = strategy.coins.length;
      const age = meta.updatedAt == null ? null : meta.now - meta.updatedAt;
      const empty = data.rows.length
        ? `No coin follows ${strategy.name} right now. The list is checked every time the table refreshes${meta.refreshMinutes ? ` (every ${meta.refreshMinutes} min)` : ''}.`
        : 'The coins are still being read.';
      return h('section', { class: 'card strat' },
        h('header', { class: 'strat-head' },
          h('div', null,
            h('h2', null, strategy.name),
            h('p', { class: 'muted s-count' }, `${n} coin${n === 1 ? '' : 's'} ready · table updated ${ago(age)}`)),
          h('a', { class: state.on ? 'push-state on' : 'push-state', href: '#settings', title: 'Open Settings' }, state.text)),
        h('ul', { class: 'rules', 'aria-label': `${strategy.name} rules, all must hold` }, strategy.rules.map((r) => h('li', null, r))),
        n ? h('div', { class: 'strat-grid' }, strategy.coins.map((c) => coinCard(c, strategy, copySymbol)))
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
