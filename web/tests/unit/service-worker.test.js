import { describe, expect, it } from 'vitest';
import { serviceWorker } from '../../vite.config.js';

// Runs the build plugin on a fake bundle and returns the sw.js it would emit.
function build(bundle) {
  let emitted = null;
  const ctx = {
    emitFile: (f) => { emitted = f; },
    error: (msg) => { throw new Error(msg); },
  };
  serviceWorker().generateBundle.call(ctx, {}, bundle);
  const precache = JSON.parse(emitted.source.match(/const PRECACHE = (\[[\s\S]*?\]);/)[1]);
  const version = emitted.source.match(/const VERSION = "([0-9a-f]+)";/)[1];
  return { file: emitted.fileName, precache, version, source: emitted.source };
}

const bundle = (overrides = {}) => ({
  'index.html': { source: '<html>v1</html>' },
  'assets/index-AAA.js': {},
  'assets/index-AAA.js.map': {},
  'assets/index-BBB.css': {},
  'assets/ponyfill-CCC.js': {},
  'assets/zxing_reader-DDD.wasm': {},
  ...overrides,
});

describe('service worker build plugin', () => {
  it('precaches the shell: page, built JS/CSS and public files; never maps or the decoder', () => {
    const { file, precache } = build(bundle());
    expect(file).toBe('sw.js');
    expect(precache).toEqual(expect.arrayContaining(['/', '/assets/index-AAA.js', '/assets/index-BBB.css',
      '/manifest.webmanifest', '/icons/icon-512.png', '/fonts/bricolage-grotesque-latin.woff2']));
    expect(precache.filter((p) => /\.map$|ponyfill|zxing|index\.html/.test(p))).toEqual([]);
  });

  it('changes version whenever the shell changes, so a deploy reaches installed apps', () => {
    const v1 = build(bundle()).version;
    expect(build(bundle()).version).toBe(v1); // same build: same worker, no needless update
    expect(build(bundle({ 'index.html': { source: '<html>v2</html>' } })).version).not.toBe(v1);
    const renamed = bundle();
    delete renamed['assets/index-AAA.js'];
    renamed['assets/index-ZZZ.js'] = {};
    expect(build(renamed).version).not.toBe(v1);
  });

  it('fills both template slots and leaves no placeholder behind', () => {
    const { source } = build(bundle());
    expect(source).not.toMatch(/const (VERSION|PRECACHE) = (__|'__)/);
  });

  it('fails the build without index.html in the bundle', () => {
    const b = bundle();
    delete b['index.html'];
    expect(() => build(b)).toThrow(/index\.html/);
  });
});
