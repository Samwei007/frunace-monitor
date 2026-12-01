"""只读：导出宇电 AI-518P/808 仪表内的多段程序（0x50 起）与当前进度。

用法:
    python dump_program.py --addr 4 --segments 20
    python dump_program.py --addr 4-8 --segments 12

只发送 0x52(读) 指令，不写任何参数。
"""

import argparse
import sys
import time

import serial

from check_devices import build_read, parse_response

SEG_BASE = 0x50


def open_port(port, wait):
    deadline = time.time() + wait
    while True:
        try:
            return serial.Serial(port=port, baudrate=9600, bytesize=8,
                                 parity='N', stopbits=1, timeout=0.35)
        except serial.SerialException:
            if time.time() > deadline:
                raise
            time.sleep(0.15)


def rd(ser, addr, param):
    ser.reset_input_buffer()
    ser.write(build_read(addr, param))
    ser.flush()
    r = b''
    t0 = time.time()
    while len(r) < 10 and time.time() - t0 < 0.35:
        r += ser.read(10 - len(r))
    if len(r) != 10:
        return None
    return parse_response(addr, r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--addr", default="4-8")
    ap.add_argument("--segments", type=int, default=20)
    ap.add_argument("--wait", type=float, default=120)
    a = ap.parse_args()

    if "-" in a.addr:
        lo, hi = a.addr.split("-")
        addrs = list(range(int(lo), int(hi) + 1))
    else:
        addrs = [int(x) for x in a.addr.split(",")]

    ser = open_port(a.port, a.wait)
    try:
        for addr in addrs:
            base = rd(ser, addr, 0x00)
            if base is None:
                print(f"\n=== 地址 {addr}: 无响应 ===")
                continue
            dpt = (rd(ser, addr, 0x0C) or {}).get("param_value", 1)
            pno = (rd(ser, addr, 0x2B) or {}).get("param_value")
            step = (rd(ser, addr, 0x2E) or {}).get("param_value")
            elapsed = (rd(ser, addr, 0x2F) or {}).get("param_value")
            srun = (rd(ser, addr, 0x1B) or {}).get("param_value")
            scale = 10.0 if dpt >= 128 else 1.0

            print(f"\n=== 地址 {addr} ===")
            print(f"  PV={base['pv_raw']/scale:.1f}  SV={base['sv_raw']/scale:.1f}  "
                  f"MV={base['mv']}%  Pno={pno}  当前段={step}  已运行={elapsed} "
                  f"({elapsed/10 if elapsed is not None else 0:.1f} min)  Srun={srun}")

            total_min = 0.0
            rows = []
            for i in range(1, a.segments + 1):
                sp = rd(ser, addr, SEG_BASE + (i - 1) * 2)
                t = rd(ser, addr, SEG_BASE + (i - 1) * 2 + 1)
                if sp is None or t is None:
                    rows.append((i, None, None))
                    break
                sp_v = sp["param_value"] / scale
                t_v = t["param_value"]
                rows.append((i, sp_v, t_v))
                if i < a.segments and sp_v == 0 and t_v == 0 and i > max(step or 0, 1) + 2:
                    break

            print(f"  {'段':>3} {'温度(℃)':>10} {'时间(min)':>10}     累计")
            run_sum = 0.0
            for i, sp_v, t_v in rows:
                if sp_v is None:
                    print(f"  {i:>3}  读失败")
                    continue
                mins = t_v / 10.0
                mark = "  <== 当前段" if i == step else ""
                print(f"  {i:>3} {sp_v:>10.1f} {mins:>10.1f} {run_sum:>9.1f}{mark}")
                run_sum += mins
            print(f"  合计(前 {len(rows)} 段): {run_sum:.1f} min")
    finally:
        ser.close()


if __name__ == "__main__":
    sys.exit(main())
