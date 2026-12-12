import { Alert, Box, Button, Chip, Snackbar, Stack, Tab, Tabs, Tooltip, Typography } from '@mui/material';
import PushPinOutlinedIcon from '@mui/icons-material/PushPinOutlined';
import DownloadIcon from '@mui/icons-material/Download';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { api, errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { downloadFile, loadStudy, useRunLoadFlow, useScopes, useStudyMutations, type RunView, type TimeseriesDto } from './api';
import { CompareTab, FaultsTab, StudiesTab, ValidationTab } from './components/AnalysisTabs';
import { LimitsDialog, type LimitsOverride } from './components/LimitsDialog';
import { AssumptionsTab, FlowsTab, OverviewTab, ProfileTab, SourcesTab, TablesTab } from './components/ResultTabs';
import { initialScope, RunBanner, ScopeBar, scopeId, type ScopeState } from './components/ScopeBar';
import { TimeSeriesTab } from './components/TimeSeriesTab';

type TabKey = 'overview' | 'profile' | 'tables' | 'flows' | 'sources' | 'timeseries' | 'compare' | 'validation' | 'faults' | 'studies' | 'assumptions';
const TABS: { key: TabKey; label: string; needsRun: boolean }[] = [
  { key: 'overview', label: 'Overview', needsRun: true }, { key: 'profile', label: 'Voltage profile', needsRun: true }, { key: 'tables', label: 'Buses · Lines · Transformers', needsRun: true },
  { key: 'flows', label: 'Power flow & losses', needsRun: true }, { key: 'sources', label: 'Source-wise consumption', needsRun: true }, { key: 'timeseries', label: 'Time series', needsRun: false },
  { key: 'compare', label: 'Compare scenarios', needsRun: false }, { key: 'validation', label: 'Calculated vs measured', needsRun: true }, { key: 'faults', label: 'Fault levels', needsRun: false },
  { key: 'studies', label: 'Studies', needsRun: false }, { key: 'assumptions', label: 'Assumptions', needsRun: true },
];

/** Load Flow Analysis (M5): real AC power flow (pandapower) on the registry network with a telemetry snapshot — results are CALCULATED. */
export default function LoadFlowPage() {
  const [params] = useSearchParams();
  const scopes = useScopes();
  const runM = useRunLoadFlow();
  const { patch } = useStudyMutations();
  const canRun = useAuth((s) => s.can('loadflow:run'));
  const [scope, setScope] = useState<ScopeState>(initialScope());
  const [tab, setTab] = useState<TabKey>('overview');
  const [run, setRun] = useState<RunView | null>(null);
  const [tsInitial, setTsInitial] = useState<TimeseriesDto | null>(null);
  const [limitsOpen, setLimitsOpen] = useState(false);
  const [limits, setLimits] = useState<LimitsOverride>({});
  const [toast, setToast] = useState<string | null>(null);
  const [openErr, setOpenErr] = useState<string | null>(null);
  const booted = useRef(false);

  const subs = scopes.data?.substations;
  // default scope: first substation (or the deep-linked one)
  useEffect(() => {
    if (!subs || booted.current) return;
    booted.current = true;
    const qs = params.get('scope'), qid = params.get('scope_id'), asset = params.get('asset');
    const apply = (s: Partial<ScopeState>) => setScope((cur) => ({ ...cur, ...s }));
    if (qs === 'feeder' && qid) {
      const f = scopes.data?.feeders.find((x) => x.asset_id === qid);
      apply({ scope: 'feeder', feederId: qid, substationId: f?.substation_id ?? '' });
    } else if (qs === 'substation' && qid) apply({ scope: 'substation', substationId: qid });
    else if (qs === 'network') apply({ scope: 'network' });
    else if (asset) {
      api.get<{ asset_type: string; feeder_id?: string; substation_id?: string }>(`/assets/${encodeURIComponent(asset)}`).then((r) => {
        const a = r.data;
        if (a.asset_type === 'substation') apply({ scope: 'substation', substationId: asset });
        else if (a.feeder_id) apply({ scope: 'feeder', feederId: a.feeder_id, substationId: a.substation_id ?? '' });
        else if (a.substation_id) apply({ scope: 'substation', substationId: a.substation_id });
      }).catch(() => undefined);
    } else apply({ scope: 'substation', substationId: subs[0]?.asset_id ?? '' });
    if (params.get('ts')) apply({ snapshot: 'historical', ts: params.get('ts') });
  }, [subs]); // eslint-disable-line react-hooks/exhaustive-deps

  const doRun = () => {
    runM.mutate(
      {
        scope: scope.scope, scope_id: scopeId(scope), ts: scope.snapshot === 'historical' ? scope.ts : null, save: scope.save, name: scope.save ? scope.name || undefined : undefined,
        limits: Object.keys(limits).length ? limits : undefined, build_options: { load_scale: scope.loadScale, fallback_dt_loading: scope.fallbackLoading },
      },
      {
        onSuccess: (r) => {
          setRun(r);
          setTsInitial(null);
        },
      },
    );
  };
  // auto-run once when deep-linked with run=1
  useEffect(() => {
    if (params.get('run') === '1' && canRun && booted.current && scopeId(scope) !== null && !run && !runM.isPending) doRun();
  }, [scope.substationId, scope.feederId]); // eslint-disable-line react-hooks/exhaustive-deps

  const open = async (id: string) => {
    setOpenErr(null);
    try {
      const r = await loadStudy(id);
      if (r.timeseries) {
        setTsInitial(r.timeseries);
        setTab('timeseries');
      } else {
        setRun(r);
        setScope((s) => ({ ...s, scope: (r.scope.scope as ScopeState['scope']) ?? s.scope, substationId: r.scope.scope === 'substation' ? r.scope.scope_id ?? '' : s.substationId, feederId: r.scope.scope === 'feeder' ? r.scope.scope_id ?? '' : s.feederId }));
        setTab('overview');
      }
    } catch (e) {
      setOpenErr(errorMessage(e));
    }
  };
  const pin = () => run?.study_id && patch.mutate({ id: run.study_id, saved: true, name: scope.name || run.study?.name }, { onSuccess: () => setToast('Run saved to Studies') });

  const lvl = run && run.converged ? (run.result.summary.n_critical > 0 ? 'error' : run.result.summary.n_violations > 0 ? 'warning' : 'success') : 'error';
  const needsRunTab = TABS.find((t) => t.key === tab)?.needsRun;
  const curLabel = useMemo(() => (run ? `${run.scope.scope} ${run.scope.scope_id ?? 'all'} @ ${run.snapshot.requested_ts ? new Date(run.snapshot.requested_ts).toLocaleString() : 'latest'}` : ''), [run]);

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1.5} useFlexGap flexWrap="wrap" sx={{ mb: 0.5 }}>
        <Typography variant="h5">Load Flow Analysis</Typography>
        <DataClassBadge dataClass="calculated" />
        <Chip size="small" variant="outlined" label="AC Newton-Raphson · pandapower" />
      </Stack>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2, maxWidth: 980 }}>
        Voltage profiles, line and transformer loading, active/reactive power flow, losses and source-wise consumption from a real AC load flow on the digitised network, driven by the telemetry snapshot you choose.
        Results are <b>calculated</b> and always shown apart from the <b>measured</b> RMS values — see “Calculated vs measured”.
      </Typography>

      <Box sx={{ p: 2, mb: 2, border: 1, borderColor: 'divider', borderRadius: 1, bgcolor: 'background.paper' }}>
        <ScopeBar scopes={scopes.data} value={scope} onChange={setScope} onRun={doRun} running={runM.isPending} onLimits={() => setLimitsOpen(true)} limitsOverridden={Object.keys(limits).length > 0} />
      </Box>
      <LimitsDialog open={limitsOpen} onClose={() => setLimitsOpen(false)} defaults={scopes.data?.limits} value={limits} onApply={setLimits} />

      {scopes.isError && <ErrorState error={scopes.error} onRetry={() => scopes.refetch()} />}
      {runM.isError && <Alert severity="error" sx={{ mb: 2 }}>{errorMessage(runM.error)}</Alert>}
      {openErr && <Alert severity="error" sx={{ mb: 2 }} onClose={() => setOpenErr(null)}>{openErr}</Alert>}
      {runM.isPending && <LoadingState message="Building the network model from the registry + telemetry and solving the AC power flow…" />}

      {run && !runM.isPending && (
        <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1.5 }} useFlexGap flexWrap="wrap">
          <Alert severity={lvl} variant="filled" sx={{ py: 0, '& .MuiAlert-message': { py: 0.5 } }}>
            {run.converged ? `Converged · ${run.result.summary.n_violations} violation${run.result.summary.n_violations === 1 ? '' : 's'}` : 'Did not converge'}
          </Alert>
          {run.study && !run.study.is_baseline && run.study_id && (
            <Tooltip describeChild title="Keep this run in the Studies list"><span><Button size="small" startIcon={<PushPinOutlinedIcon />} onClick={pin} disabled={!canRun || patch.isPending}>Save to studies</Button></span></Tooltip>
          )}
          {run.study_id && <Button size="small" startIcon={<DownloadIcon />} onClick={() => void downloadFile(`/loadflow/studies/${run.study_id}/export`, { format: 'pdf' })}>PDF</Button>}
          {run.study_id && <Button size="small" startIcon={<DownloadIcon />} onClick={() => void downloadFile(`/loadflow/studies/${run.study_id}/export`, { format: 'xlsx' })}>Excel</Button>}
          {run.study_id && <Button size="small" startIcon={<DownloadIcon />} onClick={() => void downloadFile(`/loadflow/studies/${run.study_id}/export`, { format: 'csv' })}>CSV</Button>}
          {run.study_id && <Chip size="small" variant="outlined" label={`study ${run.study_id}`} />}
        </Stack>
      )}
      {run && !runM.isPending && <RunBanner snapshot={run.snapshot} scope={run.scope} fallbacks={run.fallbacks.length} timings={run.timings_ms} />}

      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto" sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}>
        {TABS.map((t) => <Tab key={t.key} value={t.key} label={t.label} />)}
      </Tabs>

      {needsRunTab && !run && !runM.isPending && (
        <EmptyState title="No result yet" description={canRun ? 'Choose a scope and snapshot above, then run the AC load flow — or open a saved study from the Studies tab.' : 'You can open saved studies from the Studies tab. Running a new analysis needs the loadflow:run permission.'}
          action={<Button onClick={() => setTab('studies')}>Open the Studies tab</Button>} />
      )}
      {run && !runM.isPending && run.converged && tab === 'overview' && <OverviewTab run={run} />}
      {run && !runM.isPending && !run.converged && needsRunTab && tab !== 'assumptions' && <OverviewTab run={run} />}
      {run && !runM.isPending && run.converged && tab === 'profile' && <ProfileTab run={run} studyId={run.study_id} />}
      {run && !runM.isPending && run.converged && tab === 'tables' && <TablesTab run={run} />}
      {run && !runM.isPending && run.converged && tab === 'flows' && <FlowsTab run={run} />}
      {run && !runM.isPending && run.converged && tab === 'sources' && <SourcesTab run={run} />}
      {run && !runM.isPending && tab === 'assumptions' && <AssumptionsTab run={run} />}
      {tab === 'validation' && run && <ValidationTab studyId={run.study_id} isWhatIf={run.mods.length > 0} />}
      {tab === 'timeseries' && <TimeSeriesTab scope={scope} scopes={scopes.data} limitsOverride={limits as Record<string, number>} initial={tsInitial} />}
      {tab === 'compare' && <CompareTab currentStudyId={run?.study_id ?? null} currentLabel={curLabel} />}
      {tab === 'faults' && <FaultsTab scope={scope} scopes={scopes.data} />}
      {tab === 'studies' && <StudiesTab onOpen={open} currentStudyId={run?.study_id ?? null} />}
      <Snackbar open={!!toast} autoHideDuration={3000} onClose={() => setToast(null)} message={toast} />
    </Box>
  );
}
