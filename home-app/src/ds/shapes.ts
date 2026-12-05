/**
 * M3 Expressive-style shapes as SVG paths (viewBox 0 0 100 100), sampled from polar functions so
 * every shape has the same point count and can morph into any other (CSS `d` transitions).
 * Names follow the Material Shape Library where the look matches.
 */
const N = 96;
type Polar = (t: number) => number; // radius 0..1 for angle t

export const SHAPES: Record<string, Polar> = {
  circle: () => 1,
  /** 4-sided cookie */
  cookie4: t => 0.86 + 0.14 * Math.cos(4 * t),
  /** 6-sided cookie */
  cookie6: t => 0.9 + 0.1 * Math.cos(6 * t),
  /** 9-sided cookie (soft) */
  cookie9: t => 0.92 + 0.08 * Math.cos(9 * t),
  /** 12-point soft burst ("sunny") */
  sunny: t => 0.9 + 0.1 * Math.cos(12 * t),
  /** sharper 8-point burst for alarms */
  burst: t => 0.8 + 0.2 * Math.pow(Math.abs(Math.cos(4 * t)), 0.6),
  /** 4-leaf clover */
  clover4: t => 0.72 + 0.28 * Math.abs(Math.cos(2 * t)),
  /** rounded square ("square" in the library) */
  square: t => 0.92 / Math.pow(Math.pow(Math.abs(Math.cos(t)), 4) + Math.pow(Math.abs(Math.sin(t)), 4), 0.25) * 0.86,
  /** pentagon-ish */
  pentagon: t => 0.88 + 0.12 * Math.cos(5 * t),
  /** pill rotated 45° */
  gem: t => 0.78 + 0.22 * Math.cos(2 * (t - Math.PI / 4)),
};

export function shapePath(name: keyof typeof SHAPES | string, rot = -Math.PI / 2): string {
  const f = SHAPES[name] ?? SHAPES.circle;
  let d = '';
  for (let i = 0; i < N; i++) {
    const t = (i / N) * 2 * Math.PI;
    const r = 48 * f(t);
    const x = 50 + r * Math.cos(t + rot), y = 50 + r * Math.sin(t + rot);
    d += (i ? 'L' : 'M') + x.toFixed(2) + ' ' + y.toFixed(2);
  }
  return d + 'Z';
}

/** Severity → shape (shape is a non-colour cue in addition to icon + text). */
export const SEVERITY_SHAPE = { success: 'circle', info: 'cookie9', warning: 'cookie4', error: 'burst', neutral: 'square', attention: 'sunny' } as const;

/** Keyframes for the M3 Expressive loading indicator (morph through 7 shapes). Injected once. */
let injected = false;
export function ensureLoadingKeyframes() {
  if (injected || typeof document === 'undefined') return;
  injected = true;
  const seq = ['cookie9', 'cookie4', 'sunny', 'clover4', 'pentagon', 'gem', 'burst', 'cookie9'];
  const frames = seq.map((s, i) => `${Math.round((i / (seq.length - 1)) * 100)}% { d: path("${shapePath(s)}"); }`).join('\n');
  const st = document.createElement('style');
  st.textContent = `@keyframes md-morph { ${frames} } .loading-ind path { animation: md-morph 5.6s cubic-bezier(0.38,1.21,0.22,1) infinite; }`;
  document.head.appendChild(st);
}
