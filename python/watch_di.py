#!/usr/bin/env python3
"""监视 254 板的光耦输入（DI），用于验证"这块板是否真的连着炉门"。

用法：
    python watch_di.py                 # 监视 120 秒
    python watch_di.py --seconds 300   # 监视 5 分钟
    python watch_di.py --slave 254

原理：
    炉门如果有限位开关，手动开门/关门时 DI 会变化。
    - DI 有变化  → 这块板确实连着门，问题在 DO 之后
    - DI 始终全 0 → 这块板跟门没有电气连接，它不是门控板

只发送 0x02（读离散输入）指令，纯只读，不会动任何输出。
"""

import argparse
import sys
import time

import serial

DEFAULT_SLAVE = 254
REG_DI = 0x0000


def crc16(data: bytes) -> bytes:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


def f_read_di(slave, start, count):
    body = bytes([slave, 0x02, start >> 8, start & 0xFF, count >> 8, count & 0xFF])
    return body + crc16(body)


def crc_ok(r):
    return len(r) >= 5 and crc16(r[:-2]) == r[-2:]


def open_port(port, wait):
    deadline = time.time() + wait
    while True:
        try:
            return serial.Serial(port=port, baudrate=9600, bytesize=8,
                                 parity='N', stopbits=1, timeout=0.3)
        except serial.SerialException as e:
            if time.time() > deadline:
                print(f"[失败] 打开 {port}: {e}")
                return None
            time.sleep(0.2)


def main():
    ap = argparse.ArgumentParser(description="监视 254 板的 8 路光耦输入")
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--slave", type=int, default=DEFAULT_SLAVE)
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--wait", type=float, default=30)
    a = ap.parse_args()

    ser = open_port(a.port, a.wait)
    if ser is None:
        return 2

    print(f"监视 {a.slave} 板的 DI1-8，共 {a.seconds:.0f} 秒。")
    print("请在这段时间内手动推开 / 关闭炉门，或按一下门上的限位开关。")
    print("按 Ctrl+C 提前结束。\n")

    last = None
    t_end = time.time() + a.seconds
    ok_cnt = fail_cnt = 0
    try:
        while time.time() < t_end:
            ser.reset_input_buffer()
            ser.write(f_read_di(a.slave, REG_DI, 8))
            ser.flush()
            r = b''
            t0 = time.time()
            while len(r) < 6 and time.time() - t0 < 0.4:
                r += ser.read(6 - len(r))

            if len(r) >= 5 and crc_ok(r) and r[1] == 0x02:
                ok_cnt += 1
                bits = [(r[3] >> b) & 1 for b in range(8)]
                if bits != last:
                    stamp = time.strftime('%H:%M:%S')
                    print(f"{stamp}  DI1-8 = {bits}   {'(变化!)' if last else '(初始)'}")
                    last = bits
            else:
                fail_cnt += 1

            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[中断]")
    finally:
        ser.close()

    print(f"\n结束。成功读取 {ok_cnt} 次，失败 {fail_cnt} 次。")
    if last is not None and all(b == 0 for b in last):
        print("DI 全程为 0 —— 这块板的光耦输入没有任何信号。")
        print("若你刚才确实推门或多处按压限位开关而 DI 没变，基本可以判定：")
        print("  这块板与炉门之间没有电气连接，它不是门控板。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
