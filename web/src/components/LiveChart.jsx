import React, { useMemo } from 'react'
import ReactECharts from 'echarts-for-react'
import { useIsMobile } from '../useViewport.js'
import { useStore } from '../store.jsx'

const COLORS = [
  '#2563eb', '#dc2626', '#16a34a', '#f59e0b',
  '#7c3aed', '#0891b2', '#db2777', '#65a30d',
]

export default function LiveChart({ height = 380 }) {
  const isMobile = useIsMobile()
  const { devices, series } = useStore()

  const option = useMemo(() => {
    const list = devices.length
      ? devices
      : Object.keys(series).map((a) => ({ addr: Number(a), name: `${a} 号炉` }))

    return {
      animation: false,
      grid: isMobile
        ? { left: 34, right: 16, top: 54, bottom: 30 }
        : { left: 56, right: 24, top: 40, bottom: 56 },
      legend: {
        top: isMobile ? 2 : 4,
        left: 8,
        right: 8,
        type: isMobile ? 'plain' : 'scroll',
        itemWidth: isMobile ? 10 : 20,
        itemHeight: isMobile ? 7 : 12,
        itemGap: isMobile ? 7 : 14,
        textStyle: { color: '#475569', fontSize: isMobile ? 10 : 13 },
      },
      tooltip: {
        trigger: 'axis',
        valueFormatter: (v) => (v == null ? '-' : `${Number(v).toFixed(1)} ℃`),
      },
      xAxis: {
        type: 'time',
        axisLabel: {
          color: '#64748b',
          fontSize: isMobile ? 10 : 12,
          hideOverlap: true,
          formatter: (v) =>
            new Date(v).toLocaleTimeString('zh-CN', {
              hour: '2-digit',
              minute: '2-digit',
              ...(isMobile ? { second: '2-digit' } : {}),
            }),
        },
        axisLine: { lineStyle: { color: '#cbd5e1' } },
        splitLine: { show: false },
      },
      yAxis: {
        type: 'value',
        name: isMobile ? '' : '℃',
        nameTextStyle: { color: '#64748b' },
        axisLabel: { color: '#64748b', fontSize: isMobile ? 10 : 12 },
        axisLine: { show: false },
        splitLine: { lineStyle: { color: '#eef2f7' } },
      },
      dataZoom: [{ type: 'inside' }],
      series: list.map((d, i) => ({
        name: d.name,
        type: 'line',
        showSymbol: false,
        smooth: false,
        lineStyle: { width: 1.6, color: COLORS[i % COLORS.length] },
        itemStyle: { color: COLORS[i % COLORS.length] },
        data: series[d.addr] || [],
      })),
    }
  }, [devices, series])

  return (
    <ReactECharts
      option={option}
      style={{ height, width: '100%' }}
      notMerge={false}
      lazyUpdate
    />
  )
}
