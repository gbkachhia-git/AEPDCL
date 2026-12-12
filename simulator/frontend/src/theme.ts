import { createTheme } from '@mui/material/styles'
import type { ThemeMode } from './store/ui'

export function buildTheme(mode: ThemeMode) {
  const dark = mode === 'dark'
  return createTheme({
    palette: {
      mode,
      primary: { main: dark ? '#4aa3ee' : '#1565a8' },
      secondary: { main: dark ? '#f5b83d' : '#b7791f' },
      success: { main: '#2e9e5b' },
      warning: { main: '#e6c229' },
      error: { main: '#d64545' },
      info: { main: dark ? '#4aa3ee' : '#1565a8' },
      background: dark ? { default: '#0b1520', paper: '#122030' } : { default: '#f2f5f8', paper: '#ffffff' },
      divider: dark ? 'rgba(148,176,204,0.16)' : 'rgba(15,42,67,0.12)',
      text: dark ? { primary: '#e4edf5', secondary: '#93a8bc' } : { primary: '#14283b', secondary: '#53667a' },
    },
    shape: { borderRadius: 8 },
    typography: {
      fontFamily: '"Inter", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
      h5: { fontWeight: 650, letterSpacing: '-0.01em' },
      h6: { fontWeight: 600 },
      subtitle2: { fontWeight: 600 },
      button: { textTransform: 'none', fontWeight: 600 },
    },
    components: {
      MuiCssBaseline: { styleOverrides: { body: { fontFeatureSettings: '"tnum" 1, "cv11" 1' } } },
      MuiPaper: { styleOverrides: { root: { backgroundImage: 'none' } } },
      MuiCard: {
        defaultProps: { variant: 'outlined' },
        styleOverrides: { root: { backgroundImage: 'none' } },
      },
      MuiButton: { defaultProps: { disableElevation: true } },
      MuiTableCell: {
        styleOverrides: {
          root: { padding: '8px 12px' },
          head: { fontWeight: 600, fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.04em' },
        },
      },
      MuiTooltip: { defaultProps: { arrow: true } },
    },
  })
}

export const MONO = '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace'
