import { Alert, Autocomplete, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, MenuItem, Paper, Stack, Switch, TextField, Tooltip, Typography } from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import DeleteIcon from '@mui/icons-material/Delete';
import EditIcon from '@mui/icons-material/Edit';
import HistoryIcon from '@mui/icons-material/History';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { EmptyState } from '@/components/States';
import { JsonViewer } from '@/components/JsonViewer';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAgentsInvalidate, type AgentSpec, type Catalog, type ToolSpec } from './api';
import { parsePlaybook } from './format';
import { usePerms } from './perms';

interface Draft {
  key: string;
  name: string;
  description: string;
  objective: string;
  instructions: string;
  rules: string;
  permission_level: 'read' | 'analyse' | 'propose';
  allowed_tools: string[];
  playbook: string;
  note: string;
}

const EMPTY: Draft = {
  key: '',
  name: '',
  description: '',
  objective: '',
  instructions: '',
  rules: '',
  permission_level: 'analyse',
  allowed_tools: [],
  playbook: '[]',
  note: '',
};

const toDraft = (a: AgentSpec): Draft => ({
  key: a.key,
  name: a.name,
  description: a.description ?? '',
  objective: a.objective ?? '',
  instructions: a.instructions ?? '',
  rules: (a.business_rules ?? []).join('\n'),
  permission_level: a.permission_level,
  allowed_tools: a.allowed_tools,
  playbook: JSON.stringify(a.playbook ?? [], null, 2),
  note: '',
});

/** A starter step for a tool: required arguments get a `{{params.<name>}}` template so the step is ready to run. */
function skeleton(t: ToolSpec, index: number): Record<string, unknown> {
  const props = t.parameters?.properties ?? {};
  const required = new Set(t.parameters?.required ?? []);
  const args: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(props)) {
    if (required.has(k)) args[k] = `{{params.${k}}}`;
    else if (v.default !== undefined && v.default !== null && typeof v.default !== 'object') args[k] = v.default;
  }
  return { id: `s${index}`, tool: t.name, title: t.description.split('.')[0].slice(0, 60), args };
}

function EditorDialog({ open, initial, editing, tools, onClose, onSaved }: { open: boolean; initial: Draft; editing: boolean; tools: ToolSpec[]; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const [d, setD] = useState<Draft>(initial);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((x) => ({ ...x, [k]: v }));
  const pb = parsePlaybook(d.playbook);
  const selectable = tools.filter((t) => t.kind !== 'execute' && t.name !== 'verify.effect');
  const body = () => ({
    key: d.key,
    name: d.name,
    description: d.description || null,
    objective: d.objective || null,
    instructions: d.instructions || null,
    business_rules: d.rules.split('\n').map((x) => x.trim()).filter(Boolean),
    allowed_tools: d.allowed_tools,
    permission_level: d.permission_level,
    playbook: pb.steps,
    note: d.note || null,
  });
  const validate = async () => {
    setErr(null);
    setOk(null);
    try {
      const r = await api.post<{ valid: boolean; errors: string[] }>('/agents/definitions/validate', body());
      if (r.valid) setOk('The definition is valid.');
      else setErr(r.errors.join(' · '));
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      if (editing) await api.put(`/agents/definitions/${d.key}`, body());
      else await api.post('/agents/definitions', body());
      onSaved();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const addStep = (t: ToolSpec | null) => {
    if (!t) return;
    const steps = [...pb.steps, skeleton(t, pb.steps.length + 1)];
    set('playbook', JSON.stringify(steps, null, 2));
    if (!d.allowed_tools.includes(t.name)) set('allowed_tools', [...d.allowed_tools, t.name]);
  };
  return (
    <Dialog open={open} onClose={busy ? undefined : onClose} fullWidth maxWidth="md">
      <DialogTitle>{editing ? `Edit agent ${d.key}` : 'Create a custom agent'}</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2}>
          <Alert severity="info">
            Custom agents are no-code playbooks: an ordered list of platform tools whose arguments can use <code>{'{{params.x}}'}</code> and <code>{'{{steps.s1.output.field}}'}</code>. They can read, analyse and create{' '}
            <b>pending proposals</b> — they can never execute an action. Every edit is versioned.
          </Alert>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
            <TextField label="Key" value={d.key} onChange={(e) => set('key', e.target.value)} disabled={editing} helperText="lowercase, digits, underscore" fullWidth required />
            <TextField label="Name" value={d.name} onChange={(e) => set('name', e.target.value)} fullWidth required />
            <TextField select label="Permission level" value={d.permission_level} onChange={(e) => set('permission_level', e.target.value as Draft['permission_level'])} sx={{ minWidth: 170 }}>
              {['read', 'analyse', 'propose'].map((x) => (
                <MenuItem key={x} value={x}>
                  {x}
                </MenuItem>
              ))}
            </TextField>
          </Stack>
          <TextField label="Description" value={d.description} onChange={(e) => set('description', e.target.value)} fullWidth />
          <TextField label="Objective" value={d.objective} onChange={(e) => set('objective', e.target.value)} fullWidth multiline minRows={2} />
          <TextField label="Operating instructions" value={d.instructions} onChange={(e) => set('instructions', e.target.value)} fullWidth multiline minRows={2} />
          <TextField label="Business rules (one per line)" value={d.rules} onChange={(e) => set('rules', e.target.value)} fullWidth multiline minRows={2} />
          <Autocomplete
            multiple
            options={selectable.map((t) => t.name)}
            value={d.allowed_tools}
            onChange={(_, v) => set('allowed_tools', v)}
            groupBy={(o) => selectable.find((t) => t.name === o)?.kind ?? ''}
            renderInput={(p) => <TextField {...p} label="Allowed tools" helperText="Only these tools can be used by this agent. Execute-class tools are not available to custom agents." />}
            renderTags={(v, getProps) => v.map((o, i) => <Chip {...getProps({ index: i })} key={o} size="small" label={o} />)}
          />
          <Box>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} sx={{ mb: 1 }}>
              <Typography variant="subtitle2" sx={{ flex: 1 }}>
                Playbook (JSON array of steps)
              </Typography>
              <Autocomplete
                size="small"
                sx={{ width: { xs: '100%', sm: 300 } }}
                options={selectable}
                getOptionLabel={(t) => t.name}
                value={null}
                onChange={(_, t) => addStep(t)}
                renderInput={(p) => <TextField {...p} placeholder="Add a step from a tool…" />}
              />
            </Stack>
            <TextField value={d.playbook} onChange={(e) => set('playbook', e.target.value)} fullWidth multiline minRows={8} error={Boolean(pb.error)} helperText={pb.error ?? `${pb.steps.length} step(s)`} slotProps={{ input: { sx: { fontFamily: 'monospace', fontSize: 13 } } }} />
          </Box>
          {editing && <TextField label="Change note (stored with the new version)" value={d.note} onChange={(e) => set('note', e.target.value)} fullWidth />}
          {err && <Alert severity="error">{err}</Alert>}
          {ok && <Alert severity="success">{ok}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={validate} disabled={busy || Boolean(pb.error)}>
          Validate
        </Button>
        <Box sx={{ flex: 1 }} />
        <Button onClick={onClose} disabled={busy}>
          Cancel
        </Button>
        <Button variant="contained" onClick={save} disabled={busy || Boolean(pb.error) || !d.key || !d.name}>
          {busy ? 'Saving…' : editing ? 'Save new version' : 'Create agent'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

function RunDialog({ agent, onClose, onStarted }: { agent: AgentSpec; onClose: () => void; onStarted: (runId: string) => void }) {
  const api = useApi();
  const [params, setParams] = useState('{\n  \n}');
  const [err, setErr] = useState<string | null>(null);
  const go = async () => {
    setErr(null);
    let p: Record<string, unknown> = {};
    try {
      p = JSON.parse(params || '{}');
    } catch (e) {
      setErr(`Invalid JSON: ${(e as Error).message}`);
      return;
    }
    try {
      const r = await api.post<{ id: string }>('/agents/runs', { agent_key: agent.key, params: p });
      onStarted(r.id);
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>Run {agent.name}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
          Parameters are available to the playbook as <code>{'{{params.<name>}}'}</code>.
        </Typography>
        <TextField label="Parameters (JSON)" value={params} onChange={(e) => setParams(e.target.value)} fullWidth multiline minRows={4} slotProps={{ input: { sx: { fontFamily: 'monospace' } } }} />
        {err && (
          <Alert severity="error" sx={{ mt: 2 }}>
            {err}
          </Alert>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" startIcon={<PlayArrowIcon />} onClick={go}>
          Start run
        </Button>
      </DialogActions>
    </Dialog>
  );
}

function VersionsDialog({ agentKey, onClose }: { agentKey: string; onClose: () => void }) {
  const q = useApiQuery<{ items: { version: number; changed_by?: string; note?: string; created_at: string; snapshot: unknown }[] }>(`/agents/definitions/${agentKey}/versions`);
  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="md">
      <DialogTitle>Version history — {agentKey}</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={1.5}>
          {(q.data?.items ?? []).map((v) => (
            <Paper key={v.version} variant="outlined" sx={{ p: 1.5 }}>
              <Typography variant="subtitle2">
                v{v.version} · {v.changed_by ?? '—'} · {new Date(v.created_at).toLocaleString()} {v.note ? `— ${v.note}` : ''}
              </Typography>
              <JsonViewer data={v.snapshot} defaultExpandDepth={0} maxHeight={240} />
            </Paper>
          ))}
          {q.data && q.data.items.length === 0 && <Typography color="text.secondary">No versions.</Typography>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  );
}

export function BuilderTab({ onOpenRun }: { onOpenRun: (id: string) => void }) {
  const perms = usePerms();
  const api = useApi();
  const invalidate = useAgentsInvalidate();
  const cat = useApiQuery<Catalog>('/agents/catalog');
  const tools = useApiQuery<{ tools: ToolSpec[] }>('/agents/tools');
  const [editor, setEditor] = useState<{ draft: Draft; editing: boolean } | null>(null);
  const [runFor, setRunFor] = useState<AgentSpec | null>(null);
  const [verFor, setVerFor] = useState<string | null>(null);
  const [delFor, setDelFor] = useState<AgentSpec | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const canManage = perms.includes('ai:agents:manage') || perms.includes('*');
  const custom = cat.data?.custom_agents ?? [];
  const toggle = async (a: AgentSpec, enabled: boolean) => {
    setErr(null);
    try {
      await api.patch(`/agents/definitions/${a.key}/enabled`, { enabled });
      await invalidate();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  return (
    <Stack spacing={2}>
      <Stack direction={{ xs: 'column', sm: 'row' }} alignItems={{ sm: 'center' }} spacing={2}>
        <Typography variant="body2" color="text.secondary" sx={{ flex: 1 }}>
          Build domain-specific agents without writing code: choose tools, write a playbook, set business rules, optionally schedule it. Agents you build can analyse and propose — approvals stay with humans.
        </Typography>
        <Tooltip title={canManage ? '' : 'Requires the ai:agents:manage permission'}>
          <span>
            <Button variant="contained" startIcon={<AddIcon />} disabled={!canManage || !tools.data} onClick={() => setEditor({ draft: EMPTY, editing: false })}>
              New agent
            </Button>
          </span>
        </Tooltip>
      </Stack>
      {err && <Alert severity="error">{err}</Alert>}
      {custom.length === 0 && !cat.isLoading && <EmptyState title="No custom agents yet" description="Create one to automate a recurring analysis. Example: find overloaded transformers, list the consumers behind each, and propose actions." />}
      {custom.map((a) => (
        <Paper key={a.key} variant="outlined" sx={{ p: 2 }}>
          <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
              {a.name}
            </Typography>
            <Chip size="small" label={a.key} variant="outlined" />
            <Chip size="small" label={`v${a.version}`} />
            <Chip size="small" label={a.permission_level} />
            <Box sx={{ flex: 1 }} />
            <Switch checked={a.enabled} disabled={!canManage} onChange={(_, v) => toggle(a, v)} inputProps={{ 'aria-label': `Enable ${a.name}` }} />
            <Tooltip title="Run">
              <span>
                <IconButton onClick={() => setRunFor(a)} disabled={!a.enabled || !(perms.includes('ai:agents:run') || perms.includes('*'))} aria-label={`Run ${a.name}`}>
                  <PlayArrowIcon />
                </IconButton>
              </span>
            </Tooltip>
            <Tooltip title="Version history">
              <IconButton onClick={() => setVerFor(a.key)} aria-label="Version history">
                <HistoryIcon />
              </IconButton>
            </Tooltip>
            <Tooltip title="Edit">
              <span>
                <IconButton disabled={!canManage || !tools.data} onClick={() => setEditor({ draft: toDraft(a), editing: true })} aria-label={`Edit ${a.name}`}>
                  <EditIcon />
                </IconButton>
              </span>
            </Tooltip>
            <Tooltip title="Delete">
              <span>
                <IconButton disabled={!canManage} onClick={() => setDelFor(a)} aria-label={`Delete ${a.name}`}>
                  <DeleteIcon />
                </IconButton>
              </span>
            </Tooltip>
          </Stack>
          {a.description && (
            <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
              {a.description}
            </Typography>
          )}
          <Stack direction="row" spacing={0.5} sx={{ mt: 1 }} flexWrap="wrap" useFlexGap>
            {(a.playbook ?? []).map((s, i) => (
              <Chip key={i} size="small" variant="outlined" label={`${i + 1}. ${s.tool}`} />
            ))}
          </Stack>
        </Paper>
      ))}
      {editor && tools.data && <EditorDialog open initial={editor.draft} editing={editor.editing} tools={tools.data.tools} onClose={() => setEditor(null)} onSaved={() => void invalidate()} />}
      {runFor && (
        <RunDialog
          agent={runFor}
          onClose={() => setRunFor(null)}
          onStarted={(id) => {
            setRunFor(null);
            onOpenRun(id);
          }}
        />
      )}
      {verFor && <VersionsDialog agentKey={verFor} onClose={() => setVerFor(null)} />}
      <ConfirmDialog
        open={Boolean(delFor)}
        danger
        title={`Delete ${delFor?.name ?? 'agent'}?`}
        message="The definition and its version history are removed. Past runs stay in the history."
        confirmLabel="Delete"
        onClose={() => setDelFor(null)}
        onConfirm={async () => {
          if (!delFor) return;
          await api.del(`/agents/definitions/${delFor.key}`);
          await invalidate();
        }}
      />
    </Stack>
  );
}
