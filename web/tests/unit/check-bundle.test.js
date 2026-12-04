import { describe, expect, it } from 'vitest';
import { problems } from '../../scripts/check-bundle.mjs';

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url');
const jwt = (payload) => `eyJhbGciOiJIUzI1NiJ9.${b64(payload)}.c2lnbmF0dXJlLXBhcnQ`;

describe('check-bundle: only the anon key may ship', () => {
  it('allows an anon key', () => {
    expect(problems(`const k="${jwt({ iss: 'supabase', ref: 'abc', role: 'anon' })}"`)).toEqual([]);
  });
  // the M6 review showed a fixed base64 substring misses most real payloads: decode instead
  it.each([
    { role: 'service_role' },
    { iss: 'supabase', ref: 'abcdefghij', role: 'service_role', iat: 1 },
    { iss: 'supabase', role: 'service_role' },
  ])('catches a service-role JWT %#', (payload) => {
    expect(problems(`x="${jwt(payload)}"`)).toEqual([
      'JWT with role "service_role" (only the anon key may ship)',
    ]);
  });
  it('catches secret keys and credentialed DB URLs, not the bare prefix', () => {
    expect(problems('e.startsWith(`sb_secret_`)')).toEqual([]);
    expect(problems('k="sb_secret_abcdefghijklmnopqrstuvwxyz"')).toHaveLength(1);
    expect(problems('u="postgresql://postgres.ref:hunter2@db.example:5432/postgres"')).toHaveLength(1);
    expect(problems('see postgres://localhost/docs')).toEqual([]);
  });
});
