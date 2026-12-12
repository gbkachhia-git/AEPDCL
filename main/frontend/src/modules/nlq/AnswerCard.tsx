import { Alert, AlertTitle, Box, Button, Card, CardContent, Chip, CircularProgress, Collapse, IconButton, Stack, TextField, Tooltip, Typography } from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import DownloadIcon from '@mui/icons-material/Download';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import SubdirectoryArrowRightIcon from '@mui/icons-material/SubdirectoryArrowRight';
import TimerOutlinedIcon from '@mui/icons-material/TimerOutlined';
import { useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { errorMessage } from '@/lib/http';
import { useApi } from '@/hooks/useApi';
import { ResultView } from './ResultView';
import { downloadBlob, formatAsOf, formatMs } from './format';
import type { ChartType, NlqAnswer } from './types';

const STATUS_CHIP: Record<NlqAnswer['status'], { label: string; color: 'success' | 'default' | 'warning' | 'error' | 'info' }> = {
  ok: { label: 'OK', color: 'success' },
  empty: { label: 'No rows', color: 'default' },
  clarify: { label: 'Needs clarification', color: 'warning' },
  blocked: { label: 'Blocked', color: 'error' },
  error: { label: 'Error', color: 'error' },
};

interface Props {
  answer: NlqAnswer;
  onAsk: (q: string) => void;
  onChartType?: (t: ChartType) => void;
  disabled?: boolean;
}

export function AnswerCard({ answer, onAsk, onChartType, disabled }: Props) {
  const api = useApi();
  const [showSql, setShowSql] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(answer.sql ?? '');
  const [custom, setCustom] = useState<NlqAnswer | null>(null);
  const [running, setRunning] = useState(false);
  const [copied, setCopied] = useState(false);
  const [exportErr, setExportErr] = useState<string | null>(null);
  const st = STATUS_CHIP[answer.status] ?? STATUS_CHIP.error;
  const hasData = answer.columns.length > 0 && (answer.status === 'ok' || answer.status === 'empty');
  const prov = answer.provenance;

  const copySql = async () => {
    try {
      await navigator.clipboard.writeText(answer.sql ?? '');
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard unavailable */
    }
  };
  const runDraft = async () => {
    setRunning(true);
    try {
      const r = await api.post<NlqAnswer>('/nlq/sql', { sql: draft });
      setCustom(r);
    } catch (e) {
      setCustom({ ...(answer as NlqAnswer), status: 'error', rows: [], columns: [], error: { code: 'request_failed', message: errorMessage(e) }, explanation: errorMessage(e) } as NlqAnswer);
    } finally {
      setRunning(false);
    }
  };
  const exportAs = async (format: 'csv' | 'xlsx') => {
    setExportErr(null);
    try {
      const res = await api.client.get(`/nlq/messages/${answer.message_id}/export`, { params: { format }, responseType: 'blob' });
      downloadBlob(res.data as Blob, `nlq_result_${answer.message_id}.${format}`);
    } catch (e) {
      setExportErr(errorMessage(e));
    }
  };

  return (
    <Card variant="outlined" sx={{ width: '100%' }} data-testid="answer-card">
      <CardContent>
        <Stack spacing={1.5}>
          {answer.refined_from && (
            <Alert icon={<SubdirectoryArrowRightIcon fontSize="inherit" />} severity="info" variant="outlined" sx={{ py: 0 }} data-testid="refine-banner">
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                <Typography variant="body2">
                  Refining previous query: <b>{answer.refined_from}</b>
                </Typography>
                {answer.changes.map((c) => (
                  <Chip key={c} size="small" label={c} variant="outlined" />
                ))}
              </Stack>
            </Alert>
          )}

          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
            <Typography variant="subtitle1" sx={{ fontWeight: 600, flexGrow: 1, minWidth: 220 }}>
              {answer.interpretation ?? (answer.status === 'clarify' ? 'I need a bit more detail' : 'Answer')}
            </Typography>
            <Chip size="small" color={st.color} label={st.label} />
            {hasData && <Chip size="small" variant="outlined" label={`${answer.row_count} row${answer.row_count === 1 ? '' : 's'}${answer.truncated ? '+' : ''}`} />}
            {answer.exec_ms !== null && <Chip size="small" variant="outlined" icon={<TimerOutlinedIcon />} label={formatMs(answer.exec_ms)} />}
            <Chip size="small" variant="outlined" color={answer.mode.startsWith('llm') ? 'secondary' : 'default'} label={answer.mode_label} />
            {prov && <DataClassBadge dataClass={prov.data_class} origin={prov.origin} compact />}
            {answer.scope_applied && <Chip size="small" color="info" variant="outlined" label="Org scope applied" />}
          </Stack>

          {(answer.status === 'error' || answer.status === 'blocked') && answer.error && (
            <Alert severity="error">
              <AlertTitle>{answer.status === 'blocked' ? 'Query blocked by the safety validator' : 'Query failed'}</AlertTitle>
              {answer.error.message}
              {answer.error.hint ? ` — ${answer.error.hint}` : ''}
            </Alert>
          )}

          {answer.status === 'clarify' && (
            <Stack spacing={1}>
              <Typography variant="body2">{answer.explanation}</Typography>
              <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
                {answer.suggestions.map((s) => (
                  <Chip key={s} label={s} onClick={() => onAsk(s)} disabled={disabled} clickable color="primary" variant="outlined" />
                ))}
              </Stack>
            </Stack>
          )}

          {answer.status !== 'clarify' && answer.explanation && <Typography variant="body2">{answer.explanation}</Typography>}
          {answer.notes.length > 0 && (
            <Box component="ul" sx={{ m: 0, pl: 2.5, color: 'text.secondary' }}>
              {answer.notes.map((n) => (
                <li key={n}>
                  <Typography variant="caption">{n}</Typography>
                </li>
              ))}
            </Box>
          )}

          {hasData && <ResultView title={answer.interpretation} columns={answer.columns} rows={answer.rows} chart={answer.chart} onChartType={onChartType} />}

          {prov && hasData && (
            <Typography variant="caption" color="text.secondary">
              Source: {prov.sources.join(', ')} · data as of {formatAsOf(prov.as_of, prov.time_zone)} · {prov.data_class}
              {prov.origin === 'simulator' ? ' (simulator-generated)' : ''}
            </Typography>
          )}

          {(answer.sql || hasData) && (
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              {answer.sql && (
                <Button size="small" startIcon={<ExpandMoreIcon sx={{ transform: showSql ? 'rotate(180deg)' : 'none', transition: '0.2s' }} />} onClick={() => setShowSql((v) => !v)} aria-expanded={showSql}>
                  {showSql ? 'Hide SQL' : 'Show generated SQL'}
                </Button>
              )}
              <Box sx={{ flexGrow: 1 }} />
              {hasData && answer.message_id && (
                <>
                  <Button size="small" startIcon={<DownloadIcon />} onClick={() => exportAs('csv')}>CSV</Button>
                  <Button size="small" startIcon={<DownloadIcon />} onClick={() => exportAs('xlsx')}>Excel</Button>
                </>
              )}
            </Stack>
          )}
          {exportErr && <Alert severity="error">{exportErr}</Alert>}

          <Collapse in={showSql} unmountOnExit>
            <Stack spacing={1}>
              {!editing ? (
                <Box sx={{ position: 'relative' }}>
                  <Box component="pre" className="mono" sx={{ m: 0, p: 1.5, borderRadius: 1, bgcolor: 'action.hover', overflow: 'auto', maxHeight: 320, fontSize: 12.5 }} data-testid="sql-text">
                    {answer.sql}
                  </Box>
                  <Tooltip title={copied ? 'Copied' : 'Copy SQL'}>
                    <IconButton size="small" onClick={copySql} sx={{ position: 'absolute', top: 4, right: 4 }} aria-label="Copy SQL">
                      <ContentCopyIcon fontSize="small" />
                    </IconButton>
                  </Tooltip>
                </Box>
              ) : (
                <TextField multiline minRows={6} maxRows={18} fullWidth value={draft} onChange={(e) => setDraft(e.target.value)} slotProps={{ input: { className: 'mono', sx: { fontSize: 12.5 } }, htmlInput: { 'aria-label': 'Edit SQL' } }} />
              )}
              <Stack direction="row" spacing={1} alignItems="center">
                <Button size="small" variant={editing ? 'contained' : 'outlined'} onClick={() => { setEditing((v) => !v); setDraft(answer.sql ?? ''); setCustom(null); }}>
                  {editing ? 'Cancel editing' : 'Edit & run'}
                </Button>
                {editing && (
                  <Button size="small" variant="contained" startIcon={running ? <CircularProgress size={14} /> : <PlayArrowIcon />} disabled={running || !draft.trim()} onClick={runDraft}>
                    Run (read-only)
                  </Button>
                )}
                <Typography variant="caption" color="text.secondary">
                  Only a single SELECT is allowed; it runs read-only, row-limited{answer.scope_applied ? ' and restricted to your organisational scope' : ''}.
                </Typography>
              </Stack>
              {custom && (
                <Box>
                  {custom.error ? (
                    <Alert severity="error">{custom.error.message}{custom.error.hint ? ` — ${custom.error.hint}` : ''}</Alert>
                  ) : (
                    <>
                      <Typography variant="caption" color="text.secondary">
                        Edited query: {custom.row_count} rows in {formatMs(custom.exec_ms)}
                      </Typography>
                      <ResultView columns={custom.columns} rows={custom.rows} chart={custom.chart} height={260} />
                    </>
                  )}
                </Box>
              )}
            </Stack>
          </Collapse>

          {answer.suggestions.length > 0 && answer.status !== 'clarify' && (
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
              <Typography variant="caption" color="text.secondary">Follow up:</Typography>
              {answer.suggestions.map((s) => (
                <Chip key={s} size="small" label={s} onClick={() => onAsk(s)} disabled={disabled} clickable variant="outlined" />
              ))}
            </Stack>
          )}
        </Stack>
      </CardContent>
    </Card>
  );
}
