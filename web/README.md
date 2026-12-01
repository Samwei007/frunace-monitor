# furnace-web（React 前端）

烧结炉温度监控的前端。React 18 + Vite 5 + ECharts。

## 快速开始

```bash
cd web
pnpm install
pnpm dev            # http://localhost:5173
```

**没有后端也能看界面**——加 `?mock` 参数用演示数据：

```
http://localhost:5173/?mock
```

## 构建

```bash
pnpm run build      # 产物在 dist/
pnpm run preview    # 本地预览构建产物（4173）
```

生产环境把 `dist/` 交给 FastAPI 托管（`app.mount("/", StaticFiles(directory="web/dist", html=True))`），
或由 nginx 托管并把 `/api` 反代到 8010。

## 与后端的接口契约

### SSE：`GET /api/live`

`Content-Type: text/event-stream`，**每秒一条**，一条包含全部通道：

```json
{
  "ts": 1763366400000,
  "samples": [
    { "addr": 4, "pv": 925.0, "sv": 925.0, "mv": 30, "step": 4, "run": 0, "ok": 1 },
    { "addr": 5, "pv": 875.0, "sv": 875.0, "mv": 31, "step": 4, "run": 0, "ok": 1 }
  ]
}
```

注意：

- `addr` 是 AIBUS 地址（1–8）
- `pv`/`sv` 是**已按 dPt 换算过的摄氏度**，前端不再做除法
- `mv` 是整数百分比
- `run`：0=运行 1=停止 2=保持
- `ok=0` 表示这一轮通讯失败，前端显示为离线/断点

### 其它

| 接口 | 返回 |
|---|---|
| `GET /api/devices` | `[{addr, name, online}]` |
| `GET /api/history?addr=&from=&to=&step=` | `{points:[{ts,pv,sv}]}` |
| `GET /api/runs` | `{items:[{id,addr,started_at,ended_at,peak_pv,status}]}` |
| `GET /api/runs/{id}/curve.png` | PNG 曲线图 |

## 目录

```
src/
├─ main.jsx              入口
├─ App.jsx               路由 + 布局
├─ api.js                接口封装
├─ store.jsx             Context：devices / latest / series / status
├─ mock.js               演示数据
├─ hooks/useLiveStream.js   SSE + 指数退避重连 + mock 分支
├─ components/
│  ├─ LiveChart.jsx      多通道实时曲线
│  └─ DeviceCard.jsx     单通道卡片
└─ pages/
   ├─ Dashboard.jsx      实时看板
   ├─ History.jsx        历史回放 + CSV 导出
   └─ Runs.jsx           炉次列表 + 曲线图
```

## 几个实现要点

**1. SSE 回调不能进 `useEffect` 依赖**

`useLiveStream` 用 `useRef` 保存最新的 `onBatch`，否则父组件每次渲染都会断开重连。

**2. 环形缓冲**

`store.jsx` 里每条曲线只保留最近 900 点（15 分钟），超出窗口的老点会被裁掉，避免长时间运行内存膨胀。

**3. `EventSource` 遇 4xx 会永久停止重试**

所以后端 `/api/live` 必须返回 200 + `text/event-stream`；代理层（Vite/nginx）不要缓冲该响应，否则前端收不到增量。

**4. 历史数据降采样在后端做**

前端不做抽稀。`step` 参数直接决定后端查哪张表（5s / 1min / 1h），返回点数控制在 2 万以内。

**5. 打包体积**

echarts 占了大头（当前 1.2 MB / gzip 408 KB）。若嫌大，可改成按需引入：

```js
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, LegendComponent, DataZoomComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
echarts.use([LineChart, GridComponent, TooltipComponent, LegendComponent, DataZoomComponent, CanvasRenderer])
```
