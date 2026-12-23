import { h, clear } from '../dom.js';
import { api } from '../api.js';

// "Server" page: keep the Mac awake with the lid closed (server-mode.sh does the work on the Mac).
const REFRESH_MS = 10000;

function statusLine(s) {
  const bits = [];
  if (s.lid && s.lid !== 'none') bits.push(`lid ${s.lid}`);
  if (s.battery != null) bits.push(`battery ${s.battery}%${s.power === 'battery' ? ' (on battery)' : ' (charging or on the charger)'}`);
  bits.push(s.sleepDisabled ? 'sleep is disabled' : 'sleeps normally');
  return bits.join(' · ');
}

export const serverView = {
  id: 'server',
  label: 'Server',
  mount(root, ctx) {
    const card = h('section', { class: 'card' });
    root.append(h('p', { class: 'muted intro' }, 'Keeps this Mac running alerts with the lid closed. Switch it off before the laptop goes in a bag: an awake laptop in a closed bag can overheat.'), card);
    let timer = null;
    let busy = false;

    let current = { hasLid: true, on: false, ready: false };

    function draw(s, note) {
      current = s;
      clear(card);
      card.append(h('h2', null, 'Lid-closed server mode'));
      if (!s.hasLid) {
        card.append(h('p', { class: 'muted' }, 'This Mac has no lid, so there is nothing to set.'));
        return;
      }
      const input = h('input', { type: 'checkbox', id: 'server-switch', role: 'switch', checked: s.on, disabled: busy || !s.ready });
      input.addEventListener('change', () => toggle(input.checked));
      card.append(
        h('div', { class: 'row-line' },
          h('div', null,
            h('label', { class: 'lab', for: 'server-switch' }, s.on ? 'On: the Mac stays awake with the lid closed' : 'Off: the Mac sleeps normally'),
            h('div', { class: 'help' }, statusLine(s))),
          h('span', { class: 'switch' }, input, h('span'))));
      if (!s.ready) {
        card.append(h('p', { class: 'warn' }, s.on
          ? 'Server mode is on, but this page cannot switch it off until a one-time setup is done. Open Terminal on the Mac, go to the project folder and run ./start.sh once (or run ./server-mode.sh off to switch it off right now).'
          : 'One-time setup needed. Open Terminal on the Mac, go to the project folder and run ./start.sh once. It asks for your Mac password one time and lets this page switch server mode without it. The website never sees the password.'));
      }
      if (note) card.append(h('p', { class: note.ok ? 'msg ok' : 'msg err', role: 'status' }, note.text));
      card.append(h('h3', { class: 'cc-label' }, 'What it does'),
        h('p', { class: 'muted' }, 'Lid closes: media is paused, sound muted, brightness 0, Low Power Mode on, the Mac locks. Lid opens: Low Power Mode and brightness are restored, the Mac stays locked. On battery you get a critical push at 20% and 10%.'));
    }

    async function load(note) {
      try {
        draw(await api('/api/server-mode'), note);
      } catch (err) {
        clear(card);
        card.append(h('p', { class: 'msg err' }, err.message));
      }
    }

    async function toggle(on) {
      busy = true;
      draw(current, { ok: true, text: on ? 'Switching on…' : 'Switching off…' });
      try {
        const next = await api('/api/server-mode', { method: 'POST', body: { on } });
        busy = false;
        draw(next, { ok: true, text: on ? 'Server mode is on.' : 'Server mode is off.' });
      } catch (err) {
        busy = false;
        await load({ ok: false, text: err.message });
      }
    }

    load();
    timer = setInterval(() => { if (!busy && !document.hidden) load(); }, REFRESH_MS);
    return { destroy() { clearInterval(timer); } };
  },
};
