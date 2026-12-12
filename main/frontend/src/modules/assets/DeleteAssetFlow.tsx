import { useState } from 'react';
import { ConfirmDialog } from '@/components';
import { toApiError } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { useAssetMutations } from './api';

interface Props {
  /** asset to delete (null = closed) */
  asset: { asset_id: string } | null;
  onClose: () => void;
  onDeleted?: (assetId: string) => void;
}

/**
 * Two-step deletion: type-the-id confirmation; if the network depends on the asset (409 `asset_has_dependents`) the dependency
 * is explained and — only for administrators (`admin:config`) — a second, explicit force-delete confirmation is offered.
 */
export function DeleteAssetFlow({ asset, onClose, onDeleted }: Props) {
  const m = useAssetMutations();
  const can = useAuth((s) => s.can);
  const [force, setForce] = useState<{ id: string; msg: string } | null>(null);

  const run = async (id: string, forced: boolean) => {
    try {
      await m.remove.mutateAsync({ id, force: forced });
      setForce(null);
      onClose();
      onDeleted?.(id);
    } catch (e) {
      const err = toApiError(e) as any;
      if (!forced && (err.code === 'asset_has_dependents' || err.status === 409)) {
        const d = err.details ?? {};
        const parts = [d.children ? `${d.children} contained assets` : null, d.downstream_connections ? `${d.downstream_connections} downstream connections` : null].filter(Boolean);
        if (can('admin:config')) {
          onClose();
          setForce({ id, msg: `${err.message}${parts.length ? ` (${parts.join(', ')})` : ''}` });
          return;
        }
        throw new Error(`${err.message}. Disconnect or re-home the dependent assets first (force-delete needs administrator rights).`);
      }
      throw e;
    }
  };

  return (
    <>
      <ConfirmDialog
        open={!!asset}
        danger
        title={`Delete ${asset?.asset_id}?`}
        requireText={asset?.asset_id}
        message="The asset is soft-deleted (kept in the history and can be re-registered). It is refused while other assets depend on it."
        confirmLabel="Delete asset"
        onClose={onClose}
        onConfirm={() => run(asset!.asset_id, false)}
      />
      <ConfirmDialog
        open={!!force}
        danger
        title={`Force delete ${force?.id}?`}
        requireText={force?.id}
        message={`${force?.msg}. Force-deleting removes the asset although the network depends on it — this is audited.`}
        confirmLabel="Force delete"
        onClose={() => setForce(null)}
        onConfirm={() => run(force!.id, true)}
      />
    </>
  );
}
