"""只读探测：扫描 AIBUS 总线上的宇电 AI-518P 温控表。

用法:
    python check_devices.py                 # 默认 COM3，地址 1-8
    python check_devices.py --port COM3 --addrs 1-8

安全性:
    本脚本只发送 0x52(读) 指令，不写任何参数，不会改变炉子运行状态。
    但对正在控温的炉子，请不要在写入类脚本同时占用同一串口。
"""

import argparse
import sys
import time

import serial

PARAM_PV_SV = 0x00       # 读该参数同时返回 PV/SV
PARAM_DPT = 0x0C         # 小数点位置
PARAM_MODEL = 0x15       # 仪表型号特征字
PARAM_SRUN = 0x1B        # 运行/停止: 0=run 1=Stop 2=Hold
PARAM_STEP = 0x2E        # 当前程序段号

MODEL_NAMES = {
    5180: "AI-518",
    5187: "AI-518P",
    7080: "AI-708",
    7087: "AI-708P",
    7190: "AI-719",
    7197: "AI-719P",
}


def build_read(addr: int, param: int) -> bytes:
    """AIBUS 读帧: 地址代号x2 + 0x52 + 参数 + 0x0000 + 16位校验(低字节在前)"""
    addr_byte = addr + 0x80
    cksum = (param * 256 + 0x52 + addr) & 0xFFFF
    return bytes([addr_byte, addr_byte, 0x52, param,
                  0x00, 0x00, cksum & 0xFF, (cksum >> 8) & 0xFF])


def parse_response(addr: int, b: bytes):
    """官方 V8.0: PV(2) SV(2) MV(1) 状态(1) 参数值(2) 校验(2)"""
    if len(b) != 10:
        return None
    pv_raw = b[0] | (b[1] << 8)
    sv_raw = b[2] | (b[3] << 8)
    if pv_raw >= 32768:
        pv_raw -= 65536
    if sv_raw >= 32768:
        sv_raw -= 65536
    mv = b[4] - 256 if b[4] >= 128 else b[4]
    alarm = b[5]
    pval = b[6] | (b[7] << 8)
    if pval >= 32768:
        pval -= 65536
    recv_cksum = b[8] | (b[9] << 8)
    calc = (pv_raw + sv_raw + (alarm * 256 + mv) + pval + addr) & 0xFFFF
    return {
        "pv_raw": pv_raw, "sv_raw": sv_raw, "mv": mv, "alarm": alarm,
        "param_value": pval, "cksum_ok": recv_cksum == calc,
        "raw": b.hex(" ").upper(),
    }


def scale(value: int, dpt: int) -> float:
    if dpt >= 128:
        return round(value / 10.0, 1)
    return float(value)


def read_param(ser, addr: int, param: int, timeout: float = 0.4):
    ser.reset_input_buffer()
    ser.write(build_read(addr, param))
    ser.flush()
    t0 = time.perf_counter()
    resp = ser.read(10)
    elapsed = (time.perf_counter() - t0) * 1000
    while len(resp) < 10 and (time.perf_counter() - t0) < timeout:
        resp += ser.read(10 - len(resp))
    return resp, elapsed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--addrs", default="1-8")
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--wait", type=float, default=0,
                    help="串口被占用时最多等待多少秒去抢空闲窗口")
    args = ap.parse_args()

    if "-" in args.addrs:
        lo, hi = args.addrs.split("-")
        addrs = list(range(int(lo), int(hi) + 1))
    else:
        addrs = [int(x) for x in args.addrs.split(",")]

    print(f"串口 {args.port} @ {args.baud} 8N1, 地址 {addrs}")

    deadline = time.time() + args.wait
    ser = None
    last_err = None
    while True:
        try:
            ser = serial.Serial(port=args.port, baudrate=args.baud,
                                bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                                stopbits=serial.STOPBITS_ONE, timeout=0.4,
                                write_timeout=1.0)
            print(f"[ok] 已占用 {args.port}")
            break
        except serial.SerialException as e:
            last_err = e
            if time.time() >= deadline:
                print(f"[失败] 无法打开串口: {e}")
                print("       若提示拒绝访问，通常是别的程序（平台 biz-sf / LabVIEW / AIFCS）占用了该串口。")
                return 2
            time.sleep(0.15)

    online, offline = [], []
    try:
        for addr in addrs:
            resp, ms = read_param(ser, addr, PARAM_PV_SV)
            if len(resp) != 10:
                offline.append(addr)
                got = resp.hex(" ").upper() if resp else "(无响应)"
                print(f"  地址 {addr}: 无响应 ({len(resp)} 字节, 耗时 {ms:.0f} ms) {got}")
                continue

            info = parse_response(addr, resp)
            if info is None:
                offline.append(addr)
                continue

            d_dpt, _ = read_param(ser, addr, PARAM_DPT)
            dpt = parse_response(addr, d_dpt)["param_value"] if len(d_dpt) == 10 else 1
            m_model, _ = read_param(ser, addr, PARAM_MODEL)
            model = parse_response(addr, m_model)["param_value"] if len(m_model) == 10 else None
            r_srun, _ = read_param(ser, addr, PARAM_SRUN)
            srun = parse_response(addr, r_srun)["param_value"] if len(r_srun) == 10 else None
            r_step, _ = read_param(ser, addr, PARAM_STEP)
            step = parse_response(addr, r_step)["param_value"] if len(r_step) == 10 else None

            pv = scale(info["pv_raw"], dpt)
            sv = scale(info["sv_raw"], dpt)
            run_txt = {0: "run", 1: "Stop", 2: "Hold"}.get(srun, f"?({srun})")

            online.append(addr)
            print(f"  地址 {addr}: PV={pv:>7}  SV={sv:>7}  MV={info['mv']:>4}%  "
                  f"报警=0x{info['alarm']:02X}  型号={MODEL_NAMES.get(model, model)}  "
                  f"运行={run_txt}  当前段={step}  dPt={dpt}  "
                  f"校验={'OK' if info['cksum_ok'] else 'BAD'}  {ms:.0f}ms")
            print(f"           原始帧: {info['raw']}")
    finally:
        ser.close()

    print()
    print(f"在线: {online if online else '无'}")
    print(f"离线: {offline if offline else '无'}")
    return 0 if online else 1


if __name__ == "__main__":
    sys.exit(main())
