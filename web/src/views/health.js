// Data Health: what the pipeline did today, read straight from etl_runs / dq_results and the two
// Data Health views. Each audit gate is a tile; tap it to flip and read what it checked.
import { checks as getChecks, rejectCounts, runs as getRuns, shelfHealth } from '../api.js';
import { esc, formatValue } from '../lib.js';
import { errorBox, loading } from '../ui.js';

const GATE_HELP = {
  dbt_tests: 'Every dbt data test, including the 85% golden-set classification gate.',
  source_volume: 'Enough in-scope rows arrived (a truncated dump would have far fewer).',
  row_count_delta: 'Published rows changed by at most 20% since the last publish.',
  pk_unique_not_null: 'Every barcode present and unique.',
  required_not_null: 'No required column is empty.',
  taxonomy_coverage: 'Every product has a shelf and an aisle.',
  category_known: 'Every shelf named by a product exists.',
  constraints_ok: 'Rows pass every database rule before publishing.',
  incomplete_rate_shift: 'No shelf suddenly lost lots of nutrition data.',
  source_freshness: 'The Open Food Facts export is recent.',
  numeric_cast_failures: 'Number cells in the export still parse as numbers.',
  snapshot_not_older: 'We never publish older data over newer data by accident.',
};

const when = (ts) => (ts ? new Date(ts).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : 'N/A');
const num = (v) => (v === null || v === undefined ? 'N/A' : Number(v).toLocaleString('en-IN'));

export async function render(main) {
  main.innerHTML = `<div class="wrap">${loading('data health')}</div>`;
  let runs;
  let shelves;
  try {
    [runs, shelves] = await Promise.all([getRuns(14), shelfHealth()]);
  } catch (err) {
    main.innerHTML = `<div class="wrap">${errorBox(err)}</div>`;
    return;
  }
  const latest = runs[0];
  // the newest run that actually loaded data (skips have no gates or rejects of their own)
  const lastLoad = runs.find((r) => !['skipped_unchanged', 'running'].includes(r.status));
  const lastPublished = runs.find((r) => r.status === 'published');
  let gates = [];
  let rejects = [];
  let detailError = null;
  if (lastLoad) {
    try {
      [gates, rejects] = await Promise.all([getChecks(lastLoad.run_id), rejectCounts(lastLoad.run_id)]);
    } catch (err) {
      detailError = err;
    }
  }
  main.innerHTML = `<div class="wrap">
    <h1 style="margin-top:24px;font-size:clamp(44px,12vw,72px)">Data health</h1>
    <p class="note" style="font-size:16px">Every day a pipeline downloads Open Food Facts, cleans it, checks it with
      audit gates and publishes only if they all pass. This page reads the pipeline's own logs.</p>
    ${summary(latest, lastLoad, lastPublished, shelves)}
    ${detailError ? errorBox(detailError) : gatesSection(gates) + rejectsSection(rejects)}
    ${shelvesSection(shelves)}
    ${historySection(runs)}
  </div>`;
  wireTiles(main);
}

function summary(latest, lastLoad, lastPublished, shelves) {
  const totals = shelves.reduce((a, s) => ({ products: a.products + s.products, incomplete: a.incomplete + s.incomplete }), { products: 0, incomplete: 0 });
  const ok = latest && ['published', 'skipped_unchanged'].includes(latest.status);
  return `<section aria-labelledby="today-h">
    <div class="section-head"><h2 id="today-h">Latest run</h2><span>${esc(when(latest?.started_at))}</span></div>
    ${latest ? `<p class="badges" style="margin-top:0"><span class="badge ${ok ? 'good' : 'red'}">${esc(latest.status.replaceAll('_', ' '))}</span>
      ${latest.status === 'skipped_unchanged' ? '<span class="badge">Open Food Facts had nothing new</span>' : ''}</p>` : '<div class="empty">No runs yet.</div>'}
    <div class="stat-row" style="margin-top:14px">
      <div class="stat"><b>${num(totals.products)}</b><span>products live</span></div>
      <div class="stat"><b>${num(totals.products - totals.incomplete)}</b><span>with full labels</span></div>
      <div class="stat"><b>${num(lastPublished?.rows_inserted)} / ${num(lastPublished?.rows_updated)}</b><span>new / changed last publish</span></div>
      <div class="stat"><b>${num(lastLoad?.rows_rejected)}</b><span>quarantined (impossible labels)</span></div>
      <div class="stat"><b>${esc(lastLoad?.source_snapshot?.replace(/^.*_raw_/, '') ?? 'N/A')}</b><span>snapshot date</span></div>
      <div class="stat"><b>${lastLoad?.duration_s ? `${num(lastLoad.duration_s)} s` : 'N/A'}</b><span>run time</span></div>
    </div>
  </section>`;
}

function gatesSection(gates) {
  const tile = (g) => `<button type="button" class="tile ${esc(g.status)}" aria-pressed="false" data-gate="${esc(g.check_name)}">
      <span class="status">${g.status === 'pass' ? '✓ pass' : g.status === 'warn' ? '! warn' : '✕ fail'}</span>
      <span data-face>${esc(g.check_name.replaceAll('_', ' '))}</span>
      <span data-back hidden>${esc(GATE_HELP[g.check_name] ?? '')}<br><small>Saw: ${esc(g.observed ?? 'N/A')}${g.threshold !== null ? ` · limit ${esc(g.threshold)}` : ''}${g.detail ? ` · ${esc(g.detail)}` : ''}</small></span>
    </button>`;
  return `<section aria-labelledby="gates-h">
    <div class="section-head"><h2 id="gates-h">${gates.length} audit gates</h2><span>tap a tile</span></div>
    ${gates.length ? `<div class="tiles">${gates.map(tile).join('')}</div>` : '<div class="empty">No gate results recorded for this run.</div>'}
  </section>`;
}

function rejectsSection(rejects) {
  const rows = [...rejects].sort((a, b) => b.rows_rejected - a.rows_rejected)
    .map((r) => `<tr><td>${esc(r.reason.replaceAll('_', ' '))}</td><td class="num">${num(r.rows_rejected)}</td></tr>`).join('');
  return `<section aria-labelledby="rej-h">
    <div class="section-head"><h2 id="rej-h">Why labels were quarantined</h2><span>last load</span></div>
    ${rejects.length ? `<table class="data-table"><thead><tr><th scope="col">Reason</th><th scope="col" class="num">Products</th></tr></thead><tbody>${rows}</tbody></table>`
      : '<div class="empty">Nothing quarantined in the last load.</div>'}
  </section>`;
}

function shelvesSection(shelves) {
  const rows = shelves.filter((s) => s.category !== 'Other').map((s) => `<tr>
      <td><a href="#/shelf/${encodeURIComponent(s.category)}">${esc(s.category)}</a></td><td class="num">${num(s.products)}</td>
      <td class="num">${s.incomplete_pct === null ? 'N/A' : `${esc(formatValue(s.incomplete_pct))}%`}</td><td class="num">${num(s.unverified)}</td></tr>`).join('');
  return `<section aria-labelledby="shelf-h">
    <div class="section-head"><h2 id="shelf-h">Shelves</h2><span>% of labels missing protein or kcal</span></div>
    <div class="scroll-x" tabindex="0" role="region" aria-label="Shelves table"><table class="data-table"><thead><tr><th scope="col">Shelf</th><th scope="col" class="num">Products</th><th scope="col" class="num">Incomplete</th><th scope="col" class="num">Unverified</th></tr></thead><tbody>${rows}</tbody></table></div>
  </section>`;
}

function historySection(runs) {
  const rows = runs.map((r) => `<tr><td>${esc(when(r.started_at))}</td><td>${esc(r.status.replaceAll('_', ' '))}</td><td class="num">${num(r.rows_published)}</td><td class="num">${num(r.rows_inserted)}</td><td class="num">${num(r.rows_updated)}</td><td class="num">${num(r.rows_deactivated)}</td></tr>`).join('');
  return `<section aria-labelledby="hist-h">
    <div class="section-head"><h2 id="hist-h">Run history</h2><span>last ${runs.length}</span></div>
    <div class="scroll-x" tabindex="0" role="region" aria-label="Run history table"><table class="data-table"><thead><tr><th scope="col">Started</th><th scope="col">Status</th><th scope="col" class="num">Published</th><th scope="col" class="num">New</th><th scope="col" class="num">Changed</th><th scope="col" class="num">Gone</th></tr></thead><tbody>${rows}</tbody></table></div>
  </section>`;
}

function wireTiles(main) {
  main.querySelectorAll('[data-gate]').forEach((tile) => {
    tile.addEventListener('click', () => {
      const open = tile.getAttribute('aria-pressed') !== 'true';
      tile.setAttribute('aria-pressed', String(open));
      tile.querySelector('[data-face]').hidden = open;
      tile.querySelector('[data-back]').hidden = !open;
    });
  });
}
