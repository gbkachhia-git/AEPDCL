import { Box, Tab, Tabs, Typography } from '@mui/material';
import { useSearchParams } from 'react-router-dom';
import { AssetDrawer } from './AssetDrawer';
import { ConsumersTab } from './ConsumersTab';
import { HierarchyTab } from './HierarchyTab';
import { MaintenanceTab } from './MaintenanceTab';
import { RegistryTab } from './RegistryTab';

const TABS = ['registry', 'hierarchy', 'consumers', 'maintenance'] as const;
const LABEL: Record<(typeof TABS)[number], string> = { registry: 'Asset registry', hierarchy: 'Hierarchy', consumers: 'Consumers', maintenance: 'Maintenance' };

/** Electrical asset management (M3): registry with live state, hierarchy, consumers, maintenance; asset drawer for connectivity. */
export default function AssetsPage() {
  const [sp, setSp] = useSearchParams();
  const tab = (TABS as readonly string[]).includes(sp.get('tab') ?? '') ? (sp.get('tab') as (typeof TABS)[number]) : 'registry';
  const open = sp.get('asset');

  const setTab = (t: string) => {
    const n = new URLSearchParams();
    if (t !== 'registry') n.set('tab', t);
    setSp(n);
  };
  const setOpen = (id: string | null) => {
    const n = new URLSearchParams(sp);
    if (id) n.set('asset', id);
    else n.delete('asset');
    setSp(n, { replace: true });
  };

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box>
        <Typography variant="h5" component="h1" sx={{ fontWeight: 650 }}>Asset management</Typography>
        <Typography variant="body2" color="text.secondary">
          Registered grid assets and their connectivity. You are working on the <b>actual network</b> — changes are audited.
        </Typography>
      </Box>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto" aria-label="Asset management sections">
        {TABS.map((t) => <Tab key={t} value={t} label={LABEL[t]} />)}
      </Tabs>
      {tab === 'registry' && <RegistryTab onOpen={setOpen} />}
      {tab === 'hierarchy' && <HierarchyTab onOpen={setOpen} />}
      {tab === 'consumers' && <ConsumersTab />}
      {tab === 'maintenance' && <MaintenanceTab />}
      <AssetDrawer assetId={open} onClose={() => setOpen(null)} />
    </Box>
  );
}
