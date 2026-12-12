import { Box, Chip, List, ListItemButton, ListItemText, Popover, Stack, Typography } from '@mui/material';
import { useState } from 'react';
import { assetTypeLabel } from '@/components/AssetLink';
import type { AttentionItem, Cls } from './api';
import { useAttention } from './hooks';
import { CLASS_LABEL, FALLBACK_COLORS } from './mapStyle';

const ORDER: Cls[] = ['de_energised', 'critical', 'high', 'warning', 'no_comms'];
const SHORT: Record<string, string> = { de_energised: 'De-energised', critical: 'Critical', high: 'High', warning: 'Warning', no_comms: 'No comms' };

interface Props {
  palette: Record<string, string>;
  onPick: (item: AttentionItem) => void;
}

/** Live counts of assets needing attention (server-classified); click a chip to list them and jump to the asset. */
export function AttentionChips({ palette, onPick }: Props) {
  const q = useAttention();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [cls, setCls] = useState<Cls | null>(null);
  const counts = q.data?.counts ?? {};
  const color = (c: string) => palette[c] ?? FALLBACK_COLORS[c];
  const shown = ORDER.filter((c) => (counts[c] ?? 0) > 0);
  const items = (q.data?.items ?? []).filter((i) => i.cls === cls);

  return (
    <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap data-testid="attention-chips">
      {q.data && shown.length === 0 && (
        <Chip size="small" label="All monitored assets normal" sx={{ bgcolor: 'background.paper', border: 1, borderColor: color('normal') }} avatar={<Dot c={color('normal')} />} />
      )}
      {shown.map((c) => (
        <Chip
          key={c}
          size="small"
          clickable
          onClick={(e) => {
            setAnchor(e.currentTarget);
            setCls(c);
          }}
          avatar={<Dot c={color(c)} />}
          label={`${counts[c]} ${SHORT[c]}`}
          aria-label={`${counts[c]} assets ${CLASS_LABEL[c]}`}
          sx={{ bgcolor: 'background.paper', border: 1, borderColor: color(c), fontWeight: 600 }}
        />
      ))}
      <Popover
        open={!!anchor}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}
        slotProps={{ paper: { sx: { width: 360, maxHeight: 420 } } }}
      >
        <Box sx={{ px: 2, pt: 1.5 }}>
          <Typography variant="subtitle2" sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
            {cls && <Dot c={color(cls)} />}
            {cls ? CLASS_LABEL[cls] : ''} · {items.length}
            {q.data && q.data.total > q.data.items.length ? ' (top shown)' : ''}
          </Typography>
        </Box>
        <List dense>
          {items.map((i) => (
            <ListItemButton
              key={i.asset_id}
              onClick={() => {
                setAnchor(null);
                onPick(i);
              }}
            >
              <ListItemText
                primary={`${i.name}`}
                secondary={`${i.asset_id} · ${assetTypeLabel(i.asset_type)} · ${i.reason}`}
                primaryTypographyProps={{ noWrap: true, variant: 'body2' }}
                secondaryTypographyProps={{ noWrap: true, variant: 'caption' }}
              />
            </ListItemButton>
          ))}
          {items.length === 0 && (
            <Typography variant="body2" color="text.secondary" sx={{ px: 2, pb: 2 }}>
              Nothing in this class right now.
            </Typography>
          )}
        </List>
      </Popover>
    </Stack>
  );
}

function Dot({ c }: { c: string }) {
  return <Box component="span" sx={{ width: 10, height: 10, borderRadius: '50%', bgcolor: c, display: 'inline-block', ml: '6px !important', flexShrink: 0 }} />;
}
