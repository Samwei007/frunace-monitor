import React, { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'

export default function Door() {
  const [snap, setSnap] = useState(null)
  const [busy, setBusy] = useState(false)
  const [armed, setArmed] = useState(false)
  const [log, setLog] = useState([])
  const timer = useRef(null)

  const say = (m) => setLog((l) => [`${new Date().toLocaleTimeString()}  ${m}`, ...l].slice(0, 60))

  const load = async () => {
    try {
      setSnap(await api.doorStatus())
    } catch (e) {
      setSnap({ ok: false, error: e.message })
    }
  }

  useEffect(() => {
    load()
    timer.current = setInterval(load, 2000)
    return () => clearInterval(timer.current)
  }, [])

  const numOf = (d) => {
    const m = String(d.furnace || '').match(/(\d+)/)
    return m ? Number(m[1]) : 999
  }
  const doors = [...(snap?.doors || [])].sort((a, b) => numOf(a) - numOf(b))
  const safeTemp = snap?.safe_temp ?? 100
  const gangMoving = Boolean(snap?.gang?.moving)
  const runningCount = snap?.running_count || 0
  const gang = snap?.gang
  const holding = snap?.state?.phase === 'holding'

  const act = async (path, body, label) => {
    if (!armed) {
      say('✗ 请先勾选「我已确认现场安全」')
      return
    }
    setBusy(true)
    try {
      const r = await api.post(`/door/${path}`, { confirm: true, ...body })
      say(`→ ${label} 已下发，保持 ${r.hold} 秒`)
      setTimeout(load, 600)
    } catch (e) {
      const p = e.payload
      if (p?.hot) {
        say(`✗ 被拒绝：${p.hot.map((h) => `${h.addr}号=${h.pv}℃`).join(', ')}`)
      } else {
        say(`✗ ${label}：${e.message}`)
      }
    } finally {
      setBusy(false)
    }
  }

  const hotFurnaces = (snap?.doors || []).filter((d) => d.pv != null && d.pv >= safeTemp)

  const actAllOpen = () => {
    if (hotFurnaces.length > 0) {
      const list = hotFurnaces.map((d) => `${d.furnace}=${d.pv}℃`).join('，')
      if (!window.confirm(`${hotFurnaces.length} 台炉子温度 ≥ ${safeTemp}℃：\n${list}\n\n全部开门会把它们的门也一起打开，确认继续？`)) {
        return
      }
    }
    act('all', { action: 'open', force: hotFurnaces.length > 0 }, '全部开门')
  }

  return (
    <div className="stack">
      <div className="door-notice">
        <div className="door-notice-icon">⚠️</div>
        <div className="door-notice-body">
          <b>使用前请把炉门开关拨到「中间位置」</b>
          <p>
            每个炉门旁的三档开关（开 / 中 / 关），只有<b>中间位置</b>才接受本页面的远程指令。
            拨在「开」或「关」档时，门由面板开关直接控制，<b>点本页按钮不会有反应</b>。
          </p>
          <p className="door-notice-sub">
            操作顺序：开关拨到中间 → 勾选下方「我已确认现场安全」→ 点开/关门
          </p>
        </div>
      </div>

      <section className="panel">
        <div className="panel-head">
          <h2>单炉炉门</h2>
          <span className="hint">
            {gangMoving
              ? `总控执行中，剩余 ${snap.gang?.op_remain}s`
              : runningCount
              ? `${runningCount} 个门正在动作（可继续操作其它门）`
              : '运行中 = 烧结工艺已启动（与门电机状态无关）'}
          </span>
        </div>

        {!snap?.ok && <div className="warn">后端未连接：{snap?.error || '未知'}</div>}

        <div className="filters" style={{ marginBottom: 12 }}>
          <label className="chk">
            <input type="checkbox" checked={armed} onChange={(e) => setArmed(e.target.checked)} />
            我已确认现场安全（门区无人、门体无卡阻）
          </label>
        </div>

        <div className="door-grid">
          {doors.map((d) => {
            const hot = d.pv != null && d.pv >= safeTemp
            const moving = d.open_active || d.close_active
            const programRun = d.run === 0        // 0=运行 1=停止 2=保持
            const programHold = d.run === 2
            return (
              <div key={d.addr} className={`door-card ${d.online ? '' : 'off'} ${moving ? 'moving' : ''}`}>
                <div className="door-head">
                  <span className="door-name">{d.furnace}</span>
                  <span className="door-addr">地址 {d.addr}</span>
                </div>
                <div className={`door-pv ${hot ? 'hot' : ''}`}>
                  {d.pv == null ? '离线' : `${d.pv} ℃`}
                </div>
                <div className={`door-state ${programRun ? 'running' : programHold ? 'holding' : ''}`}>
                  {!d.online ? '离线' : programRun ? '运行中' : programHold ? '保持' : '停止'}
                </div>
                <div className="door-actions">
                  <button
                    onClick={() => act('one', { furnace: Number(String(d.furnace).replace(/\D/g, '')), action: 'open' }, `${d.furnace} 开门`)}
                    disabled={!d.online || hot || d.moving || gangMoving}
                  >
                    开
                  </button>
                  <button
                    onClick={() => act('one', { furnace: Number(String(d.furnace).replace(/\D/g, '')), action: 'close' }, `${d.furnace} 关门`)}
                    disabled={!d.online || d.moving || gangMoving}
                  >
                    关
                  </button>
                </div>
                {hot && <div className="door-warn">≥{safeTemp}℃ 禁止开门</div>}
              </div>
            )
          })}
        </div>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h2>总控（254 板）</h2>
          <span className="hint">对全部 8 个门同时动作，会覆盖单炉状态</span>
        </div>

        <div className="filters">
          <button
            className="danger"
            onClick={() => actAllOpen()}
            disabled={gangMoving || runningCount > 0}
          >
            全部炉门打开
          </button>
          <button onClick={() => act('all', { action: 'close' }, '全部关门')} disabled={gangMoving || runningCount > 0}>
            全部炉门关闭
          </button>
          <span className="hint">
            保持 30 秒后自动断电
            {runningCount > 0 && ` · 有 ${runningCount} 个门正在单独动作，需等待结束`}
          </span>
        </div>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h2>操作日志</h2>
        </div>
        <pre className="log">{log.length ? log.join('\n') : '（暂无）'}</pre>
      </section>
    </div>
  )
}
