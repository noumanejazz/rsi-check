import { h } from './dom.js';

// A small Markdown renderer for the trade-check analysis (Claude writes it). It builds DOM nodes with h(): every piece of
// text goes in as text, never as HTML, so nothing in the analysis can add markup or script. It knows what the skill's
// reply template uses: headings, paragraphs (line breaks kept), **bold**, *italic*, `code`, [links](https://...) (https
// only, opened in a new tab), bullet and numbered lists, tables, > quotes, --- rules and ``` code blocks.

const INLINE = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\((https:\/\/[^)\s]+)\)|(https:\/\/[^\s)<>\]]*[^\s)<>\].,;:!?'\"])|(?<![\w*])\*(?!\s)([^*]+?)\*(?![\w*])/g;

function link(text, href) {
  return h('a', { href, target: '_blank', rel: 'noopener noreferrer' }, text);
}

export function inline(text) {
  const out = [];
  const re = new RegExp(INLINE.source, 'g');   // one per call: inline() recurses, a shared lastIndex would loop forever
  let last = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[1] !== undefined) out.push(h('strong', null, inline(m[1])));
    else if (m[2] !== undefined) out.push(h('code', null, m[2]));
    else if (m[3] !== undefined) out.push(link(inline(m[3]), m[4]));
    else if (m[5] !== undefined) out.push(link(m[5], m[5]));
    else out.push(h('em', null, inline(m[6])));
    last = re.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const cells = (line) => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
const isRule = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
const BULLET = /^(\s*)[-*•]\s+(.*)$/;
const NUMBERED = /^(\s*)\d+[.)]\s+(.*)$/;
const startsBlock = (line) => /^\s*(#{1,6}\s|```|>|\|)/.test(line) || BULLET.test(line) || NUMBERED.test(line) || /^\s*(---+|\*\*\*+)\s*$/.test(line);

function list(lines, i, pattern, tag) {
  const items = [];
  while (i < lines.length && pattern.test(lines[i])) {
    const [, indent, body] = lines[i].match(pattern);
    items.push(h('li', { class: indent.length >= 2 ? 'md-sub' : null }, inline(body)));
    i += 1;
    while (i < lines.length && lines[i].trim() && !startsBlock(lines[i]) && !labelOf(lines[i].trim())) {   // a wrapped item continues on the next line (a "Label:" line starts new rows)
      items[items.length - 1].append(' ', ...inline(lines[i].trim()));
      i += 1;
    }
  }
  return [h(tag, null, items), i];
}

export function renderMarkdown(text) {
  const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    if (/^\s*```/.test(line)) {
      const code = [];
      i += 1;
      while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
      i += 1;
      out.push(h('pre', null, h('code', null, code.join('\n'))));
      continue;
    }
    const heading = line.match(/^\s*(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (heading) {
      const level = Math.min(6, Math.max(3, heading[1].length + 1));   // the page already has its own h1 / h2
      out.push(h(`h${level}`, { class: 'md-h' }, inline(heading[2])));
      i += 1;
      continue;
    }
    if (/^\s*(---+|\*\*\*+|___+)\s*$/.test(line)) { out.push(h('hr')); i += 1; continue; }
    if (/^\s*\|/.test(line) && i + 1 < lines.length && isRule(lines[i + 1])) {
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(cells(lines[i++]));
      out.push(h('div', { class: 'md-table' }, h('table', null,
        h('thead', null, h('tr', null, head.map((c) => h('th', null, inline(c))))),
        h('tbody', null, rows.map((r) => h('tr', null, head.map((name, k) => h('td', { 'data-label': name.replace(/\*\*/g, '') }, inline(r[k] || '')))))))));
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quote = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) quote.push(lines[i++].replace(/^\s*>\s?/, ''));
      out.push(h('blockquote', null, renderMarkdown(quote.join('\n'))));
      continue;
    }
    if (BULLET.test(line) || NUMBERED.test(line)) {
      const [el, next] = BULLET.test(line) ? list(lines, i, BULLET, 'ul') : list(lines, i, NUMBERED, 'ol');
      const dd = emptyValue(out[out.length - 1]);   // "**Risks:**" then a list: the list is that row's value
      if (dd) dd.append(el); else out.push(el);
      i = next;
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !startsBlock(lines[i])) para.push(lines[i++].trim());
    if (!para.length) { para.push(line.trim()); i += 1; }   // a line no block rule claimed
    out.push(...paragraph(para));
  }
  return out;
}

// "**Label:** text" lines (the skill's reply is mostly these) become label / value rows, so the analysis reads as a list of
// facts instead of one wall of text. Short plain labels ("Size: ...", "Orders on Binance: ...") count too. Other lines stay a
// paragraph, line breaks kept.
const BOLD_LABEL = /^\*\*([^*]{1,48}?[:?])\*\*\s*(.*)$|^\*\*([^*]{1,48}?)\*\*\s*:\s*(.*)$/;
const PLAIN_LABEL = /^([A-Z][A-Za-z&'/-]*(?: [A-Za-z&'/-]+){0,2}(?: \([^()]{1,40}\))?):\s+(.+)$/;

export function labelOf(line) {
  const m = line.match(BOLD_LABEL);
  if (m) return m[1] !== undefined ? [m[1].replace(/:$/, ''), m[2]] : [m[3], m[4]];
  const p = line.match(PLAIN_LABEL);
  return p && !/^https?$/i.test(p[1]) ? [p[1], p[2]] : null;
}

const MARK = /^(✅|❌|⚠️|⚠|🟢|🔴|🟡)/u;

// A value made of " · " parts becomes a list when it is a checklist (✅ / ❌ marks) or has three parts or more.
function value(text) {
  const parts = text.split(' · ').map((s) => s.trim()).filter(Boolean);
  const marked = parts.filter((s) => MARK.test(s)).length;
  if (parts.length >= 2 && (marked >= 2 || parts.length >= 3)) {
    return h('ul', { class: marked >= 2 ? 'md-checks' : 'md-parts' }, parts.map((s) => {
      const m = s.match(MARK);
      const cls = !m ? null : m[1] === '✅' || m[1] === '🟢' ? 'ok' : m[1] === '❌' || m[1] === '🔴' ? 'no' : 'meh';
      return h('li', { class: cls }, inline(s));
    }));
  }
  return inline(text);
}

function emptyValue(node) {
  if (!node || node.tagName !== 'DL' || !node.lastChild) return null;
  const dd = node.lastChild.lastChild;
  return dd && !dd.childNodes.length ? dd : null;
}

function paragraph(lines) {
  const out = [];
  let rows = null;
  let plain = null;
  for (const line of lines) {
    const kv = labelOf(line);
    if (kv) {
      plain = null;
      if (!rows) { rows = h('dl', { class: 'md-kv' }); out.push(rows); }
      rows.append(h('div', { class: 'md-row' }, h('dt', null, inline(kv[0])), h('dd', null, value(kv[1]))));
    } else {
      rows = null;
      if (!plain) { plain = h('p'); out.push(plain); } else plain.append(h('br'));
      plain.append(...inline(line));
    }
  }
  for (const p of out) {   // a paragraph that is all *italic* is a side note
    if (p.tagName === 'P' && p.childNodes.length === 1 && p.firstChild.tagName === 'EM') p.className = 'md-note';
  }
  return out;
}
