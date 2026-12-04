// Compare 2-4 products. Verdict cards up top (rank on shelf, nutrients won, flags: no invented
// score), the overlaid fingerprints, then the table with a direction on every row. The URL holds
// the comparison (#/compare?c=a,b,c), so it can be shared; the tray follows it.
import { clearCompare, setCompare } from '../main.js';
import { productRank, products as getProducts, search, shelves as getShelves } from '../api.js';
import { esc, looksLikeBarcode, normalizeBarcode, shortLabel } from '../lib.js';
import { errorBox, listLoading, loading, productRow } from '../ui.js';
import { addBox, keyFieldFor, nutrientTable, overlay, valuesOf, verdictCards } from './compare-parts.js';

const MAX = 4;
const hrefFor = (codes, perServingMode) =>
  `#/compare?c=${codes.map(encodeURIComponent).join(',')}${perServingMode ? '&per=serving' : ''}`;

export async function render(main, { query }) {
  const codes = [...new Set((query.get('c') ?? '').split(',').map((c) => c.trim()).filter(Boolean))].slice(0, MAX);
  const perServingMode = query.get('per') === 'serving';
  if (codes.length < 2) {
    main.innerHTML = `<div class="wrap"><h1 class="page-title">Compare</h1>
      <div class="empty">Pick at least two products from the same shelf: search below, tap “+ Compare” on a product, or long-press it on a shelf.</div>
      ${addBox(codes.length)}</div>`;
    wireAdd(main, codes, perServingMode);
    return;
  }
  main.innerHTML = `<div class="wrap">${loading('the comparison')}</div>`;
  let list;
  let ranks;
  let shelves;
  try {
    const rows = await getProducts(codes);
    list = codes.map((c) => rows.find((r) => r.code === c)).filter(Boolean);
    [ranks, shelves] = await Promise.all([
      Promise.all(list.map((p) => productRank(p.code).catch(() => null))),
      getShelves().catch(() => []),
    ]);
  } catch (err) {
    main.innerHTML = `<div class="wrap">${errorBox(err)}</div>`;
    return;
  }
  setCompare(list.map((p) => ({ code: p.code, name: shortLabel(p) })));
  main.innerHTML = page(list, ranks, shelves, perServingMode);
  wire(main, list.map((p) => p.code), perServingMode);
}

function page(list, ranks, shelves, perServingMode) {
  const values = valuesOf(list, perServingMode);
  const codes = list.map((p) => p.code);
  const cats = [...new Set(list.map((p) => p.category))];
  const keyField = keyFieldFor(list, shelves);
  const per = list.every((p) => p.is_liquid) ? 'ml' : list.some((p) => p.is_liquid) ? 'g / ml' : 'g';
  const context = cats.length === 1
    ? `<p class="note compare-context">All from <b>${esc(cats[0])}</b>. ${keyField ? 'The starred row is the nutrient that separates products most on this shelf.' : ''}</p>`
    : `<div class="incomplete-box" role="note">These come from different shelves (${cats.map(esc).join(', ')}). Fine to look, but PackCheck only <em>ranks</em> within one shelf.</div>`;
  return `<div class="wrap">
    <div class="compare-head">
      <h1 class="page-title">Compare</h1>
      <button type="button" class="btn" id="share">Share ↗</button>
    </div>
    <p class="note" id="share-status" role="status"></p>
    ${context}
    ${verdictCards(list, values, ranks)}
    ${overlay(list)}
    <div class="unit-toggle" role="group" aria-label="Show values">
      <a class="pill ${perServingMode ? '' : 'dark'}" href="${hrefFor(codes, false)}" aria-current="${!perServingMode}">Per 100 ${per}</a>
      <a class="pill ${perServingMode ? 'dark' : ''}" href="${hrefFor(codes, true)}" aria-current="${perServingMode}">Per serving</a>
    </div>
    ${perServingMode ? `<p class="note">Servings: ${list.map((p, i) => `${i + 1}: ${esc(p.serving_size ?? 'not on label (N/A)')}`).join(' · ')}</p>` : ''}
    <div class="scroll-x" tabindex="0" role="region" aria-label="Comparison table">${nutrientTable(list, values, keyField)}</div>
    <p class="note">♛ = best trusted value. A missing value is N/A and a doubtful one is marked; neither can win.</p>
    ${addBox(list.length)}
    <div class="actions"><button type="button" class="btn" id="clear">Clear and start over</button></div>
  </div>`;
}

function wire(main, codes, perServingMode) {
  main.querySelectorAll('[data-remove]').forEach((btn) => btn.addEventListener('click', () => {
    location.hash = hrefFor(codes.filter((c) => c !== btn.dataset.remove), perServingMode);
  }));
  main.querySelectorAll('.legend').forEach((btn) => btn.addEventListener('click', () => focusSeries(main, btn)));
  main.querySelector('#share').addEventListener('click', () => share(main));
  main.querySelector('#clear').addEventListener('click', () => {
    clearCompare();
    location.hash = '#/';
  });
  wireAdd(main, codes, perServingMode);
}

/** Tapping a legend brings that product's shape to the front and fades the others. */
function focusSeries(main, btn) {
  const on = btn.getAttribute('aria-pressed') !== 'true';
  main.querySelectorAll('.legend').forEach((b) => b.setAttribute('aria-pressed', String(on && b === btn)));
  const group = main.querySelector('.ov-shapes');
  group.classList.toggle('focused', on);
  main.querySelectorAll('.ov-shape').forEach((s) => s.classList.toggle('front', on && s.dataset.series === btn.dataset.series));
  if (on) group.appendChild(group.querySelector(`.ov-shape[data-series="${btn.dataset.series}"]`)); // SVG paints in order
}

async function share(main) {
  const status = main.querySelector('#share-status');
  const url = location.href;
  try {
    if (navigator.share) await navigator.share({ title: 'PackCheck comparison', url });
    else {
      await navigator.clipboard.writeText(url);
      status.textContent = 'Link copied. Anyone with it sees this comparison.';
    }
  } catch (err) {
    if (err?.name !== 'AbortError') status.textContent = `Copy this link: ${url}`;
  }
}

function wireAdd(main, codes, perServingMode) {
  const form = main.querySelector('#add-form');
  if (!form) return;
  const out = main.querySelector('#add-results');
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const q = new FormData(form).get('q')?.toString().trim();
    if (!q) return;
    out.innerHTML = listLoading('results');
    try {
      const rows = (await search(looksLikeBarcode(q) ? (normalizeBarcode(q) ?? q) : q))
        .filter((p) => !codes.includes(p.code)).slice(0, 6);
      out.innerHTML = rows.length
        ? rows.map((p) => productRow(p).replace('<li>', `<li class="add-row"><button type="button" class="btn primary add-btn" data-add="${esc(p.code)}" aria-label="Add ${esc(shortLabel(p))}">+ Add</button>`)).join('')
        : `<li class="empty">Nothing found for “${esc(q)}”.</li>`;
      out.querySelectorAll('[data-add]').forEach((b) => b.addEventListener('click', () => {
        location.hash = hrefFor([...codes, b.dataset.add].slice(0, MAX), perServingMode);
      }));
    } catch (err) {
      out.innerHTML = `<li>${errorBox(err)}</li>`;
    }
  });
}
