import { Box, Tab, Tabs, Typography } from '@mui/material';
import { useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { useBreadcrumbLabel } from '@/stores/breadcrumbs';
import { HotspotsTab } from './HotspotsTab';
import { LoadFactorTab } from './LoadFactorTab';
import { LossMapTab } from './LossMapTab';
import { OverviewTab } from './OverviewTab';
import { RankingTab } from './RankingTab';
import { ScreensTab } from './ScreensTab';

const TABS = ['Overview', 'Ranking', 'Hotspots', 'Theft & metering screens', 'Load factor', 'Map'] as const;

export default function LossesPage() {
  const [tab, setTab] = useState(0);
  useBreadcrumbLabel('Power loss analytics');
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, flexWrap: 'wrap' }}>
        <Typography variant="h5" sx={{ flex: 1, minWidth: 260 }}>Power loss analytics</Typography>
        <DataClassBadge dataClass="calculated" />
      </Box>
      <Typography variant="body2" color="text.secondary">
        Energy balance from SCADA/AMI energy registers (interpolated to whole hours), technical losses estimated from nameplate and conductor data, and commercial loss as the
        residual against billed energy. Estimates are validated against measured stage losses on the Overview tab.
      </Typography>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto" aria-label="Loss analytics sections">
        {TABS.map((t) => <Tab key={t} label={t} />)}
      </Tabs>
      {tab === 0 && <OverviewTab />}
      {tab === 1 && <RankingTab />}
      {tab === 2 && <HotspotsTab />}
      {tab === 3 && <ScreensTab />}
      {tab === 4 && <LoadFactorTab />}
      {tab === 5 && <LossMapTab />}
    </Box>
  );
}
