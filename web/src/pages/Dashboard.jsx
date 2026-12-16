import React from 'react'
import LiveChart from '../components/LiveChart.jsx'
import { useIsMobile } from '../useViewport.js'
import DeviceCard from '../components/DeviceCard.jsx'
import { useStore } from '../store.jsx'

const phaseText = (ph) =>
  ph === 'cooling' ? '降温中' : ph === 'panel' ? '面板运行' : '运行中'

function userLabel(o) {
  if (!o) return '未登记'
  if (o.operator === 'web') return '网页操作'
  return o.operator || '未登记'
}

export default function Dashboard() {
  const isMobile = useIsMobile()
  const { devices, occupancy } = useStore()
  const list = devices.length ? devices : [2, 3, 4, 5, 6, 7, 8].map((addr) => ({ addr }))

  // 有任务在跑，或温控表本身在运行
  const active = (occupancy || []).filter((o) => o.occupied)

  return (
    <div className="stack">
      {active.length > 0 && (
        <section className="panel">
          <div className="panel-head">
            <h2>当前运行 · 谁在用</h2>
            <span className="hint">共 {active.length} 台</span>
          </div>

          <div className="occ-list">
            {active.map((o) => (
              <div className="occ-item" key={o.addr}>
                <div className="occ-furnace">{o.furnace}</div>
                <div className="occ-user">
                  👤 {userLabel(o)}
                  <span className={`occ-phase ${o.phase || ''}`}>{phaseText(o.phase)}</span>
                </div>
                <div className="occ-meta">
                  {o.pv != null ? `${o.pv}℃` : '--'}
                  {o.phase === 'running' && o.elapsed_min != null && ` · 已运行 ${o.elapsed_min} 分钟`}
                  {o.phase === 'cooling' && ' · 待降到 100℃ 释放'}
                  {o.peak_temp != null && ` · 峰值 ${o.peak_temp}℃`}
                </div>

                {Array.isArray(o.profile) && o.profile.length > 0 && (
                  <div className="occ-prog">
                    {o.profile.map((s, i) => {
                      const same = Math.abs(Number(s.target) - Number(s.start)) < 0.05
                      return (
                        <span key={i} className="craft-seg">
                          <b>{same ? `${s.target}℃` : `${s.start}→${s.target}℃`}</b>
                          <i>
                            {same
                              ? `保 ${s.hold} min`
                              : `${s.rate}℃/min${Number(s.hold) > 0 ? ` · 保 ${s.hold} min` : ''}`}
                          </i>
                        </span>
                      )
                    })}
                    {o.program_source === 'panel' && (
                      <span className="occ-prog-tag">面板程序</span>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        </section>
      )}

      <div className="cards">
        {list.map((d) => (
          <DeviceCard key={d.addr} addr={d.addr} />
        ))}
      </div>

      <section className="panel">
        <div className="panel-head">
          <h2>实时曲线（最近 15 分钟）</h2>
        </div>
        <LiveChart height={isMobile ? 260 : 420} />
      </section>
    </div>
  )
}
