import { api, setLoggedOutHandler } from './api.js';
import { h, clear } from './dom.js';
import { makeFearGreed } from './fear-greed.js';
import { BELL, BELL_OFF, LOG_OUT, icon } from './icons.js';
import { mountLogin } from './views/login.js';
import { coinsView } from './views/coins.js';
import { strategiesView } from './views/strategies.js';
import { settingsView } from './views/settings.js';
import { serverView } from './views/server.js';
import { tradeView } from './views/trade.js';

// To add a page: write js/views/<name>.js exporting { id, label, mount(root, ctx) } and list it here.
// mount() returns { update?(dashboard), destroy?() }; update() is called with every dashboard poll.
const VIEWS = [coinsView, strategiesView, tradeView, settingsView, serverView];
const POLL_MS = 15000;

const root = document.getElementById('app');
let shell = null;       // { viewBox, tabs, fear, pause, toast }
let current = null;     // { def, instance }
let latest = null;      // last dashboard payload
let timer = null;
let lastError = '';

const viewId = () => (VIEWS.find((v) => `#${v.id}` === location.hash.split('/')[0]) || VIEWS[0]).id;   // "#strategies/smc", "#trade/<id>": the page reads the rest

function toast(text) {
  shell.toast.textContent = text;
  shell.toast.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { shell.toast.hidden = true; }, 4000);
}

const ctx = { toast, pollSoon: () => setTimeout(poll, 1200) };

async function poll() {
  if (!shell) return;
  try {
    latest = await api('/api/dashboard');
    lastError = '';
    drawPause(latest.meta);
    shell.fear.update(latest.fearGreed || null);
    if (current && current.instance.update) current.instance.update(latest);
  } catch (err) {
    if (err.status !== 401 && err.message !== lastError) toast(err.message);
    lastError = err.message;
  }
}

function drawPause(meta) {
  // A bell when notifications are on, a crossed-out bell (and amber) when paused. The words are the tooltip and the screen-reader label.
  const chip = shell.pause;
  chip.hidden = meta.paused === undefined;
  chip.className = meta.paused ? 'icon-btn paused' : 'icon-btn';
  clear(chip);
  chip.append(icon(meta.paused ? BELL_OFF : BELL));
  const words = meta.paused ? 'Notifications paused. Click to turn them back on' : 'Notifications on. Click to pause all notifications';
  chip.title = words;
  chip.setAttribute('aria-label', words);
  chip.onclick = async () => {
    try {
      await api('/api/pause', { method: 'POST', body: { paused: !meta.paused } });
      poll();
    } catch (err) {
      toast(err.message);
    }
  };
}

function openView() {
  const id = viewId();
  if (current) {
    if (current.instance.destroy) current.instance.destroy();
    clear(shell.viewBox);
  }
  const def = VIEWS.find((v) => v.id === id);
  current = { def, instance: def.mount(shell.viewBox, ctx) };
  for (const tab of shell.tabs.children) {
    tab.setAttribute('aria-current', tab.dataset.id === id ? 'page' : 'false');
    if (tab.dataset.id === id) showTab(shell.tabs, tab);
  }
  if (latest && current.instance.update) current.instance.update(latest);
}

// On a phone the tab strip scrolls sideways: keep the open tab in view and fade the edge that has more tabs behind it.
function tabEdges(tabs) {
  const max = tabs.scrollWidth - tabs.clientWidth;
  tabs.classList.toggle('more-left', max > 1 && tabs.scrollLeft > 1);
  tabs.classList.toggle('more-right', max > 1 && tabs.scrollLeft < max - 1);
}
function showTab(tabs, tab) {
  if (tabs.scrollWidth > tabs.clientWidth) {
    const left = tab.offsetLeft - tabs.offsetLeft;
    if (left < tabs.scrollLeft || left + tab.offsetWidth > tabs.scrollLeft + tabs.clientWidth) {
      tabs.scrollLeft = left - (tabs.clientWidth - tab.offsetWidth) / 2;
    }
  }
  tabEdges(tabs);
}

async function logout() {
  try { await api('/api/logout', { method: 'POST' }); } catch (err) { /* already logged out */ }
  showLogin();
}

function showApp() {
  clear(root);
  const tabs = h('nav', { class: 'tabs', 'aria-label': 'Pages' },
    VIEWS.map((v) => h('a', { class: 'tab', href: `#${v.id}`, 'data-id': v.id }, v.label)));
  const fear = makeFearGreed();
  const pause = h('button', { class: 'icon-btn', type: 'button', hidden: true });
  const viewBox = h('main');
  const toastBox = h('div', { class: 'toast', role: 'status', hidden: true });
  root.append(h('div', { class: 'wrap' },
    h('header', { class: 'top' },
      h('div', { class: 'brand' }, h('img', { src: '/favicon.svg', alt: '' }), 'RSI Alert'),
      fear.el, tabs, pause,
      h('button', { class: 'icon-btn logout', type: 'button', title: 'Log out', 'aria-label': 'Log out', onclick: logout }, icon(LOG_OUT))),
    viewBox), toastBox);
  tabs.addEventListener('scroll', () => tabEdges(tabs), { passive: true });
  window.addEventListener('resize', () => tabEdges(tabs));
  shell = { viewBox, tabs, fear, pause, toast: toastBox };
  current = null;
  latest = null;
  openView();
  poll();
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden) poll(); }, POLL_MS);
}

function showLogin() {
  clearInterval(timer);
  shell = null;
  current = null;
  clear(root);
  mountLogin(root, showApp);
}

window.addEventListener('hashchange', () => { if (shell) openView(); });
document.addEventListener('visibilitychange', () => { if (shell && !document.hidden) poll(); });
setLoggedOutHandler(showLogin);

(async function boot() {
  try {
    const session = await api('/api/session');
    if (session.authenticated) showApp(); else showLogin();
  } catch (err) {
    clear(root);
    root.append(h('p', { class: 'boot' }, err.message));
  }
})();
