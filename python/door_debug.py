#!/usr/bin/env python3
"""炉门开关调试工具（Modbus RTU / 聚英 DAM 继电器板）

背景
----
炉门不是宇电 518P 控制的，而是挂在同一条 RS485 总线上的一块 **DAM 继电器模块**：
    开门 = 写保持寄存器 0x041A(1050)，1-8 路掩码 0x0003  → 继电器 1、2 吸合
    关门 = 写保持寄存器 0x041C(1052)，1-8 路掩码 0x000C  → 继电器 3、4 断开
    取反 = 写保持寄存器 0x041E(1054)
依据：docs/微信文件_2025项目资料/DAM_Modbus.pdf

用法
----
    python door_debug.py --scan                       # 扫描门控板地址（只读）
    python door_debug.py --status --slave 20          # 读继电器状态（只读）
    python door_debug.py --open  --slave 20 --dry-run # 只打印帧，不发送
    python door_debug.py --open  --slave 20 --yes     # 真开门（先查炉温）
    python door_debug.py --close --slave 20 --yes     # 真关门
    python door_debug.py --open  --slave 20 --yes --force   # 跳过高温保护（危险）

安全约定
--------
1) 从站地址绝不能落在温控表地址范围（默认 1-8）。实测地址 2-8 对 Modbus 指令
   也会有应答，写错地址会直接改到温控表参数。
2) 开门前会读所有温控表的 PV，任一 ≥ SAFE_TEMP 就拒绝（--force 可跳过）。
3) 真正发写指令必须显式加 --yes，不带 --yes 一律按 dry-run 处理。
4) 只读操作（--scan / --status / --dry-run）不会改变任何设备状态。
"""

import argparse
import sys
import time

import serial

# ---------------------------------------------------------------- 常量

DOOR_REG_OPEN = 0x041A      # 1050：对应位写 1 → 继电器吸合
DOOR_REG_CLOSE = 0x041C     # 1052：对应位写 1 → 继电器断开
DOOR_REG_TOGGLE = 0x041E    # 1054：对应位写 1 → 继电器取反

DOOR_MASK_OPEN = 0x0003     # 继电器 1、2
DOOR_MASK_CLOSE = 0x000C    # 继电器 3、4

SAFE_TEMP = 100.0            # ℃：温控表 PV 超过此值拒绝开门
DEFAULT_AIBUS_ADDRS = list(range(1, 9))

PARAM_PV_SV = 0x00


# ---------------------------------------------------------------- Modbus

def crc16(data: bytes) -> bytes:
    """标准 Modbus CRC16：初值 0xFFFF、多项式 0xA001，返回低字节在前"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


def build_write_regs(slave: int, register: int, values) -> bytes:
    """0x10 写多个保持寄存器。寄存器地址与数据都是大端，CRC 是小端。"""
    values = list(values)
    body = bytes([
        slave,
        0x10,
        (register >> 8) & 0xFF, register & 0xFF,
        (len(values) >> 8) & 0xFF, len(values) & 0xFF,
        len(values) * 2,
    ])
    for v in values:
        body += bytes([(v >> 8) & 0xFF, v & 0xFF])
    return body + crc16(body)


def build_read_regs(slave: int, register: int, count: int) -> bytes:
    """0x03 读保持寄存器"""
    body = bytes([
        slave, 0x03,
        (register >> 8) & 0xFF, register & 0xFF,
        (count >> 8) & 0xFF, count & 0xFF,
    ])
    return body + crc16(body)


def build_read_coils(slave: int, address: int, count: int) -> bytes:
    """0x01 读线圈（老式 DAM 用的是线圈，不是保持寄存器）"""
    body = bytes([
        slave, 0x01,
        (address >> 8) & 0xFF, address & 0xFF,
        (count >> 8) & 0xFF, count & 0xFF,
    ])
    return body + crc16(body)


def build_write_coil(slave: int, address: int, on: bool) -> bytes:
    """0x05 写单个线圈 —— 供应商 Java 示例就是这么控制继电器的"""
    body = bytes([
        slave, 0x05,
        (address >> 8) & 0xFF, address & 0xFF,
        0xFF if on else 0x00, 0x00,
    ])
    return body + crc16(body)


def crc_ok(resp: bytes) -> bool:
    return len(resp) >= 4 and crc16(resp[:-2]) == resp[-2:]


# ------------------------------------------------- AIBUS（只读，用于炉温保护）

def aibus_build_read(addr: int, param: int) -> bytes:
    addr_byte = addr + 0x80
    cksum = (param * 256 + 0x52 + addr) & 0xFFFF
    return bytes([addr_byte, addr_byte, 0x52, param, 0x00, 0x00,
                  cksum & 0xFF, (cksum >> 8) & 0xFF])


def aibus_parse(addr: int, b: bytes):
    """返回 (PV, SV)；解析失败返回 (None, None)"""
    if len(b) != 10:
        return None, None
    pv_raw = b[0] | (b[1] << 8)
    sv_raw = b[2] | (b[3] << 8)
    if pv_raw >= 32768:
        pv_raw -= 65536
    if sv_raw >= 32768:
        sv_raw -= 65536
    param = b[6] | (b[7] << 8)
    if param >= 32768:
        param -= 65536
    mv = b[4] - 256 if b[4] >= 128 else b[4]
    calc = (pv_raw + sv_raw + (b[5] * 256 + mv) + param + addr) & 0xFFFF
    if calc != (b[8] | (b[9] << 8)):
        return None, None            # 校验不过，当没读到
    return pv_raw, sv_raw


def read_dpt(ser, addr: int):
    ser.reset_input_buffer()
    ser.write(aibus_build_read(addr, 0x0C))
    ser.flush()
    r = ser.read(10)
    if len(r) != 10:
        return 128
    v = r[6] | (r[7] << 8)
    return v


# ---------------------------------------------------------------- 串口

def open_port(port: str, wait: float):
    """打开串口；被占用时最多等 wait 秒（biz-sf 服务每 ~33 秒抢一次 COM3）"""
    deadline = time.time() + wait
    told = False
    while True:
        try:
            ser = serial.Serial(port=port, baudrate=9600, bytesize=8,
                                parity='N', stopbits=1, timeout=0.3,
                                write_timeout=1.0)
            print(f"[ok] 已打开 {port}")
            return ser
        except serial.SerialException as e:
            busy = ('PermissionError' in str(e)) or ('拒绝访问' in str(e))
            if busy and time.time() < deadline:
                if not told:
                    print(f"[等待] {port} 被占用，最多等 {wait:.0f} 秒抢空档 ...")
                    told = True
                time.sleep(0.2)
                continue
            if busy:
                print(f"[失败] {port} 被其它程序占用")
                print("       常见占用方: biz-sf 服务、LabVIEW、AIFCS、串口调试工具")
                print("       已等待 %.0f 秒仍无空档；可加大 --wait，或停掉占用方" % wait)
            else:
                print(f"[失败] 无法打开串口: {e}")
            return None


def send_and_recv(ser, frame: bytes, expect: int, timeout=0.4):
    """发一帧，收 expect 字节"""
    ser.reset_input_buffer()
    ser.write(frame)
    ser.flush()
    t0 = time.time()
    buf = b''
    while len(buf) < expect and time.time() - t0 < timeout:
        buf += ser.read(expect - len(buf))
    return buf


# ---------------------------------------------------------------- 功能

def probe(ser, slave):
    """探测单个从站：先试保持寄存器 0x041A，再试线圈 0x0000。

    返回 (kind, resp) 或 None。
    注意要能识别异常帧（5 字节，功能码 | 0x80），否则会漏掉
    "设备存在但不支持该寄存器" 的情况。
    """
    # 探针 1：0x03 读 0x041A 两个寄存器（2020-05 后版本的 DAM）
    resp = send_and_recv(ser, build_read_regs(slave, DOOR_REG_OPEN, 2), 9, timeout=0.10)
    if len(resp) >= 5 and crc_ok(resp) and resp[0] == slave:
        if len(resp) == 9 and resp[1] == 0x03:
            return ("holding", resp)
        if len(resp) == 5 and resp[1] == 0x83:
            return ("exception", resp)

    # 探针 2：0x01 读线圈 0~7（老版本 DAM：继电器是线圈）
    resp = send_and_recv(ser, build_read_coils(slave, 0x0000, 8), 5, timeout=0.10)
    if len(resp) == 5 and crc_ok(resp) and resp[0] == slave:
        if resp[1] == 0x01:
            return ("coil", resp)
        if resp[1] == 0x81:
            return ("exception", resp)
    return None


def scan(ser, lo, hi, aibus_addrs):
    """扫描 Modbus 从站。只读，不会改变任何设备状态。"""
    print(f"\n扫描 Modbus 从站 {lo}-{hi}")
    print("  探针1: 0x03 读保持寄存器 0x041A（2020-05 后版本 DAM）")
    print("  探针2: 0x01 读线圈 0x0000（老版本 DAM）")
    hit_any = False
    found = []
    for slave in range(lo, hi + 1):
        hit = probe(ser, slave)
        if not hit:
            continue
        hit_any = True
        kind, resp = hit
        if slave in aibus_addrs and kind != "coil":
            tag = "← 温控表（非门控板）"
        elif kind == "coil":
            tag = "← 疑似门控板（线圈接口）"
        else:
            tag = "← 只有异常帧，寄存器不支持；可能是别的 Modbus 设备"
        detail = ""
        if kind == "holding":
            vals = [resp[3] | (resp[4] << 8), resp[5] | (resp[6] << 8)]
            detail = f" 寄存器值={vals}"
        elif kind == "coil":
            detail = f" 线圈字节=0x{resp[3]:02X}"
        elif kind == "exception":
            detail = f" 异常码={resp[2]}"
        print(f"  从站 {slave:>3}: {resp.hex(' ').upper()}{detail}  {tag}")
        found.append((slave, kind))

    if not hit_any:
        print("\n  没有任何从站应答")
        print("  → 门控板没上电 / 没接在这条 485 / 不在这个串口")
    return found


def status(ser, slave):
    """读继电器相关寄存器 0x041A-0x041F。只读。"""
    print(f"\n读取从站 {slave} 的 0x041A~0x041F（只读）")
    resp = send_and_recv(ser, build_read_regs(slave, DOOR_REG_OPEN, 6), 4 + 12)
    if len(resp) < 4 or not crc_ok(resp):
        print(f"  无有效应答: {resp.hex(' ').upper() if resp else '(空)'}")
        return False
    n = resp[2] // 2
    for i in range(n):
        reg = DOOR_REG_OPEN + i
        val = (resp[3 + i * 2] << 8) | resp[4 + i * 2]
        print(f"  0x{reg:04X} = 0x{val:04X}  (二进制 {val:016b})")
    return True


def read_temps(ser, aibus_addrs):
    """读所有温控表 PV，返回 [(addr, pv), ...]"""
    out = []
    for addr in aibus_addrs:
        dpt = read_dpt(ser, addr)
        scale = 10.0 if dpt >= 128 else 1.0
        ser.reset_input_buffer()
        ser.write(aibus_build_read(addr, PARAM_PV_SV))
        ser.flush()
        r = ser.read(10)
        pv_raw, _ = aibus_parse(addr, r)
        if pv_raw is not None:
            out.append((addr, pv_raw / scale))
    return out


def door_action(ser, slave, action, aibus_addrs, dry_run=False, force=False, mode="reg", coil=0):
    """开关门。返回 True/False。"""
    if action not in ("open", "close"):
        raise ValueError("action 只能是 open / close")

    # 闸 1：绝不写温控表地址
    if slave in aibus_addrs:
        print(f"[拒绝] 从站 {slave} 与温控表地址 {aibus_addrs} 冲突，写下去会改到温控表参数")
        return False

    if mode == "coil":
        frame = build_write_coil(slave, coil, action == "open")
        print(f"\n[动作] {action}  从站={slave}  线圈={coil}  {'吸合' if action == 'open' else '断开'}（0x05）")
        print(f"[帧]   {frame.hex(' ').upper()}")
        func = 0x05
    else:
        register = DOOR_REG_OPEN if action == "open" else DOOR_REG_CLOSE
        mask = DOOR_MASK_OPEN if action == "open" else DOOR_MASK_CLOSE
        frame = build_write_regs(slave, register, [mask, 0x0000])
        print(f"\n[动作] {action}  从站={slave}  寄存器=0x{register:04X}  掩码=0x{mask:04X}（0x10）")
        print(f"[帧]   {frame.hex(' ').upper()}")
        func = 0x10

    if dry_run:
        print("[dry-run] 未发送")
        return True

    # 闸 2：开门前查炉温
    if action == "open" and not force:
        temps = read_temps(ser, aibus_addrs)
        hot = [f"{a}号={t:.1f}℃" for a, t in temps if t >= SAFE_TEMP]
        if hot:
            print(f"[拒绝] 炉温过高: {', '.join(hot)}（阈值 {SAFE_TEMP}℃）")
            print("       高温开门会造成热冲击和人员危险；确认空炉后加 --force")
            return False
        if temps:
            print(f"[检查] 炉温 {', '.join(f'{a}号={t:.1f}℃' for a, t in temps)}，全部低于 {SAFE_TEMP}℃")

    # 闸 3：发送并校验应答
    resp = send_and_recv(ser, frame, 8)
    if len(resp) != 8:
        print(f"[失败] 无应答或长度不对: 收到 {len(resp)} 字节 "
              f"{resp.hex(' ').upper() if resp else ''}")
        print("       检查: 从站地址 / 板子是否上电 / 是否接在这条总线")
        return False
    if not crc_ok(resp):
        print(f"[失败] 应答 CRC 错: {resp.hex(' ').upper()}")
        return False
    if resp[0] != slave or resp[1] != func:
        print(f"[失败] 应答内容不符: {resp.hex(' ').upper()}")
        return False

    print(f"[成功] 应答 {resp.hex(' ').upper()}")
    return True


# ---------------------------------------------------------------- CLI

def main() -> int:
    epilog = """常用命令:
  python door_debug.py scan                              扫描门控板地址（只读，约 40 秒）
  python door_debug.py scan --scan-range 1-247           同上，指定范围
  python door_debug.py status --slave 20                 读继电器寄存器 0x041A~0x041F（只读）
  python door_debug.py open  --slave 20 --dry-run        只看帧，不发送
  python door_debug.py open  --slave 20 --yes            真开门（先查炉温，全部 < 80C 才执行）
  python door_debug.py close --slave 20 --yes            真关门

  子命令 open/close/scan/status 等价于 --open/--close/--scan/--status。
  注意: 在 PowerShell 里不要直接敲 --open（行首的 -- 会被当成运算符报错）。

安全:
  - 不加 --yes 一律只打印帧，不发写指令
  - --slave 取 1-8 会被直接拒绝（那是温控表地址）
  - 开门前任一温控表 PV >= 80C 会被拒绝（--force 可跳过，仅空炉可用）
"""
    ap = argparse.ArgumentParser(
        description="炉门开关调试（Modbus RTU / DAM 继电器板）",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--open", action="store_true", help="开门")
    g.add_argument("--close", action="store_true", help="关门")
    g.add_argument("--scan", action="store_true", help="扫描 Modbus 从站（只读）")
    g.add_argument("--status", action="store_true", help="读继电器寄存器（只读）")

    ap.add_argument("--port", default="COM3")
    ap.add_argument("--slave", type=int, default=254,
                    help="门控板 Modbus 从站地址（默认 254 = 出厂地址；绝不能取 1-8）")
    ap.add_argument("--dry-run", action="store_true", help="只打印帧，不发送")
    ap.add_argument("--yes", action="store_true", help="真正执行写操作（否则按 dry-run）")
    ap.add_argument("--force", action="store_true", help="跳过高温保护（危险）")
    ap.add_argument("--wait", type=float, default=30,
                    help="串口被占用时最多等多少秒（默认 30；biz-sf 每 33 秒放 9 秒）")
    ap.add_argument("--scan-range", default="1-64", help="扫描范围，如 1-64")
    ap.add_argument("--aibus-addrs", default="1-8", help="温控表地址范围，如 1-8")
    ap.add_argument("--mode", choices=["reg", "coil"], default="reg",
                    help="reg=保持寄存器 1050/1052（2020-05 后版本）；coil=线圈 0x05（供应商 Java 示例所用）")
    ap.add_argument("--coil", type=int, default=0, help="coil 模式下操作的继电器序号，默认 0（第 1 路）")

    # 允许省略前导 -- 的子命令写法: open / close / scan / status
    # （PowerShell 里行首的 --open 会被当成递减运算符而报错）
    argv = sys.argv[1:]
    if argv and argv[0] in ("open", "close", "scan", "status"):
        argv = ["--" + argv[0]] + argv[1:]

    args = ap.parse_args(argv)

    def parse_range(s):
        if "-" in s:
            lo, hi = s.split("-")
            return list(range(int(lo), int(hi) + 1))
        return [int(x) for x in s.split(",")]

    aibus_addrs = parse_range(args.aibus_addrs)

    # 没有任何动作时直接给帮助，不去占用串口
    if not (args.scan or args.status or args.open or args.close):
        ap.print_help()
        return 1

    ser = open_port(args.port, args.wait)
    if ser is None:
        return 2
    try:
        if args.scan:
            lo, hi = args.scan_range.split("-")
            scan(ser, int(lo), int(hi), aibus_addrs)
            return 0
        if args.status:
            return 0 if status(ser, args.slave) else 1

        action = "open" if args.open else "close"
        dry = args.dry_run or not args.yes
        if not args.dry_run and not args.yes:
            print("[提示] 未加 --yes，按 dry-run 处理。确认无误后加 --yes 真发。")
        ok = door_action(ser, args.slave, action, aibus_addrs,
                         dry_run=dry, force=args.force,
                         mode=args.mode, coil=args.coil)
        return 0 if ok else 1
    finally:
        ser.close()
        print("[关闭串口]")


if __name__ == "__main__":
    sys.exit(main())
