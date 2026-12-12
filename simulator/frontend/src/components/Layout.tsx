import { useEffect, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import {
  AppBar,
  Box,
  Chip,
  Divider,
  Drawer,
  IconButton,
  List,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  Menu,
  MenuItem,
  Toolbar,
  Tooltip,
  Typography,
  useMediaQuery,
} from '@mui/material'
import { useTheme } from '@mui/material/styles'
import MenuIcon from '@mui/icons-material/Menu'
import SpaceDashboardOutlinedIcon from '@mui/icons-material/SpaceDashboardOutlined'
import HubOutlinedIcon from '@mui/icons-material/HubOutlined'
import QueryStatsOutlinedIcon from '@mui/icons-material/QueryStatsOutlined'
import ScienceOutlinedIcon from '@mui/icons-material/ScienceOutlined'
import ToggleOnOutlinedIcon from '@mui/icons-material/ToggleOnOutlined'
import HistoryOutlinedIcon from '@mui/icons-material/HistoryOutlined'
import SyncAltOutlinedIcon from '@mui/icons-material/SyncAltOutlined'
import NotificationsActiveOutlinedIcon from '@mui/icons-material/NotificationsActiveOutlined'
import PeopleOutlineIcon from '@mui/icons-material/PeopleOutline'
import LightModeOutlinedIcon from '@mui/icons-material/LightModeOutlined'
import DarkModeOutlinedIcon from '@mui/icons-material/DarkModeOutlined'
import LogoutIcon from '@mui/icons-material/Logout'
import BoltIcon from '@mui/icons-material/Bolt'
import { useAuth, usePermissions } from '../store/auth'
import { useUi } from '../store/ui'
import { useSimStatus } from '../api/hooks'
import { connectLive, disconnectLive, useLive } from '../live/liveStore'
import { fmtTime } from '../lib/format'
import { StateChip } from './common'

const DRAWER_W = 232

interface NavItem {
  to: string
  label: string
  icon: JSX.Element
  adminOnly?: boolean
}

const NAV: NavItem[] = [
  { to: '/', label: 'Dashboard', icon: <SpaceDashboardOutlinedIcon /> },
  { to: '/network', label: 'Network', icon: <HubOutlinedIcon /> },
  { to: '/telemetry', label: 'Telemetry', icon: <QueryStatsOutlinedIcon /> },
  { to: '/scenarios', label: 'Scenarios', icon: <ScienceOutlinedIcon /> },
  { to: '/switching', label: 'Switching', icon: <ToggleOnOutlinedIcon /> },
  { to: '/history', label: 'History', icon: <HistoryOutlinedIcon /> },
  { to: '/integration', label: 'Integration', icon: <SyncAltOutlinedIcon /> },
  { to: '/events', label: 'Events & Alarms', icon: <NotificationsActiveOutlinedIcon /> },
  { to: '/users', label: 'Users', icon: <PeopleOutlineIcon />, adminOnly: true },
]

export function Layout() {
  const theme = useTheme()
  const desktop = useMediaQuery(theme.breakpoints.up('md'))
  const [open, setOpen] = useState(false)
  const [anchor, setAnchor] = useState<null | HTMLElement>(null)
  const user = useAuth((s) => s.user)
  const logout = useAuth((s) => s.logout)
  const token = useAuth((s) => s.token)
  const { mode, toggle } = useUi()
  const { isAdmin } = usePermissions()
  const nav = useNavigate()
  const loc = useLocation()
  const { data: st, isError } = useSimStatus()
  const connected = useLive((s) => s.connected)

  useEffect(() => {
    if (token) connectLive()
    return () => disconnectLive()
  }, [token])

  useEffect(() => setOpen(false), [loc.pathname])

  const items = NAV.filter((n) => !n.adminOnly || isAdmin)
  const drawer = (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      <Toolbar sx={{ gap: 1 }}>
        <BoltIcon sx={{ color: 'secondary.main' }} />
        <Box>
          <Typography sx={{ fontWeight: 700, lineHeight: 1.1 }}>Grid Simulator</Typography>
          <Typography variant="caption" color="text.secondary">
            DISCOM network twin
          </Typography>
        </Box>
      </Toolbar>
      <Divider />
      <List sx={{ px: 1, py: 1, flex: 1 }}>
        {items.map((n) => (
          <ListItemButton
            key={n.to}
            component={NavLink}
            to={n.to}
            end={n.to === '/'}
            sx={{
              borderRadius: 1,
              mb: 0.25,
              '&.active': { bgcolor: 'action.selected', color: 'primary.main', '& .MuiListItemIcon-root': { color: 'primary.main' } },
            }}
          >
            <ListItemIcon sx={{ minWidth: 38 }}>{n.icon}</ListItemIcon>
            <ListItemText primary={n.label} primaryTypographyProps={{ fontSize: 14, fontWeight: 500 }} />
          </ListItemButton>
        ))}
      </List>
      <Divider />
      <Box sx={{ p: 1.5 }}>
        <Typography variant="caption" color="text.secondary" component="div">
          All locations and assets are <b>synthetic</b>, generated for demonstration. They do not represent real DISCOM assets.
        </Typography>
      </Box>
    </Box>
  )

  return (
    <Box sx={{ display: 'flex', minHeight: '100%' }}>
      <AppBar position="fixed" color="inherit" elevation={0} sx={{ zIndex: (t) => t.zIndex.drawer + 1, borderBottom: 1, borderColor: 'divider', bgcolor: 'background.paper' }}>
        <Toolbar sx={{ gap: 1.5 }}>
          {!desktop && (
            <IconButton edge="start" onClick={() => setOpen(true)} aria-label="Open navigation">
              <MenuIcon />
            </IconButton>
          )}
          {!desktop && <BoltIcon sx={{ color: 'secondary.main' }} />}
          <Box sx={{ flex: 1 }} />
          <Box className="flex items-center gap-2" sx={{ flexWrap: 'wrap', justifyContent: 'flex-end' }}>
            {isError ? (
              <Chip size="small" color="error" label="API unreachable" />
            ) : (
              <>
                <StateChip state={st?.state} />
                {desktop && (
                  <Typography variant="caption" color="text.secondary" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                    Sim time {fmtTime(st?.sim_time)}
                  </Typography>
                )}
              </>
            )}
            <Tooltip title={connected ? 'Live telemetry stream connected' : 'Live telemetry stream disconnected — retrying'}>
              <Chip
                size="small"
                variant="outlined"
                label={connected ? 'Live' : 'Offline'}
                icon={<Box className={connected ? 'live-dot' : ''} sx={{ width: 8, height: 8, borderRadius: '50%', bgcolor: connected ? 'success.main' : 'text.disabled', ml: '8px !important' }} />}
              />
            </Tooltip>
            <Tooltip title={mode === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}>
              <IconButton onClick={toggle} size="small" aria-label="Toggle theme">
                {mode === 'dark' ? <LightModeOutlinedIcon fontSize="small" /> : <DarkModeOutlinedIcon fontSize="small" />}
              </IconButton>
            </Tooltip>
            <Chip size="small" clickable onClick={(e) => setAnchor(e.currentTarget)} label={`${user?.username ?? ''} · ${(user?.role ?? '').replace('sim_', '')}`} />
            <Menu anchorEl={anchor} open={!!anchor} onClose={() => setAnchor(null)}>
              <MenuItem disabled sx={{ opacity: '1 !important' }}>
                <Typography variant="caption" color="text.secondary">
                  Role: {user?.role}
                </Typography>
              </MenuItem>
              <MenuItem
                onClick={() => {
                  setAnchor(null)
                  logout()
                  nav('/login')
                }}
              >
                <ListItemIcon>
                  <LogoutIcon fontSize="small" />
                </ListItemIcon>
                Sign out
              </MenuItem>
            </Menu>
          </Box>
        </Toolbar>
      </AppBar>

      <Box component="nav" sx={{ width: { md: DRAWER_W }, flexShrink: { md: 0 } }}>
        <Drawer
          variant={desktop ? 'permanent' : 'temporary'}
          open={desktop ? true : open}
          onClose={() => setOpen(false)}
          ModalProps={{ keepMounted: true }}
          sx={{ '& .MuiDrawer-paper': { width: DRAWER_W, boxSizing: 'border-box', borderRight: 1, borderColor: 'divider', bgcolor: 'background.paper' } }}
        >
          {drawer}
        </Drawer>
      </Box>

      <Box component="main" sx={{ flex: 1, minWidth: 0, p: { xs: 2, md: 3 }, pt: { xs: 10, md: 11 } }}>
        <Outlet />
      </Box>
    </Box>
  )
}
