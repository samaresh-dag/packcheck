// About us: the scroll story. Opened only from the header button; Home never shows it.
// Live numbers come from the shelf_health view; the two shelf medians are from the 29 Nov 2026
// snapshot (Milk 3.2 g over 175 products, Paneer 18.6 g over 70).
import { shelfHealth } from '../api.js';
import { reducedMotion } from '../ui.js';

const FLAGS = ['High sugar', 'High sodium', 'Sat fat', 'Trans fat', 'Palm oil', 'Ultra-processed', '5+ additives'];

export async function render(main) {
  const totalText = 'Thousands of';
  const hollow = 58; // 29 Nov 2026 snapshot; replaced by the live share below

  main.innerHTML = markup(totalText, hollow);

  fillLiveNumbers(main);
}

/** The story is already on screen; swap in today's numbers when they arrive. */
async function fillLiveNumbers(main) {
  let shelves;
  try {
    shelves = await shelfHealth();
  } catch {
    return; // the story reads fine with the snapshot numbers
  }
  const total = shelves.reduce((a, s) => a + s.products, 0);
  const incomplete = shelves.reduce((a, s) => a + s.incomplete, 0);
  if (!total) return;
  const big = main.querySelector('[data-count]');
  big.dataset.count = String(total);
  big.textContent = total.toLocaleString('en-IN');
  big.setAttribute('aria-label', `${total.toLocaleString('en-IN')} products`);
  const pct = Math.round((100 * incomplete) / total);
  const squares = main.querySelector('.squares');
  squares.setAttribute('aria-label', `${pct} of every 100 labels are missing protein or calories`);
  squares.querySelectorAll('span').forEach((sq, i) => sq.classList.toggle('gap', i >= 50 - Math.round(pct / 2)));
  main.querySelector('[data-pct]').textContent = `${pct}%`;
  countUp(big);
}

function countUp(el) {
  const target = Number(el?.dataset.count);
  if (!el || !target || reducedMotion() || !('IntersectionObserver' in window)) return;
  const io = new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) return;
    io.disconnect();
    const start = performance.now();
    const tick = (now) => {
      const t = Math.min((now - start) / 1200, 1);
      el.textContent = Math.round(target * (1 - (1 - t) ** 3)).toLocaleString('en-IN');
      if (t < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }, { threshold: 0.5 });
  io.observe(el);
}

const markup = (totalText, hollow) => `
    <section class="chapter" style="min-height:70vh">
      <div class="wrap">
        <p class="kicker">About us</p>
        <h1 style="font-size:clamp(56px,16vw,104px)">Kya hai is <mark style="background:var(--magenta);color:#fff;border-radius:12px;padding:0 .12em">packet</mark> mein?</h1>
        <p>We read every Indian food label on Open Food Facts, so you can compare packets in the aisle. Scroll on.</p>
      </div>
    </section>
    <section class="chapter ch-ink"><div class="wrap reveal">
      <p class="kicker">Chapter 1 · The shelf</p>
      <p class="big-number" data-count="" aria-label="${totalText} products">${totalText}</p>
      <p>packets sold in India, each label typed in by a volunteer on Open Food Facts, refreshed every day.</p>
    </div></section>
    <section class="chapter ch-magenta"><div class="wrap">
      <p class="kicker">Chapter 2 · Fair fights only</p>
      <h2 class="reveal">Milk is not paneer.</h2>
      <div class="versus" aria-hidden="true">
        <span class="card">Milk<small>median 3.2 g protein</small></span>
        <span class="card">Paneer<small>median 18.6 g protein</small></span>
      </div>
      <p class="reveal">So we never rank them together. A packet only competes with its own shelf, from Curd to Namkeen.</p>
    </div></section>
    <section class="chapter ch-white"><div class="wrap">
      <p class="kicker">Chapter 3 · The missing numbers</p>
      <h2 class="reveal">More than half the labels skip a number.</h2>
      <div class="squares" role="img" aria-label="${hollow} of every 100 labels are missing protein or calories">
        ${Array.from({ length: 50 }, (_, i) => `<span class="${i >= 50 - Math.round(hollow / 2) ? 'gap' : ''}"></span>`).join('')}
      </div>
      <p class="note" style="font-size:14px">Each square is 2% of packets. Dashed: no protein or calories on record (<span data-pct>${hollow}%</span>).</p>
      <p class="reveal">We never fill a gap with 0. Missing stays <b>N/A</b>, and one tap sends you to Open Food Facts to add it.</p>
    </div></section>
    <section class="chapter ch-leaf"><div class="wrap">
      <p class="kicker">Chapter 4 · The red flags</p>
      <h2 class="reveal">7 checks. Every packet. Every day.</h2>
      <div class="flag-stickers">${FLAGS.map((f) => `<span>${f}</span>`).join('')}</div>
      <p class="reveal">A missing input is never "clean": it shows as unverified, so you know what the label didn't say.</p>
    </div></section>
    <section class="chapter"><div class="wrap reveal">
      <p class="kicker">Your turn</p>
      <h2>Pick a shelf.</h2>
      <div class="actions"><a class="btn" href="#/shelf/Paneer">Paneer</a><a class="btn" href="#/shelf/Namkeen%20%26%20Chips">Namkeen</a>
        <a class="btn" href="#/shelf/Oats">Oats</a><a class="btn primary" href="#/scan">Scan a packet</a><a class="btn dark" href="#/">← Home</a></div>
    </div></section>`;
