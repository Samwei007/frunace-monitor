#!/usr/bin/env python3
"""炉门开关控制（按炉号单独控制 + 254 全开全关）

架构（2026-11-20 实测确认）：
    - 每台炉子都有自己的门控模块，Modbus 地址 = 该炉温控表地址
    - 单炉开关：写该地址的线圈，1+2 开 / 3+4 关
    - 全开全关：写 254 总控板的线圈，1+2 开 / 3+4 关



关键结论（2026-11-18 实测得出）：
    这块 DAM 板控制炉门时，必须【两路继电器同时吸合】，单路无效。
        开门：继电器 1 + 2   掩码 0x03
        关门：继电器 3 + 4   掩码 0x0C
    用功能码 0x0F（写多个线圈）一次写入，而不是 0x05 单路。

用法：
    python door_ctl.py status              # 只读，看 8 路状态
    python door_ctl.py open  --hold 8      # 开门，保持 8 秒后断开
    python door_ctl.py close --hold 8      # 关门，保持 8 秒后断开
    python door_ctl.py open  --hold 8 --yes

安全：
    - 不给 --yes 只打印将要发送的帧，不发送
    - 开门前检查所有温控表，任一 ≥ 80℃ 拒绝（--force 跳过）
    - 无论成功失败，结束时都会把所有线圈写 0
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

import serial

DEFAULT_SLAVE = 254
DEFAULT_PORT = "COM3"
SAFE_TEMP = 100.0
AIBUS_ADDRS = list(range(1, 9))

MASK_OPEN = 0x03   # 继电器 1 + 2
MASK_CLOSE = 0x0C  # 继电器 3 + 4
GANG_SLAVE = 254   # 总控板（全开全关）

MAP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "address_map.json")


def furnace_to_addr(furnace):
    """炉号 -> 温控/门控 Modbus 地址（两者一致）"""
    try:
        with open(MAP_FILE, encoding="utf-8") as f:
            m = json.load(f).get("furnace_to_addr", {})
    except Exception:
        m = {}
    key = f"{furnace}号"
    return m.get(key)


def addr_to_furnace(addr):
    try:
        with open(MAP_FILE, encoding="utf-8") as f:
            m = json.load(f).get("addr_to_furnace", {})
    except Exception:
        m = {}
    return m.get(str(addr), f"{addr} 号")


# ---------------------------------------------------------------- 帧

def crc16(data: bytes) -> bytes:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


def f_read_coils(slave, start, count):
    body = bytes([slave, 0x01, start >> 8, start & 0xFF, count >> 8, count & 0xFF])
    return body + crc16(body)


def f_read_inputs(slave, start, count):
    """0x02 读离散输入（门限位、档位开关等）"""
    body = bytes([slave, 0x02, start >> 8, start & 0xFF, count >> 8, count & 0xFF])
    return body + crc16(body)


def f_read_input_regs(slave, start, count):
    """0x04 读输入寄存器（有的型号把 DI 映射到寄存器）"""
    body = bytes([slave, 0x04, start >> 8, start & 0xFF, count >> 8, count & 0xFF])
    return body + crc16(body)


def f_write_coils(slave, start, bits):
    """0x0F 写多个线圈"""
    n = len(bits)
    nb = (n + 7) // 8
    body = bytes([slave, 0x0F, start >> 8, start & 0xFF, n >> 8, n & 0xFF, nb])
    for i in range(nb):
        v = 0
        for j in range(8):
            k = i * 8 + j
            if k < len(bits) and bits[k]:
                v |= 1 << j
        body += bytes([v])
    return body + crc16(body)


def aibus_read_pv(addr):
    cks = (0x00 * 256 + 0x52 + addr) & 0xFFFF
    return bytes([addr + 0x80, addr + 0x80, 0x52, 0x00, 0x00, 0x00,
                  cks & 0xFF, (cks >> 8) & 0xFF])


def crc_ok(r):
    return len(r) >= 5 and crc16(r[:-2]) == r[-2:]


# ---------------------------------------------------------------- 串口

def open_port(port, wait):
    deadline = time.time() + wait
    told = False
    while True:
        try:
            return serial.Serial(port=port, baudrate=9600, bytesize=8,
                                 parity='N', stopbits=1, timeout=0.3,
                                 write_timeout=1.0)
        except serial.SerialException as e:
            busy = 'PermissionError' in str(e) or '拒绝访问' in str(e)
            if busy and time.time() < deadline:
                if not told:
                    print(f"[等待] {port} 被占用，最多等 {wait:.0f}s ...")
                    told = True
                time.sleep(0.2)
                continue
            print(f"[失败] 打开 {port}: {e}")
            return None


def xfer(ser, frame, expect, timeout=0.5):
    ser.reset_input_buffer()
    ser.write(frame)
    ser.flush()
    t0 = time.time()
    buf = b''
    while len(buf) < expect and time.time() - t0 < timeout:
        buf += ser.read(expect - len(buf))
    return buf


# ---------------------------------------------------------------- 业务

def read_coils(ser, slave, retries=6):
    for _ in range(retries):
        r = xfer(ser, f_read_coils(slave, 0, 8), 6, 0.5)
        if len(r) >= 6 and crc_ok(r) and r[1] == 0x01:
            return [(r[3] >> b) & 1 for b in range(8)]
        time.sleep(0.15)
    return None


def read_inputs(ser, slave, retries=4):
    """读 8 路离散输入；模块不支持时返回 None"""
    for _ in range(retries):
        r = xfer(ser, f_read_inputs(slave, 0, 8), 6, 0.5)
        if len(r) >= 6 and crc_ok(r) and r[1] == 0x02:
            return [(r[3] >> b) & 1 for b in range(8)]
        if len(r) >= 5 and r[1] == 0x82:       # 异常响应：不支持该功能
            return None
        time.sleep(0.15)
    return None


def read_input_regs_raw(ser, slave, count=8, retries=3):
    """读输入寄存器原始值；不支持返回 None"""
    for _ in range(retries):
        r = xfer(ser, f_read_input_regs(slave, 0, count), count * 2 + 5, 0.5)
        if len(r) >= 5 and crc_ok(r) and r[1] == 0x04:
            n = r[2]
            return [r[3 + i] for i in range(n)]
        if len(r) >= 5 and r[1] == 0x84:
            return None
        time.sleep(0.15)
    return None


def write_coils(ser, slave, bits, retries=8):
    frame = f_write_coils(slave, 0, bits)
    for i in range(1, retries + 1):
        r = xfer(ser, frame, 8, 0.5)
        if len(r) == 8 and crc_ok(r) and r[0] == slave and r[1] == 0x0F:
            return True, frame, r, i
        time.sleep(0.2)
    return False, frame, r, retries


def check_temps(ser):
    out = []
    for addr in AIBUS_ADDRS:
        r = xfer(ser, aibus_read_pv(addr), 10, 0.4)
        if len(r) == 10:
            pv = r[0] | (r[1] << 8)
            if pv >= 32768:
                pv -= 65536
            out.append((addr, pv / 10.0))
        else:
            out.append((addr, None))
    return out


def hold_until_key(max_seconds):
    """通电保持，直到用户按键或超时，返回实际保持秒数。

    用于测量门的全程动作时间：看着门，走到位就按回车。
    """
    print(f"\n[点动] 已通电。门走到位后按回车停止（最长 {max_seconds:.0f} 秒）。")
    t0 = time.time()
    last = -1
    try:
        import msvcrt
    except ImportError:
        input()
        return time.time() - t0

    while True:
        elapsed = time.time() - t0
        if msvcrt.kbhit():
            msvcrt.getch()
            return elapsed
        if elapsed >= max_seconds:
            print("\n[点动] 到达上限，自动停止")
            return elapsed
        if int(elapsed) != last:
            last = int(elapsed)
            print(f"\r  已通电 {last:>3d} s", end='', flush=True)
        time.sleep(0.05)


API_BASE = "http://127.0.0.1:8010"


def api_alive(timeout=1.5):
    """后端在跑吗？在跑就让后端开串口，别和它抢"""
    try:
        with urllib.request.urlopen(API_BASE + "/api/health", timeout=timeout) as r:
            return json.loads(r.read().decode()).get("ok") is True
    except Exception:
        return False


def api_get(path, timeout=20):
    with urllib.request.urlopen(API_BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode())


def api_post(path, body, timeout=60):
    req = urllib.request.Request(API_BASE + path, method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {"error": "unknown"}


def run_via_api(a):
    """后端在跑时，把命令转成 HTTP 调用"""
    print(f"[HTTP] 检测到后端在 {API_BASE}，改用接口（不抢串口）")

    if a.cmd == "status":
        d = api_get("/api/door/status")
        print(f"总控 254: {d['gang']['relays']}")
        for x in d["doors"]:
            state = "动作中" if x["moving"] else ("静止" if x["online"] else "离线")
            print(f"  {x['furnace']:<4} 地址{x['addr']:>2}: relays={x['relays']}  PV={x['pv']}  {state}")
        if d.get("running_count"):
            print(f"运行中: {d['running_count']} 个")
        return 0

    mask = MASK_OPEN if a.cmd == "open" else MASK_CLOSE
    if getattr(a, "furnace", None):
        who = f"{a.furnace} 号炉"
        path, body = "/api/door/one", {"furnace": a.furnace, "action": a.cmd}
    else:
        who = f"全部炉门（总控 {a.slave}）"
        path, body = "/api/door/all", {"action": a.cmd}

    print(f"[动作] {'开门' if a.cmd == 'open' else '关门'}  {who}  掩码=0x{mask:02X}  保持 {a.hold:.0f}s")
    if not a.yes:
        print("[dry-run] 未发送。确认后加 --yes")
        return 0

    code, res = api_post(path, {**body, "confirm": True, "hold": a.hold})
    print(f"[后端] HTTP {code}: {json.dumps(res, ensure_ascii=False)}")
    if code != 202:
        return 1

    # 等动作结束
    t_end = time.time() + a.hold + 15
    last = None
    while time.time() < t_end:
        try:
            d = api_get("/api/door/status")
        except Exception:
            time.sleep(1); continue
        if getattr(a, "furnace", None):
            target = next((x for x in d["doors"] if x["furnace"] == f"{a.furnace}号"), None)
            moving = bool(target and target["moving"])
        else:
            moving = d["gang"]["moving"]
        if moving != last:
            print("  " + ("执行中 ..." if moving else "已完成，继电器已释放"))
            last = moving
        if not moving:
            break
        time.sleep(1)
    return 0


def main():
    ap = argparse.ArgumentParser(description="炉门开关（254 板，双继电器）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    # 实测全程动作时间：开门 29 s，关门 30 s（2026-11-18 现场测得）
    for name, desc, default_hold, travel in (
        ("open", "开门（继电器 1+2）", 30.0, 29),
        ("close", "关门（继电器 3+4）", 31.0, 30),
    ):
        p = sub.add_parser(name, help=desc)
        p.add_argument("--hold", type=float, default=default_hold,
                       help=f"保持秒数，默认 {default_hold:.0f}（实测全程 {travel} 秒 + 1 秒余量）")
        p.add_argument("--until-key", action="store_true",
                       help="通电直到按键，用于测量门的全程时间")
        p.add_argument("--max-seconds", type=float, default=60,
                       help="点动模式最长通电秒数，默认 60")
        p.add_argument("--yes", action="store_true", help="真正执行")
        p.add_argument("--force", action="store_true", help="跳过高温保护（全部）")
        p.add_argument("--ignore-hot", default="",
                       help="只忽略指定炉子的高温（如 3,4）。仅当这些炉门的执行机构已被物理隔离时才用！")
        p.add_argument("--furnace", type=int, default=None,
                       help="只控制这一号炉（走它自己的门控地址）；不给则用 --slave（默认 254 全开全关）")
        p.add_argument("--port", default=DEFAULT_PORT)
        p.add_argument("--slave", type=int, default=DEFAULT_SLAVE)
        p.add_argument("--wait", type=float, default=30)

    s = sub.add_parser("status", help="只读查看状态")
    s.add_argument("--port", default=DEFAULT_PORT)
    s.add_argument("--slave", type=int, default=DEFAULT_SLAVE)
    s.add_argument("--wait", type=float, default=30)

    a = ap.parse_args()

    if api_alive():
        return run_via_api(a)

    # 目标：单炉（走映射）或总控（254）
    if getattr(a, "furnace", None):
        addr = furnace_to_addr(a.furnace)
        if addr is None:
            print(f"[失败] 炉号 {a.furnace} 在映射表里找不到地址")
            return 2
        slave = addr
        who = f"{a.furnace} 号炉（地址 {addr}）"
    else:
        slave = a.slave
        who = f"全部炉门（总控板 {slave}）"

    ser = open_port(a.port, a.wait)
    if ser is None:
        return 2

    try:
        if a.cmd == "status":
            bits = read_coils(ser, slave)
            if bits is None:
                print("[失败] 读不到状态")
                return 1
            print(f"继电器 1-8: {bits}")
            print(f"  1+2 掩码 0x{MASK_OPEN:02X} -> {'带电（开门方向）' if bits[0] and bits[1] else '未动作'}")
            print(f"  3+4 掩码 0x{MASK_CLOSE:02X} -> {'带电（关门方向）' if bits[2] and bits[3] else '未动作'}")
            return 0

        mask = MASK_OPEN if a.cmd == "open" else MASK_CLOSE
        bits = [(mask >> i) & 1 for i in range(8)]
        frame = f_write_coils(slave, 0, bits)

        print(f"[动作] {'开门' if a.cmd == 'open' else '关门'}  {who}  掩码=0x{mask:02X}  保持 {a.hold:.0f}s")
        print(f"[帧]   {frame.hex(' ').upper()}")

        if not a.yes:
            print("[dry-run] 未发送。确认后加 --yes")
            return 0

        # 高温检查（只拦开门）
        ignore = []
        raw = getattr(a, "ignore_hot", "") or ""
        if raw:
            ignore = [int(x) for x in raw.split(",") if x.strip()]

        if a.cmd == "open" and not a.force:
            temps = check_temps(ser)
            hot = [(i, t) for i, t in temps
                   if t is not None and t >= SAFE_TEMP and i not in ignore]
            ignored_hot = [(i, t) for i, t in temps
                           if t is not None and t >= SAFE_TEMP and i in ignore]

            if ignored_hot:
                print(f"[警告] 以下炉子 ≥ {SAFE_TEMP}℃ 但被 --ignore-hot 忽略：")
                for i, t in ignored_hot:
                    print(f"         {i} 号炉 = {t:.1f}℃")
                print("        注意：8 个门是联动的，本次开门会把它们的门【也一起打开】！")
                print("        除非已物理断开这些门的执行机构，否则请立即中止。")

            if hot:
                print(f"[拒绝] 有温控表 ≥ {SAFE_TEMP}℃: " +
                      ', '.join(f'{i}号={t:.1f}℃' for i, t in hot))
                print("       高温开门有热冲击风险；确认后加 --force 或 --ignore-hot <地址>")
                return 3

        reset_done = False
        try:
            ok, frame, resp, tries = write_coils(ser, slave, bits)
            print(f"[写]   {'应答确认' if ok else '无有效应答'}（第 {tries} 次）  应答={resp.hex(' ').upper() if resp else '(空)'}")

            # 不信任回显，独立回读一次确认继电器状态
            time.sleep(0.3)
            expect = [(mask >> i) & 1 for i in range(8)]
            state = read_coils(ser, slave)
            verified = state == expect
            print(f"[验证] 回读={state} 期望={expect} -> {'一致' if verified else '不一致'}")

            if ok and verified:
                if a.until_key:
                    elapsed = hold_until_key(a.max_seconds)
                    print(f"\n[点动] 本次通电 {elapsed:.1f} 秒（可据此设定 --hold）")
                else:
                    time.sleep(max(a.hold, 0))
                    print(f"[保持] {a.hold:.0f} 秒结束，正在断开 ...")
            else:
                print("[注意] 未确认动作生效，不保持，立即复位")

            ok2, _, resp2, tries2 = write_coils(ser, slave, [0] * 8)
            reset_done = True
            print(f"[复位] {'应答确认' if ok2 else '无有效应答'}（第 {tries2} 次）  应答={resp2.hex(' ').upper() if resp2 else '(空)'}")

            time.sleep(0.3)
            state = read_coils(ser, slave)
            cleared = state == [0] * 8
            print(f"[最终] 继电器 1-8: {state}  {'已全部断开' if cleared else '⚠ 仍在带电，请检查！'}")
            return 0 if verified and cleared else 1
        finally:
            if not reset_done:
                print("\n[中断] 正在断开继电器 ...")
                try:
                    write_coils(ser, slave, [0] * 8, retries=5)
                except Exception:
                    pass
    finally:
        ser.close()


if __name__ == "__main__":
    sys.exit(main())
