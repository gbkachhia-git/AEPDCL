import { useState, type ReactNode } from 'react'
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  Tooltip,
  Typography,
} from '@mui/material'
import ContentCopyIcon from '@mui/icons-material/ContentCopy'
import { MONO } from '../theme'
import { STATUS_COLORS, severityColor, type Level } from '../lib/colors'
import { errMsg } from '../api/client'

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <Box className="flex flex-wrap items-start justify-between gap-3" sx={{ mb: 2.5 }}>
      <Box>
        <Typography variant="h5">{title}</Typography>
        {subtitle && (
          <Typography variant="body2" color="text.secondary" sx={{ mt: 0.25, maxWidth: 820 }}>
            {subtitle}
          </Typography>
        )}
      </Box>
      {actions && <Box className="flex flex-wrap items-center gap-2">{actions}</Box>}
    </Box>
  )
}

export function Section({
  title,
  actions,
  children,
  pad = true,
  sx,
}: {
  title?: ReactNode
  actions?: ReactNode
  children: ReactNode
  pad?: boolean
  sx?: object
}) {
  return (
    <Card sx={sx}>
      {(title || actions) && (
        <Box className="flex items-center justify-between gap-2" sx={{ px: 2, pt: 1.5, pb: pad ? 0 : 1.25 }}>
          <Typography variant="subtitle2" color="text.secondary" sx={{ textTransform: 'uppercase', letterSpacing: '0.05em', fontSize: 12 }}>
            {title}
          </Typography>
          {actions}
        </Box>
      )}
      {pad ? <CardContent sx={{ '&:last-child': { pb: 2 } }}>{children}</CardContent> : children}
    </Card>
  )
}

export function StatCard({
  label,
  value,
  sub,
  color,
  onClick,
  icon,
}: {
  label: string
  value: ReactNode
  sub?: ReactNode
  color?: string
  onClick?: () => void
  icon?: ReactNode
}) {
  return (
    <Card
      onClick={onClick}
      sx={{
        cursor: onClick ? 'pointer' : 'default',
        borderLeft: color ? `3px solid ${color}` : undefined,
        '&:hover': onClick ? { borderColor: 'primary.main' } : undefined,
        height: '100%',
      }}
    >
      <CardContent sx={{ py: 1.5, '&:last-child': { pb: 1.5 } }}>
        <Box className="flex items-center justify-between gap-2">
          <Typography variant="caption" color="text.secondary" sx={{ textTransform: 'uppercase', letterSpacing: '0.05em' }}>
            {label}
          </Typography>
          {icon}
        </Box>
        <Typography sx={{ fontSize: 24, fontWeight: 650, lineHeight: 1.25, mt: 0.25 }}>{value}</Typography>
        {sub && (
          <Typography variant="caption" color="text.secondary">
            {sub}
          </Typography>
        )}
      </CardContent>
    </Card>
  )
}

export function LevelChip({ level, label, size = 'small' }: { level: Level; label: string; size?: 'small' | 'medium' }) {
  const c = STATUS_COLORS[level]
  return (
    <Chip
      size={size}
      label={label}
      sx={{ bgcolor: `${c}26`, color: level === 'warning' ? '#b89a10' : c, fontWeight: 600, border: `1px solid ${c}66`, '& .MuiChip-label': { px: 1 } }}
    />
  )
}

export function SeverityChip({ severity }: { severity?: string | null }) {
  const c = severityColor(severity)
  return (
    <Chip
      size="small"
      label={severity ?? '—'}
      sx={{ bgcolor: `${c}26`, color: c === STATUS_COLORS.warning ? '#b89a10' : c, fontWeight: 600, border: `1px solid ${c}66`, textTransform: 'capitalize' }}
    />
  )
}

export function StateChip({ state }: { state?: string | null }) {
  const s = (state ?? '').toLowerCase()
  const map: Record<string, Level> = {
    running: 'normal',
    active: 'normal',
    closed: 'normal',
    executed: 'normal',
    done: 'normal',
    completed: 'normal',
    cleared: 'normal',
    restored: 'normal',
    paused: 'warning',
    playback: 'warning',
    queued: 'warning',
    pending: 'warning',
    simulated: 'warning',
    open: 'critical',
    rejected: 'critical',
    failed: 'critical',
    stopped: 'nocomm',
    expired: 'nocomm',
  }
  const level = map[s] ?? 'nocomm'
  return <LevelChip level={level} label={state ?? '—'} />
}

export function EmptyState({ children }: { children: ReactNode }) {
  return (
    <Box sx={{ py: 5, textAlign: 'center', color: 'text.secondary' }}>
      <Typography variant="body2">{children}</Typography>
    </Box>
  )
}

export function Loading({ label = 'Loading…' }: { label?: string }) {
  return (
    <Box className="flex items-center justify-center gap-2" sx={{ py: 5, color: 'text.secondary' }}>
      <CircularProgress size={18} />
      <Typography variant="body2">{label}</Typography>
    </Box>
  )
}

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <Alert
      severity="error"
      action={onRetry ? <Button color="inherit" size="small" onClick={onRetry}>Retry</Button> : undefined}
    >
      {errMsg(error)}
    </Alert>
  )
}

export function KeyValueGrid({ data, cols = 2 }: { data: Record<string, any>; cols?: number }) {
  const entries = Object.entries(data ?? {})
  if (!entries.length) return <EmptyState>No details</EmptyState>
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: `repeat(${cols}, 1fr)` }, gap: 1.5 }}>
      {entries.map(([k, v]) => (
        <Box key={k}>
          <Typography variant="caption" color="text.secondary" sx={{ textTransform: 'uppercase', letterSpacing: '0.04em' }}>
            {k.replace(/_/g, ' ')}
          </Typography>
          <Typography variant="body2" sx={{ fontFamily: typeof v === 'object' ? MONO : undefined, wordBreak: 'break-word' }}>
            {typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v ?? '—')}
          </Typography>
        </Box>
      ))}
    </Box>
  )
}

export function JsonBlock({ value, maxHeight = 420 }: { value: unknown; maxHeight?: number }) {
  const [copied, setCopied] = useState(false)
  const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2)
  return (
    <Box sx={{ position: 'relative' }}>
      <Tooltip title={copied ? 'Copied' : 'Copy JSON'}>
        <IconButton
          size="small"
          sx={{ position: 'absolute', top: 6, right: 6 }}
          onClick={() => {
            navigator.clipboard?.writeText(text).then(() => {
              setCopied(true)
              setTimeout(() => setCopied(false), 1500)
            })
          }}
        >
          <ContentCopyIcon fontSize="inherit" />
        </IconButton>
      </Tooltip>
      <Box
        component="pre"
        sx={{
          m: 0,
          p: 1.5,
          pr: 5,
          maxHeight,
          overflow: 'auto',
          fontFamily: MONO,
          fontSize: 12,
          lineHeight: 1.5,
          bgcolor: (t) => (t.palette.mode === 'dark' ? '#0b1520' : '#f2f5f8'),
          border: 1,
          borderColor: 'divider',
          borderRadius: 1,
        }}
      >
        {text}
      </Box>
    </Box>
  )
}

export function ConfirmDialog({
  open,
  title,
  body,
  confirmLabel = 'Confirm',
  danger,
  busy,
  confirmDisabled,
  onCancel,
  onConfirm,
}: {
  open: boolean
  title: string
  body: ReactNode
  confirmLabel?: string
  danger?: boolean
  busy?: boolean
  /** keeps the confirm button disabled (e.g. until an acknowledgement box is ticked) */
  confirmDisabled?: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <Dialog open={open} onClose={busy ? undefined : onCancel} maxWidth="xs" fullWidth>
      <DialogTitle>{title}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" component="div">
          {body}
        </Typography>
      </DialogContent>
      <DialogActions>
        <Button onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
        <Button variant="contained" color={danger ? 'error' : 'primary'} onClick={onConfirm} disabled={busy || confirmDisabled}>
          {busy ? 'Working…' : confirmLabel}
        </Button>
      </DialogActions>
    </Dialog>
  )
}

export function Mono({ children }: { children: ReactNode }) {
  return <span style={{ fontFamily: MONO, fontSize: '0.92em' }}>{children}</span>
}
