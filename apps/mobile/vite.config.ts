import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// EXITY Remote AI — mobile PWA build.
// The production bundle is served by the relay from `apps/mobile/dist`
// (EXITY_RELAY_STATIC_DIR default), so the base is the origin root.
export default defineConfig({
  base: '/',
  plugins: [react()],
  publicDir: 'public',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // "esnext" + terser keeps Vite's esbuild-transpile step out of the build
    // (renderChunk esbuild calls write temp files that some Windows AV setups
    // lock). The bundle targets modern iOS Safari (15.4+) as-is.
    target: 'esnext',
    minify: 'terser',
    terserOptions: {
      compress: { passes: 1, drop_debugger: true },
      format: { comments: false },
    },
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
  },
  server: {
    host: true,
    port: 5173,
  },
  preview: {
    host: true,
    port: 4173,
  },
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts', 'src/**/*.test.tsx'],
    restoreMocks: true,
  },
});
