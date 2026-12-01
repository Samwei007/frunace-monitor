import React, { useEffect, useState } from 'react'
import { api } from '../api.js'

export default function Login({ onLogin, feishu: feishuProp }) {
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  // null = 还没查到；{enabled} = 已查到
  const [feishu, setFeishu] = useState(() =>
    feishuProp ? { enabled: Boolean(feishuProp.enabled) } : null
  )
  const [feishuErr, setFeishuErr] = useState('')

  const loadFeishu = () => {
    api.auth
      .feishuStatus()
      .then((d) => setFeishu({ enabled: Boolean(d?.enabled) }))
      .catch(() => setFeishu({ enabled: false, failed: true }))
  }

  useEffect(() => {
    if (!feishuProp) loadFeishu()

    // 飞书回调失败时会带 ?feishu_error=xxx 跳回来
    const q = new URLSearchParams(window.location.search)
    const fe = q.get('feishu_error')
    if (fe) {
      const map = {
        state: '飞书登录已过期（可能停留太久或重复打开），请重新点击登录',
        code: '飞书授权码已失效，请重新点击登录',
        denied: '你取消了飞书授权，可重新登录',
        nocode: '飞书没有返回授权码，请重新登录',
        noconf: '飞书登录还未配置，请联系管理员',
      }
      setFeishuErr(map[fe] || '飞书登录失败，请重试')
      // 清掉地址栏参数，刷新不再重复提示
      window.history.replaceState({}, '', window.location.pathname)
    }
  }, [])

  const submit = async (e) => {
    e.preventDefault()
    if (busy) return
    setBusy(true)
    setErr('')
    try {
      await api.auth.login(username.trim(), password)
      onLogin()
    } catch (e2) {
      setErr(e2.message || '登录失败')
      setPassword('')
    } finally {
      setBusy(false)
    }
  }

  const loginWithFeishu = () => {
    setFeishuErr('')
    if (feishu === null) {
      // 状态还没查到（网络慢时常见），别急着报"未配置"
      setFeishuErr('正在检查飞书登录状态，请稍候再点一次')
      loadFeishu()
      return
    }
    if (!feishu.enabled) {
      setFeishuErr(
        feishu.failed
          ? '无法连接服务器，检查网络后重试'
          : '飞书登录还没配置，请联系管理员'
      )
      loadFeishu()
      return
    }
    // 局域网/内网访问时，把当前地址带过去；飞书回调完成后会带票据跳回这里
    const origin = window.location.origin
    const isPublic =
      origin === 'https://matpilot.top' ||
      origin === 'https://www.matpilot.top' ||
      origin === 'https://v6.matpilot.top'
    const url = isPublic
      ? api.auth.feishuStart()
      : api.auth.feishuStart() + '?return=' + encodeURIComponent(origin)
    window.location.href = url
  }

  const feishuLabel =
    feishu === null
      ? '正在检查飞书登录…'
      : feishu.enabled
      ? '使用飞书账号登录'
      : '使用飞书账号登录'

  return (
    <div className="login-wrap">
      <form className="login-card" onSubmit={submit}>
        <div className="login-brand">烧结炉温度监控</div>
        <div className="login-sub">请登录后使用</div>

        <button
          type="button"
          className="feishu-btn"
          onClick={loginWithFeishu}
          disabled={feishu === null}
        >
          {feishuLabel}
        </button>
        {feishuErr && <div className="login-err">{feishuErr}</div>}

        <div className="login-divider">
          <span>或使用本地账号</span>
        </div>

        <label className="login-field">
          <span>用户名</span>
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            autoFocus
          />
        </label>

        <label className="login-field">
          <span>密码</span>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
        </label>

        {err && <div className="login-err">{err}</div>}

        <button className="login-btn" type="submit" disabled={busy}>
          {busy ? '登录中…' : '登录'}
        </button>
      </form>
    </div>
  )
}
