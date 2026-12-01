#!/usr/bin/env python3
"""烧结炉门控试验监控：记录温度 / 炉次 / 开关门事件，并生成报告

为什么要有它
------------
门控板（254）只能读到"继电器吸合没有"，读不到门的位置。
温控表能读到 PV/SV/段号/运行状态，但**同一个人管的炉子和别人管的炉子混在同一条总线上**，
所以"用温控判断门能不能开"这件事必须先分清"哪台炉子属于本次实验"。

两个关键区分
------------
1. **本次实验的炉子**（用 --mine 指定，默认 2-8 全部）
2. **其他组的炉子**（用 --others 指定）

判断"能不能开门"时只看第 1 类；第 2 类只记录、不参与判定。

命令
----
    python monitor.py run --minutes 120 --interval 10
    python monitor.py run --minutes 120 --mine 4,5 --others 2,3,6,7,8
    python monitor.py report --csv data/monitor/20261118.csv
    python monitor.py summary --days 7

数据格式（CSV，一行一个通道一个时刻）
    ts,addr,pv,sv,mv,step,run,ok,door
"""

import argparse
import csv
import os
import sys
import time
from collections import defaultdict
from datetime import datetime

import serial

DEFAULT_PORT = "COM3"
DOOR_SLAVE = 254
DEFAULT_INTERVAL = 10
AIBUS_PARAM_PV = 0x00


# ---------------------------------------------------------------- 协议

def aibus_read(addr, param=AIBUS_PARAM_PV):
    cks = (param * 256 + 0x52 + addr) & 0xFFFF
    return bytes([addr + 0x80, addr + 0x80, 0x52, param, 0x00, 0x00,
                  cks & 0xFF, (cks >> 8) & 0xFF])


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


def f_read_coils(slave, start, count):
    body = bytes([slave, 0x01, start >> 8, start & 0xFF, count >> 8, count & 0xFF])
    return body + crc16(body)


def crc_ok(r):
    return len(r) >= 5 and crc16(r[:-2]) == r[-2:]


# ---------------------------------------------------------------- 采集

def open_port(port, wait=30):
    deadline = time.time() + wait
    while True:
        try:
            return serial.Serial(port=port, baudrate=9600, bytesize=8,
                                 parity='N', stopbits=1, timeout=0.35,
                                 write_timeout=1.0)
        except serial.SerialException as e:
            if time.time() > deadline:
                print(f"[失败] {port}: {e}")
                return None
            time.sleep(0.2)


def read_one(ser, addr):
    """返回 dict 或 None"""
    ser.reset_input_buffer()
    ser.write(aibus_read(addr))
    ser.flush()
    r = b''
    t0 = time.time()
    while len(r) < 10 and time.time() - t0 < 0.35:
        r += ser.read(10 - len(r))
    if len(r) != 10:
        return None
    pv = r[0] | (r[1] << 8)
    sv = r[2] | (r[3] << 8)
    if pv >= 32768:
        pv -= 65536
    if sv >= 32768:
        sv -= 65536
    # 校验
    mv = r[4] - 256 if r[4] >= 128 else r[4]
    param = r[6] | (r[7] << 8)
    if param >= 32768:
        param -= 65536
    if ((pv + sv + (r[5] * 256 + mv) + param + addr) & 0xFFFF) != (r[8] | (r[9] << 8)):
        return None

    def rd(p):
        ser.write(aibus_read(addr, p))
        ser.flush()
        rr = b''
        t0 = time.time()
        while len(rr) < 10 and time.time() - t0 < 0.3:
            rr += ser.read(10 - len(rr))
        return rr

    d = rd(0x0C)
    dpt = (d[6] | (d[7] << 8)) if len(d) == 10 else 128
    scale = 10.0 if dpt >= 128 else 1.0

    s = rd(0x2E)
    step = (s[6] | (s[7] << 8)) if len(s) == 10 else None
    rs = rd(0x1B)
    run = (rs[6] | (rs[7] << 8)) if len(rs) == 10 else None

    return {"pv": pv / scale, "sv": sv / scale, "mv": mv, "step": step, "run": run}


def read_door(ser):
    """读 254 的 1-4 路线圈，返回 4 位掩码；失败返回 None

    注意：应答固定 6 字节（addr + func + 字节数 + 1 数据字节 + 2 CRC），
    不能按"请求几路就读几字节"去截，否则会把 CRC 高字节留在缓冲区里污染下一帧。
    """
    for _ in range(3):
        r = b''
        ser.reset_input_buffer()
        ser.write(f_read_coils(DOOR_SLAVE, 0, 4))
        ser.flush()
        t0 = time.time()
        while len(r) < 6 and time.time() - t0 < 0.35:
            r += ser.read(6 - len(r))
        if len(r) >= 6 and crc_ok(r) and r[1] == 0x01:
            return r[3] & 0x0F
        time.sleep(0.1)
    return None


# ---------------------------------------------------------------- run

def cmd_run(a):
    mine = [int(x) for x in a.mine.split(",")] if a.mine else list(range(2, 9))
    others = [int(x) for x in a.others.split(",")] if a.others else []
    addrs = sorted(set(mine) | set(others))

    os.makedirs(a.dir, exist_ok=True)
    day = datetime.now().strftime("%Y%m%d")
    path = os.path.join(a.dir, f"{day}.csv")
    new = not os.path.exists(path)

    ser = open_port(a.port, a.wait)
    if ser is None:
        return 2

    f = open(path, "a", newline="", encoding="utf-8")
    w = csv.writer(f)
    if new:
        w.writerow(["ts", "addr", "pv", "sv", "mv", "step", "run", "ok", "door"])

    print(f"记录到 {path}")
    print(f"本次实验炉子: {mine}   其他组: {others or '无'}   间隔 {a.interval}s")
    print("Ctrl+C 结束\n")

    t_end = time.time() + a.minutes * 60
    n = 0
    try:
        while time.time() < t_end:
            ts = int(time.time() * 1000)
            door = read_door(ser)
            line = []
            for addr in addrs:
                d = read_one(ser, addr)
                if d:
                    line.append([ts, addr, round(d["pv"], 1), round(d["sv"], 1),
                                 d["mv"], d["step"], d["run"], 1, door])
                else:
                    line.append([ts, addr, "", "", "", "", "", 0, door])
            for row in line:
                w.writerow(row)
            f.flush()
            n += 1
            if n % 6 == 1:
                cur = "  ".join(
                    f"{r[1]}:{r[2] if r[7] else '--'}" for r in line
                )
                print(f"[{datetime.now():%H:%M:%S}] {cur}  门={door}")
            time.sleep(max(a.interval - 0.5, 0.5))
    except KeyboardInterrupt:
        print("\n[中断]")
    finally:
        f.close()
        ser.close()
    print(f"写入 {n} 轮，文件 {path}")
    return 0


# ---------------------------------------------------------------- 分析

def load_rows(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                rows.append({
                    "ts": int(r["ts"]),
                    "addr": int(r["addr"]),
                    "pv": float(r["pv"]) if r["pv"] else None,
                    "sv": float(r["sv"]) if r["sv"] else None,
                    "step": int(r["step"]) if r["step"] else None,
                    "run": int(r["run"]) if r["run"] else None,
                    "ok": int(r["ok"]),
                    "door": int(r["door"]) if r["door"] else None,
                })
            except (ValueError, KeyError):
                continue
    return rows


def split_runs(rows, gap_s=120):
    """按 run==0 把每台表的记录切成炉次。

    规则：
      - run==0 的连续样本 = 运行中
      - 通讯失败（ok=0）不超过 5 个连续样本时不算中断
      - 相邻两段间隔 < gap_s 且都在升温，则合并
    """
    per = defaultdict(list)
    for r in rows:
        per[r["addr"]].append(r)

    result = {}
    for addr, rs in per.items():
        rs.sort(key=lambda x: x["ts"])
        runs = []
        cur = None
        fail_streak = 0
        for r in rs:
            if not r["ok"]:
                fail_streak += 1
                if cur and fail_streak <= 5:
                    continue
                if cur:
                    runs.append(cur)
                    cur = None
                continue
            fail_streak = 0
            if r["run"] == 0:
                if cur is None:
                    cur = {"start": r["ts"], "end": None, "pv": [], "steps": set(), "samples": 0, "fails": 0}
                if cur["end"] and r["ts"] - cur["end"] < gap_s * 1000:
                    pass
                cur["end"] = r["ts"]
                cur["pv"].append(r["pv"])
                cur["samples"] += 1
                if r["step"] is not None:
                    cur["steps"].add(r["step"])
            else:
                if cur:
                    cur["end"] = cur["end"] or r["ts"]
                    runs.append(cur)
                    cur = None
        if cur:
            runs.append(cur)
        result[addr] = runs
    return result


def summarize(run):
    pv = [p for p in run["pv"] if p is not None]
    if not pv:
        return None
    return {
        "start": run["start"],
        "end": run["end"],
        "minutes": (run["end"] - run["start"]) / 60000 if run["end"] else 0,
        "min": min(pv),
        "max": max(pv),
        "steps": sorted(run["steps"]),
        "samples": run["samples"],
    }


def extract_door_events(rows):
    """从 door 掩码列提取开关门事件。

    同一时刻有多个通道的行，按 ts 去重，只取一行。
    状态：1+2 吸合 = 开；3+4 吸合 = 关；全断 = 停。
    """
    ev = []
    prev = None
    last_ts = None
    for r in sorted([x for x in rows if x["door"] is not None], key=lambda x: x["ts"]):
        if r["ts"] == last_ts:
            continue
        last_ts = r["ts"]
        d = r["door"]
        if (d & 0x03) == 0x03:
            st = "open"
        elif (d & 0x0C) == 0x0C:
            st = "close"
        else:
            st = "idle"
        if st != prev and st != "idle":
            ev.append((r["ts"], st))
        prev = st
    return ev


def cmd_report(a):
    rows = []
    for p in a.csv:
        if os.path.isdir(p):
            for fn in sorted(os.listdir(p)):
                if fn.endswith(".csv"):
                    rows += load_rows(os.path.join(p, fn))
        else:
            rows += load_rows(p)

    if not rows:
        print("没有数据")
        return 1

    runs = split_runs(rows)

    door_events = extract_door_events(rows)

    mine = [int(x) for x in a.mine.split(",")] if a.mine else None
    others = [int(x) for x in a.others.split(",")] if a.others else []

    print("=" * 66)
    print("炉次报告")
    print("=" * 66)
    if others:
        print(f"（标注：{[f'{x}号' for x in others]} 属于其他组，仅记录不参与门控判定）")

    for addr in sorted(runs):
        if mine and addr not in mine:
            continue
        rs = [summarize(x) for x in runs[addr] if summarize(x)]
        if not rs:
            print(f"\n{addr} 号炉: 无运行记录")
            continue
        print(f"\n{addr} 号炉: {len(rs)} 个炉次")
        for i, s in enumerate(rs, 1):
            st = datetime.fromtimestamp(s["start"] / 1000).strftime("%m-%d %H:%M")
            en = datetime.fromtimestamp(s["end"] / 1000).strftime("%H:%M") if s["end"] else "--"
            print(f"  #{i} {st} → {en}  {s['minutes']:.0f} 分钟  "
                  f"温度 {s['min']:.1f}~{s['max']:.1f} ℃  段 {s['steps'] or '-'}  "
                  f"样本 {s['samples']}")

    print(f"\n开关门事件: {len(door_events)} 次")
    label = {"open": "开门（1+2）", "close": "关门（3+4）"}
    for ts, kind in door_events[:20]:
        print(f"  {datetime.fromtimestamp(ts/1000):%m-%d %H:%M:%S}  {label.get(kind, kind)}")
    return 0


def cmd_summary(a):
    if not os.path.isdir(a.dir):
        print(f"目录不存在: {a.dir}")
        return 1
    files = sorted(f for f in os.listdir(a.dir) if f.endswith(".csv"))[-a.days:]
    if not files:
        print("没有 CSV 文件")
        return 1

    print(f"{'日期':<12}{'通道':<6}{'样本':<8}{'在线率':<8}{'最高温':<10}{'炉次':<6}{'运行分钟':<10}")
    print("-" * 62)
    for fn in files:
        rows = load_rows(os.path.join(a.dir, fn))
        if not rows:
            continue
        day = fn[:-4]
        per = defaultdict(list)
        for r in rows:
            per[r["addr"]].append(r)
        for addr in sorted(per):
            rs = per[addr]
            ok = sum(1 for x in rs if x["ok"])
            rate = ok / len(rs) * 100 if rs else 0
            pv = [x["pv"] for x in rs if x["ok"] and x["pv"] is not None]
            runs = split_runs(rs)
            n_runs = len(runs.get(addr, []))
            mins = sum(
                (r["end"] - r["start"]) / 60000 for r in runs.get(addr, []) if r["end"]
            )
            print(f"{day:<12}{addr:<6}{len(rs):<8}{rate:>5.1f}%  "
                  f"{(max(pv) if pv else 0):>7.1f} ℃  {n_runs:<6}{mins:>8.0f}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="炉门/温度试验监控")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="边采集边记录")
    r.add_argument("--minutes", type=float, default=60)
    r.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    r.add_argument("--port", default=DEFAULT_PORT)
    r.add_argument("--dir", default=os.path.join("data", "monitor"))
    r.add_argument("--mine", default="", help="本次实验的炉子，如 4,5；默认 2-8")
    r.add_argument("--others", default="", help="其他组的炉子，只记录不判定")
    r.add_argument("--wait", type=float, default=30)

    p = sub.add_parser("report", help="生成炉次报告")
    p.add_argument("--csv", nargs="+", required=True)
    p.add_argument("--mine", default="", help="本次实验的炉子，如 4,5")
    p.add_argument("--others", default="", help="其他组的炉子，单独统计")

    s = sub.add_parser("summary", help="跨天汇总")
    s.add_argument("--dir", default=os.path.join("data", "monitor"))
    s.add_argument("--days", type=int, default=7)

    a = ap.parse_args()
    if a.cmd == "run":
        return cmd_run(a)
    if a.cmd == "report":
        return cmd_report(a)
    return cmd_summary(a)


if __name__ == "__main__":
    sys.exit(main())
