// About us: the scroll story, opened only from the header button (Home never shows it).
// Each chapter is exactly one screen of one colour and the page snaps between them; when a
// chapter arrives, its pieces enter in a staged sequence. Live numbers come from shelf_health;
// the two shelf medians are from the 29 Nov 2026 snapshot (Milk 3.2 g over 175, Paneer 18.6 g
// over 70). With reduced motion (or no IntersectionObserver) everything is simply shown.
import { shelfHealth } from '../api.js';
import { reducedMotion } from '../ui.js';

const FLAGS = ['High sugar', 'High sodium', 'Sat fat', 'Trans fat', 'Palm oil', 'Ultra-processed', '5+ additives'];
const CHAPTERS = ['About us', 'The shelf', 'Fair fights', 'Missing numbers', 'Red flags', 'Your turn'];
const SNAPSHOT_MISSING_PCT = 58; // replaced by the live share once shelf_health answers

export async function render(main) {
  document.documentElement.classList.add('about-mode'); // scroll snapping, header over chapter 1
  main.innerHTML = markup();
  const story = { total: null, counted: false, big: main.querySelector('[data-count]') };
  const animate = !reducedMotion() && 'IntersectionObserver' in window;
  let io = null;
  if (animate) {
    main.classList.add('animate');
    io = watchChapters(main, story);
  }
  wireDots(main);
  fillLiveNumbers(main, story, animate);
  return () => {
    io?.disconnect();
    document.documentElement.classList.remove('about-mode');
  };
}

/** A chapter that is mostly on screen gets `.in` (its entrance runs once) and lights its dot. */
function watchChapters(main, story) {
  const dots = main.querySelectorAll('.chapter-dots button');
  const io = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const i = Number(entry.target.dataset.chapter);
      entry.target.classList.add('in');
      dots.forEach((d, k) => d.setAttribute('aria-current', String(k === i)));
      if (i === 1) countUp(story);
    }
  }, { threshold: 0.55 });
  main.querySelectorAll('.chapter').forEach((c) => io.observe(c));
  return io;
}

function wireDots(main) {
  main.querySelectorAll('.chapter-dots button').forEach((btn) => {
    btn.addEventListener('click', () => {
      main.querySelector(`#chapter-${btn.dataset.go}`)
        .scrollIntoView({ behavior: reducedMotion() ? 'auto' : 'smooth' });
    });
  });
}

/** The story is already on screen; swap in today's numbers when they arrive. */
async function fillLiveNumbers(main, story, animate) {
  let shelves;
  try {
    shelves = await shelfHealth();
  } catch {
    return; // the story reads fine with the snapshot numbers
  }
  const total = shelves.reduce((a, s) => a + s.products, 0);
  const incomplete = shelves.reduce((a, s) => a + s.incomplete, 0);
  if (!total) return;
  story.total = total;
  story.big.setAttribute('aria-label', `${total.toLocaleString('en-IN')} products`);
  if (!animate || story.big.closest('.chapter').classList.contains('in')) countUp(story, !animate);
  const pct = Math.round((100 * incomplete) / total);
  const squares = main.querySelector('.squares');
  squares.setAttribute('aria-label', `${pct} of every 100 labels are missing protein or calories`);
  squares.querySelectorAll('span').forEach((sq, i) => sq.classList.toggle('gap', i >= 50 - Math.round(pct / 2)));
  main.querySelector('[data-pct]').textContent = `${pct}%`;
  // the headline must stay true as the data changes, not just the small print
  main.querySelector('[data-missing-headline]').textContent = pct > 50
    ? 'More than half the labels skip a number.'
    : `${pct}% of labels skip a number.`;
}

function countUp(story, instant = false) {
  const { total, big } = story;
  if (!total || story.counted) return;
  story.counted = true;
  if (instant) {
    big.textContent = total.toLocaleString('en-IN');
    return;
  }
  const start = performance.now();
  const tick = (now) => {
    const t = Math.min((now - start) / 1400, 1);
    big.textContent = Math.round(total * (1 - (1 - t) ** 3)).toLocaleString('en-IN');
    if (t < 1) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

// `.t` = a piece that enters when its chapter arrives; --d = its place in the sequence.
// `.mask` = a headline that wipes up from behind its own edge.
const chapter = (i, cls, body) => `<section class="chapter ${cls}" id="chapter-${i}" data-chapter="${i}" aria-label="${CHAPTERS[i]}"><div class="wrap">${body}</div></section>`;

const markup = () => `
  ${chapter(0, 'ch-ground', `
    <p class="kicker t" style="--d:0">About us</p>
    <h1 class="mask hero-title"><span class="t" style="--d:1">Kya hai is <mark>packet</mark> mein?</span></h1>
    <p class="t" style="--d:3">We read every Indian food label on Open Food Facts, so you can compare packets in the aisle.</p>
    <p class="scroll-cue t" style="--d:5" aria-hidden="true">Scroll ↓</p>`)}
  ${chapter(1, 'ch-ink', `
    <p class="kicker t" style="--d:0">Chapter 1 · The shelf</p>
    <p class="big-number t" style="--d:1" data-count aria-label="Thousands of products">Thousands of</p>
    <p class="t" style="--d:3">packets sold in India, each label typed in by a volunteer on Open Food Facts, refreshed every day.</p>`)}
  ${chapter(2, 'ch-magenta', `
    <p class="kicker t" style="--d:0">Chapter 2 · Fair fights only</p>
    <h2 class="mask"><span class="t" style="--d:1">Milk is not paneer.</span></h2>
    <div class="versus" aria-hidden="true">
      <span class="card">Milk<small>median 3.2 g protein</small></span>
      <span class="card">Paneer<small>median 18.6 g protein</small></span>
    </div>
    <p class="t" style="--d:6">So we never rank them together. A packet only competes with its own shelf, from Curd to Namkeen.</p>`)}
  ${chapter(3, 'ch-white', `
    <p class="kicker t" style="--d:0">Chapter 3 · The missing numbers</p>
    <h2 class="mask"><span class="t" style="--d:1" data-missing-headline>More than half the labels skip a number.</span></h2>
    <div class="squares" role="img" aria-label="${SNAPSHOT_MISSING_PCT} of every 100 labels are missing protein or calories">
      ${Array.from({ length: 50 }, (_, i) => `<span style="--i:${i}" class="${i >= 50 - SNAPSHOT_MISSING_PCT / 2 ? 'gap' : ''}"></span>`).join('')}
    </div>
    <p class="note t" style="--d:8;font-size:14px">Each square is 2% of packets. Dashed: no protein or calories on record (<span data-pct>${SNAPSHOT_MISSING_PCT}%</span>).</p>
    <p class="t" style="--d:9">We never fill a gap with 0. Missing stays <b>N/A</b>, and one tap sends you to Open Food Facts to add it.</p>`)}
  ${chapter(4, 'ch-leaf', `
    <p class="kicker t" style="--d:0">Chapter 4 · The red flags</p>
    <h2 class="mask"><span class="t" style="--d:1">7 checks. Every packet. Every day.</span></h2>
    <div class="flag-stickers">${FLAGS.map((f, i) => `<span style="--i:${i};--r:${i % 2 ? 2 : -3}deg">${f}</span>`).join('')}</div>
    <p class="t" style="--d:9">A missing input is never "clean": it shows as unverified, so you know what the label didn't say.</p>`)}
  ${chapter(5, 'ch-ground', `
    <p class="kicker t" style="--d:0">Your turn</p>
    <h2 class="mask"><span class="t" style="--d:1">Pick a shelf.</span></h2>
    <div class="actions t" style="--d:3"><a class="btn" href="#/shelf/Paneer">Paneer</a><a class="btn" href="#/shelf/Namkeen%20%26%20Chips">Namkeen</a>
      <a class="btn" href="#/shelf/Oats">Oats</a><a class="btn primary" href="#/scan">Scan a packet</a><a class="btn dark" href="#/">← Home</a></div>
    <p class="made-by t" style="--d:5">Built by Samaresh M S, a data engineer, on open data.
      <a class="btn linkedin" href="https://www.linkedin.com/in/samaresh-m-s-882b931a0/" target="_blank" rel="noopener me">Say hi on LinkedIn ↗</a></p>`)}
  <nav class="chapter-dots" aria-label="Chapters">
    ${CHAPTERS.map((c, i) => `<button type="button" data-go="${i}" aria-label="Go to: ${c}" aria-current="${i === 0}"></button>`).join('')}
  </nav>`;
