import { h } from './dom.js';

// "Checking" badge: a coin whose data is older than it should be. The table is re-read every `meta.refreshMinutes`, and a
// pass takes `meta.cycleSeconds` (a coin is read at a different moment of each pass), so a healthy row is never older than
// those two added up. Past that, plus a little slack, the row was not read when it should have been (that coin's read
// failed, or the whole pass is late). Pure server numbers only: no clock of the browser, so a wrong phone clock cannot
// make a row look late.

export const SLACK_S = 30;

function oldText(seconds) {
  const s = Math.round(seconds);
  if (s < 3600) return `${Math.round(s / 60)} min old`;
  if (s < 86400) return `${Math.round(s / 3600)} h old`;
  return `${Math.round(s / 86400)} d old`;
}

// null while the row is fresh enough (or the page cannot tell), else { stale, text, title }.
export function lateness(updatedAt, meta) {
  if (updatedAt == null || meta.now == null || !meta.refreshMinutes) return null;
  const allowed = meta.refreshMinutes * 60 + (meta.cycleSeconds || 0) + SLACK_S;
  const age = meta.now - updatedAt;
  if (!(age > allowed)) return null;
  const stale = !!meta.engineStale;
  const old = oldText(age);
  return {
    stale,
    text: `${stale ? '⚠️ Stale' : '🔄 Checking'} · ${old}`,
    title: stale
      ? `Last read ${old.replace(' old', ' ago')}. The whole run is late (see "Alerts last checked"), so this is old data.`
      : `Last read ${old.replace(' old', ' ago')}, more than one refresh (every ${meta.refreshMinutes} min) ago. Waiting for the next read.`,
  };
}

// The small badge, or null when the row is fresh.
export function staleBadge(updatedAt, meta) {
  const late = lateness(updatedAt, meta);
  return late ? h('span', { class: 'late-badge', title: late.title }, late.text) : null;
}
