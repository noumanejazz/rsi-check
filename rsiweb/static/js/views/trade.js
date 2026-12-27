import { h, clear } from '../dom.js';
import { api } from '../api.js';
import { coinIcon } from '../coin-icon.js';
import { renderMarkdown } from '../markdown.js';

// "Trade Check" page: paste, drop or choose a chart screenshot, answer the four intake questions, click Analyze. The Mac
// runs the spot-day-trader skill with its own Claude Code (tradecheck.py), and this page follows the steps and then shows the
// decision, the drawn chart and the full analysis. #trade = the form and the past checks, #trade/<id> = one check.

const POLL_MS = 3000;
const STORE_KEY = 'trade-answers';
const TARGETS = [1, 2, 3, 5, 10];
const STYLES = [['scalp', 'Scalp', 'minutes to a few hours'], ['moderate', 'Moderate', 'a day to a few days'], ['long', 'Long term', 'weeks or more']];

function decisionClass(decision) {
  if (!decision) return 'neutral';
  if (/^(BUY|HOLD)/.test(decision)) return 'buy';
  if (/^(NEWS STOP|SELL NOW)/.test(decision)) return 'stop';
  if (/^NO TRADE/.test(decision)) return 'neutral';
  return 'wait';   // WAIT, TAKE PROFIT, TIGHTEN STOP
}

const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '');
function minutes(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
const imageUrl = (id, kind) => `/api/trade-check/image?id=${encodeURIComponent(id)}&kind=${kind}`;

function loadAnswers() {
  try { return JSON.parse(localStorage.getItem(STORE_KEY)) || {}; } catch (err) { return {}; }
}
function saveAnswers(a) {
  try { localStorage.setItem(STORE_KEY, JSON.stringify(a)); } catch (err) { /* private window: nothing to remember */ }
}

function decisionBadge(decision) {
  return h('span', { class: `dec-badge ${decisionClass(decision)}` }, decision || 'No decision');
}

// ----- the form

function mountForm(box, info, ctx) {
  const saved = loadAnswers();
  const a = {
    style: saved.style || 'scalp', target: saved.target || 2, money: saved.money || '', maxLoss: saved.maxLoss || '',
    holding: false, entryPrice: '', amount: '', note: '',
  };
  let image = null;   // { dataUrl, size, name }

  const preview = h('img', { class: 'drop-preview', alt: 'Your chart', hidden: true });
  const dropText = h('span', { class: 'drop-text' }, h('b', null, 'Paste a chart (⌘V / Ctrl+V), drop it here, or click to choose'),
    h('span', { class: 'muted' }, `PNG, JPEG or WebP, up to ${info.maxImageMB} MB`));
  const fileInput = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', class: 'sr-only', id: 'trade-file' });
  const drop = h('label', { class: 'drop', for: 'trade-file', tabindex: '0' }, fileInput, preview, dropText);
  const msg = h('p', { class: 'msg', role: 'status' });
  const go = h('button', { class: 'btn primary go', type: 'button' }, 'Analyze');

  function useFile(file) {
    if (!file) return;
    if (!/^image\/(png|jpeg|webp)$/.test(file.type)) { msg.className = 'msg err'; msg.textContent = 'That is not a PNG, JPEG or WebP image.'; return; }
    if (file.size > info.maxImageMB * 1024 * 1024) { msg.className = 'msg err'; msg.textContent = `The image is over ${info.maxImageMB} MB.`; return; }
    const reader = new FileReader();
    reader.onload = () => {
      image = { dataUrl: reader.result, size: file.size, name: file.name || 'pasted image' };
      preview.src = image.dataUrl;
      preview.hidden = false;
      drop.classList.add('has-image');
      dropText.lastChild.textContent = `${image.name} · ${(file.size / 1024 / 1024).toFixed(1)} MB · click or paste to replace`;
      msg.textContent = '';
      refresh();
    };
    reader.readAsDataURL(file);
  }
  fileInput.addEventListener('change', () => useFile(fileInput.files[0]));
  drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput.click(); } });
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('over'); useFile(e.dataTransfer.files[0]); });
  const onPaste = (e) => {
    const item = [...(e.clipboardData ? e.clipboardData.items : [])].find((it) => it.type.startsWith('image/'));
    if (item) { e.preventDefault(); useFile(item.getAsFile()); }
  };
  document.addEventListener('paste', onPaste);

  // style: three choices
  const styleBox = h('div', { class: 'seg', role: 'radiogroup', 'aria-label': 'Style' });
  function drawStyles() {
    clear(styleBox);
    for (const [id, label, help] of STYLES) {
      styleBox.append(h('button', { type: 'button', role: 'radio', 'aria-checked': String(a.style === id), class: a.style === id ? 'on' : '',
        onclick: () => { a.style = id; drawStyles(); refresh(); } }, h('b', null, label), h('span', null, help)));
    }
  }
  drawStyles();

  // target: presets + own number
  const targetInput = h('input', { type: 'number', min: '0.1', max: '1000', step: '0.1', inputmode: 'decimal', value: a.target, id: 'trade-target' });
  const chips = h('div', { class: 'chips' });
  function drawChips() {
    clear(chips);
    for (const t of TARGETS) {
      chips.append(h('button', { type: 'button', class: Number(a.target) === t ? 'chip on' : 'chip',
        onclick: () => { a.target = t; targetInput.value = t; drawChips(); refresh(); } }, `+${t}%`));
    }
  }
  targetInput.addEventListener('input', () => { a.target = targetInput.value; drawChips(); refresh(); });
  drawChips();

  const num = (key, props) => {
    const el = h('input', { type: 'number', inputmode: 'decimal', value: a[key], ...props });
    el.addEventListener('input', () => { a[key] = el.value; refresh(); });
    return el;
  };
  const money = num('money', { min: '1', step: 'any', placeholder: 'e.g. 200', id: 'trade-money' });
  const maxLoss = num('maxLoss', { min: '0.01', step: 'any', placeholder: 'optional', id: 'trade-maxloss' });
  const entry = num('entryPrice', { min: '0', step: 'any', placeholder: 'optional', id: 'trade-entry' });
  const amount = num('amount', { min: '0', step: 'any', placeholder: 'optional', id: 'trade-amount' });
  const holdBox = h('div', { class: 'two', hidden: true },
    h('div', null, h('label', { for: 'trade-entry' }, 'Bought at (price)'), entry),
    h('div', null, h('label', { for: 'trade-amount' }, 'Amount (coins)'), amount));
  const posBox = h('div', { class: 'seg two-way', role: 'radiogroup', 'aria-label': 'Position' });
  function drawPos() {
    clear(posBox);
    for (const [holding, label] of [[false, 'Not in yet'], [true, 'Already holding']]) {
      posBox.append(h('button', { type: 'button', role: 'radio', 'aria-checked': String(a.holding === holding), class: a.holding === holding ? 'on' : '',
        onclick: () => { a.holding = holding; holdBox.hidden = !holding; drawPos(); } }, h('b', null, label)));
    }
  }
  drawPos();
  const note = h('input', { type: 'text', maxlength: '300', placeholder: 'optional, e.g. "I drew a divergence on RSI"', id: 'trade-note' });
  note.addEventListener('input', () => { a.note = note.value; });

  function problem() {
    if (!image) return 'Add a chart image first.';
    const t = Number(a.target);
    if (!(t >= 0.1 && t <= 1000)) return 'Enter a profit target from 0.1 to 1000 %.';
    const m = Number(a.money);
    if (!(m >= 1)) return 'Enter how much USDT you will put in.';
    if (a.maxLoss !== '' && !(Number(a.maxLoss) > 0 && Number(a.maxLoss) <= m)) return 'Max loss must be above 0 and not more than the money.';
    return null;
  }
  function refresh() {
    const why = info.running ? 'A check is already running: wait for it to finish.' : !info.claudeFound
      ? 'Claude Code (the claude command) was not found on this Mac.' : problem();
    go.disabled = Boolean(why);
    go.title = why || '';
    if (msg.className !== 'msg err') msg.textContent = why && image ? why : '';
  }
  go.addEventListener('click', async () => {
    if (problem()) return;
    go.disabled = true;
    msg.className = 'msg';
    msg.textContent = 'Uploading…';
    saveAnswers({ style: a.style, target: a.target, money: a.money, maxLoss: a.maxLoss });
    try {
      const res = await api('/api/trade-check', { method: 'POST', body: {
        image: image.dataUrl, style: a.style, target: Number(a.target), money: Number(a.money),
        maxLoss: a.maxLoss === '' ? null : Number(a.maxLoss), holding: a.holding,
        entryPrice: a.holding && a.entryPrice !== '' ? Number(a.entryPrice) : null,
        amount: a.holding && a.amount !== '' ? Number(a.amount) : null, note: a.note,
      } });
      location.hash = `#trade/${res.id}`;
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
      go.disabled = false;
    }
  });

  box.append(h('section', { class: 'card trade-new' },
    h('h2', null, 'New check'),
    drop,
    h('div', { class: 'tform' },
      h('div', { class: 'tf' }, h('span', { class: 'lab' }, 'Style'), styleBox),
      h('div', { class: 'tf' }, h('label', { class: 'lab', for: 'trade-target' }, 'Profit target (%)'), h('div', { class: 'ctl' }, chips, targetInput)),
      h('div', { class: 'tf two' },
        h('div', null, h('label', { class: 'lab', for: 'trade-money' }, 'Money in (USDT)'), money),
        h('div', null, h('label', { class: 'lab', for: 'trade-maxloss' }, 'Max loss (USDT)'), maxLoss)),
      h('div', { class: 'tf' }, h('span', { class: 'lab' }, 'Position'), posBox, holdBox),
      h('div', { class: 'tf' }, h('label', { class: 'lab', for: 'trade-note' }, 'Note for the analyst'), note)),
    h('div', { class: 'go-row' }, go, msg),
    h('p', { class: 'muted small' }, `Runs on this Mac with your Claude Code (${info.model}, ${info.effort} effort, auto mode), about 3 to 8 minutes. `,
      `The drawn chart is also saved to ${info.downloadsFolder}.`)));
  refresh();
  return {
    setInfo(next) { info = next; refresh(); },
    destroy() { document.removeEventListener('paste', onPaste); },
  };
}

// ----- the past checks

function historyCard(checks) {
  const card = h('section', { class: 'card trade-history' }, h('h2', null, 'Past checks'));
  if (!checks.length) {
    card.append(h('p', { class: 'muted' }, 'No checks yet.'));
    return card;
  }
  card.append(h('ul', { class: 'hist' }, checks.map((c) => h('li', null,
    h('a', { href: `#trade/${c.id}`, class: 'hist-row' },
      c.symbol ? coinIcon(c.symbol, 24) : h('span', { class: 'hist-dot' }),
      h('span', { class: 'hist-name' }, h('b', null, c.symbol || 'Chart'), h('span', { class: 'muted' }, ` ${c.timeframe || ''}`)),
      c.state === 'done' ? decisionBadge(c.decision) : h('span', { class: `state-tag ${c.state}` }, c.state === 'running' ? 'Running…' : c.state),
      h('span', { class: 'muted hist-time' }, when(c.created)))))));
  return card;
}

// ----- one check

// The analysis without its "## SYMBOL · TF · PRICE → DECISION" title when the verdict card above already shows those, and with
// the closing "not financial advice" line as a small note.
function analysis(text, hasVerdict) {
  let md = String(text);
  if (hasVerdict) md = md.replace(/^\s*#{1,6} [^\n]*→[^\n]*\n/, '');
  const nodes = renderMarkdown(md);
  for (const el of nodes) {
    if (el.tagName === 'P' && /^Analysis, not financial advice/.test(el.textContent)) el.className = 'md-note';
  }
  return nodes;
}

function mountDetail(box, id, ctx) {
  const head = h('div', { class: 'detail-head' }, h('a', { href: '#trade', class: 'link back' }, '← New check'));
  const body = h('div');
  box.append(head, body);
  let timer = null;
  let gone = false;
  let lastSteps = -1;
  let shown = null;

  function stepsList(steps, open) {
    return h('details', { class: 'steps', open: open || null },
      h('summary', null, `Steps (${steps.length})`),
      h('ol', null, steps.map((s) => h('li', null, h('span', { class: 'muted num' }, new Date(s.t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })), ' ', s.text))));
  }

  function drawRunning(c) {
    if (shown === 'running' && c.steps.length === lastSteps) {
      body.querySelector('.elapsed').textContent = minutes(Date.now() / 1000 - c.created);
      return;
    }
    shown = 'running';
    lastSteps = c.steps.length;
    clear(body);
    const stop = h('button', { class: 'btn', type: 'button', onclick: async () => {
      stop.disabled = true;
      try { await api('/api/trade-check/stop', { method: 'POST', body: { id } }); } catch (err) { ctx.toast(err.message); stop.disabled = false; }
    } }, 'Stop');
    const last = c.steps[c.steps.length - 1];
    body.append(h('section', { class: 'card running' },
      h('div', { class: 'run-top' },
        h('div', null, h('h2', null, h('span', { class: 'spin', 'aria-hidden': 'true' }), 'Analyzing your chart'),
          h('p', { class: 'muted' }, 'Running for ', h('b', { class: 'elapsed num' }, minutes(Date.now() / 1000 - c.created)), ` · ${c.model}, ${c.effort} effort · you can leave this page, it keeps going`)),
        stop),
      h('p', { class: 'now-step', role: 'status' }, last ? last.text : 'Starting…'),
      stepsList(c.steps, true),
      h('img', { class: 'upload-thumb', src: imageUrl(id, 'upload'), alt: 'Your chart' })));
  }

  function drawFinished(c) {
    if (shown === 'finished') return;
    shown = 'finished';
    clear(body);
    const s = c.summary || {};
    const top = h('section', { class: `card verdict ${decisionClass(s.decision)}` },
      h('div', { class: 'verdict-top' },
        s.symbol ? coinIcon(s.symbol, 32) : null,
        h('div', { class: 'verdict-name' }, h('h2', null, s.symbol || 'Chart', s.timeframe ? h('span', { class: 'muted' }, ` · ${s.timeframe}`) : null),
          h('span', { class: 'muted small' }, [s.price ? `price ${s.price}` : null, when(c.created)].filter(Boolean).join(' · '))),
        c.state === 'done' ? decisionBadge(s.decision) : h('span', { class: `state-tag ${c.state}` }, c.state)),
      s.headline ? h('p', { class: 'headline' }, s.headline) : null,
      c.error ? h('p', { class: 'msg err' }, c.error) : null);
    body.append(top);
    // Two columns on a wide screen: the analysis on the left, the chart (normal size, click for the full one) and the steps
    // on the right, staying in view while the analysis scrolls. One column on a phone, the chart first.
    const kind = c.hasPlan ? 'plan' : 'upload';
    const side = h('aside', { class: 'trade-side' },
      h('section', { class: 'card chart-card' },
        h('a', { href: imageUrl(id, kind), target: '_blank', rel: 'noopener', title: 'Open the full-size chart' },
          h('img', { class: 'plan-img', src: imageUrl(id, kind), alt: c.hasPlan ? 'The plan drawn on your chart' : 'Your chart' })),
        h('p', { class: 'muted small chart-cap' }, c.hasPlan ? 'The plan on your chart · click for full size' : 'Your chart (no plan was drawn)'),
        c.downloadsPath ? h('p', { class: 'muted small' }, `Saved to ${c.downloadsPath}`) : null,
        c.downloadsError ? h('p', { class: 'warn' }, c.downloadsError) : null),
      stepsList(c.steps || [], false));
    const main = h('div', { class: 'trade-main' });
    if (c.result) main.append(h('section', { class: 'card md' }, analysis(c.result, Boolean(s.symbol))));
    body.append(h('div', { class: c.result ? 'trade-detail' : 'trade-detail solo' }, c.result ? main : null, side));
  }

  async function load() {
    try {
      const c = await api(`/api/trade-check?id=${encodeURIComponent(id)}`);
      if (gone) return;
      if (c.state === 'running') { drawRunning(c); timer = setTimeout(load, POLL_MS); } else drawFinished(c);
    } catch (err) {
      if (gone) return;
      if (err.status === 404) { clear(body); body.append(h('p', { class: 'msg err' }, 'This check no longer exists.')); return; }
      ctx.toast(err.message);
      timer = setTimeout(load, POLL_MS * 3);
    }
  }
  load();
  return { destroy() { gone = true; clearTimeout(timer); } };
}

export const tradeView = {
  id: 'trade',
  label: 'Trade Check',
  mount(root, ctx) {
    const id = location.hash.split('/')[1];
    if (id) return mountDetail(root, decodeURIComponent(id), ctx);
    const intro = h('p', { class: 'muted intro' }, 'Paste a chart screenshot and Claude Code on this Mac runs your spot-day-trader skill on it: news first, the live Binance scan, the trade math for your target, the plan drawn on the chart, and one clear answer.');
    const grid = h('div', { class: 'trade-grid' });
    root.append(intro, grid);
    let form = null;
    let historyBox = h('div');
    const runningNote = h('p', { class: 'warn running-note', hidden: true });
    let gone = false;
    let timer = null;
    async function load() {
      try {
        const info = await api('/api/trade-checks');
        if (gone) return;
        if (!form) {
          const formBox = h('div');
          grid.append(formBox, historyBox);
          if (!info.claudeFound) formBox.append(h('p', { class: 'warn' }, 'Claude Code (the claude command) was not found on this Mac, so checks cannot run.'));
          formBox.append(runningNote);
          form = mountForm(formBox, info, ctx);
        } else {
          form.setInfo(info);
        }
        clear(runningNote);
        runningNote.hidden = !info.running;
        if (info.running) runningNote.append('A check is running. ', h('a', { href: `#trade/${info.running}` }, 'Follow it'));
        const next = historyCard(info.checks);
        historyBox.replaceWith(next);
        historyBox = next;
        if (info.running) timer = setTimeout(load, POLL_MS * 2);
      } catch (err) {
        if (!gone) root.append(h('p', { class: 'msg err' }, err.message));
      }
    }
    load();
    return { destroy() { gone = true; clearTimeout(timer); if (form) form.destroy(); } };
  },
};
