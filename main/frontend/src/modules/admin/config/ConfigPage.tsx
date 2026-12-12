import {
  Alert, Badge, Box, Button, Card, CardContent, Dialog, DialogActions, DialogContent, DialogTitle, List, ListItemButton, ListItemText, Paper, Tab, Table, TableBody, TableCell, TableHead,
  TableRow, Tabs, Typography, useMediaQuery,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { ErrorState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { toApiError } from '@/lib/http';
import { adminApi, useAdminMutation, type ConfigResponse } from '../api';
import { AdminPage } from '../components/AdminPage';
import { useToast } from '../components/toast';
import { buildPreviews } from '../lib/bands';
import {
  EMPTY_DRAFT, FALLBACK_ORDER_RULES, effectiveValues, formatSettingValue, groupSettings, labelFor, pendingChanges, resolveFields, toPutValues, validateOrder, valuesEqual,
  type ConfigSetting, type DraftState, type Raw,
} from '../lib/settings';
import { ChangeHistory } from './ChangeHistory';
import { SettingField } from './SettingField';
import { BandPreview, ColourKey } from './ThresholdPreview';

/** Preview id for the sub-groups of the thresholds section. */
const PREVIEW_BY_SUBGROUP: Record<string, string> = {
  'Voltage (per unit)': 'voltage',
  'Loading (% of rating)': 'loading',
  'Frequency (Hz)': 'frequency',
  'Power factor': 'pf',
  'Transformer temperature (°C)': 'temperature',
  'Feeder losses (% of input energy)': 'loss',
  'Asset health score': 'health',
};

const HISTORY = 'history';

/** `/admin/config` — platform settings by category: typed inputs, validation, defaults, dirty/save, change history. */
export default function ConfigPage() {
  return (
    <AdminPage title="Configuration" subtitle="Operating thresholds and platform parameters. Changes are validated by the server, audited and take effect immediately.">
      <ConfigBody />
    </AdminPage>
  );
}

function ConfigBody() {
  const theme = useTheme();
  const narrow = useMediaQuery(theme.breakpoints.down('md'));
  const toast = useToast();
  const qc = useQueryClient();
  const cfg = useApiQuery<ConfigResponse>('/admin/config', undefined, { staleTime: 0, refetchOnMount: 'always' });

  const [draft, setDraft] = useState<DraftState>(EMPTY_DRAFT);
  const [section, setSection] = useState<string>('thresholds');
  const [reviewing, setReviewing] = useState(false);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  /** bumped on discard / successful save so field-local UI state (e.g. the secret editor) resets with the draft */
  const [draftVersion, setDraftVersion] = useState(0);

  const items: ConfigSetting[] = cfg.data?.items ?? [];
  const rules = cfg.data?.order_rules?.length ? cfg.data.order_rules : FALLBACK_ORDER_RULES;
  const sections = useMemo(() => groupSettings(items), [items]);
  const fields = useMemo(() => resolveFields(items, draft), [items, draft]);
  const values = useMemo(() => effectiveValues(items, fields), [items, fields]);
  const orderErrors = useMemo(() => validateOrder(rules, values), [rules, values]);
  const changes = useMemo(() => pendingChanges(items, draft, fields), [items, draft, fields]);
  const previews = useMemo(() => buildPreviews(values), [values]);
  const byKey = useMemo(() => new Map(items.map((s) => [s.key, s])), [items]);

  const fieldError = (k: string): string | null => fields.get(k)?.error ?? serverErrors[k] ?? (fields.get(k)?.dirty || orderTouched(k) ? orderErrors[k] : undefined) ?? null;
  // an ordering problem is only shown on settings the user touched or that take part in a touched rule
  const touchedKeys = useMemo(() => new Set(changes.map((c) => c.key)), [changes]);
  function orderTouched(k: string): boolean {
    const rule = rules.find((r) => r.keys.includes(k));
    return !!rule && rule.keys.some((x) => touchedKeys.has(x));
  }
  const blocking = items.some((s) => fields.get(s.key)?.error) || Object.keys(orderErrors).some((k) => orderTouched(k) || fields.get(k)?.dirty);

  const dirtyBySection = useMemo(() => {
    const m = new Map<string, number>();
    for (const sec of sections) m.set(sec.def.id, sec.settings.filter((s) => fields.get(s.key)?.dirty).length);
    return m;
  }, [sections, fields]);

  // leaving the page with unsaved edits
  useEffect(() => {
    if (changes.length === 0) return;
    const h = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', h);
    return () => window.removeEventListener('beforeunload', h);
  }, [changes.length]);

  const setRaw = useCallback((s: ConfigSetting, raw: Raw) => {
    setServerErrors((e) => {
      if (!(s.key in e)) return e;
      const { [s.key]: _drop, ...rest } = e; // eslint-disable-line @typescript-eslint/no-unused-vars
      return rest;
    });
    setDraft((d) => ({ ...d, raw: { ...d.raw, [s.key]: raw } }));
  }, []);
  const setSecret = useCallback((s: ConfigSetting, v: string | null | undefined) => {
    setDraft((d) => {
      const secrets = { ...d.secrets };
      if (v === undefined) delete secrets[s.key];
      else secrets[s.key] = v;
      return { ...d, secrets };
    });
  }, []);
  const reset = useCallback((s: ConfigSetting) => {
    if (s.is_secret) return setSecret(s, null);
    setDraft((d) => ({ ...d, raw: { ...d.raw, [s.key]: typeof s.default === 'boolean' ? s.default : s.default === null || s.default === undefined ? '' : String(s.default) } }));
  }, [setSecret]);

  const discard = () => {
    setDraftVersion((v) => v + 1);
    setDraft(EMPTY_DRAFT);
    setServerErrors({});
    setSaveError(null);
  };

  const save = useAdminMutation((values: Record<string, unknown>) => adminApi.saveSettings(values), ['/admin/config', '/settings', '/admin/audit']);

  const commit = async () => {
    setSaveError(null);
    try {
      await save.mutateAsync(toPutValues(changes, draft, fields));
      await qc.invalidateQueries({ queryKey: ['settings'] }); // shell colour thresholds (['settings','thresholds'])
      toast.success(`${changes.length} setting${changes.length === 1 ? '' : 's'} saved — in effect now`);
      setDraft(EMPTY_DRAFT);
      setDraftVersion((v) => v + 1);
      setServerErrors({});
      setReviewing(false);
    } catch (e) {
      const err = toApiError(e);
      const det = err.details as { key?: string; keys?: string[] } | null | undefined;
      const next: Record<string, string> = {};
      if (det?.key) next[det.key] = err.message;
      if (det?.keys) for (const k of det.keys) next[k] = err.message;
      setServerErrors(next);
      setSaveError(err.message);
      // keep the dialog open only when there is nothing to point at in the form
      if (Object.keys(next).length) {
        setReviewing(false);
        const firstKey = Object.keys(next)[0]!;
        const target = byKey.get(firstKey);
        if (target) setSection(sections.find((s) => s.settings.some((x) => x.key === firstKey))?.def.id ?? section);
      }
    }
  };

  if (cfg.isLoading) return <LoadingState message="Loading settings…" />;
  if (cfg.isError && !cfg.data) return <ErrorState error={cfg.error} onRetry={() => cfg.refetch()} />;

  const current = sections.find((s) => s.def.id === section);

  const nav = narrow ? (
    <Tabs value={section} onChange={(_, v) => setSection(v)} variant="scrollable" scrollButtons="auto" aria-label="Settings sections">
      {sections.map((s) => (
        <Tab
          key={s.def.id} value={s.def.id}
          label={<Badge color="warning" variant="dot" invisible={!dirtyBySection.get(s.def.id)} sx={{ '& .MuiBadge-badge': { right: -8 } }}>{s.def.title}</Badge>}
        />
      ))}
      <Tab value={HISTORY} label="Change history" />
    </Tabs>
  ) : (
    <Paper variant="outlined" sx={{ width: 250, flexShrink: 0, alignSelf: 'flex-start', position: 'sticky', top: 72 }}>
      <List dense disablePadding aria-label="Settings sections">
        {sections.map((s) => (
          <ListItemButton key={s.def.id} selected={section === s.def.id} onClick={() => setSection(s.def.id)}>
            <ListItemText primary={s.def.title} secondary={`${s.settings.length} settings`} />
            {!!dirtyBySection.get(s.def.id) && <Badge color="warning" badgeContent={dirtyBySection.get(s.def.id)} />}
          </ListItemButton>
        ))}
        <ListItemButton selected={section === HISTORY} onClick={() => setSection(HISTORY)} sx={{ borderTop: 1, borderColor: 'divider' }}>
          <ListItemText primary="Change history" secondary="From the audit log" />
        </ListItemButton>
      </List>
    </Paper>
  );

  return (
    <Box sx={{ display: 'flex', flexDirection: narrow ? 'column' : 'row', gap: 2, alignItems: narrow ? 'stretch' : 'flex-start', pb: changes.length ? 9 : 0 }}>
      {nav}
      <Box sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 2 }}>
        {saveError && !reviewing && (
          <Alert severity="error" onClose={() => setSaveError(null)}>
            {saveError}
          </Alert>
        )}

        {section === HISTORY ? (
          <Card>
            <CardContent>
              <Typography variant="h6" gutterBottom>
                Change history
              </Typography>
              <ChangeHistory />
            </CardContent>
          </Card>
        ) : current ? (
          <Card>
            <CardContent>
              <Typography variant="h6">{current.def.title}</Typography>
              <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
                {current.def.description}
              </Typography>
              {current.def.id === 'thresholds' && (
                <Box sx={{ mb: 2 }}>
                  <ColourKey />
                </Box>
              )}
              {current.def.id === 'ai' && values['ai.provider'] === 'none' && (
                <Alert severity="info" sx={{ mb: 1.5 }}>
                  Provider is <strong>none</strong>: the platform runs in deterministic mode (rule-based intent routing, template Text-to-SQL, rule-based agents). The fields below are kept for when a provider is enabled.
                </Alert>
              )}
              {current.def.id === 'integration' && (
                <Alert severity="warning" sx={{ mb: 1.5 }}>
                  Connection changes apply to new connections; the Integration Hub may need a reconnect to pick them up.
                </Alert>
              )}

              {current.subgroups.map((g) => {
                const preview = previews.find((p) => p.id === PREVIEW_BY_SUBGROUP[g.title]);
                const previewInvalid = preview ? preview.edges.some((e) => orderErrors[e.key]) : false;
                return (
                  <Box key={g.title || 'main'} sx={{ mb: 3, '&:last-child': { mb: 0 } }}>
                    {g.title && (
                      <Typography variant="overline" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
                        {g.title}
                      </Typography>
                    )}
                    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', xl: preview ? 'minmax(0, 1.5fr) minmax(300px, 1fr)' : '1fr' }, gap: { xs: 1, xl: 4 }, alignItems: 'start' }}>
                      <Box sx={{ minWidth: 0 }}>
                        {g.settings.map((s) => {
                          const f = fields.get(s.key);
                          const eff = values[s.key];
                          const atDefault = s.is_secret
                            ? s.is_default && !f?.dirty
                            : f?.dirty && f.error ? false : valuesEqual(eff, s.default);
                          return (
                            <SettingField
                              key={`${s.key}:${draftVersion}`}
                              setting={s}
                              raw={draft.raw[s.key]}
                              secret={draft.secrets[s.key]}
                              error={fieldError(s.key)}
                              dirty={!!f?.dirty}
                              atDefault={!!atDefault}
                              disabled={save.isPending}
                              onChange={(raw) => setRaw(s, raw)}
                              onSecret={(v) => setSecret(s, v)}
                              onReset={() => reset(s)}
                            />
                          );
                        })}
                      </Box>
                      {preview && (
                        <Box sx={{ position: { xl: 'sticky' }, top: { xl: 72 }, pt: { xs: 1, xl: 1.5 }, pb: 1, borderTop: { xs: 1, xl: 0 }, borderColor: 'divider' }}>
                          <BandPreview def={preview} invalid={previewInvalid} />
                        </Box>
                      )}
                    </Box>
                  </Box>
                );
              })}
            </CardContent>
          </Card>
        ) : (
          <Alert severity="info">No settings are available.</Alert>
        )}
      </Box>

      {changes.length > 0 && (
        <Paper
          elevation={8} role="region" aria-label="Unsaved changes"
          sx={{
            position: 'fixed', left: { xs: 8, md: 'auto' }, right: { xs: 8, md: 24 }, bottom: 16, zIndex: (t) => t.zIndex.appBar + 1, px: 2, py: 1.25,
            display: 'flex', alignItems: 'center', gap: 1.5, flexWrap: 'wrap', border: 1, borderColor: 'warning.main', maxWidth: { md: 560 },
          }}
        >
          <Typography variant="body2" sx={{ flex: 1, minWidth: 140 }}>
            <strong>{changes.length}</strong> unsaved change{changes.length === 1 ? '' : 's'}
            {blocking && <Box component="span" sx={{ color: 'error.main' }}> — fix the highlighted fields</Box>}
          </Typography>
          <Button onClick={discard} disabled={save.isPending}>
            Discard
          </Button>
          <Button variant="contained" onClick={() => { setSaveError(null); setReviewing(true); }} disabled={blocking || save.isPending}>
            Review & save
          </Button>
        </Paper>
      )}

      <Dialog open={reviewing} onClose={() => !save.isPending && setReviewing(false)} fullWidth maxWidth="sm" aria-labelledby="review-title">
        <DialogTitle id="review-title">
          Save {changes.length} change{changes.length === 1 ? '' : 's'}?
        </DialogTitle>
        <DialogContent dividers>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
            The server validates every value and ordering rule, applies the whole set atomically and records it in the audit log. Operating thresholds affect map and diagram colours immediately.
          </Typography>
          <Box sx={{ overflowX: 'auto' }}>
            <Table size="small" aria-label="Pending changes">
              <TableHead>
                <TableRow>
                  <TableCell>Setting</TableCell>
                  <TableCell>From</TableCell>
                  <TableCell>To</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {changes.map((c) => (
                  <TableRow key={c.key}>
                    <TableCell>
                      {labelFor(c.key)}
                      <Typography variant="caption" className="mono" color="text.secondary" sx={{ display: 'block' }}>
                        {c.key}
                      </Typography>
                    </TableCell>
                    <TableCell className="mono" sx={{ color: 'text.secondary' }}>{formatSettingValue(c.before)}</TableCell>
                    <TableCell className="mono" sx={{ fontWeight: 600 }}>{formatSettingValue(c.after)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Box>
          {saveError && (
            <Alert severity="error" sx={{ mt: 2 }}>
              {saveError}
            </Alert>
          )}
        </DialogContent>
        <DialogActions sx={{ px: 3, py: 2 }}>
          <Button onClick={() => setReviewing(false)} disabled={save.isPending}>
            Back
          </Button>
          <Button variant="contained" onClick={commit} disabled={save.isPending}>
            {save.isPending ? 'Saving…' : 'Save changes'}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
