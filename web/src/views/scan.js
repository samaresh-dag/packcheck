// Camera barcode scanning. Uses the browser's own BarcodeDetector when it reads EAN/UPC
// (Android Chrome); otherwise the `barcode-detector` ponyfill (zxing-wasm), loaded only here and
// with its WebAssembly served from our own origin. Typing the number always works too.
import wasmUrl from 'zxing-wasm/reader/zxing_reader.wasm?url';
import { search } from '../api.js';
import { esc, normalizeBarcode } from '../lib.js';
import { notFoundText, reducedMotion } from '../ui.js';

const FORMATS = ['ean_13', 'ean_8', 'upc_a', 'upc_e'];
const EVERY_MS = 250;

async function makeDetector() {
  if ('BarcodeDetector' in window) {
    const supported = await window.BarcodeDetector.getSupportedFormats();
    if (FORMATS.every((f) => supported.includes(f))) return new window.BarcodeDetector({ formats: FORMATS });
  }
  const mod = await import('barcode-detector/ponyfill');
  mod.prepareZXingModule({
    overrides: { locateFile: (path, prefix) => (path.endsWith('.wasm') ? wasmUrl : prefix + path) },
  });
  return new mod.BarcodeDetector({ formats: FORMATS });
}

const markup = () => `<div class="wrap">
  <h1 style="margin-top:24px;font-size:clamp(44px,12vw,72px)">Scan a packet</h1>
  <p class="note" style="font-size:16px">Point your camera at the barcode on the back.</p>
  <div class="viewfinder" id="vf"><video playsinline muted aria-label="Camera preview"></video><div class="aim" aria-hidden="true"></div></div>
  <p id="scan-status" role="status" class="note" style="font-size:15px">Starting the camera…</p>
  <p><button type="button" class="btn" id="again" hidden>Scan again</button></p>
  <form class="searchbar" id="manual">
    <label><span class="sr-only">Or type the barcode</span>
      <input name="code" inputmode="numeric" placeholder="Or type the barcode digits" autocomplete="off"></label>
    <button class="btn primary" type="submit">Go</button>
  </form>
</div>`;

export async function render(main) {
  main.innerHTML = markup();
  const ui = {
    status: main.querySelector('#scan-status'),
    video: main.querySelector('video'),
    vf: main.querySelector('#vf'),
    again: main.querySelector('#again'),
  };
  const cam = { stream: null, timer: null, busy: false, stopped: false };
  const stop = () => {
    cam.stopped = true;
    clearTimeout(cam.timer);
    cam.stream?.getTracks().forEach((t) => t.stop());
    cam.stream = null;
  };
  const start = () => startCamera(ui, cam, (code) => found(code));

  async function found(code) {
    if (cam.busy) return;
    cam.busy = true;
    stop();
    navigator.vibrate?.(60);
    await lookUp(code, ui);
    cam.busy = false;
  }

  main.querySelector('#manual').addEventListener('submit', (e) => {
    e.preventDefault();
    const code = normalizeBarcode(new FormData(e.target).get('code'));
    if (code) found(code);
    else ui.status.textContent = 'Barcodes have 8, 12, 13 or 14 digits.';
  });
  ui.again.addEventListener('click', () => {
    ui.again.hidden = true;
    ui.vf.querySelector('.stamp')?.remove();
    start();
  });
  await start();
  return stop;
}

// Ask for a sharp picture: iPhones otherwise default to 640x480, which forces the packet so
// close that the lens can't focus. Unknown constraints (focusMode) are simply ignored.
const VIDEO = {
  facingMode: { ideal: 'environment' },
  width: { ideal: 1920 },
  height: { ideal: 1080 },
  advanced: [{ focusMode: 'continuous' }],
};
const HINT_AFTER_MS = 6000; // no read yet: tell people what usually helps
const MAX_ERRORS = 12; // the reader itself keeps failing: say so instead of spinning forever

/** If Safari picked an ultra-wide lens (blurry up close), switch to the main back camera. */
async function mainBackCamera(stream) {
  const label = stream.getVideoTracks()[0]?.label ?? '';
  if (!/ultra/i.test(label)) return stream;
  const cams = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput');
  const main = cams.find((d) => /back|rear/i.test(d.label) && !/ultra|tele/i.test(d.label));
  if (!main) return stream;
  stream.getTracks().forEach((t) => t.stop());
  return navigator.mediaDevices.getUserMedia({ video: { ...VIDEO, deviceId: { exact: main.deviceId } }, audio: false });
}

/** Open the rear camera and poll the detector; a slow frame never overlaps the next. */
async function startCamera(ui, cam, onCode) {
  if (!navigator.mediaDevices?.getUserMedia || !window.isSecureContext) {
    ui.status.textContent = 'This browser cannot use the camera here. Type the barcode below.';
    return;
  }
  cam.stopped = false;
  try {
    cam.stream = await mainBackCamera(await navigator.mediaDevices.getUserMedia({ video: VIDEO, audio: false }));
    ui.video.srcObject = cam.stream;
    await ui.video.play();
    const detector = await makeDetector();
    ui.status.textContent = 'Looking for a barcode…';
    poll(ui, cam, detector, onCode);
  } catch (err) {
    cam.stream?.getTracks().forEach((t) => t.stop()); // never leave the camera on after a failure
    cam.stream = null;
    ui.status.textContent = err?.name === 'NotAllowedError'
      ? 'Camera permission was refused. You can allow it in your browser settings, or type the barcode below.'
      : 'Could not start the camera. Type the barcode below.';
  }
}

function poll(ui, cam, detector, onCode) {
  const started = Date.now();
  let errors = 0;
  let hinted = false;
  const tick = async () => {
    if (cam.stopped) return;
    if (ui.video.readyState >= 2) {
      try {
        const codes = await detector.detect(ui.video);
        errors = 0;
        const code = codes.map((c) => normalizeBarcode(c.rawValue)).find(Boolean);
        if (code) return onCode(code);
      } catch {
        errors += 1; // one unreadable frame is fine; a reader that never works is not
        if (errors >= MAX_ERRORS) {
          ui.status.textContent = "The barcode reader couldn't start in this browser. Type the barcode below.";
          return;
        }
      }
    }
    if (!hinted && Date.now() - started > HINT_AFTER_MS) {
      hinted = true;
      ui.status.textContent = 'Still looking… Hold the packet about 15–20 cm away, keep the whole barcode inside the box, and avoid glare.';
    }
    cam.timer = setTimeout(tick, EVERY_MS);
  };
  tick();
}

async function lookUp(code, ui) {
  ui.status.textContent = `Read ${code}. Looking it up…`;
  try {
    const rows = await search(code);
    if (rows.length) {
      if (!reducedMotion()) {
        ui.vf.insertAdjacentHTML('beforeend', '<div class="stamp" aria-hidden="true">Got it!</div>');
        await new Promise((r) => setTimeout(r, 450));
      }
      location.hash = `#/p/${encodeURIComponent(rows[0].code)}`;
      return;
    }
    ui.status.innerHTML = notFoundText(code);
  } catch (err) {
    ui.status.textContent = `Couldn't look it up: ${err.message}`;
  }
  ui.again.hidden = false;
}
