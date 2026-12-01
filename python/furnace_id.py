#!/usr/bin/env python3
"""炉号识别：用不同的设定值（SV）给每台温控表打"温度指纹"

为什么这么做
------------
现场 8 台温控表的地址（1-8）和物理炉号不一定对应。因为每台表的面板上都会显示 SV，
所以只要给每个地址写一个**各不相同、且一眼能认出来**的 SV，然后走到炉子前读面板，
就能把"地址 → 炉号"对上，全程不需要加热。

流程
----
    python furnace_id.py prepare          # 1. 给 2-8 号写不同的 SV（需 --yes）
    （走到现场，逐台看面板 SV 显示，记录下来）
    python furnace_id.py restore          # 2. SV 归零，恢复原状
    python furnace_id.py save --map "4=1号,5=2号"   # 3. 把结果存成映射文件

安全
----
- 写入前检查：所有表必须处于 Stop（Srun=1）且 PV < 50℃
- 指纹值都在 31~38℃ 之间，即使误启动也不会造成危险
- 每个值写后回读校验
- 不给 --yes 只打印计划，不写入
"""

import argparse
import json
import os
import sys
import time

import serial

DEFAULT_PORT = "COM3"
DEFAULT_ADDRS = [1, 2, 3, 4, 5, 6, 7, 8]
# 地址 → 指纹 SV（都接近室温，误动作也无危险）
FINGERPRINTS = {
    2: 31.1, 3: 32.2, 4: 33.3, 5: 34.4,
    6: 35.5, 7: 36.6, 8: 37.7,
}
MAP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "address_map.json")


# ---------------------------------------------------------------- AIBUS

def _cks(param, cmd, value, addr):
    if cmd == 0x43:
        s = param * 256 + cmd + (value & 0xFFFF) + addr
    else:
        s = param * 256 + cmd + addr
    s &= 0xFFFF
    return bytes([s & 0xFF, (s >> 8) & 0xFF])


def f_read(addr, param):
    return bytes([addr + 0x80, addr + 0x80, 0x52, param, 0x00, 0x00]) + _cks(param, 0x52, 0, addr)


def f_write(addr, param, value):
    v = value & 0xFFFF
    return bytes([addr + 0x80, addr + 0x80, 0x43, param,
                  v & 0xFF, (v >> 8) & 0xFF]) + _cks(param, 0x43, v, addr)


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


def xfer(ser, frame, expect=10, timeout=0.4):
    ser.reset_input_buffer()
    ser.write(frame)
    ser.flush()
    t0 = time.time()
    r = b''
    while len(r) < expect and time.time() - t0 < timeout:
        r += ser.read(expect - len(r))
    return r


def parse(addr, r):
    if len(r) != 10:
        return None
    pv = r[0] | (r[1] << 8)
    sv = r[2] | (r[3] << 8)
    if pv >= 32768:
        pv -= 65536
    if sv >= 32768:
        sv -= 65536
    mv = r[4] - 256 if r[4] >= 128 else r[4]
    param = r[6] | (r[7] << 8)
    if param >= 32768:
        param -= 65536
    if ((pv + sv + (r[5] * 256 + mv) + param + addr) & 0xFFFF) != (r[8] | (r[9] << 8)):
        return None
    return {"pv": pv, "sv": sv, "param": param}


def read_state(ser, addr):
    """读 PV/SV + dPt + 运行状态"""
    r = xfer(ser, f_read(addr, 0x00))
    d = parse(addr, r)
    if not d:
        return None
    r2 = xfer(ser, f_read(addr, 0x0C))
    dpt = parse(addr, r2)["param"] if parse(addr, r2) else 128
    r3 = xfer(ser, f_read(addr, 0x1B))
    run = parse(addr, r3)["param"] if parse(addr, r3) else None
    scale = 10.0 if dpt >= 128 else 1.0
    return {"pv": d["pv"] / scale, "sv": d["sv"] / scale, "run": run, "dpt": dpt}


def write_sv(ser, addr, temp, dpt):
    """写给定值，返回是否成功（回读校验）"""
    raw = int(round(temp * (10 if dpt >= 128 else 1)))
    for attempt in range(5):
        xfer(ser, f_write(addr, 0x00, raw), expect=10)
        time.sleep(0.15)
        st = read_state(ser, addr)
        if st and abs(st["sv"] - temp) < 0.15:
            return True
    return False


# ---------------------------------------------------------------- 命令

def do_check(ser, addrs):
    print(f"{'地址':<6}{'PV':>8}{'SV':>8}{'运行':>6}")
    print("-" * 30)
    out = {}
    for a in addrs:
        st = read_state(ser, a)
        if st:
            run_txt = {0: "运行", 1: "停止", 2: "保持"}.get(st["run"], "?")
            print(f"{a:<6}{st['pv']:>8.1f}{st['sv']:>8.1f}{run_txt:>6}")
            out[a] = st
        else:
            print(f"{a:<6}{'--':>8}{'--':>8}{'离线':>6}")
    return out


def do_prepare(ser, addrs, temps, yes, force):
    states = {}
    for a in addrs:
        st = read_state(ser, a)
        if st is None:
            print(f"[跳过] {a} 号离线")
            continue
        states[a] = st

    running = [a for a, s in states.items() if s["run"] != 1]
    hot = [f"{a}({s['pv']:.1f}℃)" for a, s in states.items() if s["pv"] >= 50]

    print(f"\n{'地址':<6}{'当前 PV':>9}{'当前 SV':>9}{'目标指纹':>10}")
    print("-" * 38)
    for a in addrs:
        if a in states:
            print(f"{a:<6}{states[a]['pv']:>9.1f}{states[a]['sv']:>9.1f}{temps[a]:>10.1f}")

    if running and not force:
        print(f"\n[拒绝] 以下温控表不处于 Stop 状态: {running}")
        print("      写 SV 可能导致加热。确认后加 --force")
        return 1
    if hot and not force:
        print(f"\n[拒绝] 以下炉子温度 ≥ 50℃: {hot}")
        return 1

    if not yes:
        print("\n[dry-run] 未写入。确认后加 --yes")
        return 0

    print()
    for a in addrs:
        if a not in states:
            continue
        ok = write_sv(ser, a, temps[a], states[a]["dpt"])
        print(f"  {a} 号表 → SV={temps[a]:.1f}  {'✓' if ok else '✗ 写入失败'}")

    print("\n现在请到现场逐台查看面板上的 SV 显示，把「SV 数值 → 几号炉」记下来。")
    print("记录完成后运行: python furnace_id.py restore --yes")
    return 0


def do_restore(ser, addrs, yes):
    if not yes:
        print("[dry-run] 未写入。确认后加 --yes")
        return 0
    for a in addrs:
        st = read_state(ser, a)
        if not st:
            print(f"  {a} 号离线，跳过")
            continue
        ok = write_sv(ser, a, 0.0, st["dpt"])
        print(f"  {a} 号表 → SV=0.0  {'✓' if ok else '✗'}")
    return 0


def do_save(mapping_text):
    mapping = {}
    for part in mapping_text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            print(f"[跳过] 无法解析: {part}")
            continue
        name, addr = part.split("=", 1)     # 格式：炉号=地址
        mapping[name.strip()] = int(addr.strip())
    data = {
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "furnace_to_addr": mapping,
        "addr_to_furnace": {str(v): k for k, v in mapping.items()},
    }
    with open(MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"已保存到 {MAP_FILE}")
    for k, v in mapping.items():
        print(f"  {k} → 地址 {v}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="炉号识别（温度指纹）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name, help_text in (("check", "只读查看当前 PV/SV"),
                            ("prepare", "写入温度指纹"),
                            ("restore", "SV 归零")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--port", default=DEFAULT_PORT)
        p.add_argument("--addrs", default="2-8")
        p.add_argument("--yes", action="store_true")
        p.add_argument("--force", action="store_true")
        p.add_argument("--wait", type=float, default=30)

    s = sub.add_parser("save", help="保存地址↔炉号映射")
    s.add_argument("--map", required=True, help='如 "地址4=1号,地址5=2号"')

    a = ap.parse_args()

    if a.cmd == "save":
        return do_save(a.map)

    addrs = []
    if "-" in a.addrs:
        lo, hi = a.addrs.split("-")
        addrs = list(range(int(lo), int(hi) + 1))
    else:
        addrs = [int(x) for x in a.addrs.split(",")]

    ser = open_port(a.port, a.wait)
    if ser is None:
        return 2
    try:
        if a.cmd == "check":
            do_check(ser, addrs)
            return 0
        if a.cmd == "prepare":
            temps = {x: FINGERPRINTS[x] for x in addrs if x in FINGERPRINTS}
            return do_prepare(ser, addrs, temps, a.yes, a.force)
        return do_restore(ser, addrs, a.yes)
    finally:
        ser.close()


if __name__ == "__main__":
    sys.exit(main())
