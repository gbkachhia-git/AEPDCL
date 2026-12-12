import { Avatar, Box, Chip, Divider, IconButton, ListItemIcon, Menu, MenuItem, Tooltip, Typography } from '@mui/material';
import LogoutIcon from '@mui/icons-material/Logout';
import MonitorHeartIcon from '@mui/icons-material/MonitorHeart';
import DarkModeOutlinedIcon from '@mui/icons-material/DarkModeOutlined';
import LightModeOutlinedIcon from '@mui/icons-material/LightModeOutlined';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '@/stores/auth';
import { useUi } from '@/stores/ui';

export const roleLabel = (r: string) => r.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

const initials = (name: string) =>
  name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]!.toUpperCase())
    .join('') || '?';

export function UserMenu() {
  const user = useAuth((s) => s.user);
  const logout = useAuth((s) => s.logout);
  const navigate = useNavigate();
  const mode = useUi((s) => s.mode);
  const toggleMode = useUi((s) => s.toggleMode);
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  if (!user) return null;
  const display = user.full_name || user.username;

  return (
    <>
      <Tooltip title={display}>
        <IconButton onClick={(e) => setAnchor(e.currentTarget)} aria-label="Account menu" sx={{ p: 0.25 }}>
          <Avatar sx={{ width: 30, height: 30, fontSize: '0.8rem', bgcolor: 'primary.main', color: '#fff' }}>{initials(display)}</Avatar>
        </IconButton>
      </Tooltip>
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)} slotProps={{ paper: { sx: { minWidth: 260 } } }}>
        <Box sx={{ px: 2, py: 1.5 }}>
          <Typography variant="subtitle1">{display}</Typography>
          <Typography variant="caption" color="text.secondary" className="mono">
            {user.username}
            {user.email ? ` · ${user.email}` : ''}
          </Typography>
          <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', mt: 1 }}>
            {user.roles.map((r) => (
              <Chip key={r} label={roleLabel(r)} size="small" variant="outlined" />
            ))}
          </Box>
        </Box>
        <Divider />
        <MenuItem
          onClick={() => {
            setAnchor(null);
            navigate('/system');
          }}
        >
          <ListItemIcon>
            <MonitorHeartIcon fontSize="small" />
          </ListItemIcon>
          System status
        </MenuItem>
        <MenuItem onClick={toggleMode}>
          <ListItemIcon>{mode === 'dark' ? <LightModeOutlinedIcon fontSize="small" /> : <DarkModeOutlinedIcon fontSize="small" />}</ListItemIcon>
          {mode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
        </MenuItem>
        <MenuItem
          onClick={async () => {
            setAnchor(null);
            await logout();
            navigate('/login', { replace: true });
          }}
        >
          <ListItemIcon>
            <LogoutIcon fontSize="small" />
          </ListItemIcon>
          Sign out
        </MenuItem>
      </Menu>
    </>
  );
}
