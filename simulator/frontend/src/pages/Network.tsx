import { useEffect, useMemo, useState } from 'react'
import { Alert, Box, Button, Checkbox, Chip, FormControl, FormControlLabel, InputLabel, MenuItem, Select, Snackbar, Tab, Tabs, TextField, Typography } from '@mui/material'
import ExpandMoreIcon from '@mui/icons-material/ExpandMore'
import ChevronRightIcon from '@mui/icons-material/ChevronRight'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { errMsg, get, post, put, type Rec } from '../api/client'
import { usePermissions } from '../store/auth'
import { NetworkMap } from '../components/NetworkMap'
import { ConfirmDialog, EmptyState, ErrorBox, Loading, Mono, PageHeader, Section } from '../components/common'
import { coerceLike, configFieldLabel, hierarchyTitle, mergeLabels, plannedAssetCount, validateNetworkConfig, type LevelLabels } from '../lib/netConfig'
import { fmtInt, prettyKey } from '../lib/format'

/* ------------------------------ hierarchy tree ------------------------------ */

function nodeId(n: Rec): string {
  return n.asset_id ?? n.unit_id ?? n.id ?? ''
}

const COUNT_KEYS = ['substation_count', 'power_transformers', 'feeders', 'distribution_transformers', 'meters', 'consumers']

function TreeNode({ node, depth, labels }: { node: Rec; depth: number; labels: LevelLabels }) {
  // org units list their child units in `children` and the substations they own in `substations`
  const children: Rec[] = [...(Array.isArray(node.children) ? node.children : []), ...(Array.isArray(node.substations) ? node.substations : [])]
  const [open, setOpen] = useState(depth < 3)
  const own = Object.fromEntries(COUNT_KEYS.filter((k) => typeof node[k] === 'number').map((k) => [k, node[k]]))
  const counts: Rec = { ...(node.counts && typeof node.counts === 'object' ? node.counts : {}), ...own }
  const level = node.level ?? node.asset_type ?? node.type
  const levelText = node.level_label ?? (level ? labels[String(level)] ?? String(level).replace(/_/g, ' ') : '')
  return (
    <Box>
      <Box
        className="flex flex-wrap items-center gap-2"
        sx={{ pl: depth * 2.5, py: 0.5, cursor: children.length ? 'pointer' : 'default', '&:hover': { bgcolor: 'action.hover' }, borderRadius: 1 }}
        onClick={() => children.length && setOpen((o) => !o)}
      >
        <Box sx={{ width: 20, display: 'grid', placeItems: 'center', color: 'text.secondary' }}>
          {children.length ? open ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" /> : null}
        </Box>
        <Typography variant="body2" sx={{ fontWeight: depth < 3 ? 600 : 400 }}>
          {node.name ?? nodeId(node)}
        </Typography>
        {nodeId(node) && node.name !== nodeId(node) && (
          <Typography variant="caption" color="text.secondary">
            <Mono>{nodeId(node)}</Mono>
          </Typography>
        )}
        {level && <Chip size="small" variant="outlined" label={levelText} sx={{ height: 20, fontSize: 11 }} />}
        {Object.keys(counts).length > 0 &&
          Object.entries(counts).map(([k, v]) => (
            <Chip key={k} size="small" label={`${prettyKey(k)}: ${typeof v === 'number' ? fmtInt(v) : String(v)}`} sx={{ height: 20, fontSize: 11 }} />
          ))}
        {typeof node.count === 'number' && <Chip size="small" label={fmtInt(node.count)} sx={{ height: 20, fontSize: 11 }} />}
      </Box>
      {open && children.map((c, i) => <TreeNode key={`${nodeId(c)}-${i}`} node={c} depth={depth + 1} labels={labels} />)}
    </Box>
  )
}

function Hierarchy() {
  const q = useQuery({ queryKey: ['hierarchy'], queryFn: () => get('/network/hierarchy'), staleTime: 30000 })
  if (q.isLoading) return <Loading />
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />
  const root = q.data
  const labels = mergeLabels({ ...(root?.level_labels ?? {}) })
  const roots: Rec[] = Array.isArray(root) ? root : root?.children && !root.name && !root.asset_id ? root.children : root ? [root] : []
  if (!roots.length) return <EmptyState>No hierarchy — generate a network.</EmptyState>
  return (
    <Section title={`Network hierarchy (${hierarchyTitle(labels)})`}>
      {roots.map((r, i) => (
        <TreeNode key={`${nodeId(r)}-${i}`} node={r} depth={0} labels={labels} />
      ))}
    </Section>
  )
}

/* ------------------------------ configuration form ------------------------------ */

function setPath(obj: Rec, path: string[], value: any): Rec {
  if (path.length === 1) return { ...obj, [path[0]]: value }
  return { ...obj, [path[0]]: setPath(obj[path[0]] ?? {}, path.slice(1), value) }
}

function Fields({ value, path, edit, errors, disabled, derived = [], labels }: { value: Rec; path: string[]; edit: (p: string[], v: any) => void; errors: Record<string, string>; disabled: boolean; derived?: string[]; labels?: LevelLabels }) {
  return (
    <>
      {Object.entries(value).map(([k, v]) => {
        const p = [...path, k]
        if (v && typeof v === 'object' && !Array.isArray(v)) {
          const err = path.length === 0 ? errors[k] : undefined
          return (
            <Box key={p.join('.')} sx={{ gridColumn: '1 / -1', border: 1, borderColor: err ? 'error.main' : 'divider', borderRadius: 1, p: 1.5 }}>
              <Typography variant="subtitle2" sx={{ mb: 1 }}>
                {prettyKey(k)}
              </Typography>
              {err && (
                <Typography variant="caption" color="error" component="div" sx={{ mb: 1 }}>
                  {err}
                </Typography>
              )}
              <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', md: 'repeat(4, 1fr)' }, gap: 1.5 }}>
                <Fields value={v} path={p} edit={edit} errors={errors} disabled={disabled} derived={derived} labels={labels} />
              </Box>
            </Box>
          )
        }
        const isNum = typeof v === 'number' || (typeof v === 'string' && v !== '' && !Number.isNaN(Number(v)))
        const err = path.length === 0 ? errors[k] : undefined
        return (
          <TextField
            key={p.join('.')}
            size="small"
            label={(path.length === 0 && configFieldLabel(k, labels)) || prettyKey(k)}
            value={v ?? ''}
            type={isNum ? 'number' : 'text'}
            disabled={disabled || (path.length === 0 && derived.includes(k))}
            error={!!err}
            helperText={err ?? (path.length === 0 && derived.includes(k) ? 'always equals meters' : undefined)}
            inputProps={{ step: 'any' }}
            onChange={(e) => edit(p, e.target.value)}
          />
        )
      })}
    </>
  )
}

function Configuration() {
  const qc = useQueryClient()
  const { canConfigure } = usePermissions()
  // backend answers { config, defaults, counts } (docs/04 section 12)
  const raw = useQuery({ queryKey: ['network-config'], queryFn: () => get('/network/config') })
  const q = { ...raw, data: (raw.data?.config ?? (raw.data && !raw.data.defaults ? raw.data : undefined)) as Rec | undefined }
  const defaults: Rec | undefined = raw.data?.defaults
  const counts: Rec | undefined = raw.data?.counts
  const labels = mergeLabels(raw.data?.level_labels)
  const [draft, setDraft] = useState<Rec | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [ack, setAck] = useState(false)
  const [histDays, setHistDays] = useState<string>('')
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null)

  useEffect(() => {
    if (q.data) setDraft(q.data)
  }, [q.data])

  const errors = useMemo(() => (draft ? validateNetworkConfig(coerceLike(q.data ?? {}, draft)) : {}), [draft, q.data])
  const dirty = !!draft && !!q.data && JSON.stringify(coerceLike(q.data, draft)) !== JSON.stringify(q.data)
  const valid = Object.keys(errors).length === 0

  const save = useMutation({
    mutationFn: () => put('/network/config', coerceLike(q.data!, draft!)),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['network-config'] })
      setToast({ sev: 'success', msg: 'Configuration saved. Regenerate the network to apply structural changes.' })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const regen = useMutation({
    mutationFn: () => post('/network/generate', { ...(dirty ? { config: coerceLike(q.data!, draft!) } : {}), confirm: true, ...(histDays ? { history_days: Number(histDays) } : {}) }),
    onSuccess: (r) => {
      setConfirm(false)
      setAck(false)
      qc.invalidateQueries()
      setToast({ sev: 'success', msg: `Network regenerated${r?.counts ? ` — ${Object.entries(r.counts).map(([k, v]) => `${v} ${k}`).slice(0, 4).join(', ')}…` : ''}` })
    },
    onError: (e) => {
      setConfirm(false)
      setToast({ sev: 'error', msg: errMsg(e) })
    },
  })

  if (q.isLoading) return <Loading />
  if (q.error) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />
  if (!draft) return <EmptyState>No configuration returned.</EmptyState>

  const planned = plannedAssetCount(coerceLike(q.data ?? {}, draft))

  return (
    <Section
      title="Network configuration"
      actions={
        <Box className="flex items-center gap-2">
          <Button size="small" disabled={!dirty || save.isPending} onClick={() => setDraft(q.data!)}>
            Reset
          </Button>
          <Button size="small" disabled={!canConfigure || !defaults} onClick={() => defaults && setDraft(defaults)}>
            Load defaults
          </Button>
          <Button size="small" variant="outlined" disabled={!canConfigure || !dirty || !valid || save.isPending} onClick={() => save.mutate()}>
            {save.isPending ? 'Saving…' : 'Save'}
          </Button>
          <Button size="small" variant="contained" color="warning" disabled={!canConfigure || !valid || regen.isPending} onClick={() => setConfirm(true)}>
            Regenerate network…
          </Button>
        </Box>
      }
    >
      {!canConfigure && (
        <Alert severity="info" sx={{ mb: 2 }}>
          Network configuration is restricted to the <b>sim_admin</b> role. You can view it but not change it.
        </Alert>
      )}
      {!valid && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          {Object.keys(errors).length} field(s) need attention before saving or regenerating.
        </Alert>
      )}
      {counts && (
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 1.5 }}>
          Currently generated: {Object.entries(counts).map(([k, v]) => fmtInt(v) + ' ' + prettyKey(k).toLowerCase()).join(' · ')}
        </Typography>
      )}
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', md: 'repeat(4, 1fr)' }, gap: 1.5 }}>
        <Fields
          value={draft}
          path={[]}
          derived={['consumers']}
          labels={labels}
          edit={(p, v) => setDraft((d) => (p.length === 1 && p[0] === 'meters' ? { ...(d ?? {}), meters: v, consumers: v } : setPath(d ?? {}, p, v)))}
          errors={errors}
          disabled={!canConfigure}
        />
      </Box>
      <ConfirmDialog
        open={confirm}
        danger
        busy={regen.isPending}
        confirmDisabled={!ack}
        title="Regenerate the whole network?"
        confirmLabel="Regenerate"
        onCancel={() => {
          setConfirm(false)
          setAck(false)
        }}
        onConfirm={() => ack && regen.mutate()}
        body={
          <Box>
            <Typography variant="body2" sx={{ mb: 1 }}>
              This stops the simulator, deletes the current network, telemetry history, events, alarms and scenarios, and rebuilds about <b>{fmtInt(planned)}</b> assets from the{dirty ? ' edited (unsaved)' : ' saved'} configuration and seed.
            </Typography>
            <FormControl size="small" fullWidth sx={{ my: 1.5 }}>
              <InputLabel>History to generate</InputLabel>
              <Select label="History to generate" value={histDays} onChange={(e) => setHistDays(e.target.value)}>
                <MenuItem value="">Server default</MenuItem>
                <MenuItem value="1">1 day (fastest)</MenuItem>
                <MenuItem value="7">7 days</MenuItem>
              </Select>
            </FormControl>
            <FormControlLabel control={<Checkbox checked={ack} onChange={(e) => setAck(e.target.checked)} />} label="I understand this cannot be undone" />
          </Box>
        }
      />
      <Snackbar open={!!toast} autoHideDuration={7000} onClose={() => setToast(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        {toast ? (
          <Alert severity={toast.sev} variant="filled" onClose={() => setToast(null)}>
            {toast.msg}
          </Alert>
        ) : undefined}
      </Snackbar>
    </Section>
  )
}

/* ------------------------------ page ------------------------------ */

export default function Network() {
  const [tab, setTab] = useState(0)
  return (
    <>
      <PageHeader title="Network" subtitle="Hierarchy, configuration and geography of the simulated DISCOM network. All assets are synthetic." />
      <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}>
        <Tab label="Map" />
        <Tab label="Hierarchy" />
        <Tab label="Configuration" />
      </Tabs>
      {tab === 0 && <NetworkMap />}
      {tab === 1 && <Hierarchy />}
      {tab === 2 && <Configuration />}
    </>
  )
}
