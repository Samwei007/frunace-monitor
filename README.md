# 烧结炉温度监控系统

车间 8 台烧结炉的**温度监控 · 程序下发 · 炉门控制 · 历史追溯**系统。

- 交付时间：2026-11-27
- 运行主机：DESKTOP-VIH72L0（Windows）
- **完整交付说明：[docs/项目交付说明.md](docs/项目交付说明.md)**

---

## 快速访问

| 场景 | 地址 |
|---|---|
| 车间 WiFi | `http://192.168.0.2` |
| 手机流量（有 IPv6） | `https://v6.matpilot.top` |
| 外网任意网络 | `https://matpilot.top` |

## 快速启动（正常情况无需操作）

四个组件已注册为 Windows 服务，开机自动启动：

```powershell
Get-Service Furnace*        # 查看状态
nssm restart FurnaceAPI     # 重启后端
```

## 目录

```
python/     后端（sinter_api.py 为主）
web/        前端（React + Vite）
data/       运行数据（CSV 记录、SQLite 索引、日志）
docs/       文档
deploy/     部署资源（Caddy / 隧道 / Windows 服务脚本）
```

## 文档导航

| 文档 | 内容 |
|---|---|
| [项目交付说明](docs/项目交付说明.md) | **从这里开始**：架构、功能、部署、运维 |
| [温控协议](docs/aibus-protocol.md) | AIBUS 私有协议 |
| [门控协议](docs/门控协议.md) | Modbus RTU 与温度联锁 |
| [地址映射](docs/address-map.md) | 地址 ↔ 炉号对照 |
| [接口文档](docs/烧结任务接口.md) | REST API |
| [占用与抢占](docs/炉子占用与抢占.md) | 谁在用、冲突处理 |
| [历史索引](docs/历史回放索引方案.md) | SQLite 索引设计 |
| [飞书接入](docs/飞书接入.md) | 登录与通知配置 |
| [外网访问](docs/外网访问-Cloudflare.md) | 隧道与 IPv6 双路径 |
| [服务部署](deploy/windows-service/README.md) | NSSM 服务化 |

## 版本管理

```powershell
git log --oneline           # 历史
git status                  # 当前改动
git checkout -- <文件>      # 回滚单个文件
```

---

<details>
<summary>历史：本仓库最初的文件归集记录（2026-11-12）</summary>

本仓库最初用于归集本机与烧结炉相关的上位机工程、温控脚本、仪表组态与实验数据，
从桌面、`D:\topaz` 等位置复制而来。文件清单见 `manifest.csv`。

后续已发展为完整的监控系统，原始归集内容保留在 `docs/微信文件_2025项目资料/`。

</details>
