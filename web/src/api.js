// Every network call the app makes. Only the public anon (publishable) key is ever used; it can
// call the read-only API in sql/schema.sql and nothing else (RLS + grants, tested in pytest).
import { createClient } from '@supabase/supabase-js';

const URL = import.meta.env.VITE_SUPABASE_URL;
const KEY = import.meta.env.VITE_SUPABASE_KEY;

export const configured = Boolean(URL && KEY);
const db = configured
  ? createClient(URL, KEY, { auth: { persistSession: false, autoRefreshToken: false } })
  : null;

export class ApiError extends Error {}

async function call(promise) {
  if (!db) throw new ApiError('PackCheck is not connected to its database yet.');
  const { data, error } = await promise;
  if (error) throw new ApiError(error.message || 'The database did not answer.');
  return data;
}

// Columns a list row needs (the product page reads the full row).
const LIST = 'code,name,brand,category,aisle,is_liquid,protein_100g,fiber_100g,sugars_100g,'
  + 'sodium_mg_100g,sat_fat_100g,fat_100g,kcal_100g,red_flags,unknown_flags,good_flags,dq_warnings,'
  + 'is_incomplete,category_source,family_id,family_size,is_family_rep';

export const shelves = () =>
  call(db?.from('categories').select('*').order('display_order'));

export const shelfHealth = () =>
  call(db?.from('shelf_health').select('*').order('display_order'));

export const PAGE = 100;

export const leaderboard = (
  shelf, sort, { strict = false, excludeRed = false, lowFat = false, maxRows = PAGE } = {},
) =>
  call(
    db?.rpc('leaderboard', {
      shelf, sort, strict, exclude_red: excludeRed, low_fat: lowFat, max_rows: maxRows,
    }).select(LIST),
  );

/** { rank, ranked, sort } on the shelf's default sort, however far down; null if not ranked. */
export async function productRank(code) {
  const rows = await call(db?.rpc('product_rank', { product_code: code }));
  return rows[0] ?? null;
}

export const search = (q) => call(db?.rpc('search_products', { q, max_rows: 20 }).select(LIST));

export async function product(code) {
  const rows = await call(db?.from('products').select('*').eq('code', code).limit(1));
  return rows[0] ?? null;
}

export const products = (codes) =>
  call(db?.from('products').select('*').in('code', codes));

/** Every live pack size of one product (M6 product families), smallest name first. */
export const family = (familyId) =>
  call(db?.from('products').select('code,name,serving_size').eq('family_id', familyId).eq('is_active', true).order('name'));

export const runs = (limit = 14) =>
  call(db?.from('etl_runs').select('*').order('started_at', { ascending: false }).limit(limit));

export const checks = (runId) =>
  call(db?.from('dq_results').select('*').eq('run_id', runId).order('check_name'));

export const rejectCounts = (runId) =>
  call(db?.from('reject_reason_counts').select('*').eq('run_id', runId));
