#!/usr/bin/env python3
"""炉门开关端到端测试（自动找设备 → 试开 → 试关）

特点
----
* 自包含：只依赖 pyserial，可以单独拷到任何目录运行。
* 先找后动：先用只读探针扫描，找到应答设备才发写指令；找不到就只报告不动作。
* 双协议：同时支持
      - 线圈   0x05 写单线圈（供应商 Java 示例 jydamserial 的方式）
      - 寄存器 0x10 写 1050/1052（DAM_Modbus.pdf 2020-05 后版本，平台 DoorService 的方式）
* 安全：默认拒绝操作 1-8（温控表地址），开门前读炉温，>80℃ 拒绝。

用法
----
    python door_test.py                      # 自动搜索（只读，不动门）
    python door_test.py --yes                # 自动搜索 + 找到就试开关
    python door_test.py --slave 9 --yes      # 已知地址，直接试
    python door_test.py --slave 9 --proto coil --yes
    python door_test.py --port COM1 --yes    # 试虚拟串口
"""

import argparse
import sys
import time

import serial

# ---------------------------------------------------------------- 常量

SAFE_TEMP = 100.0
AIBUS_ADDRS = list(range(1, 9))

REG_OPEN = 0x041A      # 1050：位写 1 → 继电器吸合
REG_CLOSE = 0x041C     # 1052：位写 1 → 继电器断开
MASK_OPEN = 0x0003     # 平台 DoorService 用的掩码（继电器 1、2）
MASK_CLOSE = 0x000C    # 平台 DoorService 用的掩码（继电器 3、4）

# 默认搜索范围：避开 1-8（温控表），覆盖常见出厂地址
DEFAULT_SCAN = list(range(9, 33)) + [254, 255]


# ---------------------------------------------------------------- 帧构造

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


def f_read_holding(slave, start, count):
    body = bytes([slave, 0x03, start >> 8, start & 0xFF, count >> 8, count & 0xFF])
    return body + crc16(body)


def f_write_coil(slave, coil, on):
    body = bytes([slave, 0x05, coil >> 8, coil & 0xFF, 0xFF if on else 0x00, 0x00])
    return body + crc16(body)


def f_write_regs(slave, start, values):
    body = bytes([slave, 0x10, start >> 8, start & 0xFF,
                  len(values) >> 8, len(values) & 0xFF, len(values) * 2])
    for v in values:
        body += bytes([(v >> 8) & 0xFF, v & 0xFF])
    return body + crc16(body)


def crc_ok(r):
    return len(r) >= 4 and crc16(r[:-2]) == r[-2:]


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


def xfer(ser, frame, expect, timeout=0.4):
    ser.reset_input_buffer()
    ser.write(frame)
    ser.flush()
    t0 = time.time()
    buf = b''
    while len(buf) < expect and time.time() - t0 < timeout:
        buf += ser.read(expect - len(buf))
    return buf


def show(tag, tx, rx):
    print(f"  TX {tag:<28} {tx.hex(' ').upper()}")
    print(f"  RX {'':<28} {rx.hex(' ').upper() if rx else '(无应答)'}")


# ---------------------------------------------------------------- 只读探测

def probe(ser, slave):
    """返回 (名称, 应答) 或 None。

    不固定长度读，而是先看功能码再决定还要读多少：
    正常帧 = addr + func + bytecount + data + 2 字节 CRC
    异常帧 = addr + (func|0x80) + 异常码 + 2 字节 CRC（共 5 字节）
    """
    for name, frame in (
        ("读线圈 0x01@0 x8", f_read_coils(slave, 0, 8)),
        ("读保持 0x03@0 x8", f_read_holding(slave, 0, 8)),
        ("读保持 0x03@0x041A x2", f_read_holding(slave, REG_OPEN, 2)),
    ):
        ser.reset_input_buffer()
        ser.write(frame)
        ser.flush()
        rx = b''
        t0 = time.time()
        while time.time() - t0 < 0.25:
            chunk = ser.read(1)
            if not chunk:
                continue
            rx += chunk
            if len(rx) >= 2:
                func = rx[1]
                if func & 0x80:
                    need = 5                     # 异常帧：addr+func+code+crc2
                elif len(rx) >= 3:
                    need = 5 + rx[2]             # 正常帧：头 3 字节 + 数据 + CRC2
                else:
                    need = None
                if need and len(rx) >= need:
                    break
        if len(rx) >= 5 and crc_ok(rx) and rx[0] == slave:
            return (name, rx)
    return None


def scan(ser, slaves):
    print(f"\n[1/3] 只读探测 {len(slaves)} 个地址 ...")
    found = []
    for s in slaves:
        hit = probe(ser, s)
        if hit:
            name, rx = hit
            kind = "温控表" if s in AIBUS_ADDRS else "★ 候选门控板"
            print(f"  地址 {s:>3}: {name:<20} 应答={rx.hex(' ').upper():<24} {kind}")
            found.append(s)
    if not found:
        print("  无任何应答")
    return found


# ---------------------------------------------------------------- 动作

def aibus_temp(ser, addr):
    """读温控表 PV（只读），失败返回 None"""
    cmd = bytes([addr + 0x80, addr + 0x80, 0x52, 0x00, 0x00, 0x00,
                 ((0x00 * 256 + 0x52 + addr) & 0xFF),
                 (((0x00 * 256 + 0x52 + addr) >> 8) & 0xFF)])
    ser.reset_input_buffer()
    ser.write(cmd)
    ser.flush()
    r = ser.read(10)
    if len(r) != 10:
        return None
    pv = r[0] | (r[1] << 8)
    if pv >= 32768:
        pv -= 65536
    # 读 dPt
    cmd2 = bytes([addr + 0x80, addr + 0x80, 0x52, 0x0C, 0x00, 0x00,
                  ((0x0C * 256 + 0x52 + addr) & 0xFF),
                  (((0x0C * 256 + 0x52 + addr) >> 8) & 0xFF)])
    ser.write(cmd2)
    ser.flush()
    r2 = ser.read(10)
    dpt = 128
    if len(r2) == 10:
        dpt = r2[6] | (r2[7] << 8)
    return pv / (10.0 if dpt >= 128 else 1.0)


def do_action(ser, slave, action, proto, coil=0, retries=1):
    """发一条动作指令，返回是否成功"""
    if proto == "coil":
        frame = f_write_coil(slave, coil, action == "open")
        tag = f"线圈 0x05 第{coil+1}路 {'吸合' if action == 'open' else '断开'}"
        expect, func = 8, 0x05
    else:
        reg = REG_OPEN if action == "open" else REG_CLOSE
        mask = MASK_OPEN if action == "open" else MASK_CLOSE
        frame = f_write_regs(slave, reg, [mask, 0])
        tag = f"寄存器 0x10 @0x{reg:04X} 掩码 0x{mask:04X}"
        expect, func = 8, 0x10

    for attempt in range(1, retries + 1):
        rx = xfer(ser, frame, expect)
        prefix = f"{tag}" if retries == 1 else f"{tag} [第{attempt}/{retries}次]"
        show(prefix, frame, rx)
        if len(rx) == 8 and crc_ok(rx) and rx[0] == slave and rx[1] == func:
            return True
        if attempt < retries:
            time.sleep(0.3)
    return False


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser(description="炉门开关端到端测试")
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--slave", type=int, help="已知门控板地址；不给则自动搜索")
    ap.add_argument("--proto", choices=["auto", "coil", "reg"], default="auto")
    ap.add_argument("--yes", action="store_true", help="真正发写指令（默认只读）")
    ap.add_argument("--force", action="store_true", help="跳过高温保护")
    ap.add_argument("--wait", type=float, default=30)
    ap.add_argument("--close-only", action="store_true", help="只发关门指令，不开门（高温炉可安全使用）")
    ap.add_argument("--coil", type=int, default=0, help="coil 模式下操作的继电器序号，默认 0（第 1 路）")
    ap.add_argument("--retries", type=int, default=8, help="写指令重试次数（默认 8，链路差时提高成功率）")
    ap.add_argument("--mask", default="", help="高温检查里屏蔽的温控表地址，如 2,3（只用于确认门不属于那几台炉时）")
    ap.add_argument("--sweep", type=int, default=0, help="逐路扫描：依次点动前 N 路继电器，每路保持 --hold 秒")
    ap.add_argument("--hold", type=float, default=2, help="开门后保持多少秒再复位（默认 2；观察门动作时建议 10~20）")
    ap.add_argument("--scan-range", default=None, help="如 9-32,254")
    a = ap.parse_args()

    print("=" * 62)
    print("炉门开关端到端测试")
    print("=" * 62)

    ser = open_port(a.port, a.wait)
    if ser is None:
        return 2

    try:
        # ---------- 1. 搜索 ----------
        if a.slave:
            slaves = [a.slave]
        elif a.scan_range:
            if "-" in a.scan_range:
                lo, hi = a.scan_range.split("-")
                slaves = list(range(int(lo), int(hi) + 1))
            else:
                slaves = [int(x) for x in a.scan_range.split(",")]
        else:
            slaves = DEFAULT_SCAN

        found = scan(ser, slaves)

        # ---------- 2. 判定 ----------
        candidates = [s for s in found if s not in AIBUS_ADDRS]
        print(f"\n[2/3] 候选门控板: {candidates if candidates else '无'}")

        if not candidates:
            print("\n[3/3] 结论：没有找到门控板，未发送任何写指令。")
            print("  请依次确认：")
            print("   1) 门控板是否上电（看电源指示灯）")
            print("   2) A/B 两线是否接到 COM3 这条 485 上（和温控表同一对线）")
            print("   3) 板子地址是否为出厂默认 254（本脚本已扫）")
            print("   4) 是否其实是网口型（TCP 10000 端口），需换 --port 思路")
            return 1

        target = a.slave if a.slave else candidates[0]
        print(f"  选定目标: 地址 {target}")

        # ---------- 3. 开门前查炉温 ----------
        temps = []
        for i in AIBUS_ADDRS:
            t = aibus_temp(ser, i)
            if t is not None:
                temps.append((i, t))
        if temps:
            print("  当前炉温: " + ", ".join(f"{i}号={t:.1f}℃" for i, t in temps))
        masked = [int(x) for x in a.mask.split(',') if x.strip()]
        if masked:
            print(f"  已屏蔽高温检查: {masked}")
        hot = [(i, t) for i, t in temps if t >= SAFE_TEMP and i not in masked]
        if hot and not a.force and not a.close_only:
            print(f"\n[拒绝] 有温控表 ≥ {SAFE_TEMP}℃: {hot}")
            print("  高温开门有热冲击和人员风险。确认空炉后加 --force。")
            return 3

        if a.sweep:
            if not a.yes:
                print(f"\n[提示] 未加 --yes。加 --yes 才会逐路点动前 {a.sweep} 路继电器。")
                return 0
            print(f"\n[3/3] 逐路扫描：依次点动 1~{a.sweep} 路，每路保持 {a.hold:.0f} 秒")
            print("  请盯着炉门、听继电器声音，记下哪一路有反应。")
            for c in range(a.sweep):
                print(f"\n  === 第 {c+1} 路（coil {c}）吸合 ===")
                if not do_action(ser, target, "open", "coil", c, a.retries):
                    print(f"  第 {c+1} 路无有效应答，跳过")
                    continue
                time.sleep(max(a.hold, 0.5))
                print(f"  --- 第 {c+1} 路断开 ---")
                do_action(ser, target, "close", "coil", c, a.retries)
                time.sleep(0.8)
            print("\n  扫描结束，所有通道已复位。")
            return 0

        if a.close_only:
            if not a.yes:
                print("\n[提示] 未加 --yes，只做只读探测。加 --yes 才会真正发关门指令。")
                return 0
            print("\n[3/3] 只测关门（不涉及开门）")
            for proto in (["coil", "reg"] if a.proto == "auto" else [a.proto]):
                print(f"  --- 协议 {proto} ---")
                if do_action(ser, target, "close", proto, a.coil, a.retries):
                    print("\n  关门指令已被设备确认。请到现场听继电器动作声。")
                    return 0
            print("\n  两种协议都没有有效应答。")
            return 1

        if not a.yes:
            print("\n[提示] 未加 --yes，只做只读探测，不发写指令。")
            print(f"  确认无误后执行: python door_test.py --slave {target} --yes")
            return 0

        # ---------- 4. 试动作 ----------
        protos = ["coil", "reg"] if a.proto == "auto" else [a.proto]
        for proto in protos:
            print(f"\n[3/3] 用 {proto} 协议测试（地址 {target}）")
            print("  --- 关门 ---")
            ok_close = do_action(ser, target, "close", proto, a.coil, a.retries)
            if not ok_close:
                print(f"  {proto} 协议无有效应答，换下一种")
                continue
            time.sleep(2)
            print("  --- 开门 ---")
            ok_open = do_action(ser, target, "open", proto, a.coil, a.retries)
            print(f"  --- 保持开门 {a.hold:.0f} 秒，观察门动作 ---")
            time.sleep(max(a.hold, 0))
            print("  --- 再关门（复位）---")
            closed = do_action(ser, target, "close", proto, a.coil, a.retries)
            for _ in range(5):
                if closed:
                    break
                print("  关门未确认，再试 ...")
                time.sleep(0.3)
                closed = do_action(ser, target, "close", proto, a.coil, a.retries)
            print(f"  复位结果: {'已确认关门' if closed else '⚠ 未确认，请现场检查门状态'}")
            print(f"\n  结果: 关门={'成功' if ok_close else '失败'}  开门={'成功' if ok_open else '失败'}")
            print("  请到现场听继电器动作声 / 看炉门是否动作。")
            return 0 if ok_open else 1

        print("\n  两种协议都没有有效应答。")
        return 1
    finally:
        ser.close()


if __name__ == "__main__":
    sys.exit(main())
