import { h } from '../dom.js';
import { api } from '../api.js';

// "Password" card on the Settings page. Changing it logs every other device out; this one stays logged in.
const MIN_LENGTH = 12;

export function passwordCard() {
  // A password manager (iCloud Keychain) updates a saved password only next to a username, so there is a hidden one.
  const username = h('input', { type: 'text', class: 'sr-only', value: 'rsi-alert', autocomplete: 'username', tabindex: '-1', 'aria-hidden': 'true' });
  const field = (id, label, autocomplete) => {
    const input = h('input', { type: 'password', id, autocomplete, required: true });
    return { input, row: h('div', { class: 'field' }, h('label', { class: 'lab', for: id }, label), input) };
  };
  const current = field('pw-current', 'Current password', 'current-password');
  const next = field('pw-new', `New password (at least ${MIN_LENGTH} characters)`, 'new-password');
  const again = field('pw-again', 'New password again', 'new-password');
  const message = h('p', { class: 'msg', role: 'status' });
  const button = h('button', { class: 'btn primary', type: 'submit' }, 'Change password');
  const form = h('form', null, username, current.row, next.row, again.row, h('div', { class: 'ctl' }, button, message));
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    message.className = 'msg err';
    if (next.input.value.length < MIN_LENGTH) { message.textContent = `The new password needs at least ${MIN_LENGTH} characters.`; return; }
    if (next.input.value !== again.input.value) { message.textContent = 'The two new passwords are different.'; return; }
    button.disabled = true;
    try {
      await api('/api/password', { method: 'POST', body: { current: current.input.value, new: next.input.value } });
      form.reset();
      message.className = 'msg ok';
      message.textContent = 'Password changed. Every other device has to log in again.';
    } catch (err) {
      message.textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });
  return h('section', { class: 'card' }, h('h2', null, 'Password'), form);
}
