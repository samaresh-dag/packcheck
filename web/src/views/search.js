// Text or barcode search. A barcode with exactly one match goes straight to the product.
import { search } from '../api.js';
import { esc, looksLikeBarcode, normalizeBarcode } from '../lib.js';
import { errorBox, loading, notFoundText, productRow } from '../ui.js';

export async function render(main, { query }) {
  const q = (query.get('q') ?? '').trim();
  const asCode = looksLikeBarcode(q) ? normalizeBarcode(q) : null;
  main.innerHTML = `<div class="wrap">
    <h1 class="sr-only">Search</h1>
    <form class="searchbar" role="search" style="margin-top:24px">
      <label><span class="sr-only">Search products or type a barcode</span>
        <input name="q" type="search" value="${esc(q)}" placeholder="Paneer, Maggi, oats, or a barcode" enterkeyhint="search"></label>
      <button class="btn primary" type="submit">Search</button>
    </form>
    <div id="results">${q ? loading('results') : ''}</div>
  </div>`;
  main.querySelector('form').addEventListener('submit', (e) => {
    e.preventDefault();
    const next = new FormData(e.target).get('q')?.toString().trim();
    if (next) location.hash = `#/search?q=${encodeURIComponent(next)}`;
  });
  if (!q) return;
  const out = main.querySelector('#results');
  if (looksLikeBarcode(q) && !asCode) {
    out.innerHTML = `<div class="empty">“${esc(q)}” isn't a valid barcode: they have 8, 12, 13 or 14 digits.</div>`;
    return;
  }
  try {
    const rows = await search(asCode ?? q);
    if (asCode && rows.length === 1) {
      location.replace(`#/p/${encodeURIComponent(rows[0].code)}`);
      return;
    }
    out.innerHTML = rows.length
      ? `<p class="note" role="status">${rows.length} result${rows.length > 1 ? 's' : ''} for “${esc(q)}”</p>
         <ol class="rows" style="margin-top:10px">${rows.map((p) => productRow(p)).join('')}</ol>`
      : `<div class="empty" role="status">${asCode ? notFoundText(asCode) : `Nothing found for “${esc(q)}”. Try a shorter word or the brand name.`}</div>`;
  } catch (err) {
    out.innerHTML = errorBox(err);
  }
}
