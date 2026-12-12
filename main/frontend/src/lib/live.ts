/** Application-wide LiveSocket singleton wired to the auth store. */
import { LiveSocket } from './liveSocket';
import { wsUrl } from './config';
import { useAuth } from '@/stores/auth';

export const liveSocket = new LiveSocket({
  url: wsUrl,
  getToken: () => useAuth.getState().accessToken,
  onAuthError: async () => !!(await useAuth.getState().refresh()),
});

// Token changed: logout -> close; login / refresh -> reconnect with the new token.
useAuth.subscribe((s, prev) => {
  if (s.accessToken === prev.accessToken) return;
  if (!s.accessToken) liveSocket.disconnect();
  else liveSocket.reset();
});
