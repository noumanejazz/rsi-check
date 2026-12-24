// A classic (not module) script on purpose: when one of the page's module files fails to load, main.js never runs and the page
// would stay on "Loading…" with no message. After 8 s still loading, reload once (a failed file is almost always a one-off), and if
// it is still stuck say so, with a button. A healthy page removes the placeholder first, and this script then only clears its flag.
(function () {
  var KEY = 'rsiBootRetry';
  setTimeout(function () {
    var boot = document.getElementById('boot-loading');
    var retried = false;
    try {
      retried = sessionStorage.getItem(KEY) === '1';
      if (!boot) { sessionStorage.removeItem(KEY); return; }
      sessionStorage.setItem(KEY, '1');
    } catch (err) {
      retried = true;   // no storage: do not risk a reload loop
    }
    if (!boot) return;
    if (!retried) { location.reload(); return; }
    boot.textContent = 'The page did not finish loading. ';
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn';
    button.textContent = 'Reload';
    button.addEventListener('click', function () { location.reload(); });
    boot.appendChild(button);
  }, 8000);
})();
