import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const read = (p) => readFileSync(new URL(p, import.meta.url), 'utf8');

describe('Cloudflare _headers', () => {
  const headers = read('../../public/_headers');
  const csp = headers.match(/Content-Security-Policy: (.*)/)[1];

  it("allows index.html's inline script by its exact hash (edit one, update the other)", () => {
    const script = read('../../index.html').match(/<script>([\s\S]*?)<\/script>/)[1];
    const hash = createHash('sha256').update(script).digest('base64');
    expect(csp).toContain(`'sha256-${hash}'`);
  });

  it('only talks to our own origin and Supabase', () => {
    // pinned to the one live project; check-bundle fails a deploy build pointed elsewhere
    expect(csp).toMatch(/connect-src 'self' https:\/\/[a-z0-9]{20}\.supabase\.co;/);
    expect(csp).not.toContain('*');
    expect(csp).not.toContain("'unsafe-eval'");
    expect(csp).toContain("frame-ancestors 'none'");
  });

  it('never lets a browser cache the service worker or manifest (a deploy must reach installed apps)', () => {
    for (const path of ['/sw.js', '/manifest.webmanifest']) {
      const block = headers.split(/\n(?=\/)/).find((b) => b.startsWith(`${path}\n`));
      expect(block, path).toMatch(/Cache-Control: no-cache/);
    }
    expect(headers).toMatch(/\/manifest\.webmanifest\n\s+Content-Type: application\/manifest\+json/);
  });

  it('lets only this site use the camera (barcode scanning)', () => {
    expect(headers).toContain('Permissions-Policy: camera=(self)');
  });
});
