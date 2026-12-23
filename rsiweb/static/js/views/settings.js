import { h, clear } from '../dom.js';
import { api } from '../api.js';
import { fieldRow } from './settings-fields.js';
import { coinsCard } from './settings-coins.js';
import { passwordCard } from './password-card.js';

// A field with a `parent` (a sub-switch) is indented under that switch and shown only while the switch is on, as it
// stands on the page right now, saved or not. The click listener catches "Use config.json", which sets the switch in code.
function nest(rows, fields, i) {
  const at = fields.findIndex((f) => f.key === fields[i].parent);
  const box = at < 0 ? null : rows[at].querySelector('input[type=checkbox]');
  rows[i].classList.add('sub');
  if (!box) return;
  const sync = () => { rows[i].hidden = !box.checked; };
  rows[at].addEventListener('change', sync);
  rows[at].addEventListener('click', sync);
  sync();
}

export const settingsView = {
  id: 'settings',
  label: 'Settings',
  mount(root, ctx) {
    const pending = new Map();   // key -> new value, not saved yet
    const resets = new Set();    // keys to hand back to config.json
    const body = h('div');
    const message = h('p', { class: 'msg', role: 'status' });
    const count = h('span', { class: 'muted' });
    const discard = h('button', { class: 'btn', type: 'button' }, 'Discard');
    const save = h('button', { class: 'btn primary', type: 'button' }, 'Save');
    const bar = h('div', { class: 'savebar' }, h('div', null, count, message), h('div', { class: 'ctl' }, discard, save));
    root.append(
      h('p', { class: 'muted intro' }, 'Changes are saved on the Mac in config.web.json and win over config.json. The alert run and the table use them on their next run.'),
      body, bar);

    let data = null;
    const page = {
      pending, resets,
      changed() {
        const n = pending.size + resets.size;
        count.textContent = n ? `${n} unsaved change${n === 1 ? '' : 's'}` : 'No changes';
        save.disabled = discard.disabled = n === 0;
        message.textContent = '';
        message.className = 'msg';
      },
    };

    function build() {
      pending.clear();
      resets.clear();
      clear(body);
      data.groups.forEach((group, index) => {
        const rows = group.fields.map((f) => fieldRow(f, page));
        group.fields.forEach((f, i) => { if (f.parent) nest(rows, group.fields, i); });
        body.append(h('section', { class: 'card' }, h('h2', null, group.title), rows));
        if (index === 0) body.append(coinsCard(data, page));
      });
      body.append(passwordCard());
      page.changed();
    }

    async function load() {
      try {
        data = await api('/api/settings');
        build();
      } catch (err) {
        message.textContent = err.message;
        message.className = 'msg err';
      }
    }

    discard.addEventListener('click', build);
    save.addEventListener('click', async () => {
      save.disabled = true;
      try {
        data = await api('/api/settings', { method: 'PUT', body: { values: Object.fromEntries(pending), reset: [...resets] } });
        build();
        message.textContent = 'Saved.';
        message.className = 'msg ok';
        ctx.pollSoon();
      } catch (err) {
        message.textContent = err.message;  // names the setting, e.g. "rsi_range.rsi_low: ..."
        message.className = 'msg err';
        save.disabled = false;
      }
    });

    load();
    return { destroy() {} };
  },
};
