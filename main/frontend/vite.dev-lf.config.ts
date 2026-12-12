// GRID-LF dev helper (not used by the production build): own port + own Vite cache dir so that several streams can run a dev server
// against the same shared node_modules junction without clobbering each other's dependency pre-bundle. The watcher ignores the
// transient `node_modules.old-delete` folder (a purge leftover inside the synced tree) so Vite does not crawl it.
//   $env:VITE_PROXY_TARGET='http://localhost:8050'; npx vite --config vite.dev-lf.config.ts
import { mergeConfig } from 'vite';
import base from './vite.config';

export default mergeConfig(base, {
  cacheDir: 'node_modules/.vite-lf',
  server: { port: 3050, strictPort: true, watch: { ignored: ['**/node_modules.old-delete/**', '**/node_modules/**', '**/dist/**'] } },
  preview: { port: 3050, strictPort: true },
});
