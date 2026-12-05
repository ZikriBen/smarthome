/* settings-r1: the saved theme, applied BEFORE first paint. A classic, synchronous, external script in <head> (the public origin's CSP is
 * script-src 'self': no inline script). Same rules as src/theme.ts: localStorage 'm3-theme' = light | dark | auto (missing / anything else = auto);
 * ?theme=light|dark (screenshots) wins for this page only. auto = no data-theme: tokens.color.css follows prefers-color-scheme, and
 * <meta name="color-scheme" content="light dark"> paints the empty page in the system scheme until the CSS chunk arrives. */
(function () {
  try {
    var d = document.documentElement, t = null;
    try { t = new URLSearchParams(location.search).get('theme'); } catch (e) { /* */ }
    if (t !== 'light' && t !== 'dark') { try { t = localStorage.getItem('m3-theme'); } catch (e) { t = null; } }
    if (t === 'light' || t === 'dark') { d.setAttribute('data-theme', t); d.style.colorScheme = t; }
  } catch (e) { /* never block the app */ }
})();
