# 烧结炉监控 —— Windows 服务部署

## 一、方案对比：哪个更好

| 方案 | 需要管理员 | 开机自启（无需登录） | 崩溃自动重启 | 日志轮转 | 额外代码 | 评价 |
|---|---|---|---|---|---|---|
| **NSSM** | 一次性 | ✅ | ✅ | ✅ 自带 | 无 | **本项目选它** |
| WinSW | 一次性 | ✅ | ✅ | ✅ | 无 | 同样好，但要下载 jar/exe |
| pywin32 服务 | 一次性 | ✅ | 自己写 | 自己写 | 要写 ServiceFramework 类 | 过度设计 |
| 计划任务（开机） | 一次性 | ✅ | 部分（仅非零退出） | 需自己写 | 无 | 可行但弱 |
| 计划任务（登录） | ❌ | ❌ 必须有人登录 | 部分 | 需自己写 | 无 | 目前的做法 |
| `sc create` 直接跑 python.exe | ❌ 会失败 | — | — | — | — | **不可行**（错误 1053） |

### 为什么 NSSM

1. **已经装在本机**：`D:\topaz\nssm-2.24\win64\nssm.exe`，不用额外下载
2. **不用改一行业务代码**：它把任意 exe 包装成服务
3. **四个组件统一管理**：python、caddy、cloudflared 同一套配置
4. **自带日志轮转**：`AppRotateFiles`，解决日志无限增长
5. **崩溃自动重启**：`AppExit Default Restart` + 5 秒延迟
6. **开机即启，不依赖登录**：服务在登录界面前就起来了

### 为什么不用 `sc create` 直接跑 python

Windows 服务必须实现 `StartServiceCtrlDispatcher` 协议。`python.exe` 没有实现，直接注册会：

```
错误 1053：服务没有及时响应启动或控制请求
```

必须先有一个"包装器"（NSSM / WinSW / pywin32），由它接管服务和子进程。

### 为什么不用 pywin32

要在 Python 里实现 `win32serviceutil.ServiceFramework`，自己处理：
- 服务生命周期回调
- 子进程管理
- 日志重定向
- 重启策略

**这些 NSSM 全都自带**，没必要重复实现。

---

## 二、服务规划

| 服务名 | 程序 | 作用 | 依赖 |
|---|---|---|---|
| `FurnaceAPI` | python.exe | 后端接口 + 前端静态文件 | — |
| `FurnaceCaddy` | caddy.exe | 443（域名直连）/ 80（局域网 IP） | — |
| `FurnaceTunnel` | cloudflared.exe | Cloudflare 隧道（IPv4 兜底） | FurnaceAPI |
| `FurnaceDDNS` | pythonw.exe | IPv6 地址变化时更新 DNS | — |

启动顺序：API → 隧道（其他并行）。

---

## 三、安装（需要管理员）

**以管理员身份**打开 PowerShell：

```powershell
cd D:\hukaijia\code\furnace\deploy\windows-service
powershell -ExecutionPolicy Bypass -File .\install-services.ps1
```

脚本会做这些事：

1. 停掉当前手动启动的进程（释放 8010 / 443）
2. 注册 4 个服务（NSSM）
3. 配置日志轮转（10 MB 转一次，保留 3 份）
4. 配置崩溃自动重启（5 秒后）
5. 删除启动文件夹里的旧快捷方式（避免重复启动）
6. 启动全部服务
7. 注册健康检查任务（每 5 分钟，接口无响应就重启 FurnaceAPI）

---

## 四、日常运维

```powershell
# 查看状态
Get-Service Furnace*

# 重启某一项
nssm restart FurnaceAPI

# 改配置（会弹图形界面）
nssm edit FurnaceAPI

# 看日志
Get-Content D:\hukaijia\code\furnace\data\api.log -Tail 30

# 停止全部
Get-Service Furnace* | Stop-Service
```

---

## 五、卸载

```powershell
cd D:\hukaijia\code\furnace\deploy\windows-service
powershell -ExecutionPolicy Bypass -File .\uninstall-services.ps1
```

---

## 六、注意事项

### ① 服务账号

默认用 **LocalSystem**，不需要密码。它访问：
- `D:\hukaijia\...` 代码目录 ✅
- `C:\Users\admin\.cloudflared\*.json` 隧道凭据 ✅
- `COM3` 串口 ✅

如果隧道报"读不到凭据"，改成用管理员账号运行：

```powershell
nssm set FurnaceTunnel ObjectName ".\admin" "你的登录密码"
nssm restart FurnaceTunnel
```

### ② 装完要验证

```powershell
Get-Service Furnace* | Format-Table Name, Status
curl http://127.0.0.1:8010/api/health
```

然后**重启电脑**，登录后不点任何东西，直接：

```powershell
Get-Service Furnace*
```

四个都是 `Running` 才算成功。

### ③ 证书续期任务不受影响

`FurnaceCertRenew` 计划任务仍然独立运行（每周一 03:00），续期后会自动重启 `FurnaceCaddy` 服务（脚本里已兼容服务模式）。

### ④ 服务模式下不能用 `Ctrl+C` 停止

要用 `nssm stop FurnaceAPI` 或 `Stop-Service FurnaceAPI`。

### ⑤ 服务之间不要加依赖

装服务时我给 `FurnaceTunnel` 加过 `DependOnService FurnaceAPI`，想着"先起 API 再起隧道"更合理。

**实际后果**：停 API 会连带停隧道，`nssm restart FurnaceAPI` 会被系统拦住：

```
FurnaceAPI: STOP: 停止控制被发送到其他正在运行的服务所依赖的服务
```

后端的重启就一直失败，代码更新不生效。

**解除**：

```powershell
sc.exe config FurnaceTunnel depend= ""
```

注意 `depend=` 后面必须有空格，不能写成 `depend=""`。

四个服务本来就该完全独立：隧道先起只是返回 502，API 好了自动恢复，不需要启动顺序。
