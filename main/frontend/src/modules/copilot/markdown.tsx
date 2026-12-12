import { Box, Typography } from '@mui/material';
import type { ReactNode } from 'react';

/** Inline: **bold**, `code`. Everything else is plain text (never HTML — answers may quote untrusted document text). */
export function renderInline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const tok = m[0];
    out.push(
      tok.startsWith('**') ? (
        <strong key={i++}>{tok.slice(2, -2)}</strong>
      ) : (
        <Box component="code" key={i++} sx={{ fontFamily: 'JetBrains Mono, monospace', fontSize: '0.85em', px: 0.5, borderRadius: 0.5, bgcolor: 'action.hover' }}>
          {tok.slice(1, -1)}
        </Box>
      ),
    );
    last = m.index + tok.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

/** Small markdown subset: paragraphs, "- " bullets, "1. " lists, fenced code blocks, **bold**, `code`. */
export function MiniMarkdown({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  const lines = (text || '').split('\n');
  let para: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  let k = 0;
  const flushPara = () => {
    if (para.length) {
      blocks.push(
        <Typography key={k++} variant="body2" sx={{ lineHeight: 1.6, mb: 1, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          {renderInline(para.join(' '))}
        </Typography>,
      );
      para = [];
    }
  };
  const flushList = () => {
    if (list) {
      const items = list.items.map((it, i) => (
        <li key={i}>
          <Typography variant="body2" component="span" sx={{ lineHeight: 1.6 }}>
            {renderInline(it)}
          </Typography>
        </li>
      ));
      blocks.push(
        <Box key={k++} component={list.ordered ? 'ol' : 'ul'} sx={{ m: 0, mb: 1, pl: 3 }}>
          {items}
        </Box>,
      );
      list = null;
    }
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.trim().startsWith('```')) {
      flushPara();
      flushList();
      const code: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) code.push(lines[i++]);
      blocks.push(
        <Box key={k++} component="pre" sx={{ m: 0, mb: 1, p: 1, borderRadius: 1, bgcolor: 'action.hover', overflowX: 'auto', fontSize: 12, fontFamily: 'JetBrains Mono, monospace' }}>
          {code.join('\n')}
        </Box>,
      );
      continue;
    }
    const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
    const num = /^\s*\d+\.\s+(.*)$/.exec(line);
    if (bullet || num) {
      flushPara();
      const ordered = !!num;
      if (list && list.ordered !== ordered) flushList();
      list = list ?? { ordered, items: [] };
      list.items.push((bullet ?? num)![1]);
      continue;
    }
    if (!line.trim()) {
      flushPara();
      flushList();
      continue;
    }
    flushList();
    para.push(line.trim());
  }
  flushPara();
  flushList();
  return <Box>{blocks}</Box>;
}
