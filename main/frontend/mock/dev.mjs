/** `npm run dev:mock` — starts the dev-only mock backend (:8010) and Vite (:3000) proxying to it, in one process. */
process.env.VITE_PROXY_TARGET = `http://127.0.0.1:${process.env.MOCK_PORT || 8010}`;
await import('./server.mjs');
const { createServer } = await import('vite');
const vite = await createServer();
await vite.listen();
vite.printUrls();
const stop = async () => {
  await vite.close();
  process.exit(0);
};
process.on('SIGINT', stop);
process.on('SIGTERM', stop);
