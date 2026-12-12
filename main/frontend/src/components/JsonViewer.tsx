import { Box, IconButton, Tooltip } from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useState } from 'react';
import { fontMono } from '@/theme/theme';

interface Props {
  data: unknown;
  /** Levels expanded initially (default 1). */
  defaultExpandDepth?: number;
  maxHeight?: number | string;
}

const isObj = (v: unknown): v is Record<string, unknown> | unknown[] => typeof v === 'object' && v !== null;

function Scalar({ value }: { value: unknown }) {
  if (value === null) return <Box component="span" sx={{ color: 'text.disabled' }}>null</Box>;
  if (typeof value === 'string') return <Box component="span" sx={{ color: 'success.main', wordBreak: 'break-word' }}>"{value}"</Box>;
  if (typeof value === 'number') return <Box component="span" sx={{ color: 'info.main' }}>{String(value)}</Box>;
  if (typeof value === 'boolean') return <Box component="span" sx={{ color: 'warning.main' }}>{String(value)}</Box>;
  return <Box component="span">{String(value)}</Box>;
}

function Node({ name, value, depth, expandDepth, last }: { name?: string; value: unknown; depth: number; expandDepth: number; last: boolean }) {
  const [open, setOpen] = useState(depth < expandDepth);
  const comma = last ? '' : ',';
  const label = name !== undefined ? (
    <Box component="span" sx={{ color: 'text.secondary' }}>
      {name}:{' '}
    </Box>
  ) : null;

  if (!isObj(value)) {
    return (
      <Box sx={{ pl: 2 }}>
        {label}
        <Scalar value={value} />
        {comma}
      </Box>
    );
  }
  const isArr = Array.isArray(value);
  const entries: [string, unknown][] = isArr ? (value as unknown[]).map((v, i) => [String(i), v]) : Object.entries(value);
  const [oB, cB] = isArr ? ['[', ']'] : ['{', '}'];
  if (entries.length === 0) {
    return (
      <Box sx={{ pl: 2 }}>
        {label}
        {oB}
        {cB}
        {comma}
      </Box>
    );
  }
  return (
    <Box sx={{ pl: 2 }}>
      <Box
        component="span"
        role="button"
        tabIndex={0}
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), setOpen((o) => !o))}
        sx={{ cursor: 'pointer', display: 'inline-flex', alignItems: 'center', ml: -2 }}
      >
        {open ? <ExpandMoreIcon sx={{ fontSize: 16 }} /> : <ChevronRightIcon sx={{ fontSize: 16 }} />}
        {label}
        {oB}
        {!open && (
          <Box component="span" sx={{ color: 'text.disabled', mx: 0.5 }}>
            {entries.length} {isArr ? 'items' : 'keys'}
          </Box>
        )}
        {!open && cB}
      </Box>
      {open && (
        <>
          {entries.map(([k, v], i) => (
            <Node key={k} name={isArr ? undefined : k} value={v} depth={depth + 1} expandDepth={expandDepth} last={i === entries.length - 1} />
          ))}
          <Box>{cB}{comma}</Box>
        </>
      )}
      {!open && comma}
    </Box>
  );
}

/** Collapsible, copyable JSON tree for payloads, evidence and audit before/after views. */
export function JsonViewer({ data, defaultExpandDepth = 1, maxHeight = 420 }: Props) {
  const copy = () => navigator.clipboard?.writeText(JSON.stringify(data, null, 2)).catch(() => undefined);
  return (
    <Box sx={{ position: 'relative', border: 1, borderColor: 'divider', borderRadius: 1, bgcolor: 'background.default', p: 1, pr: 5, fontFamily: fontMono, fontSize: '0.78rem', maxHeight, overflow: 'auto' }}>
      {typeof navigator !== 'undefined' && navigator.clipboard && (
        <Tooltip title="Copy JSON">
          <IconButton size="small" onClick={copy} aria-label="Copy JSON" sx={{ position: 'absolute', top: 4, right: 4 }}>
            <ContentCopyIcon sx={{ fontSize: 16 }} />
          </IconButton>
        </Tooltip>
      )}
      <Node value={data} depth={0} expandDepth={defaultExpandDepth} last />
    </Box>
  );
}
