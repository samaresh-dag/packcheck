// M6b: make PackCheck installable. Registers the service worker (dist/sw.js, built from
// src/sw.js) and offers "Install app" in the footer where the browser allows it:
//   * Chrome/Edge/Samsung on Android fire `beforeinstallprompt`: a button shows the native dialog;
//   * iPhone/iPad have no such event (Apple lets no website install itself), so the same
//     "Install app" button opens a 3-step picture guide to Apple's own Share -> Add to Home
//     Screen (user call: "Add to Home Screen" is jargon next to "Install app");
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
    slot().innerHTML = '<button type="button" class="install-btn">Install app</button>';
    slot().querySelector('button').addEventListener('click', showIosGuide);
  }
}

// Apple's own icons, drawn so people can spot them on screen: Share (box + up arrow) and
// Add to Home Screen (box + plus)
const SHARE = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 3v12M8 7l4-4 4 4M6 11H5v10h14V11h-1"/></svg>';
const ADD = '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="4" y="4" width="16" height="16" rx="4"/><path d="M12 8v8M8 12h8"/></svg>';

function showIosGuide() {
  let dialog = document.getElementById('install-guide');
  if (!dialog) {
    dialog = document.createElement('dialog');
    dialog.id = 'install-guide';
    dialog.className = 'install-guide';
    dialog.setAttribute('aria-labelledby', 'install-guide-title');
    dialog.innerHTML = `
      <h2 id="install-guide-title">Install PackCheck</h2>
      <p class="note">On iPhone, Apple installs apps from websites in two taps:</p>
      <ol>
        <li><span class="icon">${SHARE}</span><span>Tap <strong>Share</strong>: at the bottom of
          Safari, or behind the <strong>•••</strong> button.</span></li>
        <li><span class="icon">${ADD}</span><span>Scroll down and tap <strong>Add to Home
          Screen</strong>, then <strong>Add</strong>.</span></li>
        <li><span class="icon app-dot" aria-hidden="true">p.</span><span>PackCheck appears on your
          home screen. Open it from there, like any app.</span></li>
      </ol>
      <form method="dialog"><button class="btn" autofocus>Got it</button></form>`;
    document.body.append(dialog);
  }
  dialog.showModal();
}
