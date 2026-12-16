import React, { useEffect, useMemo, useRef, useState } from 'react'
import ReactECharts from 'echarts-for-react'
import { useIsMobile } from '../useViewport.js'
import { api } from '../api.js'
import { MOCK, useStore } from '../store.jsx'

function toLocalInput(d) {
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

export default function History() {
  const isMobile = useIsMobile()
  const { devices } = useStore()
  const [addr, setAddr] = useState(4)
  const [from, setFrom] = useState(() => toLocalInput(new Date(Date.now() - 6 * 3600e3)))
  const [to, setTo] = useState(() => toLocalInput(new Date()))
  const [step, setStep] = useState(5)
  const [rows, setRows] = useState([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [records, setRecords] = useState([])
  const autoPicked = useRef(false)
  // 「查询历史记录」的条件与结果（null = 还没查过）
  const [hAddr, setHAddr] = useState('')
  const [hFrom, setHFrom] = useState('')
  const [hTo, setHTo] = useState('')
  const [hQ, setHQ] = useState('')
  const [hResults, setHResults] = useState(null)
  const [hLoading, setHLoading] = useState(false)

  const load = async (override) => {
    const q = {
      addr: override?.addr ?? addr,
      from: override?.from ?? new Date(from).getTime(),
      to: override?.to ?? new Date(to).getTime(),
      step,
    }
    setLoading(true)
    setError('')
    try {
      const data = await api.history(q)
      setRows(data.points || [])
    } catch (e) {
      setError(`查询失败：${e.message}`)
      setRows([])
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    api
      .records()
      .then((d) => {
        const list = d.records || []
        setRecords(list)
        if (list.length && !autoPicked.current) {
          autoPicked.current = true
          openRecord(list[0])          // 默认打开最新一条
        }
      })
      .catch(() => setRecords([]))
  }, [])

  // 每台炉的最新一条记录
  const latestRows = useMemo(() => {
    const byAddr = {}
    for (const r of records) {
      if (r.started_at == null) continue
      const cur = byAddr[r.addr]
      if (!cur || r.started_at > cur.started_at) byAddr[r.addr] = r
    }
    const fallback = [7, 8, 5, 6, 4, 1, 3, 2].map((a) => ({ addr: a, furnace: `地址 ${a}` }))
    const devs = devices.length ? devices : fallback
    return devs
      .map((d) => ({
        addr: d.addr,
        furnace: d.furnace || d.name || `地址 ${d.addr}`,
        rec: byAddr[d.addr] || null,
      }))
      .sort((a, b) => {
        const na = parseInt(String(a.furnace).replace(/\D/g, ''), 10) || 0
        const nb = parseInt(String(b.furnace).replace(/\D/g, ''), 10) || 0
        return na - nb
      })
  }, [records, devices])

  const queryHistory = async () => {
    setHLoading(true)
    try {
      const d = await api.records()
      const list = d.records || []
      setRecords(list)
      const f0 = hFrom ? new Date(`${hFrom}T00:00:00`).getTime() : null
      const f1 = hTo ? new Date(`${hTo}T23:59:59`).getTime() : null
      const kw = hQ.trim().toLowerCase()
      const out = list.filter((r) => {
        if (hAddr && String(r.addr) !== String(hAddr)) return false
        if (f0 != null && r.started_at != null && r.started_at < f0) return false
        if (f1 != null && r.started_at != null && r.started_at > f1) return false
        if (kw) {
          const hay = `${r.file} ${r.task_id || ''} ${r.furnace || ''}`.toLowerCase()
          if (!hay.includes(kw)) return false
        }
        return true
      })
      setHResults(out)
    } catch (e) {
      setError(`查询失败：${e.message}`)
    } finally {
      setHLoading(false)
    }
  }

  const recTable = (list) => (
    <table className="tbl">
      <thead>
        <tr>
          <th>炉号</th><th>开始时间</th><th>时长</th><th>采样点</th><th>状态</th><th className="hide-sm">文件</th>
        </tr>
      </thead>
      <tbody>
        {list.map((r) => (
          <tr key={r.file} className="rec-row" onClick={() => openRecord(r)}>
            <td>{r.furnace}</td>
            <td>{r.started_at ? new Date(r.started_at).toLocaleString() : '--'}</td>
            <td>{r.recording ? '进行中' : `${r.duration_min} 分钟`}</td>
            <td>{r.samples}</td>
            <td className={r.recording ? 'ok-cell' : ''}>{r.recording ? '记录中' : '已结束'}</td>
            <td className="hint hide-sm">{r.file}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )

  const openRecord = (r) => {
    if (!r.started_at) return
    const start = new Date(r.started_at)
    const end = new Date(r.ended_at || Date.now())
    setAddr(r.addr)
    setFrom(toLocalInput(start))
    setTo(toLocalInput(end))
    load({ addr: r.addr, from: start.getTime(), to: end.getTime() + 60000 })
  }

  useEffect(() => {
    if (!MOCK) load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const option = useMemo(
    () => ({
      animation: false,
      grid: isMobile
        ? { left: 40, right: 12, top: 24, bottom: 64 }
        : { left: 56, right: 24, top: 30, bottom: 56 },
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'time', axisLabel: { color: '#64748b' } },
      yAxis: {
        type: 'value',
        name: isMobile ? '' : '℃',
        nameTextStyle: { color: '#64748b' },
        axisLabel: { color: '#64748b' },
      },
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 20, bottom: 8 }],
      series: [
        {
          name: `${addr} 号炉 PV（实测）`,
          type: 'line',
          showSymbol: false,
          lineStyle: { width: 2 },
          data: rows.map((r) => [r.ts, r.pv]),
        },
        {
          name: `${addr} 号炉 SV（设定）`,
          type: 'line',
          showSymbol: false,
          lineStyle: { width: 1.5, type: 'dashed' },
          data: rows.map((r) => [r.ts, r.sv]),
        },
      ],
    }),
    [rows, addr]
  )

  const exportCsv = () => {
    const head = 'ts,time,pv,sv\n'
    const body = rows
      .map((r) => `${r.ts},${new Date(r.ts).toISOString()},${r.pv},${r.sv}`)
      .join('\n')
    const blob = new Blob([head + body], { type: 'text/csv;charset=utf-8' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `furnace-${addr}-${Date.now()}.csv`
    a.click()
    URL.revokeObjectURL(a.href)
  }

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h2>烧结记录</h2>
          <span className="hint">
            每台炉显示最新一条 · 历史记录共 {records.length} 条
          </span>
        </div>
        {records.length === 0 ? (
          <p className="hint">还没有记录。在「烧结程序」页启动任务后会自动开始记录。</p>
        ) : (
          <table className="tbl">
            <thead>
              <tr>
                <th>炉号</th><th>开始时间</th><th>时长</th><th>采样点</th><th>状态</th><th className="hide-sm">文件</th>
              </tr>
            </thead>
            <tbody>
              {latestRows.map(({ addr: a, furnace, rec }) =>
                rec ? (
                  <tr key={a} className="rec-row" onClick={() => openRecord(rec)}>
                    <td>{furnace}</td>
                    <td>{rec.started_at ? new Date(rec.started_at).toLocaleString() : '--'}</td>
                    <td>{rec.recording ? '进行中' : `${rec.duration_min} 分钟`}</td>
                    <td>{rec.samples}</td>
                    <td className={rec.recording ? 'ok-cell' : ''}>{rec.recording ? '记录中' : '已结束'}</td>
                    <td className="hint hide-sm">{rec.file}</td>
                  </tr>
                ) : (
                  <tr key={a}>
                    <td>{furnace}</td>
                    <td className="hint" colSpan={5}>暂无记录</td>
                  </tr>
                )
              )}
            </tbody>
          </table>
        )}
      </section>

      <section className="panel">
        <div className="panel-head">
          <h2>查询历史记录</h2>
          <span className="hint">其他更早的记录在这里按条件查</span>
        </div>
        <div className="filters">
          <label>
            炉号
            <select value={hAddr} onChange={(e) => setHAddr(e.target.value)}>
              <option value="">全部</option>
              {(devices.length ? devices : [7, 8, 5, 6, 4, 1, 3, 2].map((a) => ({ addr: a }))).map((d) => (
                <option key={d.addr} value={d.addr}>
                  {d.furnace || d.name || `地址 ${d.addr}`}
                </option>
              ))}
            </select>
          </label>
          <label>
            从
            <input type="date" value={hFrom} onChange={(e) => setHFrom(e.target.value)} />
          </label>
          <label>
            到
            <input type="date" value={hTo} onChange={(e) => setHTo(e.target.value)} />
          </label>
          <label>
            关键词
            <input
              type="text"
              placeholder="任务号 / 文件名"
              value={hQ}
              onChange={(e) => setHQ(e.target.value)}
            />
          </label>
          <button onClick={queryHistory} disabled={hLoading}>
            {hLoading ? '查询中…' : '查询'}
          </button>
        </div>
        {hResults === null ? (
          <p className="hint">输入条件后点「查询」；条件全空则列出全部历史记录。</p>
        ) : hResults.length === 0 ? (
          <p className="hint">没有符合条件的记录。</p>
        ) : (
          <>
            <p className="hint">
              找到 {hResults.length} 条{hResults.length > 100 ? '（显示前 100 条）' : ''}
            </p>
            {recTable(hResults.slice(0, 100))}
          </>
        )}
      </section>

      <section className="panel">
        <div className="filters">
          <label>
            通道
            <select value={addr} onChange={(e) => setAddr(Number(e.target.value))}>
              {(devices.length ? devices : [7, 8, 5, 6, 4, 1, 3, 2].map((a) => ({ addr: a }))).map(
                (d) => (
                  <option key={d.addr} value={d.addr}>
                    {d.furnace || d.name || `地址 ${d.addr}`}
                  </option>
                )
              )}
            </select>
          </label>
          <label>
            起
            <input type="datetime-local" value={from} onChange={(e) => setFrom(e.target.value)} />
          </label>
          <label>
            止
            <input type="datetime-local" value={to} onChange={(e) => setTo(e.target.value)} />
          </label>
          <label>
            粒度
            <select value={step} onChange={(e) => setStep(Number(e.target.value))}>
              <option value={5}>5 秒</option>
              <option value={60}>1 分钟</option>
              <option value={3600}>1 小时</option>
            </select>
          </label>
          <button onClick={load} disabled={loading}>
            {loading ? '查询中…' : '查询'}
          </button>
          <button onClick={exportCsv} disabled={!rows.length}>
            导出 CSV
          </button>
        </div>

        {MOCK && <p className="hint">演示模式：历史查询需要后端。</p>}
        {error && <p className="error">{error}</p>}

        {rows.length === 0 ? (
          <div className="empty-chart">
            <div className="empty-icon">📈</div>
            <p className="empty-title">暂无曲线数据</p>
            <p className="hint" style={{ maxWidth: 520, lineHeight: 1.8 }}>
              {records.length
                ? '当前通道或时间范围内没有采样点。点上方的烧结记录试试，或者放宽「起 / 止」时间范围。'
                : '还没有任何烧结记录。到「烧结程序」页选择炉子、下发并启动程序后，系统会自动开始记录温度曲线。'}
            </p>
          </div>
        ) : (
          <>
            <p className="hint">共 {rows.length} 个点</p>
            <ReactECharts
              option={option}
              style={{ height: isMobile ? 300 : 460 }}
              notMerge
              lazyUpdate
            />
          </>
        )}
      </section>
    </div>
  )
}
