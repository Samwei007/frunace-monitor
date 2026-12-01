import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react'
import { api, liveUrl } from './api'
import { useLiveStream } from './hooks/useLiveStream'

const MAX_POINTS = 900 // 1 秒一点 → 15 分钟滚动窗口
export const MOCK =
  typeof window !== 'undefined' && new URLSearchParams(window.location.search).has('mock')

const StoreCtx = createContext(null)

const furnaceNo = (x) => {
  const name = String(x?.furnace || x?.name || '')
  const m = name.match(/(\d+)/)
  return m ? Number(m[1]) : 999
}

const byFurnace = (arr) => [...(arr || [])].sort((a, b) => furnaceNo(a) - furnaceNo(b))

export function StoreProvider({ children, initial }) {
  const [devices, setDevices] = useState(() => byFurnace(initial?.furnaces?.furnaces || []))
  const [latest, setLatest] = useState({}) // addr -> sample
  const [series, setSeries] = useState({}) // addr -> [[ts, pv], ...]
  const [status, setStatus] = useState('connecting')
  const [lastTs, setLastTs] = useState(0)
  const [occupancy, setOccupancy] = useState(() => byFurnace(initial?.occupancy || []))

  const ingest = useCallback((batch) => {
    if (!batch || !Array.isArray(batch.samples)) return
    setStatus('open')
    setLastTs(batch.ts)

    setLatest((prev) => {
      const next = { ...prev }
      for (const s of batch.samples) {
        next[s.addr] = { ...(prev[s.addr] || {}), ...s, ts: batch.ts }
      }
      return next
    })

    setSeries((prev) => {
      const next = { ...prev }
      const keepFrom = batch.ts - MAX_POINTS * 1000
      for (const s of batch.samples) {
        const arr = next[s.addr] ? next[s.addr].slice() : []
        arr.push([batch.ts, s.pv])
        // 超出窗口的老点丢掉，避免数组无限增长
        let cut = 0
        while (cut < arr.length && arr[cut][0] < keepFrom) cut += 1
        next[s.addr] = cut ? arr.slice(cut) : arr
      }
      return next
    })
  }, [])

  useLiveStream(liveUrl(), ingest, { mock: MOCK })

  useEffect(() => {
    let cancelled = false
    if (initial?.furnaces?.furnaces?.length) return    // bootstrap 已带设备列表
    api
      .devices()
      .then((list) => {
        const arr = Array.isArray(list) ? list : list?.furnaces || []
        const numOf = (d) => {
          const m = String(d.furnace || d.name || '').match(/(\d+)/)
          return m ? Number(m[1]) : 999
        }
        arr.sort((a, b) => numOf(a) - numOf(b))   // 按炉号排序，不是地址
        if (!cancelled) setDevices(arr)
      })
      .catch(() => {
        if (!cancelled) {
          // 后端没起来时给一份占位配置，界面不至于空白
          setDevices(
            [2, 3, 4, 5, 6, 7, 8].map((addr) => ({
              addr,
              name: `${addr} 号炉`,
              online: true,
            }))
          )
        }
      })
    return () => {
      cancelled = true
    }
  }, [])

  // 炉子占用：谁在用什么炉子（10 秒刷新一次）
  useEffect(() => {
    let cancelled = false
    const load = () =>
      api
        .occupancy()
        .then((d) => {
          if (!cancelled && d?.occupancy) setOccupancy(byFurnace(d.occupancy))
        })
        .catch(() => {})
    if (!initial?.occupancy?.length) load()      // bootstrap 已带，省一次请求
    const timer = setInterval(load, 10000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [])

  const onlineCount = useMemo(
    () => Object.values(latest).filter((s) => s.ok).length,
    [latest]
  )

  const value = useMemo(
    () => ({ devices, latest, series, status, lastTs, onlineCount, occupancy, mock: MOCK }),
    [devices, latest, series, status, lastTs, onlineCount, occupancy]
  )

  return <StoreCtx.Provider value={value}>{children}</StoreCtx.Provider>
}

export function useStore() {
  const ctx = useContext(StoreCtx)
  if (!ctx) throw new Error('useStore 必须在 StoreProvider 内使用')
  return ctx
}
