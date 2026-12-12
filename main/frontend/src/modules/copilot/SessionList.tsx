import { Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, List, ListItemButton, ListItemText, Stack, TextField, Tooltip, Typography } from '@mui/material';
import AddCommentIcon from '@mui/icons-material/AddComment';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import EditOutlinedIcon from '@mui/icons-material/EditOutlined';
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { useApiQuery } from '@/hooks/useApi';
import { api } from '@/lib/http';
import type { SessionLite } from './types';

interface Props {
  activeId: string | null;
  onSelect: (id: string | null) => void;
}

export function SessionList({ activeId, onSelect }: Props) {
  const qc = useQueryClient();
  const q = useApiQuery<{ items: SessionLite[] }>('/copilot/sessions', undefined, { refetchOnWindowFocus: false });
  const [rename, setRename] = useState<SessionLite | null>(null);
  const [title, setTitle] = useState('');
  const [del, setDel] = useState<SessionLite | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ['/copilot/sessions'] });
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%', minHeight: 0 }}>
      <Button variant="contained" startIcon={<AddCommentIcon />} onClick={() => onSelect(null)} sx={{ m: 1 }}>
        New conversation
      </Button>
      <List dense sx={{ overflowY: 'auto', flex: 1 }} aria-label="Conversations">
        {q.data?.items.map((s) => (
          <ListItemButton key={s.id} selected={s.id === activeId} onClick={() => onSelect(s.id)} sx={{ pr: 1 }}>
            <ListItemText primary={s.title} secondary={`${s.messages} messages`} primaryTypographyProps={{ noWrap: true }} />
            <Stack direction="row" onClick={(e) => e.stopPropagation()}>
              <Tooltip title="Rename">
                <IconButton size="small" aria-label={`Rename ${s.title}`} onClick={() => { setRename(s); setTitle(s.title); }}>
                  <EditOutlinedIcon fontSize="small" />
                </IconButton>
              </Tooltip>
              <Tooltip title="Delete (also removes documents attached to it)">
                <IconButton size="small" aria-label={`Delete ${s.title}`} onClick={() => setDel(s)}>
                  <DeleteOutlineIcon fontSize="small" />
                </IconButton>
              </Tooltip>
            </Stack>
          </ListItemButton>
        ))}
        {q.data && !q.data.items.length && (
          <Typography variant="body2" color="text.secondary" sx={{ p: 2 }}>
            No conversations yet.
          </Typography>
        )}
      </List>
      <Dialog open={!!rename} onClose={() => setRename(null)} fullWidth maxWidth="xs">
        <DialogTitle>Rename conversation</DialogTitle>
        <DialogContent>
          <TextField autoFocus fullWidth margin="dense" label="Title" value={title} onChange={(e) => setTitle(e.target.value)} inputProps={{ maxLength: 200 }} />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setRename(null)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={!title.trim()}
            onClick={async () => {
              await api.patch(`/copilot/sessions/${rename!.id}`, { title: title.trim() });
              setRename(null);
              refresh();
            }}
          >
            Save
          </Button>
        </DialogActions>
      </Dialog>
      <ConfirmDialog
        open={!!del}
        title="Delete this conversation?"
        message="The messages, generated reports and any documents attached to this conversation are deleted. This cannot be undone."
        confirmLabel="Delete"
        danger
        onConfirm={async () => {
          await api.delete(`/copilot/sessions/${del!.id}`);
          if (del!.id === activeId) onSelect(null);
          refresh();
        }}
        onClose={() => setDel(null)}
      />
    </Box>
  );
}
