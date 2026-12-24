import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// The Python server checks this file at startup (interface/core/frontend_assets.py).
const assetManifest = () => ({
  name: 'asset-manifest',
  generateBundle(_options, bundle) {
    const files = new Set();
    const add = (fileName) => {
      const chunk = bundle[fileName];
      if (files.has(fileName) || chunk?.type !== 'chunk') return;
      files.add(fileName);
      chunk.viteMetadata?.importedCss.forEach((css) => files.add(css));
      chunk.imports.forEach(add);
    };
    Object.values(bundle)
      .filter((chunk) => chunk.type === 'chunk' && chunk.isEntry)
      .forEach((chunk) => add(chunk.fileName));
    this.emitFile({
      type: 'asset',
      fileName: 'asset-manifest.json',
      source: `${JSON.stringify({ entrypoints: [...files].sort() }, null, 2)}\n`,
    });
  },
});

export default defineConfig({
  // Scripts load each other relative to their own URL, so the build works under any base path.
  experimental: {
    renderBuiltUrl: (filename, { hostType }) => (hostType === 'html' ? `/${filename}` : { relative: true }),
  },
  plugins: [react(), assetManifest()],
  build: {
    outDir: 'build',
    // Safari before 16.4 ignores the newer media query syntax Vite writes by default.
    target: 'safari15',
    sourcemap: true,
    license: { fileName: 'static/LICENSES.md' },
    rollupOptions: {
      output: {
        entryFileNames: 'static/js/[name].[hash].js',
        chunkFileNames: 'static/js/[name].[hash].js',
        assetFileNames: ({ names }) =>
          names.some((name) => name.endsWith('.css'))
            ? 'static/css/[name].[hash][extname]'
            : 'static/media/[name].[hash][extname]',
      },
    },
  },
});
