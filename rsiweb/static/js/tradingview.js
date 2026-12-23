import { h, copyText } from './dom.js';
import { EXTERNAL, LINK, icon } from './icons.js';

// The TradingView chart of a coin on Binance: one button opens it in a new tab, one copies the link. A futures pair would
// get ".P" (the owner only trades spot). The link carries no page address: the browser sends no referrer (see the server's headers).

export function tradingViewUrl(symbol, market = 'spot') {
  return `https://www.tradingview.com/chart/?symbol=BINANCE:${encodeURIComponent(symbol)}${market === 'futures' ? '.P' : ''}`;
}

// What clicking "copy link" does: put the link on the clipboard and say so (or say it failed).
export async function copyChartLink(toast, symbol, url) {
  toast((await copyText(url)) ? `Copied the TradingView link of ${symbol}` : 'Could not copy the link');
}

// The two buttons. `copyLink(symbol, url)` is the page's own handler. Small icon buttons by default; with `labels` real buttons
// with words (for the roomy details card).
export function chartLinks(symbol, market, copyLink, labels = false) {
  const url = tradingViewUrl(symbol, market);
  const open = h('a', {
    class: labels ? 'btn' : 'cc-act', href: url, target: '_blank', rel: 'noopener noreferrer',
    title: 'Open the chart in TradingView', 'aria-label': `Open ${symbol} in TradingView (new tab)`,
  }, icon(EXTERNAL, 15), labels ? 'Open in TradingView' : null);
  const copy = h('button', {
    class: labels ? 'btn' : 'cc-act', type: 'button', title: 'Copy the TradingView link', 'aria-label': `Copy the TradingView link of ${symbol}`,
    onclick: () => copyLink(symbol, url),
  }, icon(LINK, 15), labels ? 'Copy link' : null);
  return h('div', { class: labels ? 'tv-acts wide' : 'tv-acts' }, open, copy);
}
