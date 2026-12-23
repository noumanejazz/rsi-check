import { h, clear } from '../dom.js';
import { api } from '../api.js';
import { fieldRow } from './settings-fields.js';
import { coinsCard } from './settings-coins.js';
import { passwordCard } from './password-card.js';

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
        body.append(h('section', { class: 'card' }, h('h2', null, group.title), group.fields.map((f) => fieldRow(f, page))));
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
