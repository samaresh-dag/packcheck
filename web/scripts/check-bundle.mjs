// Fails the build if a privileged credential reached the files we are about to publish.
// Runs inside `npm run build`, so it checks the real Cloudflare build (with the real key), not
// only CI's placeholder build. Usage: node scripts/check-bundle.mjs [dir=dist]
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const JWT = /eyJ[A-Za-z0-9_-]{8,}\.(eyJ[A-Za-z0-9_-]{8,})\.[A-Za-z0-9_-]+/g;
const SECRET_KEY = /sb_secret_[A-Za-z0-9_-]{20,}/; // supabase-js itself contains the bare prefix
const DB_URL = /postgres(?:ql)?:\/\/[^/\s"'`]+:[^@\s"'`]+@/; // a URL with a password in it

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) yield* files(path);
    else if (/\.(js|mjs|html|css|json|map|txt)$/.test(name)) yield path;
  }
}

/** Problems found in one file's text (exported for the unit test). */
export function problems(text) {
  const out = [];
  for (const [, payload] of text.matchAll(JWT)) {
    let role;
    try {
      role = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')).role;
    } catch {
      continue; // not a real token
    }
    if (role !== 'anon') out.push(`JWT with role "${role}" (only the anon key may ship)`);
  }
  if (SECRET_KEY.test(text)) out.push('Supabase secret key (sb_secret_…)');
  if (DB_URL.test(text)) out.push('database URL with a password');
  return out;
}

/**
 * A deploy build (one pointed at a real *.supabase.co project) must be allowed to call that
 * project by the CSP in _headers, which is pinned to one exact host. Without this check a new
 * Supabase project would deploy a site whose every request the browser blocks. Builds against
 * other hosts (CI's mock API) are not deploys, so they pass. Exported for the unit test.
 */
export function cspProblems(headersText, apiUrl, isDeploy = false) {
  // Cloudflare Pages sets CF_PAGES=1: a deploy build without a real project URL would ship a
  // site that can't load any data (M6 review: it used to pass silently)
  if (isDeploy && !/^https:\/\/[a-z0-9]+\.supabase\.co\/?$/.test(apiUrl ?? '')) {
    return ['deploy build without a https://<project>.supabase.co VITE_SUPABASE_URL'];
  }
  let origin;
  try {
    origin = new URL(apiUrl ?? '').origin;
  } catch {
    return [];
  }
  if (!origin.endsWith('.supabase.co')) return [];
  const connect = headersText.match(/connect-src ([^;]*)/)?.[1].split(/\s+/) ?? [];
  return connect.includes(origin)
    ? []
    : [`CSP connect-src does not allow ${origin}: update public/_headers`];
}

// run as a script (not when imported by the unit test); paths may contain spaces
if (fileURLToPath(import.meta.url) === resolve(process.argv[1] ?? '')) {
  const dir = process.argv[2] ?? 'dist';
  let bad = 0;
  const headers = readFileSync(join(dir, '_headers'), 'utf8');
  for (const p of cspProblems(headers, process.env.VITE_SUPABASE_URL, Boolean(process.env.CF_PAGES))) {
    console.error(`::error file=public/_headers::${p}`);
    bad += 1;
  }
  for (const path of files(dir)) {
    for (const p of problems(readFileSync(path, 'utf8'))) {
      console.error(`::error file=${path}::${p}`);
      bad += 1;
    }
  }
  if (bad) process.exit(1);
  console.log(`check-bundle: no privileged credentials in ${dir}/`);
}
