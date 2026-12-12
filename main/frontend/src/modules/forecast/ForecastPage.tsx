import { Box, Tab, Tabs, Typography } from '@mui/material';
import { useState } from 'react';
import { useBreadcrumbLabel } from '@/stores/breadcrumbs';
import { ForecastTab } from './ForecastTab';
import { AnomaliesTab, HealthTab, OverloadsTab, StatusTab } from './PredictiveTabs';

const TABS = ['Load forecast', 'Predicted overloads', 'Anomalies', 'Transformer health', 'Data & status'] as const;

export default function ForecastPage() {
  const [tab, setTab] = useState(0);
  useBreadcrumbLabel('Forecast & predictive');
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Typography variant="h5">Forecasting, anomaly detection &amp; predictive maintenance</Typography>
      <Typography variant="body2" color="text.secondary">
        Every result is labelled forecast / AI-inferred / calculated and states the history behind it. With less than 14 days of history the validated forecasting engine is not used —
        a clearly marked low-confidence seasonal projection is shown instead.
      </Typography>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto" aria-label="Forecast and predictive sections">{TABS.map((t) => <Tab key={t} label={t} />)}</Tabs>
      {tab === 0 && <ForecastTab />}{tab === 1 && <OverloadsTab />}{tab === 2 && <AnomaliesTab />}{tab === 3 && <HealthTab />}{tab === 4 && <StatusTab />}
    </Box>
  );
}
