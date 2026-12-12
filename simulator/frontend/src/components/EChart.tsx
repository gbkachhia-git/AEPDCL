import * as echarts from 'echarts/core'
import { BarChart, GaugeChart, LineChart } from 'echarts/charts'
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import ReactEChartsCore from 'echarts-for-react/lib/core'
import { useMemo } from 'react'
import { useTheme } from '@mui/material/styles'

echarts.use([
  LineChart,
  BarChart,
  GaugeChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
  MarkLineComponent,
  MarkAreaComponent,
  CanvasRenderer,
])

/** Theme-aware ECharts wrapper (core build, canvas renderer). */
export function EChart({
  option,
  height = 260,
  onEvents,
}: {
  option: Record<string, any>
  height?: number | string
  onEvents?: Record<string, (p: any) => void>
}) {
  const theme = useTheme()
  const dark = theme.palette.mode === 'dark'
  const merged = useMemo(() => {
    const axisColor = theme.palette.divider
    const text = theme.palette.text.secondary
    const styleAxis = (ax: any) =>
      ax
        ? Array.isArray(ax)
          ? ax.map(styleOne)
          : styleOne(ax)
        : ax
    function styleOne(a: any) {
      return {
        axisLine: { lineStyle: { color: axisColor } },
        axisTick: { lineStyle: { color: axisColor } },
        axisLabel: { color: text, hideOverlap: true },
        nameTextStyle: { color: text },
        splitLine: { lineStyle: { color: axisColor, opacity: 0.6 } },
        ...a,
      }
    }
    return {
      backgroundColor: 'transparent',
      textStyle: { fontFamily: theme.typography.fontFamily, color: text },
      animation: false,
      grid: { left: 52, right: 20, top: 36, bottom: 32, containLabel: false },
      legend: { textStyle: { color: text }, top: 0, type: 'scroll' },
      tooltip: {
        trigger: 'axis',
        backgroundColor: dark ? '#0b1520' : '#fff',
        borderColor: axisColor,
        textStyle: { color: theme.palette.text.primary, fontSize: 12 },
      },
      ...option,
      xAxis: styleAxis(option.xAxis),
      yAxis: styleAxis(option.yAxis),
    }
  }, [option, theme, dark])

  return (
    <ReactEChartsCore
      echarts={echarts}
      option={merged}
      notMerge
      lazyUpdate
      style={{ height, width: '100%' }}
      onEvents={onEvents}
    />
  )
}

/** Semi-circular gauge with coloured bands. `max` is the full scale; bands = [[fraction,color],…]. */
export function gaugeOption(opts: {
  value: number | null | undefined
  max: number
  unit: string
  name: string
  bands: Array<[number, string]>
  decimals?: number
  min?: number
}) {
  const { value, max, unit, name, bands, decimals = 1, min = 0 } = opts
  return {
    series: [
      {
        type: 'gauge',
        min,
        max,
        startAngle: 200,
        endAngle: -20,
        radius: '92%',
        center: ['50%', '62%'],
        axisLine: { lineStyle: { width: 12, color: bands } },
        pointer: { length: '58%', width: 4 },
        axisTick: { show: false },
        splitLine: { length: 8, lineStyle: { width: 1 } },
        axisLabel: { distance: 14, fontSize: 10 },
        title: { offsetCenter: [0, '88%'], fontSize: 12 },
        detail: {
          valueAnimation: false,
          offsetCenter: [0, '58%'],
          fontSize: 20,
          fontWeight: 600,
          formatter: (v: number) => (value === null || value === undefined ? '—' : `${v.toFixed(decimals)} ${unit}`),
        },
        data: [{ value: value ?? 0, name }],
      },
    ],
    tooltip: { show: false },
    grid: undefined,
  }
}
