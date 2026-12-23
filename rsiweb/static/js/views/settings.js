import { h, clear } from '../dom.js';
import { api } from '../api.js';
import { fieldRow } from './settings-fields.js';
import { coinsCard } from './settings-coins.js';
import { passwordCard } from './password-card.js';
import { linkFields, rememberedTab, tabForError, tabStrip } from './settings-tabs.js';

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
    let strip = null;            // the tab strip of the current build
    let keyTab = new Map();      // setting key -> tab id
    const page = {
      pending, resets,
      changed() {
        const n = pending.size + resets.size;
        if (strip) strip.mark(new Set([...pending.keys(), ...resets].map((key) => keyTab.get(key)).filter(Boolean)));
        count.textContent = n ? `${n} unsaved change${n === 1 ? '' : 's'}` : 'No changes';
        save.disabled = discard.disabled = n === 0;
        message.textContent = '';
        message.className = 'msg';
      },
    };

    function build() {
      // The page files are read fresh, the server's Python only at start: after an update the old server sends no tabs.
      if (!Array.isArray(data.tabs)) throw new Error('The website is still running its older code. Run ./start.sh again to restart it, then reload this page.');
      pending.clear();
      resets.clear();
      clear(body);
      const tabs = data.tabs;
      const ids = tabs.map((t) => t.id);
      const shown = strip ? ids.find((id) => strip.el.querySelector(`#set-tab-${id}`).getAttribute('aria-selected') === 'true') : null;
      const panels = new Map(tabs.map((t) => [t.id, h('div', {
        class: 'tab-panel', role: 'tabpanel', id: `set-panel-${t.id}`, 'aria-labelledby': `set-tab-${t.id}`, hidden: true })]));
      keyTab = new Map([['coins', 'coins'], ['coin_overrides', 'coins']]);
      const rows = new Map();
      const notes = [];
      const coins = coinsCard(data, page);
      coins.classList.add('wide');
      panels.get('coins').append(coins);
      for (const group of data.groups) {
        const els = group.fields.map((f) => {
          const row = fieldRow(f, page);
          rows.set(f.key, { row, field: f });
          keyTab.set(f.key, group.tab);
          return row;
        });
        if (group.offNote) {
          const note = h('p', { class: 'off-note', hidden: true }, group.offNote);
          notes.push({ el: note, key: group.fields[0].key });
          els.splice(1, 0, note);
        }
        panels.get(group.tab).append(h('section', { class: 'card' },
          h('h2', null, group.title), group.info ? h('p', { class: 'muted set-info' }, group.info) : null, els));
      }
      panels.get('general').append(passwordCard());
      strip = tabStrip(tabs, panels, shown || rememberedTab(ids));
      body.append(strip.el, ...panels.values());
      linkFields(rows, notes, body);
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
        const tab = tabForError(err.message, keyTab);
        if (tab && strip) strip.select(tab);
        save.disabled = false;
      }
    });

    load();
    return { destroy() {} };
  },
};
