#!/usr/bin/env python3
"""DDNS 守护进程：网络变化时立即更新 DNS

和 ddns.py 的区别：
    ddns.py        跑一次就退出，靠计划任务定时调用（最慢要等一个周期）
    ddns_watch.py  常驻后台，每 15 秒看一眼本机 IPv6，
                   一旦变化（或断网后恢复）立刻更新解析，通常 15 秒内生效

用法：
    python ddns_watch.py              # 前台运行
    python ddns_watch.py --interval 10

开机自启：放到启动文件夹的快捷方式里（见 README）

日志：data/ddns.log（和 ddns.py 共用一个文件）
"""

import argparse
import io
import json
import os
import sys

# 服务模式下 stdout 是管道，编码跟系统区域（GBK）走，
# 打印 ✔ / → 这类字符会 UnicodeEncodeError，导致日志丢行甚至任务中断。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import ddns  # noqa: E402

CONF_FILE = os.path.join(HERE, "ddns.json")


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass          # pythonw 下没有 stdout
    try:
        os.makedirs(os.path.dirname(ddns.LOG_FILE), exist_ok=True)
        with open(ddns.LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_conf():
    with io.open(CONF_FILE, encoding="utf-8-sig") as f:
        return json.load(f)


def apply_update(conf, ipv6):
    """按 provider 更新一次，返回是否成功"""
    provider = (conf.get("provider") or "").lower()
    if provider == "dnspod":
        d = conf.get("dnspod", {})
        if d.get("secret_id"):
            return ddns.update_tencentcloud(d, ipv6)
        return ddns.update_dnspod(d, ipv6)
    if provider == "cloudflare":
        return ddns.update_cloudflare(conf.get("cloudflare", {}), ipv6)
    if provider == "duckdns":
        return ddns.update_duckdns(conf.get("duckdns", {}), ipv6)
    if provider == "feishu":
        return ddns.update_feishu(conf.get("feishu", {}), ipv6)
    log(f"不支持的 provider: {provider}")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=15, help="检测间隔秒数")
    a = ap.parse_args()

    if not os.path.exists(CONF_FILE):
        print(f"没有配置文件 {CONF_FILE}")
        return 1

    conf = load_conf()
    iface = conf.get("interface") or None
    log(f"DDNS 守护启动（间隔 {a.interval}s，网卡 {iface or '自动'}）")

    last = None             # 上次成功同步的地址
    pending = True          # 是否有待同步的变化
    fail_streak = 0

    while True:
        try:
            cur = ddns.global_ipv6(iface)

            if not cur:
                # 断网：清空状态，恢复后强制重新同步
                if last is not None or not pending:
                    log("⚠ 检测不到公网 IPv6（网络断开？），等待恢复")
                last = None
                pending = True
            else:
                if last is None:
                    log(f"检测到公网 IPv6: {cur}")
                    pending = True
                elif cur != last:
                    log(f"地址变化: {last} → {cur}")
                    pending = True

                if pending:
                    ok = apply_update(conf, cur)
                    if ok:
                        last = cur
                        pending = False
                        fail_streak = 0
                    else:
                        fail_streak += 1
                        # 失败后 5 秒重试，最多连续重试，避免刷屏
                        if fail_streak <= 3 or fail_streak % 20 == 0:
                            log(f"更新失败（第 {fail_streak} 次），稍后重试")
                        time.sleep(5)
                        continue

        except Exception as e:  # noqa: BLE001
            log(f"守护循环异常: {e}")

        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
