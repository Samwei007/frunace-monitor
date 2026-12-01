import React, { useCallback, useEffect, useState } from 'react'
import { NavLink, Route, Routes } from 'react-router-dom'
import { StoreProvider, useStore } from './store.jsx'
import { api } from './api.js'
import Dashboard from './pages/Dashboard.jsx'
import History from './pages/History.jsx'
import Program from './pages/Program.jsx'
import Door from './pages/Door.jsx'
import Login from './pages/Login.jsx'
import ErrorBoundary from './components/ErrorBoundary.jsx'

function TopBar({ onLogout, me }) {
  const { status, onlineCount, lastTs, mock } = useStore()
  const color = status === 'open' ? '#16a34a' : '#dc2626'
  return (
    <header className="topbar">
      <div className="brand">烧结炉温度监控</div>
      <div className="meta">
        {mock && <span className="tag tag-mock">演示数据</span>}
        <span className="dot" style={{ background: color }} />
        <span>{status === 'open' ? '采集中' : '未连接'}</span>
        <span className="sep">|</span>
        <span>在线 {onlineCount}</span>
        <span className="sep hide-mobile">|</span>
        <span className="hide-mobile">
          最后采样 {lastTs ? new Date(lastTs).toLocaleTimeString() : '--'}
        </span>
        {me?.name && (
          <>
            <span className="sep">|</span>
            <span className="user-tag">
              {me.source === 'feishu' ? '飞书 · ' : ''}
              {me.name}
            </span>
          </>
        )}
        <span className="sep">|</span>
        <button className="logout-btn" onClick={onLogout}>
          退出登录
        </button>
      </div>
    </header>
  )
}

function SideNav() {
  return (
    <nav className="sidenav">
      <NavLink to="/" end>
        实时看板
      </NavLink>
      <NavLink to="/history">历史回放</NavLink>
      <NavLink to="/program">烧结程序</NavLink>
      <NavLink to="/door">炉门控制</NavLink>
    </nav>
  )
}

export default function App() {
  // null = 检查中, false = 未登录, true = 已登录
  const [authed, setAuthed] = useState(null)
  const [me, setMe] = useState(null)
  const [boot, setBoot] = useState(null)

  useEffect(() => {
    let alive = true

    // 飞书登录成功后会用 ?feishu_ticket=xxx 跳回来，
    // 在这里用同源请求把票据换成会话（不依赖跨站跳转时设置的 Cookie）
    const q = new URLSearchParams(window.location.search)
    const ticket = q.get('feishu_ticket')

    const boot = async () => {
      if (ticket) {
        try {
          await api.auth.exchange(ticket)
        } catch {
          /* 票据失效就走普通未登录流程 */
        }
        window.history.replaceState({}, '', window.location.pathname)
      }
      try {
        const b = await api.bootstrap()
        if (!alive) return
        setBoot(b)
        if (b?.user) {
          setMe(b.user)
          setAuthed(true)
        } else {
          setAuthed(false)
        }
      } catch {
        if (alive) setAuthed(false)
      }
    }

    boot()

    const onExpired = () => setAuthed(false)
    window.addEventListener('auth-expired', onExpired)
    return () => {
      alive = false
      window.removeEventListener('auth-expired', onExpired)
    }
  }, [])

  const refreshMe = useCallback(async () => {
    try {
      const d = await api.auth.me()
      setMe(d)
      return true
    } catch {
      return false
    }
  }, [])

  const onLogin = async () => {
    // 登录后用一次 bootstrap 拿全首屏数据（省掉 me/furnaces/occupancy 三次往返）
    try {
      const b = await api.bootstrap()
      setBoot(b)
      setMe(b?.user || null)
    } catch {
      await refreshMe()
    }
    setAuthed(true)
  }

  const logout = async () => {
    try {
      await api.auth.logout()
    } catch {
      /* 忽略 */
    }
    setAuthed(false)
  }

  if (authed === null) {
    return <div className="boot">正在检查登录状态…</div>
  }

  if (!authed) {
    return <Login onLogin={onLogin} feishu={boot?.feishu} />
  }

  return (
    <StoreProvider initial={boot}>
      <div className="layout">
        <SideNav />
        <div className="main">
          <TopBar onLogout={logout} me={me} />
          <main className="content">
            <ErrorBoundary>
              <Routes>
                <Route path="/" element={<Dashboard />} />
                <Route path="/history" element={<History />} />
                <Route path="/program" element={<Program />} />
                <Route path="/door" element={<Door />} />
              </Routes>
            </ErrorBoundary>
          </main>
        </div>
      </div>
    </StoreProvider>
  )
}
