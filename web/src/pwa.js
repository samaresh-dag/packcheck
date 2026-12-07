// M6b: make PackCheck installable. Registers the service worker (dist/sw.js, built from
// src/sw.js) and offers "Install app" in the footer where the browser allows it:
//   * Chrome/Edge/Samsung on Android fire `beforeinstallprompt`: a button shows the native dialog;
//   * Safari on iPhone has no such event: a short "Share → Add to Home Screen" tip instead;
//   * already installed (running standalone) or unsupported: nothing is shown.
const slot = () => document.getElementById('install-slot');
const standalone = () =>
  matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
// iPhone/iPad (iPadOS Safari says "Macintosh", so touch points tell it apart) in a browser that
// has Share -> Add to Home Screen: Safari, and Chrome/Edge/Firefox since iOS 16.4. Not in-app
// browsers (LinkedIn, Instagram, Facebook, Google app): they have no such menu, and the footer
// links to LinkedIn, so that is a likely way in (M6b review).
export function iosInstallTip(ua = navigator.userAgent, platform = navigator.platform, touch = navigator.maxTouchPoints) {
  const ios = /iphone|ipad|ipod/i.test(ua) || (platform === 'MacIntel' && touch > 1);
  const inApp = /FBAN|FBAV|Instagram|LinkedInApp|GSA\//.test(ua);
  return ios && !inApp;
}

export function setup() {
  // Only the production build has a dist/sw.js; the dev server must never get a stale worker
  if ('serviceWorker' in navigator && import.meta.env.PROD) {
    // After the page has loaded: installing caches the whole ~300 KB shell, which must not compete
    // with the first visit's own downloads on a slow phone network (Lighthouse Home: 76 -> back up)
    const register = () =>
      navigator.serviceWorker.register('/sw.js').catch(() => {
        /* no worker (private mode, blocked): the site works exactly as before */
      });
    if (document.readyState === 'complete') register();
    else addEventListener('load', register, { once: true });
  }
  if (standalone() || !slot()) return;

  let deferred = null;
  addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault(); // our button, not the browser's mini-bar
    deferred = event;
    slot().innerHTML = '<button type="button" class="install-btn">Install app</button>';
    slot().querySelector('button').addEventListener('click', async () => {
      try {
        await deferred?.prompt();
        await deferred?.userChoice;
      } catch {
        /* the browser refused (e.g. already shown once): nothing to do */
      }
      deferred = null;
      slot().replaceChildren();
      document.getElementById('main')?.focus({ preventScroll: true }); // keyboard focus isn't lost
    });
  });
  addEventListener('appinstalled', () => slot().replaceChildren());
  if (iosInstallTip()) {
    slot().textContent = 'iPhone: tap Share, then "Add to Home Screen" to install.';
  }
}
