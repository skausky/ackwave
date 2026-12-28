// The theme, and which of the two views opens first: the same for the simple app and the console,
// remembered by this browser. Loaded first, in the page's head, so nothing flashes.
// Automatic follows Home Assistant's own light or dark when the page sits in its sidebar
// (the two share an address there), else the system's.
(function () {
  'use strict';
  const root = document.documentElement;
  const get = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  const put = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } };
  const FULL = /\/index\.html$/.test(location.pathname), NAMED = /\/simple\.html$/.test(location.pathname);
  if (!FULL && !NAMED && get('ackwave.first') === 'full') location.replace(`index.html${location.hash.startsWith('#/') ? location.hash : ''}`);

  function host() {                                  // Home Assistant's page around this one, or null
    try { return window.parent !== window && window.parent.document.querySelector('home-assistant') ? window.parent.document : null; } catch (e) { return null; }
  }
  function hostLook() {                              // 'light', 'dark' or null (not in Home Assistant)
    const d = host();
    if (!d) return null;
    try {
      const v = d.defaultView.getComputedStyle(d.documentElement).getPropertyValue('--primary-background-color').trim();
      if (!v) return null;
      const cv = document.createElement('canvas').getContext('2d');
      cv.fillStyle = '#000'; cv.fillStyle = v;       // any way of writing a colour, read back as #rrggbb
      const m = /^#(..)(..)(..)$/.exec(cv.fillStyle);
      if (!m) return null;
      const [r, g, b] = m.slice(1).map((x) => parseInt(x, 16));
      return 0.299 * r + 0.587 * g + 0.114 * b > 128 ? 'light' : 'dark';
    } catch (e) { return null; }
  }
  const T = {
    pick: get('ackwave.theme') || 'auto',
    inHA: !!host(),
    onchange: null,
    apply() {
      const want = T.pick === 'light' || T.pick === 'dark' ? T.pick : hostLook();
      if ((root.dataset.theme || null) === want) return;
      if (want) root.dataset.theme = want; else delete root.dataset.theme;
      if (T.onchange) T.onchange();
    },
    set(v) { T.pick = v === 'light' || v === 'dark' ? v : 'auto'; put('ackwave.theme', T.pick); T.apply(); },
    first() { return get('ackwave.first') === 'full' ? 'full' : 'simple'; },
    setFirst(v) { put('ackwave.first', v === 'full' ? 'full' : 'simple'); },
  };
  window.AckTheme = T;
  T.apply();
  try {                                              // Home Assistant's theme changed while open
    const d = host();
    if (d) new MutationObserver(() => T.apply()).observe(d.documentElement, { attributes: true, attributeFilter: ['style', 'class'] });
  } catch (e) { /* not ours to watch */ }
}());

// How this browser likes to look at things (never the map's layout: that lives on the Pi)
window.AckPref = {
  get: (k) => { try { return localStorage.getItem('ackwave.' + k); } catch (e) { return null; } },
  set: (k, v) => { try { localStorage.setItem('ackwave.' + k, v); } catch (e) { /* private mode */ } },
};
