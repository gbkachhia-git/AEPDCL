import { createTheme, type Theme } from '@mui/material/styles';
import { palette } from './tokens';
import type { ThemeMode } from '@/stores/ui';

const fontSans = '"Inter", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
export const fontMono = '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace';

export function buildTheme(mode: ThemeMode): Theme {
  const p = palette[mode];
  return createTheme({
    palette: {
      mode,
      primary: { main: p.primary },
      secondary: { main: p.secondary },
      success: { main: '#2e9e5b' },
      warning: { main: '#e6c229' },
      error: { main: '#d64545' },
      info: { main: p.primary },
      background: { default: p.bg, paper: p.paper },
      text: { primary: p.text, secondary: p.textMuted },
      divider: p.border,
    },
    shape: { borderRadius: 8 },
    typography: {
      fontFamily: fontSans,
      fontSize: 13.5,
      h4: { fontWeight: 600, fontSize: '1.6rem', letterSpacing: '-0.01em' },
      h5: { fontWeight: 600, fontSize: '1.3rem', letterSpacing: '-0.01em' },
      h6: { fontWeight: 600, fontSize: '1.05rem' },
      subtitle1: { fontWeight: 600, fontSize: '0.95rem' },
      subtitle2: { fontWeight: 600, fontSize: '0.82rem' },
      overline: { fontWeight: 600, letterSpacing: '0.08em', fontSize: '0.68rem' },
      button: { textTransform: 'none', fontWeight: 600 },
    },
    components: {
      MuiCssBaseline: {
        styleOverrides: {
          body: { backgroundColor: p.bg, fontVariantNumeric: 'tabular-nums' },
          '*::-webkit-scrollbar': { width: 10, height: 10 },
          '*::-webkit-scrollbar-thumb': { backgroundColor: p.border, borderRadius: 8, border: `2px solid ${p.bg}` },
        },
      },
      MuiPaper: {
        defaultProps: { elevation: 0 },
        styleOverrides: { root: { backgroundImage: 'none' } },
      },
      MuiCard: {
        defaultProps: { variant: 'outlined' },
        styleOverrides: { root: { backgroundColor: p.paper, borderColor: p.border } },
      },
      MuiButton: { defaultProps: { size: 'small', disableElevation: true } },
      MuiIconButton: { defaultProps: { size: 'small' } },
      MuiTextField: { defaultProps: { size: 'small' } },
      MuiFormControl: { defaultProps: { size: 'small' } },
      MuiChip: { defaultProps: { size: 'small' }, styleOverrides: { root: { fontWeight: 600 } } },
      MuiTooltip: { defaultProps: { arrow: true } },
      MuiTableCell: { styleOverrides: { root: { borderColor: p.border } } },
      MuiDivider: { styleOverrides: { root: { borderColor: p.border } } },
      MuiAppBar: { styleOverrides: { root: { backgroundImage: 'none' } } },
    },
  });
}
