# 外网访问方案 A：WireGuard VPN

> 目标：外网用户在浏览器打开 `http://10.8.0.2:5173`，看到烧结炉控制页面。
> 前提：车间能访问外网（已验证：工控机可连 baidu:443）。

## 架构

```
外网用户 ──① 连 VPN ──▶ 云服务器（公网 IP, UDP 51820）
                              │ ② 加密隧道
                              ▼
                       工控机 10.8.0.2（主动连出，不用开端口）
                              │
                              ▼
                    http://10.8.0.2:5173  ← 炉子控制页面
```

**关键点**：工控机是主动连出去的一方，所以

- 不需要公网 IP
- 不需要路由器端口映射
- 车间防火墙不用开任何入站端口

## 网段规划

| 角色 | VPN 地址 | 说明 |
|---|---|---|
| 云服务器 | `10.8.0.1` | WireGuard 服务端 |
| 工控机 | `10.8.0.2` | 跑烧结炉系统 |
| 用户 | `10.8.0.11` 起 | 每人一个 |

**用户只能看到 `10.8.0.2` 这一台**，看不到车间里其它设备。

---

## 第 1 步：准备云服务器

| 项 | 建议 |
|---|---|
| 配置 | 1 核 1G 足够（只做转发） |
| 系统 | Ubuntu 22.04 / Debian 12 |
| 带宽 | 1–2 Mbps 够用（页面很小，SSE 数据量少） |
| 价格 | 轻量应用服务器约 60–100 元/月 |
| 必须 | **有公网 IP** |

国内厂商（阿里云/腾讯云/华为云）需要**备案**才能用 80/443；但 WireGuard 走 **UDP 51820**，一般不需要备案。

---

## 第 2 步：生成配置

在**工控机**上执行（把 `203.0.113.10` 换成你的服务器公网 IP）：

```powershell
cd D:\hukaijia\code\furnace\deploy\vpn
C:\ProgramData\miniconda3\python.exe gen-configs.py --endpoint 203.0.113.10 --users "张工,李工,王工"
```

生成到 `out/`：

| 文件 | 用途 |
|---|---|
| `server-wg0.conf` | 给云服务器 |
| `pc-furnace.conf` | 给工控机 |
| `user-张工.conf` 等 | 给每位同事 |
| `keys.txt` | 公钥清单（留着备份） |

> ⚠️ `out/` 里是**私钥**，不要发到群里、不要提交到 git。

---

## 第 3 步：部署服务端

1. 把 `server-wg0.conf` 和 `server-setup.sh` 上传到服务器（同一目录）
2. 登录服务器执行：

```bash
sudo bash server-setup.sh
```

脚本会：安装 WireGuard → 开启 IP 转发 → 装配置 → 放行 UDP 51820 → 启动服务。

3. **去云厂商控制台的安全组放行 UDP 51820**（这一步只能手动点）

4. 确认公网 IP：

```bash
curl -s ifconfig.me ; echo
```

必须和配置里的 `Endpoint` 一致。不一致就重新跑一次 `gen-configs.py`。

---

## 第 4 步：配置工控机

**需要管理员权限**（当前会话不是管理员，所以这一步要你手动做）。

1. 安装 WireGuard：

```powershell
winget install --id WireGuard.WireGuard -e
```

或从 https://www.wireguard.com/install/ 下载安装。

2. **以管理员身份**打开 PowerShell，执行：

```powershell
cd D:\hukaijia\code\furnace\deploy\vpn
powershell -ExecutionPolicy Bypass -File .\apply-pc-config.ps1 -Config .\out\pc-furnace.conf
```

3. 验证网卡出现：

```powershell
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like "10.8.0.*" }
# 应显示 10.8.0.2
```

---

## 第 5 步：用户连接

1. 安装 WireGuard 客户端（Windows / macOS / 手机都有）
2. 导入对应的 `user-XXX.conf`
3. 点「连接」
4. 浏览器打开 **http://10.8.0.2:5173**

---

## 第 6 步：验证

**在工控机上**：

```powershell
# 隧道是否通
ping 10.8.0.1

# Web 服务是否监听在所有网卡
Get-NetTCPConnection -LocalPort 5173 -State Listen | Select LocalAddress
# 应该是 0.0.0.0
```

**在用户机器上**（连上 VPN 后）：

```powershell
ping 10.8.0.2
Test-NetConnection 10.8.0.2 -Port 5173
# TcpTestSucceeded : True
```

浏览器打开 `http://10.8.0.2:5173` 即可。

---

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 连了 VPN 但 ping 不通 10.8.0.2 | 服务端没开 IP 转发 | `sysctl net.ipv4.ip_forward` 应为 1 |
| 握手成功但访问超时 | 云安全组没放行 UDP 51820 | 控制台放行 |
| 隧道几分钟就断 | NAT 超时 | 配置里 `PersistentKeepalive = 25` 别删 |
| 工控机上网变慢或断 | 客户端 `AllowedIPs` 写成了 `0.0.0.0/0` | 必须只写 `10.8.0.0/24` |
| 页面能开但数据不刷新 | 防火墙拦了 8010 | 后端只被本机代理访问，正常不该有问题；检查 Windows 防火墙 |

**查看握手状态**（服务器上）：

```bash
wg show
# 每个 peer 的 latest handshake 应该是几十秒内
```

---

## 安全须知

**这套系统目前没有任何登录验证**——能连上 VPN 的人，打开页面就能：

- 下发烧结程序
- 启动/停止炉子
- 开关炉门

所以：

1. **VPN 配置就是唯一凭证**，`out/` 里的 `.conf` 文件等同于钥匙，不要外传
2. 建议**尽快加网页登录**（只读/操作两级权限），我可以实现
3. 离职人员要**及时删除其 peer**（见下）

---

## 运维命令

### 新增用户

```powershell
# 重新生成（会覆盖所有配置，需要重新分发）
C:\ProgramData\miniconda3\python.exe gen-configs.py --endpoint <IP> --users "张工,李工,王工,新同事"
```

### 查看谁在线（服务器上）

```bash
wg show
```

### 踢掉某个用户

编辑服务器 `/etc/wireguard/wg0.conf`，删掉对应 `[Peer]` 段，然后：

```bash
sudo wg syncconf wg0 <(wg-quick strip wg0)
```

---

## 当前进度

| 步骤 | 状态 |
|---|---|
| 生成密钥与配置 | ✅ 已完成（`out/`，Endpoint 是占位 IP，需替换） |
| 服务端一键脚本 | ✅ 已完成（`server-setup.sh`） |
| 工控机安装脚本 | ✅ 已完成（`apply-pc-config.ps1`） |
| 云服务器 | ⬜ **待采购** |
| 服务端部署 | ⬜ 待执行 |
| 工控机装 WireGuard | ⬜ 需要管理员权限 |
| 客户端分发 | ⬜ 待执行 |
