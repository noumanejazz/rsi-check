import { h } from '../dom.js';

// The Settings page's tab strip, the "options follow their switch" rule, and the little helpers around them.
// Pure page logic: nothing here talks to the server.

const REMEMBER = 'rsi-settings-tab';

export function rememberedTab(ids) {
  try {
    const id = localStorage.getItem(REMEMBER);
    return ids.includes(id) ? id : ids[0];
  } catch (err) {
    return ids[0];
  }
}

function remember(id) {
  try { localStorage.setItem(REMEMBER, id); } catch (err) { /* private window: the tab is simply not remembered */ }
}

// { el, select(id), mark(Set of tab ids with unsaved changes) }. `panels` is a Map id -> element. Arrow keys, Home and End move
// between tabs (the usual tab pattern); every tab's panel stays in the page, only hidden, so edits survive a tab change.
export function tabStrip(tabs, panels, first) {
  const buttons = new Map();
  const labels = new Map(tabs.map((t) => [t.id, t.label]));
  const strip = h('div', { class: 'stabs', role: 'tablist', 'aria-label': 'Settings sections' });

  function select(id, focus = false) {
    for (const [tabId, button] of buttons) {
      const on = tabId === id;
      button.setAttribute('aria-selected', on ? 'true' : 'false');
      button.tabIndex = on ? 0 : -1;
      panels.get(tabId).hidden = !on;
    }
    remember(id);
    if (focus) buttons.get(id).focus();
  }

  for (const t of tabs) {
    const dot = h('span', { class: 'dot', hidden: true, 'aria-hidden': 'true', title: 'Unsaved changes' }, '●');
    const button = h('button', {
      class: 'stab', type: 'button', role: 'tab', id: `set-tab-${t.id}`, 'aria-controls': `set-panel-${t.id}`,
      onclick: () => select(t.id),
    }, t.label, dot);
    button.dot = dot;
    buttons.set(t.id, button);
    strip.append(button);
  }
  strip.addEventListener('keydown', (event) => {
    const ids = tabs.map((t) => t.id);
    const now = ids.findIndex((id) => buttons.get(id).getAttribute('aria-selected') === 'true');
    const to = { ArrowRight: now + 1, ArrowLeft: now - 1, Home: 0, End: ids.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    select(ids[(to + ids.length) % ids.length], true);
  });
  select(first);
  return {
    el: strip,
    select,
    mark(dirty) {
      for (const [id, button] of buttons) {
        const on = dirty.has(id);
        button.dot.hidden = !on;
        button.setAttribute('aria-label', on ? `${labels.get(id)}, unsaved changes` : labels.get(id));
      }
    },
  };
}

// Options follow their switch. `rows` is a Map key -> { row, field }; a field with `parent` follows that switch (and, through it,
// the switch's own parent). While the switch is off a switch-child is hidden (the strategy sub-switches) and any other child is
// dimmed but still editable, because those values also drive the Coins and Strategies pages. `notes` are { el, key }: the "push
// is off" line under a section's own switch. One listener on `container`, so a value set in code ("Use config.json") counts too.
export function linkFields(rows, notes, container) {
  const switchOn = (key) => {
    const box = rows.has(key) ? rows.get(key).row.querySelector('input[type=checkbox]') : null;
    return !box || box.checked;
  };
  const live = (key) => {
    const entry = rows.get(key);
    return switchOn(key) && (!entry || !entry.field.parent || live(entry.field.parent));
  };
  function refresh() {
    for (const { row, field } of rows.values()) {
      if (!field.parent) continue;
      const on = live(field.parent);
      const isSwitch = field.kind === 'bool';
      row.classList.toggle('sub', isSwitch);
      row.hidden = isSwitch && !on;
      row.classList.toggle('dim', !isSwitch && !on);
    }
    for (const note of notes) note.el.hidden = live(note.key);
  }
  container.addEventListener('change', refresh);
  container.addEventListener('click', refresh);
  refresh();
}

// The tab that holds the setting an error message names (the longest key found in it wins: "leading_rsi.interval" beats
// "rsi.interval"), or null.
export function tabForError(text, keyTab) {
  let best = null;
  for (const key of keyTab.keys()) {
    if (text.includes(key) && (best === null || key.length > best.length)) best = key;
  }
  return best === null ? null : keyTab.get(best);
}
