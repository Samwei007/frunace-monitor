// 所有后端接口的封装。
// 约定：
//   - 所有请求都带 Cookie（credentials: 'include'），后端用 sid 判断登录态
//   - 除 /auth/* 外，任何接口返回 401 都会派发 auth-expired 事件，由 App 跳回登录页
const BASE = '/api'

function onUnauthorized(path) {
  if (path.startsWith('/auth/')) return
  window.dispatchEvent(new Event('auth-expired'))
}

async function getJSON(path) {
  const res = await fetch(BASE + path, {
    credentials: 'include',
    headers: { Accept: 'application/json' },
  })
  if (res.status === 401) {
    onUnauthorized(path)
    throw new Error('未登录或会话已过期')
  }
  if (!res.ok) {
    const txt = await res.text().catch(() => '')
    throw new Error(`${path} -> HTTP ${res.status} ${txt.slice(0, 120)}`)
  }
  return res.json()
}

async function postJSON(path, body) {
  const res = await fetch(BASE + path, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
    body: JSON.stringify(body ?? {}),
  })
  const text = await res.text().catch(() => '')
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = { raw: text }
  }
  if (res.status === 401) {
    onUnauthorized(path)
    const err = new Error(data?.error || '未登录或会话已过期')
    err.payload = data
    err.status = 401
    throw err
  }
  if (!res.ok) {
    const err = new Error(data?.error || `HTTP ${res.status}`)
    err.payload = data
    err.status = res.status
    throw err
  }
  return data
}

export const api = {
  // ---- 登录
  auth: {
    login: (username, password) => postJSON('/auth/login', { username, password }),
    logout: () => postJSON('/auth/logout', {}),
    me: () => getJSON('/auth/me'),
    feishuStatus: () => getJSON('/auth/feishu/status'),
    feishuStart: () => '/api/auth/feishu/start',
    exchange: (ticket) => postJSON('/auth/feishu/exchange', { ticket }),
  },

  bootstrap: () => getJSON('/bootstrap'),
  health: () => getJSON('/health'),
  devices: () =>
    getJSON('/furnaces').then((d) => (Array.isArray(d) ? d : d?.furnaces || [])),
  furnaces: () => getJSON('/furnaces'),
  map: () => getJSON('/map'),

  records: (addr) => getJSON('/records' + (addr ? `?addr=${addr}` : '')),
  history: ({ addr, from, to, step = 5 }) =>
    getJSON(`/history?addr=${addr}&from=${from}&to=${to}&step=${step}`),

  // ---- 烧结任务
  createTask: (spec) => postJSON('/tasks', spec),
  taskAction: (id, action, body = {}) => postJSON(`/tasks/${id}/${action}`, body),
  task: (id) => getJSON(`/tasks/${id}`),
  taskStatus: (id) => getJSON(`/tasks/${id}/status`),
  tasks: () => getJSON('/tasks'),

  // ---- 工步模板
  profiles: () => getJSON('/profiles'),
  saveProfile: (body) => postJSON('/profiles', body),
  deleteProfile: (id) =>
    fetch(`/api/profiles/${id}`, { method: 'DELETE', credentials: 'include' }).then((r) => {
      if (!r.ok) throw new Error(`删除失败 HTTP ${r.status}`)
      return r.json()
    }),

  // ---- 炉门
  post: (path, body) => postJSON(path, body),
  occupancy: () => getJSON('/occupancy'),
  doorStatus: () => getJSON('/door/status'),
  doorAction: (action, body = {}) => postJSON(`/door/${action}`, body),
}

// SSE 地址：EventSource 会自动带上同源 Cookie
export const liveUrl = () => `${BASE}/live`
