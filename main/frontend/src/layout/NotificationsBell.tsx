import { Badge, Box, Button, Divider, IconButton, List, ListItem, ListItemText, Popover, Tooltip, Typography } from '@mui/material';
import NotificationsNoneIcon from '@mui/icons-material/NotificationsNone';
import NotificationsActiveIcon from '@mui/icons-material/NotificationsActive';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { StatusChip } from '@/components/StatusChip';
import { AssetLink } from '@/components/AssetLink';
import { useLive } from '@/hooks/useLive';
import { isRegistered } from '@/modules/registry';
import { useNotifications } from '@/stores/notifications';

const ago = (iso: string): string => {
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (!Number.isFinite(s)) return '';
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
};

/** Bell fed by the live `alerts` channel (alert_new / alert_update / alert_cleared). Shows only what actually arrived. */
export function NotificationsBell() {
  const { items, ingest, markAllRead, clear } = useNotifications();
  useLive('alerts', ingest);
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const unread = items.filter((n) => !n.read).length;
  const hasAlertsPage = isRegistered('/alerts');

  return (
    <>
      <Tooltip title={unread ? `${unread} new alert${unread > 1 ? 's' : ''}` : 'Notifications'}>
        <IconButton onClick={(e) => setAnchor(e.currentTarget)} aria-label={`Notifications, ${unread} unread`}>
          <Badge badgeContent={unread} color="error" max={99}>
            {unread ? <NotificationsActiveIcon /> : <NotificationsNoneIcon />}
          </Badge>
        </IconButton>
      </Tooltip>
      <Popover
        open={Boolean(anchor)}
        anchorEl={anchor}
        onClose={() => {
          setAnchor(null);
          markAllRead();
        }}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
        transformOrigin={{ vertical: 'top', horizontal: 'right' }}
        slotProps={{ paper: { sx: { width: 380, maxWidth: '92vw' } } }}
      >
        <Box sx={{ p: 1.5, display: 'flex', alignItems: 'center' }}>
          <Typography variant="subtitle1" sx={{ flex: 1 }}>
            Alerts this session
          </Typography>
          {items.length > 0 && (
            <Button size="small" onClick={clear}>
              Clear
            </Button>
          )}
        </Box>
        <Divider />
        {items.length === 0 ? (
          <Typography variant="body2" color="text.secondary" sx={{ p: 2 }}>
            No alerts received since you signed in. New alerts appear here in real time.
          </Typography>
        ) : (
          <List dense disablePadding sx={{ maxHeight: 380, overflowY: 'auto' }}>
            {items.map((n) => (
              <ListItem key={n.id} divider alignItems="flex-start" sx={{ gap: 1, opacity: n.cleared ? 0.6 : 1 }}>
                <ListItemText
                  primary={
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                      <StatusChip severity={n.severity} />
                      <Typography variant="body2" sx={{ fontWeight: n.read ? 400 : 700, textDecoration: n.cleared ? 'line-through' : 'none' }} noWrap>
                        {n.title}
                      </Typography>
                    </Box>
                  }
                  secondary={
                    <Box component="span" sx={{ display: 'flex', gap: 1, alignItems: 'center', mt: 0.5 }}>
                      {n.assetId && <AssetLink asset={n.assetId} />}
                      <Typography component="span" variant="caption" color="text.secondary">
                        {ago(n.ts)}
                        {n.cleared ? ' · cleared' : ''}
                      </Typography>
                    </Box>
                  }
                />
              </ListItem>
            ))}
          </List>
        )}
        {hasAlertsPage && (
          <>
            <Divider />
            <Box sx={{ p: 1, textAlign: 'center' }}>
              <Button component={RouterLink} to="/alerts" size="small" onClick={() => setAnchor(null)}>
                Open alert management
              </Button>
            </Box>
          </>
        )}
      </Popover>
    </>
  );
}
