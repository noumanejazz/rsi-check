import { h } from '../dom.js';

// One settings row: a label, a control for the field's kind, its help text, and the "set on website /
// use config.json" handling. `ctx` is the settings page's bookkeeping: { pending: Map, resets: Set, changed() }.

export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const words = (text) => text.split(/[\s,;]+/).filter(Boolean);

// A control is { el, read(), write(value) }; read() gives undefined while the input is not usable yet.
export function makeControl(field, id) {
  switch (field.kind) {
    case 'bool': {
      const input = h('input', { type: 'checkbox', id, role: 'switch', checked: !!field.value });
      return { el: h('span', { class: 'switch' }, input, h('span')), read: () => input.checked, write: (v) => { input.checked = !!v; } };
    }
    case 'int':
    case 'float': {
      const input = h('input', {
        type: 'number', id, min: field.min, max: field.max, step: field.kind === 'int' ? '1' : 'any',
        inputmode: 'decimal', value: field.value == null ? '' : String(field.value),
      });
      return { el: input, read: () => (input.value === '' ? undefined : Number(input.value)), write: (v) => { input.value = v == null ? '' : String(v); } };
    }
    case 'choice': {
      const input = h('select', { id, value: field.value }, field.choices.map((c) => h('option', { value: c }, c)));
      return { el: input, read: () => input.value, write: (v) => { input.value = v; } };
    }
    case 'date': {
      const input = h('input', { type: 'date', id, value: field.value || '' });
      return { el: input, read: () => input.value || undefined, write: (v) => { input.value = v || ''; } };
    }
    case 'times': {
      const input = h('input', { type: 'text', id, value: (field.value || []).join(', '), placeholder: '00:00, 12:00', autocomplete: 'off' });
      return { el: input, read: () => words(input.value), write: (v) => { input.value = (v || []).join(', '); } };
    }
    case 'symbols': {
      const input = h('textarea', { id, rows: 5, spellcheck: 'false', autocapitalize: 'characters', value: (field.value || []).join(', ') });
      return { el: input, read: () => words(input.value.toUpperCase()), write: (v) => { input.value = (v || []).join(', '); } };
    }
    default:
      throw new Error(`no control for kind ${field.kind}`);
  }
}

export function fieldRow(field, ctx, control) {
  const id = `f-${field.key.replace(/\W/g, '-')}`;
  const ctl = control || makeControl(field, id);
  const badge = h('span', { class: 'badge' });
  const reset = h('button', { class: 'link', type: 'button' }, 'Use config.json');
  const help = field.help ? h('div', { class: 'help' }, field.help) : null;
  const label = h('label', { class: 'lab', for: id }, field.label, ' ', badge);

  const row = field.kind === 'bool'
    ? h('div', { class: 'field' }, h('div', { class: 'row-line' }, h('div', null, label, help), ctl.el), reset)
    : h('div', { class: 'field' }, label, h('div', { class: 'ctl' }, ctl.el, reset), help);

  function marks() {
    const going = ctx.resets.has(field.key);
    badge.textContent = going ? 'will use config.json' : field.overridden ? 'set on website' : '';
    badge.hidden = !badge.textContent;
    reset.hidden = going || !field.overridden;
  }

  function edited() {
    const value = ctl.read();
    if (value === undefined) return;
    ctx.resets.delete(field.key);
    if (same(value, field.value)) ctx.pending.delete(field.key);
    else ctx.pending.set(field.key, value);
    marks();
    ctx.changed();
  }
  row.addEventListener('input', edited);
  row.addEventListener('change', edited);
  reset.addEventListener('click', () => {
    ctx.pending.delete(field.key);
    ctx.resets.add(field.key);
    ctl.write(field.base);
    marks();
    ctx.changed();
  });
  marks();
  return row;
}
