import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';
import { viteSingleFile } from 'vite-plugin-singlefile';
/** Standalone demo: ONE self-contained html (JS, CSS, Rubik font, icons inlined). Opens from file://, makes no network requests. */
export default defineConfig({
  plugins: [preact(), viteSingleFile({ removeViteModuleLoader: true })],
  base: './', publicDir: false,
  build: { outDir: 'dist-demo', emptyOutDir: true, assetsInlineLimit: 100_000_000, cssCodeSplit: false, rollupOptions: { input: 'demo.html' } },
});
