/** Tailwind is used for utility classes only (layout/spacing helpers). MUI is the primary design system.
 *  preflight is disabled so Tailwind's reset never fights MUI's CssBaseline. */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  darkMode: ['class', '[data-theme="dark"]'],
  corePlugins: { preflight: false },
  theme: {
    extend: {
      colors: {
        status: {
          normal: 'var(--status-normal)',
          warning: 'var(--status-warning)',
          high: 'var(--status-high)',
          critical: 'var(--status-critical)',
          nocomms: 'var(--status-nocomms)',
          deenergised: 'var(--status-deenergised)',
        },
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'monospace'],
      },
    },
  },
  plugins: [],
};
