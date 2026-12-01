import { useEffect, useRef } from 'react'
import { startMock } from '../mock'

/**
 * 全应用只维持一条 SSE 连接。
 * - 自动重连（指数退避 1s → 30s）
 * - mock=1 时用本地演示数据顶替，便于前端独立开发
 */
export function useLiveStream(url, onBatch, { mock = false } = {}) {
  // 用 ref 保存最新回调，避免父组件每次渲染都触发重连
  const handler = useRef(onBatch)
  handler.current = onBatch

  useEffect(() => {
    if (mock) {
      const stop = startMock((batch) => handler.current?.(batch))
      return stop
    }

    let es
    let timer
    let attempt = 0
    let closed = false

    const connect = () => {
      if (closed) return
      es = new EventSource(url)

      es.onopen = () => {
        attempt = 0
      }

      es.onmessage = (evt) => {
        try {
          handler.current?.(JSON.parse(evt.data))
        } catch (e) {
          console.warn('SSE 数据解析失败', e)
        }
      }

      es.onerror = () => {
        es.close()
        const delay = Math.min(1000 * 2 ** attempt, 30000)
        attempt += 1
        timer = setTimeout(connect, delay)
      }
    }

    connect()

    return () => {
      closed = true
      es?.close()
      clearTimeout(timer)
    }
  }, [url, mock])
}
