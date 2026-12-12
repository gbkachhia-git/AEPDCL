import { useAuth } from '@/stores/auth';

const NO_PERMS: string[] = [];

/** Granted permissions of the signed-in user (stable fallback constant: a fresh `[]` per call never stabilises under zustand v5). */
export function usePerms(): string[] {
  return useAuth((s) => s.user?.permissions ?? NO_PERMS);
}
