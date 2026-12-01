# 外网访问（IPv6 直连）

> 已验证：用手机蜂窝流量打开 `http://[2409:8950:...]:8010` 能出登录页。

## 一、为什么 IPv6 能通而 IPv4 不行

| | IPv4 | IPv6 |
|---|---|---|
| 地址 | 出口 `223.104.132.96` 是运营商 **CGNAT 共享池** | 本机直接拿到 `2409:8950:...::/64` 公网地址 |
| NAT | 两层（热点 + 运营商） | **无 NAT** |
| 端口映射 | ❌ 不可能 | 不需要 |

移动网络给了真正的公网 IPv6，所以**不需要做任何端口映射**。

## 二、当前可访问地址

```
http://[2409:8950:7ce:643:23b2:42fc:7b08:9bb8]:8010
```

查看当前地址：

```powershell
cd D:\hukaijia\code\furnace\python
C:\ProgramData\miniconda3\python.exe net_info.py
```

输出会标出「★ 推荐」的那个（稳定地址）和「临时」的（会轮换）。

## 三、问题：地址会变

移动网络每次重连，`/64` 前缀可能变化（`2409:8950:7ce:643` 这段）。

所以要配 **DDNS**：把当前 IPv6 自动同步到一个固定域名。

## 四、DDNS：四种可选方案

DuckDNS 在国内登录困难，已不推荐。下面几种都能用：

| 方案 | 需要域名 | 费用 | 国内可用 | 适用 |
|---|---|---|---|---|
| **DNSPod（腾讯云）** | ✅ 要 | 域名约 30 元/年 | ⭐⭐⭐⭐⭐ | **推荐** |
| **飞书推送** | ❌ | 0 元 | ⭐⭐⭐⭐⭐ | 不买域名时 |
| **Cloudflare** | ✅ 要 | 域名约 70 元/年 | ⭐⭐⭐ | 需要 IPv4 兼容时 |
| **公云 3322 / 花生壳** | ❌ | 免费（有限制） | ⭐⭐⭐⭐ | 临时用 |

---

### 方案 A：DNSPod（推荐）

**为什么推荐**：腾讯云的 DNS 服务，国内访问稳定、免费、API 简单，支持 AAAA 记录。

#### 1. 准备域名

买一个便宜域名即可（`.top` / `.xyz` 约 30 元/年，在腾讯云/阿里云买都行）。

#### 2. 托管到 DNSPod

腾讯云控制台 → DNS 解析 DNSPod → 添加域名 → 按提示把域名的 NS 改到 DNSPod。

#### 3. 加一条 AAAA 记录

在 DNSPod 控制台给 `furnace.你的域名` 加一条 **AAAA** 记录，值随便填（比如 `::1`），后面脚本会更新它。

#### 4. 生成 API Token

DNSPod 控制台 → 右上角头像 → **密钥管理** → 创建密钥。

会得到两段：`ID` 和 `Token`，拼成 `123456,abcdef...` 的格式。

#### 5. 配置

```powershell
cd D:\hukaijia\code\furnace\python
copy ddns.json.example ddns.json
notepad ddns.json
```

```json
{
  "provider": "dnspod",
  "interface": "WLAN",
  "dnspod": {
    "token": "123456,abcdefghijklmn",
    "domain": "example.com",
    "sub_domain": "furnace"
  }
}
```

#### 6. 测试

```powershell
C:\ProgramData\miniconda3\python.exe ddns.py
```

成功：

```
[2026-11-25 10:05:03] dnspod furnace.example.com → 2409:8950:... ✔
```

#### 7. 定时更新

管理员 PowerShell：

```powershell
schtasks /create /tn "FurnaceDDNS" /tr "C:\ProgramData\miniconda3\python.exe D:\hukaijia\code\furnace\python\ddns.py" /sc minute /mo 5 /ru SYSTEM /f
```

访问地址：`http://furnace.你的域名:8010`

---

### 方案 B：飞书推送（不买域名）

如果不想买域名，可以**不解析域名**，而是让系统在地址变化时把新地址推到飞书群。

#### 配置

```json
{
  "provider": "feishu",
  "interface": "WLAN",
  "feishu": { "notify_port": 8020 }
}
```

前提：`feishu_bot.py` 正在运行（见 `docs/飞书接入.md`）。

#### 效果

IPv6 变化时，飞书群收到：

```
烧结炉监控外网地址已更新
http://[2409:8950:...]:8010
（IPv6 变化时自动推送）
```

**优点**：零成本、不用域名。
**缺点**：要打开飞书才能拿到地址，不能直接点链接（IPv6 地址长）。

---

### 方案 C：Cloudflare（需要 IPv4 兼容时）

如果访问方只有 IPv4（很多公司网络），Cloudflare 代理可以同时提供 IPv4 和 HTTPS。

```json
{
  "provider": "cloudflare",
  "interface": "WLAN",
  "cloudflare": {
    "token": "Cloudflare API Token（Zone.DNS 编辑权限）",
    "zone": "example.com",
    "record": "furnace"
  }
}
```

注意：要用 Cloudflare 的 IPv4 代理，需要在后台把记录设为**橙色云（已代理）**。
但代理到 IPv6 源站需要 Cloudflare 支持（免费版可用），且登录 Cookie 要适应 HTTPS。

---

### 方案 D：公云 3322 / 花生壳

| 项 | 说明 |
|---|---|
| 公云 3322 | https://www.pubyun.com，免费三级域名，需实名 |
| 花生壳 | 免费版有流量限制，适合临时 |

这两家没有提供稳定的开放 API 文档，建议用它们的**客户端软件**而不是脚本。

---

### 关于配置文件编码

`ddns.py` 已兼容 **UTF-8 BOM**（用记事本保存也不会报错）。

---

## 五、注意事项

### ① 访问方必须支持 IPv6

| 场景 | 是否可用 |
|---|---|
| 手机 4G/5G | ✅ 基本都支持 |
| 家里宽带 | ✅ 多数支持 |
| 公司网络 | ⚠️ 很多只给 IPv4 |
| 老旧系统/设备 | ❌ |

如果访问方只有 IPv4，就访问不了——这是 IPv6 方案的唯一硬伤。
需要兼容 IPv4 的话，得用 Cloudflare 代理（需要域名）。

### ② 热点必须一直开着

手机休眠、断网、离开，服务就不可达。

### ③ 地址稳定性

- `★ 推荐` 的地址（SuffixOrigin=Link）只要前缀不变就稳定
- `临时` 的地址（Random）会轮换，**不要用它做 DDNS**

脚本已经自动优先选稳定的那个。

### ④ 安全

| 风险 | 现状 | 建议 |
|---|---|---|
| 密码明文传输 | HTTP | 有域名的话上 HTTPS |
| 弱密码 | `admin / <初始密码>` | **改掉** |
| 任何人可访问登录页 | 是 | 密码改强，必要时加 IP 白名单 |

改密码：

```powershell
cd D:\hukaijia\code\furnace\python
C:\ProgramData\miniconda3\python.exe set_password.py
```

## 六、故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 外网打不开 | 热点换了网络 / IPv6 前缀变了 | `net_info.py` 看新地址，等 DDNS 更新 |
| DDNS 显示 OK 但打不开 | 用了 Random 地址 | 确认 `interface` 配置，或手动指定稳定地址 |
| 只有部分人能开 | 对方网络没 IPv6 | 无解，需 Cloudflare 代理 |
| 早上能用晚上不行 | 手机断过网 | 检查热点是否在线 |
| `net_info.py` 没输出 | 网卡没有公网 IPv6 | 换回能下发 IPv6 的网络 |

## 七、一句话总结

```
外网访问 = http://furnace.你的域名:8010   （方案 A，约 30 元/年）
       或 飞书群里查当前地址              （方案 B，0 元）
前提     = 手机热点在线 + 访问方支持 IPv6
维护     = DDNS 每 5 分钟自动同步地址
```
