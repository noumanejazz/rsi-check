import { api, setLoggedOutHandler } from './api.js';
import { h, clear } from './dom.js';
import { mountLogin } from './views/login.js';
import { coinsView } from './views/coins.js';
import { settingsView } from './views/settings.js';
import { serverView } from './views/server.js';

// To add a page: write js/views/<name>.js exporting { id, label, mount(root, ctx) } and list it here.
// mount() returns { update?(dashboard), destroy?() }; update() is called with every dashboard poll.
const VIEWS = [coinsView, settingsView, serverView];
const POLL_MS = 15000;

const root = document.getElementById('app');
let shell = null;       // { viewBox, tabs, pause, toast }
let current = null;     // { def, instance }
let latest = null;      // last dashboard payload
let timer = null;
let lastError = '';

const viewId = () => (VIEWS.find((v) => `#${v.id}` === location.hash) || VIEWS[0]).id;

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
    if (current && current.instance.update) current.instance.update(latest);
  } catch (err) {
    if (err.status !== 401 && err.message !== lastError) toast(err.message);
    lastError = err.message;
  }
}

function drawPause(meta) {
  const chip = shell.pause;
  chip.hidden = meta.paused === undefined;
  chip.className = meta.paused ? 'chip paused' : 'chip';
  clear(chip);
  chip.append(h('span', { class: 'dot' }), meta.paused ? 'Notifications paused' : 'Notifications on');
  chip.title = meta.paused ? 'Click to turn notifications back on' : 'Click to pause all notifications';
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
  for (const tab of shell.tabs.children) tab.setAttribute('aria-current', tab.dataset.id === id ? 'page' : 'false');
  if (latest && current.instance.update) current.instance.update(latest);
}

async function logout() {
  try { await api('/api/logout', { method: 'POST' }); } catch (err) { /* already logged out */ }
  showLogin();
}

function showApp() {
  clear(root);
  const tabs = h('nav', { class: 'tabs', 'aria-label': 'Pages' },
    VIEWS.map((v) => h('a', { class: 'tab', href: `#${v.id}`, 'data-id': v.id }, v.label)));
  const pause = h('button', { class: 'chip', type: 'button', hidden: true });
  const viewBox = h('main');
  const toastBox = h('div', { class: 'toast', role: 'status', hidden: true });
  root.append(h('div', { class: 'wrap' },
    h('header', { class: 'top' },
      h('div', { class: 'brand' }, h('img', { src: '/favicon.svg', alt: '' }), 'RSI Alert'),
      tabs, pause, h('button', { class: 'link', type: 'button', onclick: logout }, 'Log out')),
    viewBox), toastBox);
  shell = { viewBox, tabs, pause, toast: toastBox };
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
