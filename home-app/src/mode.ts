/** ONE switch for real vs example data, used by every tab (nomock package, 26 Oct 2026).
 *  Production kit build (`vite build`, mode "production"): isLive() is ALWAYS true. No URL, query, hash, PWA start_url or redirect
 *  can select a mock source there, and the mock modules are dead code (MOCK_BUILD is a compile-time false, so the bundler drops them).
 *  Example data only in: the vite dev server, the box harness build (`vite build --mode harness`) and the one-file chat demo;
 *  in those, `?source=http` still selects the real proxy (in dev: server/mock-api.ts). */
// (outside Vite, e.g. a test bundling this file with plain esbuild, import.meta.env is undefined: then = production, live)
export const MOCK_BUILD: boolean = typeof import.meta.env === 'undefined' ? false : import.meta.env.DEV || import.meta.env.MODE === 'harness';

export function isLive(): boolean {
  return !MOCK_BUILD || new URLSearchParams(location.search).get('source') === 'http';
}
