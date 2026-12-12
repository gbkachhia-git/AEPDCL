import { Box, Button, CircularProgress, Typography } from '@mui/material';
import ErrorOutlineIcon from '@mui/icons-material/ErrorOutline';
import InboxOutlinedIcon from '@mui/icons-material/InboxOutlined';
import type { ElementType, ReactNode } from 'react';
import { errorMessage } from '@/lib/http';

const centered = { display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 1.5, py: 6, px: 2, textAlign: 'center' } as const;

export function LoadingState({ message = 'Loading…', minHeight }: { message?: string; minHeight?: number | string }) {
  return (
    <Box sx={{ ...centered, minHeight }} role="status" aria-live="polite">
      <CircularProgress size={28} />
      <Typography variant="body2" color="text.secondary">
        {message}
      </Typography>
    </Box>
  );
}

export function EmptyState({
  title = 'Nothing to show',
  description,
  icon: Icon = InboxOutlinedIcon,
  action,
}: {
  title?: string;
  description?: ReactNode;
  icon?: ElementType;
  action?: ReactNode;
}) {
  return (
    <Box sx={centered}>
      <Icon sx={{ fontSize: 40, color: 'text.disabled' }} />
      <Typography variant="subtitle1">{title}</Typography>
      {description && (
        <Typography variant="body2" color="text.secondary" sx={{ maxWidth: 460 }}>
          {description}
        </Typography>
      )}
      {action}
    </Box>
  );
}

export function ErrorState({ error, title = 'Something went wrong', onRetry }: { error?: unknown; title?: string; onRetry?: () => void }) {
  return (
    <Box sx={centered} role="alert">
      <ErrorOutlineIcon sx={{ fontSize: 40, color: 'error.main' }} />
      <Typography variant="subtitle1">{title}</Typography>
      {error !== undefined && error !== null && (
        <Typography variant="body2" color="text.secondary" sx={{ maxWidth: 520, wordBreak: 'break-word' }}>
          {errorMessage(error)}
        </Typography>
      )}
      {onRetry && (
        <Button variant="outlined" onClick={onRetry}>
          Try again
        </Button>
      )}
    </Box>
  );
}
