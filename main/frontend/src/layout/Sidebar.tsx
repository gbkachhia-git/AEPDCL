import { Box, Divider, IconButton, List, ListItemButton, ListItemIcon, ListItemText, Tooltip, Typography } from '@mui/material';
import BoltIcon from '@mui/icons-material/Bolt';
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import CircleOutlinedIcon from '@mui/icons-material/CircleOutlined';
import { Link as RouterLink, useLocation } from 'react-router-dom';
import { useMemo } from 'react';
import { getModules, buildNavGroups } from '@/modules/registry';
import { useAuth } from '@/stores/auth';
import { useUi } from '@/stores/ui';
import { sidebar } from '@/theme/tokens';

interface Props {
  /** Collapsed icon rail (desktop only). Always false inside the mobile drawer. */
  collapsed: boolean;
  onNavigate?: () => void;
  showCollapseToggle?: boolean;
}

const isActive = (pathname: string, path: string) => (path === '/' ? pathname === '/' : pathname === path || pathname.startsWith(path + '/'));

/** Role-aware navigation built from the module registry (permission-filtered, grouped, ordered). */
export function Sidebar({ collapsed, onNavigate, showCollapseToggle = true }: Props) {
  const { pathname } = useLocation();
  const permissions = useAuth((s) => s.user?.permissions);
  const toggle = useUi((s) => s.toggleSidebar);
  const groups = useMemo(() => buildNavGroups(getModules(), permissions), [permissions]);

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column', bgcolor: sidebar.bg, color: sidebar.text, borderRight: `1px solid ${sidebar.border}` }}>
      <Box sx={{ height: 56, display: 'flex', alignItems: 'center', gap: 1.25, px: collapsed ? 0 : 2, justifyContent: collapsed ? 'center' : 'flex-start', borderBottom: `1px solid ${sidebar.border}` }}>
        <Box sx={{ width: 32, height: 32, borderRadius: 1.5, display: 'grid', placeItems: 'center', background: 'linear-gradient(135deg,#1769d6,#22c7b8)', flexShrink: 0 }}>
          <BoltIcon sx={{ color: '#fff', fontSize: 20 }} />
        </Box>
        {!collapsed && (
          <Box sx={{ minWidth: 0 }}>
            <Typography sx={{ color: sidebar.textStrong, fontWeight: 700, lineHeight: 1.1, letterSpacing: '0.02em' }}>DISCOM</Typography>
            <Typography sx={{ fontSize: '0.68rem', lineHeight: 1.2, color: sidebar.text, letterSpacing: '0.08em', textTransform: 'uppercase' }}>Grid Intelligence</Typography>
          </Box>
        )}
      </Box>

      <Box component="nav" aria-label="Main navigation" sx={{ flex: 1, overflowY: 'auto', py: 1 }}>
        {groups.length === 0 && !collapsed && (
          <Typography variant="body2" sx={{ px: 2, py: 1, color: sidebar.text }}>
            No modules available for your role.
          </Typography>
        )}
        {groups.map((g, gi) => (
          <List key={g.group} dense disablePadding sx={{ px: 1, mb: 0.5 }}>
            {collapsed ? (
              gi > 0 && <Divider sx={{ borderColor: sidebar.border, my: 1 }} />
            ) : (
              <Typography variant="overline" sx={{ px: 1.5, pt: 1.25, pb: 0.5, display: 'block', color: '#6f84a6' }}>
                {g.group}
              </Typography>
            )}
            {g.items.map((m) => {
              const Icon = m.icon ?? CircleOutlinedIcon;
              const active = isActive(pathname, m.path);
              const item = (
                <ListItemButton
                  key={m.id}
                  component={RouterLink}
                  to={m.path}
                  onClick={onNavigate}
                  aria-current={active ? 'page' : undefined}
                  sx={{
                    borderRadius: 1.5,
                    mb: 0.25,
                    minHeight: 38,
                    px: collapsed ? 0 : 1.5,
                    justifyContent: collapsed ? 'center' : 'flex-start',
                    position: 'relative',
                    color: active ? sidebar.textStrong : sidebar.text,
                    bgcolor: active ? sidebar.active : 'transparent',
                    '&:hover': { bgcolor: active ? sidebar.active : sidebar.hover },
                    '&::before': active ? { content: '""', position: 'absolute', left: -8, top: 8, bottom: 8, width: 3, borderRadius: 2, bgcolor: sidebar.activeBar } : {},
                  }}
                >
                  <ListItemIcon sx={{ minWidth: collapsed ? 0 : 34, color: 'inherit', justifyContent: 'center' }}>
                    <Icon sx={{ fontSize: 20 }} />
                  </ListItemIcon>
                  {!collapsed && <ListItemText primary={m.title} primaryTypographyProps={{ fontSize: '0.86rem', fontWeight: active ? 600 : 500, noWrap: true }} />}
                </ListItemButton>
              );
              return collapsed ? (
                <Tooltip key={m.id} title={m.title} placement="right">
                  {item}
                </Tooltip>
              ) : (
                item
              );
            })}
          </List>
        ))}
      </Box>

      {showCollapseToggle && (
        <Box sx={{ borderTop: `1px solid ${sidebar.border}`, p: 1, display: 'flex', justifyContent: collapsed ? 'center' : 'flex-end' }}>
          <Tooltip title={collapsed ? 'Expand navigation' : 'Collapse navigation'} placement="right">
            <IconButton onClick={toggle} aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'} sx={{ color: sidebar.text }}>
              {collapsed ? <ChevronRightIcon /> : <ChevronLeftIcon />}
            </IconButton>
          </Tooltip>
        </Box>
      )}
    </Box>
  );
}
