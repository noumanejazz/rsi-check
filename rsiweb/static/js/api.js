// One place that talks to the server. Every call carries the header the server requires for changes
// (a page on another website cannot add it), and a 401 sends the page back to the login form.

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

let onLoggedOut = () => {};
export function setLoggedOutHandler(fn) {
  onLoggedOut = fn;
}

export async function api(path, { method = 'GET', body } = {}) {
  const headers = { 'X-RSI-Web': '1' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch(path, {
      method,
      headers,
      credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    throw new ApiError(0, 'Cannot reach the server. Is the Mac on?');
  }
  let data = null;
  try {
    data = await res.json();
  } catch (err) {
    /* not JSON */
  }
  if (res.status === 401 && path !== '/api/login') onLoggedOut();
  if (!res.ok) throw new ApiError(res.status, (data && data.error) || `Error ${res.status}`);
  return data;
}
