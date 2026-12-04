// Compare 2-4 products side by side. Bars race from 0; the best known value per nutrient gets
// a crown. Unknown is N/A and never wins (lib.winners).
import { clearCompare } from '../main.js';
import { products as getProducts } from '../api.js';
import { NA, NUTRIENTS, doubtful, esc, formatValue, perServing, winners } from '../lib.js';
import { errorBox, loading, productHref } from '../ui.js';

export async function render(main, { query }) {
  const codes = (query.get('c') ?? '').split(',').map((c) => c.trim()).filter(Boolean).slice(0, 4);
  const perServingMode = query.get('per') === 'serving';
  if (codes.length < 2) {
    main.innerHTML = `<div class="wrap"><h1 style="margin-top:24px">Compare</h1>
      <div class="empty">Pick at least two products: tap “+ Compare” on a product, or long-press it on a shelf.</div></div>`;
    return;
  }
  main.innerHTML = `<div class="wrap">${loading('the comparison')}</div>`;
  let list;
  try {
    const rows = await getProducts(codes);
    list = codes.map((c) => rows.find((r) => r.code === c)).filter(Boolean);
  } catch (err) {
    main.innerHTML = `<div class="wrap">${errorBox(err)}</div>`;
    return;
  }
  const shelvesShown = new Set(list.map((p) => p.category));
  const base = `#/compare?c=${codes.map(encodeURIComponent).join(',')}`;
  const per = list.every((p) => p.is_liquid) ? 'ml' : list.some((p) => p.is_liquid) ? 'g / ml' : 'g';
  main.innerHTML = `<div class="wrap">
    <h1 style="margin-top:24px;font-size:clamp(44px,12vw,72px)">Compare</h1>
    ${shelvesShown.size > 1 ? `<div class="incomplete-box" role="note">These come from different shelves
      (${[...shelvesShown].map(esc).join(', ')}). Fine to look, but PackCheck only <em>ranks</em> within one shelf.</div>` : ''}
    <div class="unit-toggle" role="group" aria-label="Show values">
      <a class="pill ${perServingMode ? '' : 'dark'}" href="${base}" aria-current="${!perServingMode}">Per 100 ${per}</a>
      <a class="pill ${perServingMode ? 'dark' : ''}" href="${base}&per=serving" aria-current="${perServingMode}">Per serving</a>
    </div>
    <div class="scroll-x" tabindex="0" role="region" aria-label="Comparison table">${table(list, perServingMode)}</div>
    <p class="note">♛ = best trusted value. A missing value is N/A and a doubtful one is marked; neither can win.</p>
    <div class="actions"><button type="button" class="btn" id="clear">Clear and start over</button></div>
  </div>`;
  main.querySelector('#clear').addEventListener('click', () => {
    clearCompare();
    location.hash = '#/';
  });
}

/** One row per nutrient; bars scaled to the row's largest value; the winner gets a crown. */
function table(list, perServingMode) {
  const values = list.map((p) => ({
    ...Object.fromEntries(NUTRIENTS.map((n) => [
      n.field, perServingMode ? perServing(p[n.field], p.serving_quantity_g) : p[n.field],
    ])),
    dq_warnings: p.dq_warnings,
  }));
  const best = winners(values);
  const cell = (v, n, i, max) => {
    const shown = formatValue(v[n.field], n.unit);
    const isBest = best[n.field] === i;
    const width = shown === NA || !max ? 0 : Math.max((Number(v[n.field]) / max) * 100, 2);
    const doubt = doubtful(v, n.field) ? ' <small>(doubtful)</small>' : '';
    return `<td>${isBest ? '<span class="crown" aria-label="best">♛ </span>' : ''}${esc(shown)}${doubt}
      ${shown === NA ? '' : `<div class="bar ${isBest ? 'best' : ''}" style="width:${width}%" aria-hidden="true"></div>`}</td>`;
  };
  const rows = NUTRIENTS.map((n) => {
    const max = Math.max(...values.map((v) => Number(v[n.field]) || 0), 0);
    return `<tr><td>${esc(n.label)}</td>${values.map((v, i) => cell(v, n, i, max)).join('')}</tr>`;
  }).join('');
  return `<table class="compare-table">
    <thead><tr><th scope="col">Nutrient</th>${list.map((p) => `<th scope="col"><a href="${productHref(p.code)}">${esc(p.name)}</a><br><small>${esc(p.brand ?? '')}</small></th>`).join('')}</tr></thead>
    <tbody>${rows}
      <tr><td>Red flags</td>${list.map((p) => `<td>${p.red_flags?.length ?? 0}${p.unknown_flags?.length ? ` <small>(+${p.unknown_flags.length} unverified)</small>` : ''}</td>`).join('')}</tr>
    </tbody>
  </table>`;
}
