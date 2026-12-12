import { AppBar, Box, IconButton, Toolbar, Tooltip } from '@mui/material';
import MenuIcon from '@mui/icons-material/Menu';
import DarkModeOutlinedIcon from '@mui/icons-material/DarkModeOutlined';
import LightModeOutlinedIcon from '@mui/icons-material/LightModeOutlined';
import { useLocation } from 'react-router-dom';
import { StatusChip } from '@/components/StatusChip';
import { TimeRangePicker } from '@/components/TimeRangePicker';
import { useLiveStatus } from '@/hooks/useLive';
import { findModuleForPath, getModules } from '@/modules/registry';
import { useAuth } from '@/stores/auth';
import { useUi } from '@/stores/ui';
import { GlobalSearch } from './GlobalSearch';
import { NotificationsBell } from './NotificationsBell';
import { UserMenu } from './UserMenu';

const LIVE: Record<string, { level: 'normal' | 'warning' | 'nocomms'; label: string }> = {
  open: { level: 'normal', label: 'Live' },
  connecting: { level: 'warning', label: 'Connecting' },
  reconnecting: { level: 'warning', label: 'Reconnecting' },
  idle: { level: 'nocomms', label: 'Offline' },
  closed: { level: 'nocomms', label: 'Offline' },
};

export function TopBar({ onMenu }: { onMenu: () => void }) {
  const { pathname } = useLocation();
  const mode = useUi((s) => s.mode);
  const toggleMode = useUi((s) => s.toggleMode);
  const canSearch = useAuth((s) => s.can('assets:read'));
  const live = useLiveStatus();
  const active = findModuleForPath(pathname, getModules());
  const l = LIVE[live.status] ?? LIVE.idle;

  return (
    <AppBar position="sticky" color="inherit" elevation={0} sx={{ borderBottom: 1, borderColor: 'divider', bgcolor: 'background.paper' }}>
      <Toolbar variant="dense" sx={{ minHeight: 56, gap: { xs: 0.5, sm: 1.5 } }}>
        <IconButton onClick={onMenu} aria-label="Open navigation" sx={{ display: { md: 'none' } }}>
          <MenuIcon />
        </IconButton>
        {canSearch && (
          <Box sx={{ flex: { xs: 1, md: '0 1 auto' }, minWidth: 0 }}>
            <GlobalSearch />
          </Box>
        )}
        <Box sx={{ flex: 1, display: { xs: 'none', md: 'block' } }} />
        {active?.timeRange && (
          <Box sx={{ display: { xs: 'none', sm: 'block' } }}>
            <TimeRangePicker />
          </Box>
        )}
        <Tooltip title={`Real-time channel: ${live.status}${live.reconnectAttempts ? ` (retry ${live.reconnectAttempts})` : ''}`}>
          <span>
            <StatusChip level={l.level} label={l.label} sx={{ display: { xs: 'none', sm: 'inline-flex' } }} />
          </span>
        </Tooltip>
        <NotificationsBell />
        <Tooltip title={mode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}>
          {/* on phones the toggle lives in the account menu to leave room for search */}
          <IconButton onClick={toggleMode} aria-label={mode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'} sx={{ display: { xs: 'none', sm: 'inline-flex' } }}>
            {mode === 'dark' ? <LightModeOutlinedIcon /> : <DarkModeOutlinedIcon />}
          </IconButton>
        </Tooltip>
        <UserMenu />
      </Toolbar>
      {active?.timeRange && (
        <Box sx={{ display: { xs: 'flex', sm: 'none' }, px: 2, pb: 1 }}>
          <TimeRangePicker />
        </Box>
      )}
    </AppBar>
  );
}
