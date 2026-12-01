// 演示数据：不接后端也能看界面（URL 加 ?mock 即可）
// 模拟 7 路通道从室温按各自目标温度升温，然后保温
const ADDRS = [2, 3, 4, 5, 6, 7, 8]
const TARGETS = { 2: 1200, 3: 900, 4: 850, 5: 800, 6: 875, 7: 925, 8: 600 }

export function startMock(onBatch) {
  const t0 = Date.now()
  const timer = setInterval(() => {
    const now = Date.now()
    const minutes = (now - t0) / 60000
    const samples = ADDRS.map((addr, i) => {
      const target = TARGETS[addr]
      const rampMin = 40
      const pv = Math.min(target, 25 + (minutes / rampMin) * (target - 25))
      const wobble = Math.sin(now / 7000 + i) * 1.2
      const atTarget = pv >= target - 0.5
      return {
        addr,
        pv: +(pv + wobble).toFixed(1),
        sv: +target.toFixed(1),
        mv: atTarget ? 28 + ((i * 3) % 6) : 62,
        step: atTarget ? 2 : 1,
        run: 0,
        ok: 1,
      }
    })
    onBatch({ ts: now, samples })
  }, 1000)
  return () => clearInterval(timer)
}
