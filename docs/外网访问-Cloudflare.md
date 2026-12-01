# 外网访问（Cloudflare Tunnel）

> 现状：IPv4 和 IPv6 都能访问 `https://matpilot.top`。

## 一、为什么用隧道

车间上网靠手机热点，出口是运营商 CGNAT，**没有公网 IPv4**，端口映射做不了。

原来的 IPv6 直连方案只能让有 IPv6 的人访问。改用 Cloudflare Tunnel 后：

```
用户（IPv4 / IPv6 都行）
   │  HTTPS
   ▼
Cloudflare 边缘节点
   │  隧道（工控机主动连出，QUIC）
   ▼
工控机 cloudflared → 127.0.0.1:8010 → sinter_api.py
```

**工控机不需要公网 IP，也不需要动态 DNS。**

## 二、当前架构

```
matpilot.top      CNAME → 35d3993b-...cfargotunnel.com（橙色云，已代理）
www.matpilot.top  CNAME → 同上

隧道 furnace      2 条 QUIC 连接（lax10 / lax13）
源站              http://127.0.0.1:8010
证书              Cloudflare 边缘证书（*.matpilot.top，2027-02-23）
```

## 三、文件位置

| 文件 | 作用 |
|---|---|
| `deploy/cloudflared/cloudflared.exe` | 隧道程序 |
| `deploy/cloudflared/config.yml` | 隧道配置（域名 → 8010） |
| `C:\Users\admin\.cloudflared\cert.pem` | 账号凭据（授权时生成） |
| `C:\Users\admin\.cloudflared\35d3993b-....json` | 隧道凭据 |
| `data/cloudflared.log` | 运行日志 |

开机自启：启动文件夹 `FurnaceTunnel.lnk`

## 四、日常运维

### 查看隧道状态

```powershell
cd D:\hukaijia\code\furnace\deploy\cloudflared
.\cloudflared.exe tunnel info furnace
```

正常会看到 `CONNECTIONS` 列的 1xlax09 等边缘节点。

### 重启隧道

```powershell
Get-Process cloudflared | Stop-Process -Force
# 然后重新运行，或注销重登
.\cloudflared.exe tunnel --config config.yml run furnace
```

### 看日志

```powershell
Get-Content D:\hukaijia\code\furnace\data\cloudflared.log -Tail 30
```

## 五、已退役的组件

改用隧道后，这些不再需要（文件保留，随时可恢复）：

| 组件 | 原作用 | 状态 |
|---|---|---|
| **Caddy** | 本地 HTTPS 反代（80/443） | 已停，启动项移到 `deploy/retired/` |
| **DDNS 守护** | 追踪变化的 IPv6 | 已停，启动项已移出 |
| **FurnaceDDNS 任务** | 每小时兜底更新 | 已删除 |
| **DNSPod Token** | 更新 DNSPod 解析 | 已失效（DNS 已迁到 Cloudflare） |

恢复方法：把 `deploy/retired/` 里的 `.lnk` 复制回启动文件夹。

## 六、访问方式对照

| 场景 | 地址 | 说明 |
|---|---|---|
| 外网（IPv4/IPv6） | `https://matpilot.top` | Cloudflare 隧道 |
| 车间局域网 | `http://192.168.0.2:8010` | 直连后端 |
| 同一热点 | `http://<主机热点IP>:8010` | 直连后端 |

> 注意：本地 HTTPS（443）已随 Caddy 一起停掉，局域网内请用 `http://` 加 8010 端口。

## 七、建议开启的设置

**① Always Use HTTPS**

Cloudflare 控制台 → SSL/TLS → Edge Certificates → **Always Use HTTPS** → 开启

现在 `http://matpilot.top` 返回 200（不跳转），开了之后会 301 到 HTTPS。

**② Cloudflare Access（可选，双因子）**

Zero Trust → Access → Applications → 添加 `matpilot.top`
→ 策略：只允许指定邮箱，CF 发验证码。

等于在登录之上再加一层邮箱验证。

## 八、故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 502 / 1033 | 隧道没连上 | 检查 cloudflared 进程 |
| 521 / 522 | 源站 8010 没起来 | 检查 sinter_api |
| 页面能开但数据不刷新 | SSE 被缓冲 | 已实测正常；若复现，检查 CF 是否开了某些缓冲优化 |
| 局域网打不开 https | Caddy 已停 | 改用 `http://IP:8010` |
| 证书错误 | 边缘证书未签发 | 等 15 分钟~24 小时 |

## 九、成本

```
Cloudflare Tunnel   免费
边缘证书            免费
出口带宽            走现有热点
合计                0 元/月
```

代价：流量绕行 Cloudflare 境外节点，国内访问延迟约 100–300ms（实测 1–2 秒首屏）。
