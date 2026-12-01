import React from 'react'
import { useStore } from '../store.jsx'

export default function DeviceCard({ addr }) {
  const { devices, latest, occupancy } = useStore()
  const occ = (occupancy || []).find((o) => o.addr === addr)
  const dev = devices.find((d) => d.addr === addr)
  const s = latest[addr]
  const online = Boolean(s && s.ok)

  return (
    <div className={`card ${online ? '' : 'card-offline'}`}>
      <div className="card-head">
        <span className="card-title">{dev?.furnace || dev?.name || `地址 ${addr}`}</span>
        <span className={`badge ${online ? 'badge-on' : 'badge-off'}`}>
          {online ? '在线' : '离线'}
        </span>
      </div>

      <div className="card-pv">
        {online ? Number(s.pv).toFixed(1) : '--'}
        <span className="unit">℃</span>
      </div>

      {occ && occ.occupied && (
        <div className="card-user">
          👤 {occ.operator === 'web' ? '网页操作' : occ.operator || '未登记'}
          {occ.phase === 'cooling' ? (
            <span className="card-user-sub"> · 降温中</span>
          ) : (
            occ.elapsed_min != null && <span className="card-user-sub"> · {occ.elapsed_min} 分钟</span>
          )}
        </div>
      )}

      <div className="card-rows">
        <div>
          <label>SV</label>
          <b>{online ? Number(s.sv).toFixed(1) : '--'}</b>
        </div>
        <div>
          <label>MV</label>
          <b>{online ? `${s.mv}%` : '--'}</b>
        </div>
        <div>
          <label>段</label>
          <b>{online ? s.step : '--'}</b>
        </div>
        <div>
          <label>状态</label>
          <b>{online ? ({ 0: '运行', 1: '停止', 2: '保持' }[s.run] ?? s.run) : '--'}</b>
        </div>
      </div>
    </div>
  )
}
