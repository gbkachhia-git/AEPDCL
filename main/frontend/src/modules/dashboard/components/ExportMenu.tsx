import { Alert, Button, CircularProgress, Menu, MenuItem, ListItemIcon, ListItemText, Snackbar } from '@mui/material';
import FileDownloadIcon from '@mui/icons-material/FileDownload';
import PictureAsPdfIcon from '@mui/icons-material/PictureAsPdf';
import TableViewIcon from '@mui/icons-material/TableView';
import DescriptionIcon from '@mui/icons-material/Description';
import { useState } from 'react';
import { errorMessage } from '@/lib/http';
import { downloadSnapshot, useRangeParams } from '../api';
import type { ViewKey } from '../types';

/** Snapshot export of the dashboard as shown (same data as the screen): PDF / Excel / CSV. */
export function ExportMenu({ view }: { view: ViewKey }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const params = useRangeParams();
  const run = async (fmt: 'pdf' | 'xlsx' | 'csv') => {
    setAnchor(null);
    setBusy(fmt);
    try {
      await downloadSnapshot(fmt, params, view);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <>
      <Button variant="outlined" size="small" startIcon={busy ? <CircularProgress size={14} /> : <FileDownloadIcon />} onClick={(e) => setAnchor(e.currentTarget)} disabled={!!busy}>
        Export snapshot
      </Button>
      <Menu anchorEl={anchor} open={!!anchor} onClose={() => setAnchor(null)}>
        <MenuItem onClick={() => run('pdf')}><ListItemIcon><PictureAsPdfIcon fontSize="small" /></ListItemIcon><ListItemText>PDF report</ListItemText></MenuItem>
        <MenuItem onClick={() => run('xlsx')}><ListItemIcon><TableViewIcon fontSize="small" /></ListItemIcon><ListItemText>Excel workbook</ListItemText></MenuItem>
        <MenuItem onClick={() => run('csv')}><ListItemIcon><DescriptionIcon fontSize="small" /></ListItemIcon><ListItemText>CSV</ListItemText></MenuItem>
      </Menu>
      <Snackbar open={!!error} autoHideDuration={6000} onClose={() => setError(null)}>
        <Alert severity="error" onClose={() => setError(null)}>Export failed: {error}</Alert>
      </Snackbar>
    </>
  );
}
