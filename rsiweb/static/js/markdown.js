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
    while (i < lines.length && lines[i].trim() && !startsBlock(lines[i])) {   // a wrapped item continues on the next line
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
        h('tbody', null, rows.map((r) => h('tr', null, head.map((_, k) => h('td', null, inline(r[k] || '')))))))));
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quote = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) quote.push(lines[i++].replace(/^\s*>\s?/, ''));
      out.push(h('blockquote', null, renderMarkdown(quote.join('\n'))));
      continue;
    }
    if (BULLET.test(line)) { const [el, next] = list(lines, i, BULLET, 'ul'); out.push(el); i = next; continue; }
    if (NUMBERED.test(line)) { const [el, next] = list(lines, i, NUMBERED, 'ol'); out.push(el); i = next; continue; }
    const para = [];
    while (i < lines.length && lines[i].trim() && !startsBlock(lines[i])) {
      if (para.length) para.push(h('br'));
      para.push(...inline(lines[i].trim()));
      i += 1;
    }
    if (!para.length) { para.push(...inline(line.trim())); i += 1; }   // a line no block rule claimed
    out.push(h('p', null, para));
  }
  return out;
}
