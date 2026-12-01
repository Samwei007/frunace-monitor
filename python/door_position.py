#!/usr/bin/env python3
"""炉门位置控制（相对位置 / 点动）——建立在 door_ctl.py 的底层帧之上

背景
----
254 板只能"给电/断电"，读不到门的位置（DI 全 0，没有限位开关接入）。
所以位置只能靠**时间推算（死区推算 dead reckoning）**：

    位置变化 = 通电时间 / 全程时间 × 100%

必须先用一次实测标定"全程时间"，此后才能做百分比定位。

命令
----
    python door_position.py calibrate --full-seconds 20    # 标定：门必须处于全关
    python door_position.py goto --percent 50 --yes        # 走到 50%
    python door_position.py jog --dir close --seconds 2 --yes
    python door_position.py status

安全性
------
- 未标定时拒绝 goto，只允许原始 jog
- 目标位置自动夹到 0–100
- 已到端点还继续同向驱动时，除非 --force 否则拒绝
- 任何异常都会把继电器写 0
"""

import argparse
import json
import os
import sys
import time

import serial

import door_ctl as dc

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "door_state.json")


# ---------------------------------------------------------------- 状态

def load_state():
    if not os.path.exists(STATE_FILE):
        return {"percent": 0.0, "full_travel_s": None, "updated": None}
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"percent": 0.0, "full_travel_s": None, "updated": None}


def save_state(st):
    st["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 动作

def drive(ser, slave, direction, seconds, hold_label=""):
    """给电 seconds 秒后全断。返回是否成功。"""
    mask = dc.MASK_OPEN if direction == "open" else dc.MASK_CLOSE
    bits = [(mask >> i) & 1 for i in range(8)]

    ok, frame, resp, tries = dc.write_coils(ser, slave, bits)
    if not ok:
        print(f"[失败] 写入未确认: {resp.hex(' ').upper() if resp else '(空)'}")
        return False

    expect = bits
    state = dc.read_coils(ser, slave)
    if state != expect:
        print(f"[失败] 回读不一致: {state} != {expect}")
        dc.write_coils(ser, slave, [0] * 8)
        return False

    print(f"[驱动] {direction} {seconds:.1f}s {hold_label}", end="", flush=True)
    t0 = time.time()
    try:
        while time.time() - t0 < seconds:
            time.sleep(0.1)
    finally:
        dc.write_coils(ser, slave, [0] * 8)
    print("  -> 已断电")
    return True


def clamp(p):
    return max(0.0, min(100.0, p))


def main():
    ap = argparse.ArgumentParser(description="炉门位置控制（时间推算）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("calibrate", help="标定全程时间（门必须全关）")
    c.add_argument("--full-seconds", type=float, required=True, help="实测的全程动作秒数")
    c.add_argument("--slave", type=int, default=dc.DEFAULT_SLAVE)

    g = sub.add_parser("goto", help="走到指定百分比")
    g.add_argument("--percent", type=float, required=True)
    g.add_argument("--yes", action="store_true")
    g.add_argument("--force", action="store_true", help="允许朝端点方向继续驱动")
    g.add_argument("--slave", type=int, default=dc.DEFAULT_SLAVE)
    g.add_argument("--wait", type=float, default=30)

    j = sub.add_parser("jog", help="点动（不看位置，给电 N 秒）")
    j.add_argument("--dir", choices=["open", "close"], required=True)
    j.add_argument("--seconds", type=float, default=2)
    j.add_argument("--yes", action="store_true")
    j.add_argument("--force", action="store_true")
    j.add_argument("--slave", type=int, default=dc.DEFAULT_SLAVE)
    j.add_argument("--wait", type=float, default=30)

    s = sub.add_parser("status", help="查看记录的位置")
    s.add_argument("--slave", type=int, default=dc.DEFAULT_SLAVE)

    s.add_argument("--wait", type=float, default=30)
    a = ap.parse_args()

    st = load_state()

    if a.cmd == "status":
        print(f"记录位置: {st['percent']:.1f}%")
        print(f"全程时间: {st['full_travel_s']} 秒" if st["full_travel_s"] else "全程时间: 未标定")
        print(f"更新时间: {st['updated'] or '--'}")
        return 0

    if a.cmd == "calibrate":
        st["full_travel_s"] = float(a.full_seconds)
        st["percent"] = 0.0
        save_state(st)
        print(f"[标定] 全程 {a.full_seconds:.1f} 秒，当前位置记为 0%（全关）")
        print("       请确认门此刻确实是全关状态。")
        return 0

    full = st.get("full_travel_s")

    if a.cmd == "goto":
        if not full:
            print("[拒绝] 还没标定。先跑：python door_position.py calibrate --full-seconds <实测秒数>")
            return 1
        target = clamp(a.percent)
        cur = st["percent"]
        delta = target - cur
        if abs(delta) < 0.5:
            print(f"[无需动作] 当前 {cur:.1f}%，目标 {target:.1f}%")
            return 0
        direction = "open" if delta > 0 else "close"
        seconds = abs(delta) / 100.0 * full
        print(f"[计划] 当前 {cur:.1f}% -> 目标 {target:.1f}%  方向 {direction}  预计 {seconds:.1f}s")
        if not a.yes:
            print("[dry-run] 加 --yes 执行")
            return 0
        if (direction == "close" and cur <= 0.5) or (direction == "open" and cur >= 99.5):
            if not a.force:
                print(f"[拒绝] 已在端点（{cur:.1f}%），继续同向驱动会顶到限位。加 --force 可强制。")
                return 1
    else:  # jog
        direction = a.dir
        seconds = a.seconds
        if full:
            delta = (seconds / full) * 100.0
            newp = clamp(st["percent"] + (delta if direction == "open" else -delta))
        else:
            newp = None
        print(f"[点动] {direction} {seconds:.1f}s" + (f"，预计位置 {st['percent']:.1f}% -> {newp:.1f}%" if newp is not None else "（未标定，不记录位置）"))
        if full and not a.force:
            if direction == "close" and st["percent"] <= 0.5:
                print(f"[拒绝] 记录位置已是 {st['percent']:.1f}%（全关），继续关门会顶到限位。")
                print("       若位置记录不准，加 --force 强制，或重新 calibrate。")
                return 1
            if direction == "open" and st["percent"] >= 99.5:
                print(f"[拒绝] 记录位置已是 {st['percent']:.1f}%（全开），继续开门会顶到限位。")
                print("       若位置记录不准，加 --force 强制，或重新 calibrate。")
                return 1
        if not a.yes:
            print("[dry-run] 加 --yes 执行")
            return 0

    ser = dc.open_port(dc.DEFAULT_PORT, getattr(a, "wait", 30))
    if ser is None:
        return 2
    try:
        if not drive(ser, a.slave, direction, seconds):
            return 1
    finally:
        ser.close()

    if a.cmd == "goto":
        st["percent"] = clamp(target)
    elif full:
        st["percent"] = newp
    save_state(st)
    print(f"[完成] 位置记为 {st['percent']:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
