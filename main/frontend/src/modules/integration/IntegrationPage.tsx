import { Box, Stack, Tab, Tabs, Typography } from '@mui/material';
import { lazy, Suspense, useState, type SyntheticEvent } from 'react';
import { useSearchParams } from 'react-router-dom';
import { LoadingState } from '@/components';
import { useAuth } from '@/stores/auth';
import { ToastHost } from './common';
import { MessageDrawer } from './MessageDrawer';
import OverviewTab from './OverviewTab';

const MessagesTab = lazy(() => import('./MessagesTab'));
const MappingsTab = lazy(() => import('./MappingsTab'));
const DeadLettersTab = lazy(() => import('./DeadLettersTab'));
const ImportTab = lazy(() => import('./ImportTab'));
const PublishTab = lazy(() => import('./PublishTab'));

const TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'messages', label: 'Message log' },
  { id: 'mappings', label: 'Mappings & routing' },
  { id: 'dead-letters', label: 'Dead letters' },
  { id: 'import', label: 'CSV import' },
  { id: 'publish', label: 'Publish test' },
] as const;

export default function IntegrationPage() {
  const [params, setParams] = useSearchParams();
  const canManage = useAuth((s) => s.can('integration:manage'));
  const canPublish = useAuth((s) => s.can('integration:publish'));
  const tabs = TABS.filter((t) => (t.id === 'import' ? canManage : t.id === 'publish' ? canPublish : true));
  const current = tabs.find((t) => t.id === params.get('tab'))?.id ?? 'overview';
  const [openMsg, setOpenMsg] = useState<number | null>(null);
  const onChange = (_: SyntheticEvent, v: string) => setParams(v === 'overview' ? {} : { tab: v }, { replace: true });

  return (
    <ToastHost>
      <Stack spacing={1.5}>
        <Box>
          <Typography variant="h5" component="h1">Utility IT/OT Integration Hub</Typography>
          <Typography variant="body2" color="text.secondary">
            Bidirectional integration with GIS, SCADA, AMI/MDMS, OMS, Billing, ERP and Asset Management: live ingestion (MQTT · REST · WebSocket · JSON · CSV) with mapping, validation, de-duplication and retry —
            and verified publication of AI insights back to the source systems.
          </Typography>
        </Box>
        <Tabs value={current} onChange={onChange} variant="scrollable" scrollButtons="auto" aria-label="Integration sections">
          {tabs.map((t) => <Tab key={t.id} value={t.id} label={t.label} id={`integ-tab-${t.id}`} aria-controls={`integ-panel-${t.id}`} />)}
        </Tabs>
        <Box role="tabpanel" id={`integ-panel-${current}`} aria-labelledby={`integ-tab-${current}`}>
          <Suspense fallback={<LoadingState />}>
            {current === 'overview' ? <OverviewTab /> : null}
            {current === 'messages' ? <MessagesTab /> : null}
            {current === 'mappings' ? <MappingsTab /> : null}
            {current === 'dead-letters' ? <DeadLettersTab /> : null}
            {current === 'import' ? <ImportTab /> : null}
            {current === 'publish' ? <PublishTab onOpenMessage={setOpenMsg} /> : null}
          </Suspense>
        </Box>
        {openMsg !== null ? <MessageDrawer id={openMsg} onClose={() => setOpenMsg(null)} /> : null}
      </Stack>
    </ToastHost>
  );
}
