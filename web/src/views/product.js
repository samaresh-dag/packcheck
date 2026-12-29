// One product: fingerprint (tap a spoke), rank sticker (tap: peels back to show the shelf's #1),
// per-100 g / per-serving facts with N/A for anything missing, and the "help fill it in" link.
import { addToCompare } from '../main.js';
import { family, leaderboard, product as getProduct, productRank } from '../api.js';
import { LOW_ENERGY, MACROS_EXCEED_ENERGY, NA, NUTRIENTS, SORTS, brandOf, doubtful, energySplit, esc, formatValue, notRankedReason, perServing, shortLabel } from '../lib.js';
import {
  errorBox, fingerprintSvg, flagBadges, loading, notFoundText, productHref, shelfHref, wireFlips,
} from '../ui.js';

const OFF = (code) => `https://in.openfoodfacts.org/product/${encodeURIComponent(code)}`;

export async function render(main, { segment: code, query }) {
  main.innerHTML = `<div class="wrap">${loading('the product')}</div>`;
  let p;
  try {
    p = await getProduct(code);
  } catch (err) {
    main.innerHTML = `<div class="wrap">${errorBox(err)}</div>`;
    return;
  }
  if (!p) {
    main.innerHTML = `<div class="wrap"><h1 class="sr-only">Product not found</h1>
      <div class="empty">${notFoundText(code)}</div></div>`;
    return;
  }
  const perServingMode = Boolean(query.get('per') === 'serving' && p.serving_quantity_g);
  main.innerHTML = `<div class="wrap">
    ${header(p)}
    <section class="print-card" aria-labelledby="fp-h">
      <h2 id="fp-h" class="sr-only">Nutrient fingerprint</h2>
      ${fingerprintSvg(p)}
      <p class="fp-readout" aria-live="polite" id="readout">Tap a point to read it</p>
      <div id="rank-slot"></div>
    </section>
    <div id="peel-slot"></div>
    ${facts(p, perServingMode)}
    <div id="family-slot"></div>
    <div class="actions">
      <button type="button" class="btn primary" id="add-compare">+ Compare</button>
      <a class="btn" href="${OFF(p.code)}" rel="noopener">On Open Food Facts ↗</a>
    </div>
  </div>`;
  wireFlips(main);
  wireSpokes(main);
  main.querySelector('#add-compare').addEventListener('click', (e) => {
    addToCompare(p.code, shortLabel(p));
    e.currentTarget.textContent = 'Added ✓';
  });
  if (p.family_size > 1) showFamily(main, p); // no await: the rank shouldn't wait for it
  if (!notRankedReason(p) && p.category !== 'Other') await showRank(main, p);
}

/** Pack sizes of this product (same label per 100 g): ranked together, each barcode its own page. */
async function showFamily(main, p) {
  let members;
  try {
    members = await family(p.family_id);
  } catch {
    return;
  }
  const others = members.filter((m) => m.code !== p.code);
  if (!others.length) return;
  main.querySelector('#family-slot').innerHTML = `<section class="family-box" aria-labelledby="fam-h">
    <h2 id="fam-h">Other packs and label versions</h2>
    <p class="note">The same product under other barcodes: other pack sizes, or an older label on Open Food Facts. They count as one product, ranked on its newest label.</p>
    <ul class="family-list">${others.map((m) => `<li><a href="${productHref(m.code)}">${esc(m.name)}</a> <small>${esc(m.code)}</small></li>`).join('')}</ul>
  </section>`;
}

/** A Google search for this product: brand + name, the way a shopper would type it (user request).
 *  A plain link the user clicks: nothing is sent anywhere until then. */
const googleHref = (p) => `https://www.google.com/search?q=${encodeURIComponent(
  [brandOf(p), p.name].filter(Boolean).join(' '),
)}`;

// Shelves not taken from OFF's own category tags or a human review get a badge saying why.
const AUTO_SHELVED = {
  name_rule: ['auto-shelved', 'Shelf picked from the product name'],
  cap_reroute: ['auto-shelved', "Moved here because its fat or protein is beyond what the tagged shelf's products contain"],
  llm: ['AI-shelved', 'No rule or OFF tag places this product; an AI picked the shelf from its name, brand and ingredients'],
};
const shelvedBadge = (p) => {
  const why = AUTO_SHELVED[p.category_source];
  return why ? `<span class="badge warn" title="${why[1]}">${why[0]}</span>` : '';
};

function header(p) {
  return `<p class="crumbs"><a href="#/">Home</a> <span aria-hidden="true">→</span>
      ${p.category === 'Other' ? '<span>Unranked</span>' : `<a href="${shelfHref(p.category)}">${esc(p.category)}</a>`}
      ${shelvedBadge(p)}</p>
    ${brandOf(p) ? `<p class="brand-big">${esc(brandOf(p))}</p>` : ''}
    <h1 class="product-title ${brandOf(p) ? 'under-brand' : ''}"><a class="title-link" href="${googleHref(p)}"
      target="_blank" rel="noopener noreferrer" title="Search Google for this product (opens a new tab)">${esc(p.name)}<span
      class="ext" aria-hidden="true"> ↗</span><span class="sr-only"> (search Google, opens a new tab)</span></a></h1>
    ${flagBadges(p)}
    ${p.is_incomplete ? `<div class="incomplete-box"><strong>This label is missing protein or calories</strong>, so it isn't ranked.
      Anyone can add the numbers from the pack on Open Food Facts; they reach PackCheck the next day.
      <p style="margin:10px 0 0"><a class="btn primary" href="${OFF(p.code)}" rel="noopener">Help fill this in on OFF ↗</a></p></div>` : ''}
    ${energyBox(p)}`;
}

/** Why a label with impossible energy isn't ranked: less than its own macros hold, or too little for its shelf. */
function energyBox(p) {
  if (p.is_incomplete || !p.dq_warnings?.includes(LOW_ENERGY)) return '';
  const kcal = formatValue(p.kcal_100g, 'kcal');
  const per = `100 ${p.is_liquid ? 'ml' : 'g'}`;
  const why = p.dq_warnings.includes(MACROS_EXCEED_ENERGY)
    ? `<strong>The calories on this label don't add up</strong>: ${kcal} per ${per} is less than its own protein, carbs and fat
      contain. At least one of these numbers is wrong, and we can't tell which.`
    : `<strong>These numbers don't fit a ${esc(p.category.toLowerCase())} product per ${per}</strong>:
      ${kcal} is too little energy. They were most likely copied from the pack's per-serving column,
      or the product sits on the wrong shelf.`;
  return `<div class="incomplete-box">${why} So it isn't ranked, and every value below is marked doubtful.
      <p style="margin:10px 0 0"><a class="btn primary" href="${OFF(p.code)}" rel="noopener">Fix it on OFF ↗</a></p></div>`;
}

/** Per-100 g (or ml) / per-serving facts. Missing is N/A; a doubtful value says so in place. */
function facts(p, perServingMode) {
  const per = p.is_liquid ? '100 ml' : '100 g';
  const href = productHref(p.code);
  const servingToggle = p.serving_quantity_g
    ? `<a class="pill ${perServingMode ? 'dark' : ''}" href="${href}?per=serving" aria-current="${perServingMode}">Per serving (${esc(formatValue(p.serving_quantity_g, p.is_liquid ? 'ml' : 'g'))})</a>`
    : '<span class="pill" aria-disabled="true">Per serving: N/A</span>';
  const cells = NUTRIENTS.map((n) => {
    const raw = perServingMode ? perServing(p[n.field], p.serving_quantity_g) : p[n.field];
    const shown = formatValue(raw, n.unit);
    const doubt = doubtful(p, n.field) ? '<small class="doubt">doubtful: label value looks wrong</small>' : '';
    const kind = n.parent ? 'sub' : n.field === 'kcal_100g' ? 'energy' : 'total';
    return `<div class="${kind}"><dt>${esc(n.label)}</dt><dd class="${shown === NA || doubt ? 'na' : ''}">${esc(shown)}${doubt}</dd></div>`;
  }).join('');
  const notes = p.dq_warnings?.length ? ` · data notes: ${esc(p.dq_warnings.join(', ').replaceAll('_', ' '))}` : '';
  return `<div class="unit-toggle" role="group" aria-label="Show values">
      <a class="pill ${perServingMode ? '' : 'dark'}" href="${href}" aria-current="${!perServingMode}">Per ${per}</a>
      ${servingToggle}
    </div>
    <section class="label-panel" aria-labelledby="facts-title">
      <h2 id="facts-title">Nutrition <span>${perServingMode ? 'per serving' : `per ${per}`}</span></h2>
      ${splitBar(energySplit(p))}
      <dl class="facts">${cells}</dl>
    </section>
    <p class="note">${perServingMode ? `Per serving: ${esc(p.serving_size ?? '')}` : `Per ${per}`} · Source: Open Food Facts${notes}</p>`;
}

/** Where the calories come from: protein / carbs / fat, labelled (colour is never the only cue). */
function splitBar(split) {
  if (!split) return '';
  const parts = [['protein', 'Protein'], ['carbs', 'Carbs'], ['fat', 'Fat']].filter(([k]) => split[k] > 0);
  const text = parts.map(([k, l]) => `${l} ${split[k]}%`).join(', ');
  return `<figure class="split">
      <div class="split-bar" role="img" aria-label="Calories from: ${text}">${parts.map(([k]) => `<span class="${k}" style="flex-grow:${split[k]}"></span>`).join('')}</div>
      <figcaption>Calories from ${parts.map(([k, l]) => `<span class="key ${k}">${l} <b>${split[k]}%</b></span>`).join('')}</figcaption>
    </figure>`;
}

function wireSpokes(main) {
  const readout = main.querySelector('#readout');
  main.querySelectorAll('.fp-spoke').forEach((g) => {
    const show = () => { readout.textContent = g.getAttribute('aria-label'); };
    g.addEventListener('click', show);
    g.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); show(); }
    });
  });
}

async function showRank(main, p) {
  let rank;
  try {
    rank = await productRank(p.code);
  } catch {
    return; // the rank is a bonus; the page is complete without it
  }
  if (!rank) return; // a shelf with no default sort (Ghee): no rank to show
  const s = SORTS[rank.sort];
  const label = s.label.toLowerCase();
  const slot = main.querySelector('#rank-slot');
  slot.innerHTML = `<button type="button" class="rank-sticker" aria-expanded="false" aria-controls="peel-slot">
    #${rank.rank}<small>of ${Number(rank.ranked).toLocaleString('en-IN')} · ${esc(label)}</small></button>`;
  slot.querySelector('button').addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    const open = btn.getAttribute('aria-expanded') !== 'true';
    btn.setAttribute('aria-expanded', String(open));
    const peel = main.querySelector('#peel-slot');
    if (!open) { peel.innerHTML = ''; return; }
    if (Number(rank.rank) === 1) { peel.innerHTML = '<div class="peel">This is the #1 on the shelf.</div>'; return; }
    try {
      const [best] = await leaderboard(p.category, [rank.sort], { maxRows: 1 });
      peel.innerHTML = `<div class="peel">#1 on ${esc(p.category)} by ${esc(label)}:
        <a href="${productHref(best.code)}">${esc(best.name)}</a> (${esc(formatValue(best[s.field], s.unit))})</div>`;
    } catch (err) {
      peel.innerHTML = errorBox(err);
    }
  });
}
