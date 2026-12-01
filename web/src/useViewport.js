import { useEffect, useState } from 'react'

// 判断是否手机屏幕（默认 768px 断点）
export function useIsMobile(bp = 768) {
  const [isMobile, setIsMobile] = useState(
    () => typeof window !== 'undefined' && window.innerWidth <= bp
  )

  useEffect(() => {
    const onResize = () => setIsMobile(window.innerWidth <= bp)
    window.addEventListener('resize', onResize)
    window.addEventListener('orientationchange', onResize)
    return () => {
      window.removeEventListener('resize', onResize)
      window.removeEventListener('orientationchange', onResize)
    }
  }, [bp])

  return isMobile
}
