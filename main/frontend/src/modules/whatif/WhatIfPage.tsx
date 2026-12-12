import { Alert, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, Snackbar, Stack, Tab, Tabs, TextField, Typography } from '@mui/material';
import Grid from '@mui/material/Grid2';
import ScienceOutlinedIcon from '@mui/icons-material/ScienceOutlined';
import DownloadIcon from '@mui/icons-material/Download';
import SaveIcon from '@mui/icons-material/Save';
import { useEffect, useRef, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EmptyState, LoadingState } from '@/components/States';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { downloadFile, useScopes } from '../loadflow/api';
import { LimitsDialog, type LimitsOverride } from '../loadflow/components/LimitsDialog';
import { initialScope, ScopeBar, scopeId, type ScopeState } from '../loadflow/components/ScopeBar';
import { RunBanner } from '../loadflow/components/ScopeBar';
import { useCatalog, usePreview, useWhatIfMode, useWhatIfMutations, type Mod, type PreviewDto, type WhatIfStudyOut } from './api';
import { Builder } from './components/Builder';
import { GrowthPanel, Optimisers } from './components/Optimisers';
import { Results } from './components/Results';
import { StudiesPanel } from './components/StudiesPanel';

type Tab_ = 'scenario' | 'optimisers' | 'growth' | 'studies';

/** What-If / Analysis mode (RFP "AI-powered What-If Simulations"): sandbox edits on a copy of the network, real load-flow comparison. */
export default function WhatIfPage() {
  const mode = useWhatIfMode();
  const scopes = useScopes();
  const can = useAuth((s) => s.can('whatif:run'));
  const [scope, setScope] = useState<ScopeState>({ ...initialScope(), scope: 'substation' });
  const [tab, setTab] = useState<Tab_>('scenario');
  const [mods, setMods] = useState<Mod[]>([]);
  const [res, setRes] = useState<PreviewDto | null>(null);
  const [limits, setLimits] = useState<LimitsOverride>({});
  const [limitsOpen, setLimitsOpen] = useState(false);
  const [saveOpen, setSaveOpen] = useState(false);
  const [name, setName] = useState('');
  const [editing, setEditing] = useState<WhatIfStudyOut | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const preview = usePreview();
  const { create, update } = useWhatIfMutations();
  const sid = scopeId(scope);
  const catalog = useCatalog(scope.scope, sid);
  const booted = useRef(false);
  const ts = scope.snapshot === 'historical' ? scope.ts : null;

  useEffect(() => {
    const subs = scopes.data?.substations;
    if (subs?.length && !booted.current) { booted.current = true; setScope((s) => ({ ...s, substationId: subs[0].asset_id })); }
  }, [scopes.data]);
  // the previous result no longer describes the current scope/edits → keep it visible but mark stale via the banner below
  const stale = !!res && (res.scope.scope !== scope.scope || res.scope.scope_id !== sid || JSON.stringify(res.mods) !== JSON.stringify(mods));

  const req = () => ({ scope: scope.scope, scope_id: sid, ts, mods, limits: Object.keys(limits).length ? limits : undefined });
  const run = () => preview.mutate(req(), { onSuccess: (r) => { setRes(r); setTab('scenario'); } });
  const save = () => {
    const body = { ...req(), name: name.trim() };
    const done = (r: PreviewDto) => { setRes(r); setSaveOpen(false); setEditing(r.study ?? null); setToast(`Saved “${r.study?.name}”`); };
    if (editing) update.mutate({ id: editing.study_id, ...body }, { onSuccess: done });
    else create.mutate(body, { onSuccess: done });
  };
  const open = (s: WhatIfStudyOut) => {
    setScope((cur) => ({ ...cur, scope: s.scope as ScopeState['scope'], substationId: s.scope === 'substation' ? s.scope_id ?? '' : cur.substationId, feederId: s.scope === 'feeder' ? s.scope_id ?? '' : cur.feederId, snapshot: s.snapshot_ts ? 'historical' : 'latest', ts: s.snapshot_ts }));
    setMods(s.mods ?? []);
    setEditing(s);
    setName(s.name);
    setTab('scenario');
    preview.mutate({ scope: s.scope, scope_id: s.scope_id, ts: s.snapshot_ts, mods: s.mods ?? [] }, { onSuccess: setRes });
  };

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1.5} useFlexGap flexWrap="wrap" sx={{ mb: 0.5 }}>
        <Typography variant="h5">What-If Simulation</Typography>
        <Chip icon={<ScienceOutlinedIcon />} color="info" size="small" label="ANALYSIS MODE" />
        <DataClassBadge dataClass="calculated" />
      </Stack>
      <Alert severity="info" variant="outlined" sx={{ mb: 2 }}>
        {mode.data?.statement ?? 'Analysis mode — edits apply to a sandbox copy of the network model. Actual network data is never changed from this module.'}
        {' '}New elements you add are drawn dashed / flagged <i>proposed</i> and vanish when you close or clear the scenario; save a scenario as a named study to keep it.
      </Alert>

      <Box sx={{ p: 2, mb: 2, border: 1, borderColor: 'divider', borderRadius: 1, bgcolor: 'background.paper' }}>
        <ScopeBar scopes={scopes.data} value={scope} onChange={setScope} onRun={run} running={preview.isPending} onLimits={() => setLimitsOpen(true)} limitsOverridden={Object.keys(limits).length > 0} runLabel="Run scenario" hideSave />
      </Box>
      <LimitsDialog open={limitsOpen} onClose={() => setLimitsOpen(false)} defaults={scopes.data?.limits} value={limits} onApply={setLimits} />

      <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }} variant="scrollable">
        <Tab value="scenario" label="Scenario" /><Tab value="optimisers" label="Optimisers" /><Tab value="growth" label="Load growth" /><Tab value="studies" label="Saved studies" />
      </Tabs>

      {tab === 'scenario' && (
        <Grid container spacing={2}>
          <Grid size={{ xs: 12, lg: 4 }}>
            <Builder catalog={catalog.data} loading={catalog.isLoading} mods={mods} onChange={setMods} />
            <Stack direction="row" spacing={1} sx={{ mt: 2 }} useFlexGap flexWrap="wrap">
              <Button variant="contained" onClick={run} disabled={!can || preview.isPending || mods.length === 0 || (scope.scope !== 'network' && !sid)}>{preview.isPending ? 'Solving…' : 'Run scenario'}</Button>
              <Button variant="outlined" startIcon={<SaveIcon />} onClick={() => { if (!name) setName(editing?.name ?? `What-if ${scope.scope === 'network' ? 'network' : sid}`); setSaveOpen(true); }} disabled={!can || mods.length === 0 || (scope.scope !== 'network' && !sid)}>
                {editing ? 'Update study' : 'Save as study'}
              </Button>
              {editing && <Button color="inherit" onClick={() => { setEditing(null); setName(''); }}>Detach from “{editing.name}”</Button>}
            </Stack>
            {!can && <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>Running scenarios needs the whatif:run permission.</Typography>}
          </Grid>
          <Grid size={{ xs: 12, lg: 8 }}>
            {preview.isPending && <LoadingState message="Solving the baseline and the scenario with a real AC load flow…" />}
            {preview.isError && <Alert severity="error" sx={{ mb: 2 }}>{errorMessage(preview.error)}</Alert>}
            {!preview.isPending && !res && <EmptyState title="Build a scenario" description="Add one or more edits (load change, new DT, capacitor, tie reconfiguration, DER…) and run it. The baseline and the scenario are solved with the same real load flow and compared." />}
            {!preview.isPending && res && (
              <>
                {stale && <Alert severity="warning" sx={{ mb: 2 }}>The scope or edits changed since this result — run the scenario again to refresh it.</Alert>}
                <RunBanner snapshot={res.snapshot} scope={res.scope} fallbacks={res.fallbacks.length} />
                <Stack direction="row" spacing={1} sx={{ mb: 1.5 }} useFlexGap flexWrap="wrap">
                  {res.study && <Chip size="small" variant="outlined" label={`study ${res.study.study_id}`} />}
                  {res.study && ['xlsx', 'pdf'].map((f) => <Button key={f} size="small" startIcon={<DownloadIcon />} onClick={() => void downloadFile(`/whatif/studies/${res.study!.study_id}/export`, { format: f })}>{f.toUpperCase()} report</Button>)}
                </Stack>
                <Results data={res} />
              </>
            )}
          </Grid>
        </Grid>
      )}
      {tab === 'optimisers' && <Optimisers scope={scope.scope} scopeId={sid} ts={ts} catalog={catalog.data} scopes={scopes.data} onAddMods={(m) => { setMods([...mods, ...m]); setTab('scenario'); setToast(`${m.length} edit(s) added to the scenario`); }} />}
      {tab === 'growth' && <GrowthPanel scope={scope.scope} scopeId={sid} ts={ts} />}
      {tab === 'studies' && <StudiesPanel onOpen={open} />}

      <Dialog open={saveOpen} onClose={() => setSaveOpen(false)} maxWidth="xs" fullWidth>
        <DialogTitle>{editing ? 'Update what-if study' : 'Save what-if study'}</DialogTitle>
        <DialogContent>
          <TextField autoFocus fullWidth size="small" label="Study name" value={name} onChange={(e) => setName(e.target.value)} sx={{ mt: 1 }} />
          {(create.isError || update.isError) && <Alert severity="error" sx={{ mt: 1.5 }}>{errorMessage(create.error ?? update.error)}</Alert>}
        </DialogContent>
        <DialogActions><Button onClick={() => setSaveOpen(false)}>Cancel</Button><Button variant="contained" disabled={!name.trim() || create.isPending || update.isPending} onClick={save}>Save</Button></DialogActions>
      </Dialog>
      <Snackbar open={!!toast} autoHideDuration={3500} onClose={() => setToast(null)} message={toast} />
    </Box>
  );
}
