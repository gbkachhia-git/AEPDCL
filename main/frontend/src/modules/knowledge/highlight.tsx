import { Box, Typography } from '@mui/material';
import type { ReactNode } from 'react';

const STOP = new Set('a an and are as at be by for from how i in is it of on or that the this to was what when where which who why with you your can do does should shall about into than then not no'.split(' '));

/** Query terms worth highlighting (lower-case, ≥3 chars, no stop-words). */
export function queryTerms(q: string): string[] {
  return [...new Set((q.toLowerCase().match(/[a-z0-9]+/g) ?? []).filter((t) => t.length >= 3 && !STOP.has(t)))];
}

/** Wrap occurrences of the terms (and simple word-stem variants) in <mark>. */
export function highlight(text: string, terms: string[]): ReactNode {
  if (!terms.length) return text;
  const stems = terms.map((t) => t.replace(/(ing|ed|es|s)$/, '')).filter((t) => t.length >= 3);
  const re = new RegExp(`(${stems.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi');
  const parts = text.split(re);
  return parts.map((p, i) => (i % 2 === 1 ? <mark key={i}>{p}</mark> : <span key={i}>{p}</span>));
}

/** Tiny markdown-ish renderer (headings, bullets, numbered items, bold) for the document viewer. */
export function MarkdownView({ text, terms = [] }: { text: string; terms?: string[] }) {
  const blocks: ReactNode[] = [];
  const lines = text.split('\n');
  let para: string[] = [];
  const flush = (k: number) => {
    if (para.length) {
      blocks.push(
        <Typography key={`p${k}`} variant="body2" sx={{ mb: 1.25, lineHeight: 1.65 }}>
          {highlight(para.join(' '), terms)}
        </Typography>,
      );
      para = [];
    }
  };
  lines.forEach((raw, i) => {
    const line = raw.replace(/\*\*(.+?)\*\*/g, '$1');
    const h = /^(#{1,4})\s+(.*)$/.exec(line);
    const li = /^\s*(?:[-*]|\d+\.)\s+(.*)$/.exec(line);
    if (h) {
      flush(i);
      const lvl = h[1].length;
      blocks.push(
        <Typography key={`h${i}`} variant={lvl === 1 ? 'h6' : lvl === 2 ? 'subtitle1' : 'subtitle2'} component="h3" sx={{ mt: lvl === 1 ? 0 : 2, mb: 0.75, fontWeight: 600 }}>
          {highlight(h[2], terms)}
        </Typography>,
      );
    } else if (li) {
      flush(i);
      blocks.push(
        <Box key={`l${i}`} sx={{ display: 'flex', gap: 1, pl: 1, mb: 0.5 }}>
          <Typography variant="body2" color="text.secondary">•</Typography>
          <Typography variant="body2" sx={{ lineHeight: 1.6 }}>{highlight(li[1], terms)}</Typography>
        </Box>,
      );
    } else if (line.startsWith('>')) {
      flush(i);
      blocks.push(
        <Box key={`q${i}`} sx={{ borderLeft: 3, borderColor: 'warning.main', pl: 1.5, py: 0.25, mb: 1.5, bgcolor: 'action.hover' }}>
          <Typography variant="caption">{line.replace(/^>\s?/, '')}</Typography>
        </Box>,
      );
    } else if (!line.trim()) {
      flush(i);
    } else {
      para.push(line.trim());
    }
  });
  flush(lines.length);
  return <Box>{blocks}</Box>;
}
