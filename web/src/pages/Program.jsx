import React, { useEffect, useMemo, useState } from 'react'
import { api } from '../api.js'
import { useStore } from '../store.jsx'

const emptySeg = (start) => ({ start: start ?? '', rate: 2, target: 700, hold: 60 })

// 起始温度留空 → 用该炉当前温度；填了值（包括 0）→ 按填的值算
const resolveStart = (s, curPv) => {
  if (s.start === '' || s.start == null) {
    return curPv != null && !Number.isNaN(Number(curPv)) ? Number(curPv) : 0
  }
  return Number(s.start)
}

const rampMinutes = (s, curPv) => {
  const d = Math.abs(Number(s.target) - resolveStart(s, curPv))
  const r = Number(s.rate)
  return r > 0 ? d / r : 0
}

const CURRENT_TASK_KEY = 'furnace.currentTask'

function saveCurrentTask(id, status, extra) {
  try {
    if (!id) {
      localStorage.removeItem(CURRENT_TASK_KEY)
      return
    }
    const prev = readCurrentTask() || {}
    localStorage.setItem(
      CURRENT_TASK_KEY,
      JSON.stringify({ ...prev, ...(extra || {}), id, status })
    )
  } catch {
    /* 隐私模式忽略 */
  }
}

function readCurrentTask() {
  try {
    const raw = localStorage.getItem(CURRENT_TASK_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

export default function Program() {
  const { latest, devices } = useStore()
  const [map, setMap] = useState(null)
  const [addrs, setAddrs] = useState([7])
  const [segments, setSegments] = useState([emptySeg()])
  const [profiles, setProfiles] = useState([])
  const [profileId, setProfileId] = useState('')
  const [taskId, setTaskId] = useState(null)
  const [status, setStatus] = useState(null)
  const [taskAddrs, setTaskAddrs] = useState([])   // 本任务的炉子
  const [startSel, setStartSel] = useState([])     // 勾选要启动的炉子
  const [currentStarted, setCurrentStarted] = useState([])  // 本任务已启动过的炉子
  const [crafts, setCrafts] = useState([])     // 每台炉子当前的烧结工艺
  const [craftSel, setCraftSel] = useState([]) // 勾选的炉子地址
  const [live, setLive] = useState(null)
  const [results, setResults] = useState([])
  const [log, setLog] = useState([])
  const [busy, setBusy] = useState(false)

  const say = (msg) => setLog((l) => [`${new Date().toLocaleTimeString()}  ${msg}`, ...l].slice(0, 80))

  useEffect(() => {
    api.map().then(setMap).catch(() => setMap(null))
    loadProfiles()
  }, [])

  // 从炉门控制页切回来时，恢复上次的任务，保证「启动/停止」仍可点
  useEffect(() => {
    const saved = readCurrentTask()
    if (!saved?.id) return
    let alive = true
    api
      .task(saved.id)
      .then((t) => {
        if (!alive || !t || t.error || !t.id) {
          saveCurrentTask(null)
          return
        }
        setTaskId(t.id)
        setStatus(t.status)
        // 炉号以后端为准；工艺参数用本地快照（后端存的是温控表格式 {index,temp,minutes}）
        const a = t.addrs && t.addrs.length ? t.addrs : t.addr != null ? [t.addr] : []
        if (a.length) {
          setAddrs(a)
          setTaskAddrs(a)
          const already = Array.isArray(t.started_addrs) ? t.started_addrs : []
          setCurrentStarted(already)
          // 默认只勾还没启动的
          const rest = a.filter((x) => !already.includes(x))
          setStartSel(rest.length ? rest : a)
        }
        if (Array.isArray(saved.segments) && saved.segments.length) setSegments(saved.segments)
        if (t.profile || saved.profileId) setProfileId(String(t.profile || saved.profileId))
        say(`已恢复任务 #${t.id}（${t.status}）`)
      })
      .catch(() => {
        /* 任务可能已被删除，忽略 */
      })
    return () => {
      alive = false
    }
  }, [])

  const loadProfiles = async () => {
    try {
      if (typeof api.profiles !== 'function') {
        setProfiles([])
        return
      }
      const d = await api.profiles()
      setProfiles(d?.profiles || [])
    } catch {
      setProfiles([])
    }
  }

  const furnaceName = (a) => map?.addr_to_furnace?.[String(a)] || `${a} 号`

  const deviceList = Array.isArray(devices) ? devices : devices?.furnaces || []

  const allAddrs = useMemo(() => {
    const fromMap = Object.keys(map?.addr_to_furnace || {}).map(Number)
    const fromDev = deviceList.map((d) => d.addr).filter((a) => a != null)
    const uniq = Array.from(new Set([...fromMap, ...fromDev]))
    const numOf = (a) => {
      const n = map?.addr_to_furnace?.[String(a)]
      const m = n && String(n).match(/(\d+)/)
      return m ? Number(m[1]) : 999
    }
    return uniq.sort((a, b) => numOf(a) - numOf(b))
  }, [map, deviceList])

  const isOffline = (a) => {
    if (!deviceList.length) return false
    const d = deviceList.find((x) => x.addr === a)
    return d ? d.online === false : true      // 不在返回列表里 = 离线
  }

  const toggleAddr = (a) =>
    setAddrs((cur) => (cur.includes(a) ? cur.filter((x) => x !== a) : [...cur, a].sort((x, y) => x - y)))

  const curPv = latest?.[addrs[0]]?.pv ?? null

  const totals = useMemo(() => {
    let minutes = 0
    let peak = 0
    for (const s of segments) {
      minutes += rampMinutes(s, curPv) + (Number(s.hold) || 0)
      peak = Math.max(peak, Number(s.target) || 0, Number(s.start) || 0)
    }
    return { minutes: Math.round(minutes), peak }
  }, [segments, curPv])

  const update = (i, key, value) =>
    setSegments((s) => s.map((seg, idx) => (idx === i ? { ...seg, [key]: value } : seg)))

  const addSeg = () => {
    const last = segments[segments.length - 1]
    setSegments((s) => [...s, emptySeg(last ? Number(last.target) : '')])
  }

  const profilePayload = () =>
    segments.map((s) => ({
      start: resolveStart(s, curPv),
      rate: Number(s.rate),
      target: Number(s.target),
      hold: Number(s.hold) || 0,
    }))

  const loadProfile = (id) => {
    setProfileId(id)
    const p = profiles.find((x) => String(x.id) === String(id))
    if (p?.profile) {
      setSegments(p.profile.map((s) => ({ ...s })))
      say(`✓ 已载入工步「${p.name}」：${p.profile.length} 段，${p.total_minutes} 分钟`)
    }
  }

  const saveProfile = () =>
    run(async () => {
      const name = window.prompt('工步名称', `工步-${new Date().toLocaleDateString()}`)
      if (!name) return
      const res = await api.saveProfile({ name, profile: profilePayload() })
      await loadProfiles()
      setProfileId(String(res.profile.id))
      say(`✓ 已保存工步「${res.profile.name}」（${res.profile.total_minutes} 分钟）`)
    }, '保存工步')

  const delProfile = () =>
    run(async () => {
      if (!profileId) throw new Error('先选择一个工步')
      if (!window.confirm('确定删除这个工步？')) return
      await api.deleteProfile(profileId)
      setProfileId('')
      await loadProfiles()
      say('✓ 工步已删除')
    }, '删除工步')

  const run = async (fn, label) => {
    if (busy) return
    setBusy(true)
    try {
      await fn()
    } catch (e) {
      say(`✗ ${label}：${e.message}`)
    } finally {
      setBusy(false)
    }
  }

  const create = () =>
    run(async () => {
      if (!addrs.length) throw new Error('至少选一个炉子')
      const res = await api.createTask({
        furnace: addrs.map(furnaceName).join('+'),
        addrs,
        profile: profilePayload(),
      })
      setTaskId(res.task.id)
      setStatus(res.task.status)
      setTaskAddrs(addrs)
      setStartSel(addrs)
      setCurrentStarted([])
      saveCurrentTask(res.task.id, res.task.status, {
        addrs,
        segments,
        profileId,
      })
      setResults([])
      say(`✓ 任务 #${res.task.id}：${addrs.length} 台炉子，${res.task.total_minutes} 分钟，展开 ${res.task.segments.length} 个设备段`)
    }, '创建任务')


  // 统一的抢占处理：遇到 409 询问是否强制
  const withForce = async (fn) => {
    try {
      return await fn(false)
    } catch (e) {
      if (e.status !== 409 || !e.payload?.conflicts) throw e
      const cs = e.payload.conflicts
      const lines = cs.map(
        (c) =>
          `  ${c.furnace}：${c.operator}` +
          (c.pv != null ? `（${c.pv}℃）` : '') +
          (c.kind === 'panel' ? ' —— 面板启动，无任务记录' : '')
      )
      const ok = window.confirm(
        `以下炉子正在被使用：\n\n${lines.join('\n')}\n\n` +
          `继续会【停止他们的程序并覆盖工艺】。\n确定要强制抢占吗？`
      )
      if (!ok) throw new Error('已取消')
      return await fn(true)
    }
  }

  const upload = () =>
    run(async () => {
      if (!taskId) throw new Error('请先创建任务')
      const ok = window.confirm(
        `将向 ${addrs.length} 台炉子下发程序：\n` +
          addrs.map((a) => `  ${furnaceName(a)}（地址 ${a}）`).join('\n') +
          `\n\n共 ${segments.length} 个工艺段，确认下发？`
      )
      if (!ok) return
      const res = await withForce((force) =>
        api.taskAction(taskId, 'upload', { confirm: true, execute: true, force })
      )
      setResults(res.results || [])
      if (res.ok) {
        loadCrafts()
        setStatus('uploaded')
    saveCurrentTask(taskId, 'uploaded')
        say(`✓ 已下发到 ${res.results.length} 台炉子，回读校验通过`)
      } else {
        say(`✗ 部分失败：${(res.results || []).filter((r) => !r.ok).map((r) => `地址${r.addr}`).join(', ')}`)
      }
    }, '下发程序')

  const act = (action, label, extra = {}) =>
    run(async () => {
      if (!taskId) throw new Error('请先创建任务')
      if (action === 'start' && !(extra.addrs || []).length) {
        throw new Error('请先勾选要启动的炉子')
      }
      const call = (force) =>
        api.taskAction(taskId, action, { confirm: true, execute: true, force, ...extra })
      const res = action === 'start' ? await withForce(call) : await call(false)
      setResults(res.results || [])
      if (res.ok) {
        if (action === 'start') {
          const done = (res.results || []).filter((r) => r.ok).map((r) => r.addr)
          setCurrentStarted((cur) => Array.from(new Set([...cur, ...done])).sort((x, y) => x - y))
          setStartSel((cur) => cur.filter((a) => !done.includes(a)))
        }
        if (action === 'stop') {
          const done = (res.results || []).filter((r) => r.ok).map((r) => r.addr)
          setCurrentStarted((cur) => cur.filter((a) => !done.includes(a)))
        }
        const next = action === 'start' ? 'running' : action === 'pause' ? 'paused' : 'stopped'
    setStatus(next)
    saveCurrentTask(taskId, next)
        say(`✓ ${label}：${(res.results || []).map((r) => `地址${r.addr}=${r.run_text}`).join('，')}`)
      } else {
        say(`✗ ${label}失败：${JSON.stringify(res.results || res)}`)
      }
    }, label)

  // 汇总所有「已下发但还没启动」的炉子（可能来自多个任务）
  // 每台炉子当前的烧结工艺：取该炉最新的那条任务（不论状态）
  const STATUS_TEXT = {
    planned: '未下发',
    uploaded: '已下发',
    running: '运行中',
    paused: '已暂停',
    done: '已完成',
    stopped: '已停止',
    preempted: '被抢占',
    superseded: '已作废',
  }
  const STATUS_KIND = {
    planned: 'idle',
    uploaded: 'ready',
    running: 'run',
    paused: 'hold',
    done: 'done',
    stopped: 'done',
    preempted: 'warn',
    superseded: 'mute',
  }

  const loadCrafts = async () => {
    try {
      const d = await api.tasks()
      const tasks = (d && d.tasks) || []
      const latest = new Map()
      for (const t of tasks) {
        for (const a of t.addrs || (t.addr != null ? [t.addr] : [])) {
          const prev = latest.get(a)
          if (!prev || t.id > prev.id) latest.set(a, t)
        }
      }
      const rows = []
      for (const a of allAddrs) {
        const t = latest.get(a)
        rows.push({
          addr: a,
          taskId: t ? t.id : null,
          status: t ? t.status : null,
          segs: t ? (t.segments || []).length : 0,
          total: t ? t.total_minutes : null,
          peak: t ? t.peak_temp : null,
          operator: t ? t.operator : null,
          profile: (t && t.profile) || null,
          segments: (t && t.segments) || null,
        })
      }
      setCrafts(rows)
      setCraftSel((cur) => cur.filter((a) => rows.some((r) => r.addr === a)))
    } catch {
      /* 拿不到保持原样 */
    }
  }

  useEffect(() => {
    loadCrafts()
    const t = setInterval(loadCrafts, 30000)
    return () => clearInterval(t)
  }, [allAddrs.length])

  // 把工艺描述成「起始→目标 速率 保温」的列表
  const segLines = (r) => {
    const p = r.profile
    if (Array.isArray(p) && p.length) {
      return p.map((s, i) => ({
        key: i,
        text: `${s.start}→${s.target}℃`,
        sub: `${s.rate}℃/min${Number(s.hold) > 0 ? ` · 保${s.hold}min` : ''}`,
      }))
    }
    // 老任务没存 profile：从设备段反推
    const segs = (r.segments || []).filter((x) => x && x.minutes > 0)
    const out = []
    for (let i = 0; i < segs.length; i++) {
      const a = segs[i]
      const b = segs[i + 1]
      if (b && Math.abs(b.temp - a.temp) > 0.1) {
        out.push({
          key: i,
          text: `${a.temp}→${b.temp}℃`,
          sub: `${(Math.abs(b.temp - a.temp) / a.minutes).toFixed(1)}℃/min`,
        })
      } else if (b && Math.abs(b.temp - a.temp) <= 0.1) {
        out.push({ key: i, text: `${a.temp}℃`, sub: `保${a.minutes}min` })
      }
    }
    return out
  }

  // 选中的炉子里，按状态分组
  const selectedRows = crafts.filter((r) => craftSel.includes(r.addr))
  const dispatchable = selectedRows.filter((r) => r.taskId && r.status === 'planned')
  const startable = selectedRows.filter(
    (r) => r.taskId && (r.status === 'uploaded' || r.status === 'paused')
  )

  // 下发选中的（只对「未下发」的任务生效）
  const dispatchPicked = () =>
    run(async () => {
      if (!dispatchable.length) throw new Error('选中的炉子里没有「未下发」的工艺')
      const byTask = new Map()
      for (const r of dispatchable) {
        const arr = byTask.get(r.taskId) || []
        arr.push(r.addr)
        byTask.set(r.taskId, arr)
      }
      const done = []
      const failed = []
      for (const [tid, addrs] of byTask) {
        try {
          const call = (force) =>
            api.taskAction(tid, 'upload', { confirm: true, execute: true, force, addrs })
          const res = await withForce(call)
          const ok = (res.results || []).filter((x) => x.ok).map((x) => x.addr)
          done.push(...ok)
          if (!res.ok) failed.push(`#${tid}`)
        } catch (e) {
          if (e.message === '已取消') throw e
          failed.push(`#${tid}（${e.message}）`)
        }
      }
      await loadCrafts()
      if (failed.length) say(`✗ 部分下发失败：${failed.join('，')}；成功 ${done.length} 台`)
      else say(`✓ 已下发 ${done.map((a) => furnaceName(a)).join('、')}`)
    }, '下发选中')

  // 启动选中的（只对「已下发 / 已暂停」的任务生效）
  const startPicked = () =>
    run(async () => {
      if (!startable.length) throw new Error('选中的炉子里没有「已下发」的工艺')
      const byTask = new Map()
      for (const r of startable) {
        const arr = byTask.get(r.taskId) || []
        arr.push(r.addr)
        byTask.set(r.taskId, arr)
      }
      const done = []
      const failed = []
      for (const [tid, addrs] of byTask) {
        try {
          const call = (force) =>
            api.taskAction(tid, 'start', { confirm: true, execute: true, force, addrs })
          const res = await withForce(call)
          const ok = (res.results || []).filter((x) => x.ok).map((x) => x.addr)
          done.push(...ok)
          if (!res.ok) failed.push(`#${tid}`)
        } catch (e) {
          if (e.message === '已取消') throw e
          failed.push(`#${tid}（${e.message}）`)
        }
      }
      setCurrentStarted((cur) => Array.from(new Set([...cur, ...done])).sort((a, b) => a - b))
      await loadCrafts()
      if (failed.length) say(`✗ 部分失败：${failed.join('，')}；成功 ${done.length} 台`)
      else say(`✓ 已启动 ${done.map((a) => furnaceName(a)).join('、')}`)
    }, '启动选中')

  const refresh = () =>
    run(async () => {
      if (!taskId) throw new Error('请先创建任务')
      const res = await api.taskStatus(taskId)
      setLive(res.statuses || [])
      say((res.statuses || []).map((s) => `地址${s.addr}: 段${s.step} ${s.run_text} PV${s.pv}℃`).join('   '))
    }, '刷新状态')

  const [occupancy, setOccupancy] = useState([])
  const liveRows = (Array.isArray(live) ? live : []).filter((s) => s && s.addr != null)

  // 炉子占用：谁在用（30 秒刷新）
  useEffect(() => {
    let cancelled = false
    const load = () =>
      api
        .occupancy()
        .then((d) => {
          if (!cancelled && d?.occupancy) setOccupancy(d.occupancy)
        })
        .catch(() => {})
    load()
    const t = setInterval(load, 30000)
    return () => {
      cancelled = true
      clearInterval(t)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const occOf = (a) => (occupancy || []).find((o) => o.addr === a && o.occupied)

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-head">
          <h2>烧结工艺</h2>
          <span className="hint">
            {segments.length} 段 · 合计 {totals.minutes} 分钟 · 峰值 {totals.peak}℃ · 已选 {addrs.length} 台炉子
          </span>
        </div>

        <div className="filters" style={{ alignItems: 'flex-start' }}>
          <div>
            <div className="hint" style={{ marginBottom: 6 }}>下发到（可多选）</div>
            <div className="addr-grid">
              {allAddrs.map((a) => (
                <label key={a} className={`addr-chip ${addrs.includes(a) ? 'on' : ''} ${isOffline(a) ? 'off' : ''}`}>
                  <input
                    type="checkbox"
                    checked={addrs.includes(a)}
                    onChange={() => toggleAddr(a)}
                    disabled={isOffline(a)}
                  />
                  {furnaceName(a)}
                  {occOf(a) && (
                    <span
                      className={`addr-occ ${occOf(a).phase === 'cooling' ? 'cooling' : ''}`}
                      title={
                        occOf(a).phase === 'cooling'
                          ? `${occOf(a).operator} 的这炉在降温，降到 100℃ 后自动释放`
                          : `正在被 ${occOf(a).operator} 使用`
                      }
                    >
                      👤{occOf(a).operator}
                      {occOf(a).phase === 'cooling' && '·冷'}
                    </span>
                  )}
                  <span className="addr-num">{a}</span>
                </label>
              ))}
            </div>
            {occupancy.some((o) => o.occupied) && (
              <div className="hint" style={{ marginTop: 6 }}>
                👤 标记的炉子正在被别人使用，下发/启动时会提示是否抢占
              </div>
            )}
          </div>
        </div>

        <div className="filters" style={{ marginTop: 12 }}>
          <label>
            历史工步
            <select value={profileId} onChange={(e) => loadProfile(e.target.value)}>
              <option value="">（选择以载入）</option>
              {profiles.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}（{p.total_minutes} 分钟 / 峰值 {p.peak_temp}℃）
                </option>
              ))}
            </select>
          </label>
          <button onClick={saveProfile} disabled={busy}>存为工步</button>
          <button onClick={delProfile} disabled={busy || !profileId}>删除工步</button>
        </div>

        <div className="tbl-scroll">
          <table className="tbl">
          <thead>
            <tr>
              <th className="col-num">段</th>
              <th>起始温度 ℃</th>
              <th>升温速率 ℃/min</th>
              <th>目标温度 ℃</th>
              <th>升温时长</th>
              <th>保温 min</th>
              <th className="col-act"></th>
            </tr>
          </thead>
          <tbody>
            {segments.map((s, i) => (
              <tr key={i}>
                <td>{i + 1}</td>
                <td><input
                    type="number"
                    value={s.start}
                    placeholder={curPv != null ? String(curPv) : '当前温度'}
                    onChange={(e) => update(i, 'start', e.target.value)}
                    className="seg-input"
                  /></td>
                <td><input type="number" step="0.1" value={s.rate} onChange={(e) => update(i, 'rate', e.target.value)} className="seg-input" /></td>
                <td><input type="number" value={s.target} onChange={(e) => update(i, 'target', e.target.value)} className="seg-input" /></td>
                <td className="calc">
                  {rampMinutes(s, curPv).toFixed(1)} 分钟
                  {(s.start === '' || s.start == null) && (
                    <span className="calc-sub">按 {curPv != null ? `${curPv}℃` : '0℃'} 起算</span>
                  )}
                </td>
                <td><input type="number" value={s.hold} onChange={(e) => update(i, 'hold', e.target.value)} className="seg-input" /></td>
                <td><button onClick={() => setSegments((x) => x.filter((_, k) => k !== i))} disabled={segments.length <= 1}>删</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>

        {taskId && taskAddrs.length > 0 && (
          <div className="start-pick">
            <div className="start-pick-head">
              <b>选择要启动的炉子</b>
              <span className="hint">
                可以先启动一台，另一台稍后再勾上启动
              </span>
              <span className="start-pick-actions">
                <button
                  type="button"
                  onClick={() => setStartSel(taskAddrs)}
                  disabled={busy || startSel.length === taskAddrs.length}
                >
                  全选
                </button>
                <button
                  type="button"
                  onClick={() => setStartSel([])}
                  disabled={busy || startSel.length === 0}
                >
                  清空
                </button>
              </span>
            </div>
            <div className="start-pick-list">
              {taskAddrs.map((a) => {
                const st = (live || []).find((x) => x && x.addr === a)
                const started = Array.isArray(currentStarted) && currentStarted.includes(a)
                return (
                  <label
                    key={a}
                    className={`start-pick-item ${startSel.includes(a) ? 'on' : ''}`}
                  >
                    <input
                      type="checkbox"
                      checked={startSel.includes(a)}
                      onChange={() =>
                        setStartSel((cur) =>
                          cur.includes(a) ? cur.filter((x) => x !== a) : [...cur, a].sort((x, y) => x - y)
                        )
                      }
                      disabled={busy}
                    />
                    <span className="start-pick-name">{furnaceName(a)}</span>
                    <span className="start-pick-state">
                      {started ? '已启动' : st?.run_text || '未启动'}
                    </span>
                  </label>
                )
              })}
            </div>
          </div>
        )}

        <div className="filters" style={{ marginTop: 12 }}>
          <button onClick={addSeg}>+ 增加一段</button>
          <button onClick={create} disabled={busy}>保存任务</button>
          <button onClick={upload} disabled={busy || !taskId}>下发程序</button>
          <button
            onClick={() => act('start', '启动', { addrs: startSel })}
            disabled={busy || !taskId || startSel.length === 0}
          >
            启动选中（{startSel.length}）
          </button>
          <button onClick={() => act('pause', '暂停')} disabled={busy || !taskId}>暂停</button>
          <button onClick={() => act('stop', '停止')} disabled={busy || !taskId}>停止</button>
          <button onClick={refresh} disabled={busy || !taskId}>刷新状态</button>
        </div>

        <p className="hint" style={{ marginTop: 10, lineHeight: 1.8 }}>
          升温时长 = <code>|目标 − 起始| ÷ 速率</code>。
          <b>起始温度留空 = 用该炉当前温度（{curPv != null ? `${curPv}℃` : '离线'}）</b>；
          填 <code>0</code> 则按 0℃ 起算。
          <br />
          每段会展开成设备段：<code>(起始温度, 升温时长)</code> + <code>(目标温度, 保温)</code>，末尾补 <code>-121</code> 结束标记。
        </p>
      </section>

      {results.length > 0 && (
        <section className="panel">
          <div className="panel-head"><h2>执行结果</h2></div>
          <div className="tbl-scroll">
            <table className="tbl">
            <thead>
              <tr><th>地址</th><th>炉号</th><th>结果</th><th>说明</th></tr>
            </thead>
            <tbody>
              {results.map((r) => (
                <tr key={r.addr}>
                  <td>{r.addr}</td>
                  <td>{furnaceName(r.addr)}</td>
                  <td className={r.ok ? 'ok-cell' : 'bad-cell'}>{r.ok ? '成功' : '失败'}</td>
                  <td>
                    {r.errors?.length ? r.errors.join('; ') : r.mismatch?.length ? r.mismatch.join('; ') : r.run_text || '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </section>
      )}

      <section className="panel">
        <div className="panel-head">
          <h2>运行状态</h2>
          <span className="hint">{taskId ? `任务 #${taskId} · ${status || 'planned'}` : '尚未创建任务'}</span>
        </div>
        {liveRows.length === 0 ? (
          <p className="hint">点「刷新状态」读取各炉的当前段、运行状态与 PV/SV。</p>
        ) : (
          <div className="tbl-scroll">
            <table className="tbl">
            <thead>
              <tr><th>炉号</th><th>地址</th><th>段</th><th>状态</th><th>PV ℃</th><th>SV ℃</th><th>本段已运行</th></tr>
            </thead>
            <tbody>
              {liveRows.map((s) => (
                <tr key={s.addr}>
                  <td>{furnaceName(s.addr)}</td>
                  <td>{s.addr}</td>
                  <td>{s.step ?? '--'}</td>
                  <td>{s.run_text}</td>
                  <td>{s.pv}</td>
                  <td>{s.sv}</td>
                  <td>{s.elapsed_min != null ? `${s.elapsed_min} 分钟` : '--'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel-head">
          <h2>当前烧结工艺</h2>
          <span className="hint">
            每台炉子当前挂着的那份工艺，勾选后可以统一下发或启动
          </span>
          <span className="start-pick-actions">
            <button type="button" onClick={() => setCraftSel(crafts.map((r) => r.addr))}>
              全选
            </button>
            <button type="button" onClick={() => setCraftSel([])}>
              清空
            </button>
            <button type="button" onClick={loadCrafts}>刷新</button>
          </span>
        </div>

        <div className="pending-list">
          {[...crafts]
            .sort((x, y) => {
              const num = (addr) => {
                const m = String(furnaceName(addr)).match(/(\d+)/)
                return m ? Number(m[1]) : 999
              }
              return num(x.addr) - num(y.addr)
            })
            .map((r) => {
            const on = craftSel.includes(r.addr)
            const kind = r.status ? STATUS_KIND[r.status] || 'mute' : 'mute'
            return (
              <label key={r.addr} className={`pending-item ${on ? 'on' : ''}`}>
                <input
                  type="checkbox"
                  checked={on}
                  onChange={() =>
                    setCraftSel((cur) =>
                      cur.includes(r.addr) ? cur.filter((a) => a !== r.addr) : [...cur, r.addr]
                    )
                  }
                />
                <span className="pending-furnace">{furnaceName(r.addr)}</span>
                {r.taskId ? (
                  <span className="pending-meta">
                    任务 #{r.taskId} · {r.segs} 段 · {r.total ?? '?'} 分钟 · 峰值{' '}
                    {r.peak ?? '?'}℃
                  </span>
                ) : (
                  <span className="pending-meta">还没有创建工艺</span>
                )}
                <span className={`craft-status ${kind}`}>
                  {r.status ? STATUS_TEXT[r.status] || r.status : '无'}
                </span>
                {r.operator && <span className="pending-op">{r.operator}</span>}

                {r.taskId && (
                  <span className="craft-segs">
                    {segLines(r).map((x) => (
                      <span key={x.key} className="craft-seg">
                        <b>{x.text}</b>
                        <i>{x.sub}</i>
                      </span>
                    ))}
                  </span>
                )}
              </label>
            )
          })}
        </div>

        <div className="filters" style={{ marginTop: 12 }}>
          <button
            className="primary"
            onClick={dispatchPicked}
            disabled={busy || dispatchable.length === 0}
          >
            下发选中的 {dispatchable.length} 台
          </button>
          <button onClick={startPicked} disabled={busy || startable.length === 0}>
            启动选中的 {startable.length} 台
          </button>
          <span className="hint">
            下发只对「未下发」生效，启动只对「已下发 / 已暂停」生效
          </span>
        </div>
      </section>

      <section className="panel">
        <div className="panel-head"><h2>操作日志</h2></div>
        <pre className="log">{log.length ? log.join('\n') : '（暂无）'}</pre>
      </section>
    </div>
  )
}
