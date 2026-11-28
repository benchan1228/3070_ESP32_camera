/* No login. A random browser session protects review, family and speaker actions. */
(() => {
  'use strict';
  const originalFetch = window.fetch.bind(window);
  let browserSession, refreshedAt = 0, refreshing;
  function refreshSession() {
    return originalFetch('/api/auth/me', {credentials:'same-origin', cache:'no-store'})
      .then(async response => {
        if (!response.ok) throw Error('Could not connect to the dashboard. Reload to retry.');
        browserSession = await response.json();
        refreshedAt = Date.now();
        return browserSession;
      });
  }
  window.authReady = refreshSession();
  window.fetch = async (input, options = {}) => {
    const url = new URL(input instanceof Request ? input.url : String(input), location.href);
    if (url.origin !== location.origin) return originalFetch(input, options);
    await window.authReady;
    const headers = new Headers(options.headers || (input instanceof Request ? input.headers : undefined));
    const method = (options.method || (input instanceof Request ? input.method : 'GET')).toUpperCase();
    if (!['GET','HEAD','OPTIONS'].includes(method)) {
      // Refresh before a user action after an idle tab; never replay a mutation.
      if (Date.now() - refreshedAt > 20 * 60 * 1000) {
        refreshing ||= refreshSession().finally(() => { refreshing = null; });
        await refreshing;
      }
      headers.set('X-CSRF-Token', browserSession.csrf);
    }
    return originalFetch(input, {...options, headers, credentials:'same-origin'});
  };
})();
