import { h } from '../dom.js';
import { api } from '../api.js';

// A view is { id, label, mount(root, ctx) -> { update?(dashboard), destroy?() } }. The login form is the
// one screen outside that list: main.js shows it whenever the session is missing.
export function mountLogin(root, onLoggedIn) {
  const message = h('p', { class: 'msg err', role: 'alert' });
  // A password manager (iCloud Keychain) saves a password only next to a username, so there is a hidden one.
  const username = h('input', {
    type: 'text', class: 'sr-only', value: 'rsi-alert', autocomplete: 'username', tabindex: '-1', 'aria-hidden': 'true',
  });
  const input = h('input', {
    type: 'password', id: 'password', autocomplete: 'current-password', required: true,
    'aria-label': 'Password',
  });
  const button = h('button', { class: 'btn primary', type: 'submit' }, 'Log in');
  const form = h('form', { class: 'login' },
    h('h1', null, 'RSI Alert'),
    username, input, button, message);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    button.disabled = true;
    message.textContent = '';
    try {
      await api('/api/login', { method: 'POST', body: { password: input.value } });
      input.value = '';
      onLoggedIn();
    } catch (err) {
      message.textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });
  root.append(form);
  input.focus();
  return { destroy() { form.remove(); } };
}
