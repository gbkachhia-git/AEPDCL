import { Box, Stack, Tab, Tabs, Typography } from '@mui/material';
import { useState } from 'react';
import { CatalogTab, type Preset } from './CatalogTab';
import { emptySchedule } from './helpers';
import { RunsTab } from './RunsTab';
import { SavedTab } from './SavedTab';
import { SchedulesTab } from './SchedulesTab';
import type { ReportFormat, ReportParams, SavedReport, ScheduleForm } from './types';

type TabKey = 'catalog' | 'runs' | 'saved' | 'schedules';

export default function ReportsPage() {
  const [tab, setTab] = useState<TabKey>('catalog');
  const [preset, setPreset] = useState<Preset | null>(null);
  const [draft, setDraft] = useState<ScheduleForm | null>(null);

  const openSaved = (s: SavedReport) => {
    setPreset({ nonce: Date.now(), report_id: s.report_id, params: s.params, format: s.format });
    setTab('catalog');
  };
  const schedule = (reportId: string, params: ReportParams, format: ReportFormat) => {
    setDraft(emptySchedule(reportId, params, format));
    setTab('schedules');
  };

  return (
    <Stack spacing={2}>
      <Box>
        <Typography variant="h5">Reports & Analytics</Typography>
        <Typography variant="body2" color="text.secondary">Twelve reports computed from the platform database at request time — preview them here, download PDF, Excel or CSV, save configurations and schedule recurring runs.</Typography>
      </Box>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto" aria-label="Reports sections">
        <Tab value="catalog" label="Catalog & preview" />
        <Tab value="runs" label="Run history" />
        <Tab value="saved" label="Saved configurations" />
        <Tab value="schedules" label="Schedules" />
      </Tabs>
      {/* the catalog stays mounted so a preview survives a visit to another tab */}
      <Box hidden={tab !== 'catalog'}><CatalogTab preset={preset} onSchedule={schedule} /></Box>
      {tab === 'runs' && <RunsTab />}
      {tab === 'saved' && <SavedTab onOpen={openSaved} />}
      {tab === 'schedules' && <SchedulesTab draft={draft} onDraftHandled={() => setDraft(null)} />}
    </Stack>
  );
}
