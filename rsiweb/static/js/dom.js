// Tiny DOM helpers. Text always goes in as text (never innerHTML), so nothing from the server can inject markup.

const PROPERTIES = new Set(['value', 'checked', 'disabled', 'selected']);

export function append(parent, kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    parent.append(kid instanceof Node ? kid : String(kid));
  }
}

// h('div', { class: 'x', onclick: fn }, 'text', childElement)
export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  const properties = [];
  for (const [key, val] of Object.entries(props || {})) {
    if (val == null) continue;
    if (PROPERTIES.has(key)) properties.push([key, val]);
    else if (val === false) continue;
    else if (key === 'class') el.className = val;
    else if (key.startsWith('on')) el.addEventListener(key.slice(2), val);
    else el.setAttribute(key, val === true ? '' : String(val));
  }
  append(el, kids);
  for (const [key, val] of properties) el[key] = val; // after the children, so a <select> already has its options
  return el;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
}

// Copy text to the clipboard. True when it worked. `navigator.clipboard` needs https or localhost (both true here);
// the hidden-textarea way is the fallback for a browser that refuses it.
export async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (err) { /* blocked: try the old way */ }
  const focused = document.activeElement;
  const area = h('textarea', { readonly: true, 'aria-hidden': 'true', tabindex: '-1', value: text });
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.append(area);
  let ok = false;
  try {
    area.select();
    area.setSelectionRange(0, text.length);
    ok = document.execCommand('copy');
  } catch (err) { /* nothing more to try */ }
  area.remove();
  if (focused && focused.focus) focused.focus();
  return ok;
}
