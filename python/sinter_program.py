#!/usr/bin/env python3
"""烧结程序下发与运行控制（宇电 AI-808 / AIBUS）

寄存器依据（官方 AIBUS V8.0 表 + 2026-11-15 现场实测确认）
---------------------------------------------------------
    0x18  AMAn   手动/自动     1 = 自动
    0x1B  Srun   运行/停止     0 = 运行   1 = 停止   2 = 保持（暂停）
    0x2B  Pno    程序段数
    0x2C  PonP   上电行为     0 Cont / 1 StoP / 2 run1 / 3 dASt / 4 HoLd
    0x2D  PAF    程序参数（决定时间单位：0.1 min 或 0.1 h）
    0x2E  STEP   当前段号（只读）
    0x2F  已运行时间（只读，段内）
    0x50 + (n-1)*2  SPn   第 n 段温度（原始值，按 dPt 换算）
    0x51 + (n-1)*2  tn    第 n 段时长（0.1 分钟）

⚠️ 网上旧示例（sf.py / revised1.1）把 Pno 写成 0x2F、PonP 写成 0x30，是错的
   （0x2F 是"已运行时间"，只读）。本模块用的是上表。
"""

import time

import serial

PARAM_AUTO = 0x18
PARAM_SRUN = 0x1B
PARAM_PNO = 0x2B
PARAM_PONP = 0x2C
PARAM_PAF = 0x2D
PARAM_STEP = 0x2E
PARAM_ELAPSED = 0x2F
SEG_BASE = 0x50

RUN_TEXT = {0: "运行", 1: "停止", 2: "保持"}


# ---------------------------------------------------------------- 帧

def _cks(param, cmd, value, addr):
    s = param * 256 + cmd + (value & 0xFFFF) + addr if cmd == 0x43 else param * 256 + cmd + addr
    s &= 0xFFFF
    return bytes([s & 0xFF, (s >> 8) & 0xFF])


def f_read(addr, param):
    return bytes([addr + 0x80, addr + 0x80, 0x52, param, 0, 0]) + _cks(param, 0x52, 0, addr)


def f_write(addr, param, value):
    v = value & 0xFFFF
    return bytes([addr + 0x80, addr + 0x80, 0x43, param,
                  v & 0xFF, (v >> 8) & 0xFF]) + _cks(param, 0x43, v, addr)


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
    return {"pv": pv, "sv": sv, "mv": mv, "param": param}


def read_param(ser, addr, param, retries=3):
    for _ in range(retries):
        d = parse(addr, xfer(ser, f_read(addr, param)))
        if d:
            return d
        time.sleep(0.08)
    return None


def write_param(ser, addr, param, value, verify=True, retries=5, settle=None):
    """写一个参数。

    verify=True  写后回读校验（慢，0.12 秒等待 + 一次读）
    verify=False 只写不回读；调用方会用最后的整段回读统一校验
    """
    delay = settle if settle is not None else (0.12 if verify else 0.08)
    for _ in range(retries):
        xfer(ser, f_write(addr, param, value))
        time.sleep(delay)
        if not verify:
            return True
        d = read_param(ser, addr, param)
        if d and d["param"] == (value if value < 32768 else value - 65536):
            return True
    return False


# ---------------------------------------------------------------- 状态 / 程序

def read_dpt(ser, addr):
    d = read_param(ser, addr, 0x0C)
    return d["param"] if d else 128


def read_status(ser, addr):
    r = read_param(ser, addr, 0x00)
    if not r:
        return None
    dpt = read_dpt(ser, addr)
    scale = 10.0 if dpt >= 128 else 1.0
    step = read_param(ser, addr, PARAM_STEP)
    run = read_param(ser, addr, PARAM_SRUN)
    elapsed = read_param(ser, addr, PARAM_ELAPSED)
    pno = read_param(ser, addr, PARAM_PNO)
    return {
        "addr": addr,
        "dpt": dpt,
        "pv": round(r["pv"] / scale, 1),
        "sv": round(r["sv"] / scale, 1),
        "mv": r["mv"],
        "step": step["param"] if step else None,
        "run": run["param"] if run else None,
        "run_text": RUN_TEXT.get(run["param"] if run else None, "?"),
        "elapsed_min": round(elapsed["param"] / 10, 1) if elapsed and elapsed["param"] >= 0 else None,
        "pno": pno["param"] if pno else None,
    }


def read_program(ser, addr, max_segments=12):
    """读取表内现有程序（用于备份 / 展示）"""
    dpt = read_dpt(ser, addr)
    scale = 10.0 if dpt >= 128 else 1.0
    pno = read_param(ser, addr, PARAM_PNO)
    count = pno["param"] if pno else 0
    count = max(0, min(count, max_segments))
    segs = []
    for i in range(1, count + 1):
        sp = read_param(ser, addr, SEG_BASE + (i - 1) * 2)
        t = read_param(ser, addr, SEG_BASE + (i - 1) * 2 + 1)
        if not sp or not t:
            break
        segs.append({
            "index": i,
            "temp": round(sp["param"] / scale, 1),
            "minutes": round(t["param"] / 10, 1),
        })
    return {"addr": addr, "dpt": dpt, "pno": count, "segments": segs,
            "ponp": (read_param(ser, addr, PARAM_PONP) or {}).get("param"),
            "paf": (read_param(ser, addr, PARAM_PAF) or {}).get("param")}


# ---------------------------------------------------------------- 下发

DEFAULT_PNO = 50   # 现场习惯：Pno 保持 50，程序靠 -121 结束标记终止


def read_program_brief(ser, addr, max_segments=12):
    """读温控表里的程序，遇到 -121 结束标记就停

    面板手工编的程序 Pno 可能是 50，但真正用到的只有几段，
    读到 -121 就结束，不用把 50 段全读一遍（每段 2 次通讯，很慢）。
    """
    dpt = read_dpt(ser, addr)
    scale = 10.0 if dpt >= 128 else 1.0
    pno = read_param(ser, addr, PARAM_PNO)
    count = pno["param"] if pno else 0
    count = max(0, min(count, max_segments))

    segs = []
    for i in range(1, count + 1):
        sp = read_param(ser, addr, SEG_BASE + (i - 1) * 2)
        t = read_param(ser, addr, SEG_BASE + (i - 1) * 2 + 1)
        if not sp or not t:
            break
        minutes = round(t["param"] / 10, 1)
        segs.append({"index": i, "temp": round(sp["param"] / scale, 1),
                     "minutes": minutes})
        if abs(minutes + 121) < 0.5:
            break
    return {"addr": addr, "dpt": dpt, "pno": count, "segments": segs}


def read_program_meta(ser, addr):
    """只读程序头（分度/段数/上电行为/程序参数），不读段内容

    下发前的「备份」只需要这 4 个数：段数用来决定 Pno 要不要改，
    PonP / PAF 必须沿用表内原值。原来用 read_program 把 12 段全读一遍
    （约 28 次通讯，近 1 秒），这里 4 次就够。
    """
    dpt = read_dpt(ser, addr)
    pno = read_param(ser, addr, PARAM_PNO)
    ponp = read_param(ser, addr, PARAM_PONP)
    paf = read_param(ser, addr, PARAM_PAF)
    return {
        "addr": addr, "dpt": dpt,
        "pno": pno["param"] if pno else None,
        "ponp": ponp["param"] if ponp else None,
        "paf": paf["param"] if paf else None,
        "segments": [],
    }


def _diff_segments(check, segments):
    """回读结果和期望段做比较，返回不一致项描述"""
    mismatch = []
    if check.get("pno") != len(segments):
        mismatch.append(f"段数 读回 {check.get('pno')} != {len(segments)}")
    for a, b in zip(check.get("segments") or [], segments):
        if abs(a["temp"] - b["temp"]) > 0.3:
            mismatch.append(f"第 {a['index']} 段温度 {a['temp']} != {b['temp']}")
        if abs(a["minutes"] - b["minutes"]) > 0.3:
            mismatch.append(f"第 {a['index']} 段时间 {a['minutes']} != {b['minutes']}")
    return mismatch


def upload_program(ser, addr, segments, ponp=None, paf=None, pno=None,
                   progress=None, dry_run=False):
    """把程序段写入温控表

    segments: [{"temp": 25.0, "minutes": 60}, ...]

    返回 {"ok": bool, "backup": 原程序, "writes": [...], "errors": [...]}
    """
    errors = []
    backup = read_program_meta(ser, addr)

    # 没显式指定就沿用表里现有的值（PAF 决定时间单位，读不到绝对不能猜）
    if (ponp is None and backup.get("ponp") is None) or (paf is None and backup.get("paf") is None):
        time.sleep(0.3)
        backup = read_program_meta(ser, addr)   # 通讯不稳，再读一次

    missing = []
    if ponp is None:
        ponp = backup.get("ponp")
        if ponp is None:
            missing.append("PonP(0x2C)")
    if paf is None:
        paf = backup.get("paf")
        if paf is None:
            missing.append("PAF(0x2D)")

    if missing and not dry_run:
        return {"ok": False, "backup": backup, "writes": [], "errors": [
            f"读不到 {'/'.join(missing)}，已中止：这些参数必须沿用表内原值，不能猜"],
            "mismatch": [], "readback": None}

    dpt = backup.get("dpt")
    if dpt is None:
        dpt = read_dpt(ser, addr)

    if dry_run:
        scale = 10 if dpt >= 128 else 1
        plan = [{"param": "0x2B", "name": "Pno", "value": len(segments)},
                {"param": "0x2C", "name": "PonP", "value": ponp if ponp is not None else "读取失败"},
                {"param": "0x2D", "name": "PAF", "value": paf if paf is not None else "读取失败"}]
        for i, seg in enumerate(segments, 1):
            plan.append({"param": f"0x{SEG_BASE + (i-1)*2:02X}", "name": f"SP{i}",
                         "value": int(round(seg["temp"] * scale)), "temp": seg["temp"]})
            plan.append({"param": f"0x{SEG_BASE + (i-1)*2 + 1:02X}", "name": f"t{i}",
                         "value": int(round(seg["minutes"] * 10)), "minutes": seg["minutes"]})
        return {"ok": True, "dry_run": True, "backup": backup, "plan": plan,
                "writes": [], "errors": [], "mismatch": [], "readback": None}

    scale = 10 if dpt >= 128 else 1

    def say(msg):
        if progress:
            progress(msg)

    # 0) 先停止，避免边跑边改
    say("停止程序")
    if not write_param(ser, addr, PARAM_SRUN, 1):
        errors.append("停止程序失败")

    # 1) 自动模式
    say("切换到自动模式")
    if not write_param(ser, addr, PARAM_AUTO, 1):
        errors.append("设置自动模式失败")

    # 2) 段数：只增不减
    #    不要把 Pno 缩小成实际段数——那会把手动改段数的空间锁死。
    #    现场做法是 Pno 保持较大值（如 50），靠段里的 -121 结束标记终止程序。
    need = len(segments)
    cur_pno = backup.get("pno") or 0
    target_pno = pno if pno is not None else max(cur_pno, need, DEFAULT_PNO)
    if cur_pno != target_pno:
        say(f"设置程序段数 = {target_pno}（原来 {cur_pno}，本次实际用 {need} 段）")
        if not write_param(ser, addr, PARAM_PNO, target_pno):
            errors.append(f"写段数 0x2B={target_pno} 失败")
    else:
        say(f"段数保持 {cur_pno}（本次实际用 {need} 段，靠 -121 结束标记终止）")

    # 3) 上电行为（和表里一样就不写）
    say(f"设置上电行为 = {ponp}")
    if backup.get("ponp") != ponp:
        if not write_param(ser, addr, PARAM_PONP, ponp):
            errors.append(f"写上电行为 0x2C={ponp} 失败")
    else:
        say("上电行为未变，跳过")

    # 4) 程序参数（和表里一样就不写）
    say(f"设置程序参数 = {paf}")
    if backup.get("paf") != paf:
        if not write_param(ser, addr, PARAM_PAF, paf):
            errors.append(f"写程序参数 0x2D={paf} 失败")
    else:
        say("程序参数未变，跳过")

    # 5) 逐段写
    writes = []
    for i, seg in enumerate(segments, 1):
        sp_addr = SEG_BASE + (i - 1) * 2
        t_addr = sp_addr + 1
        temp_raw = int(round(seg["temp"] * scale))
        time_raw = int(round(seg["minutes"] * 10))
        say(f"第 {i} 段: {seg['temp']}℃ -> 0x{sp_addr:02X}={temp_raw}, 0x{t_addr:02X}={time_raw}")
        # 不回读（每段 2 次写入，末尾统一回读校验；省掉 2N 次串口通讯）
        ok1 = write_param(ser, addr, sp_addr, temp_raw, verify=False)
        ok2 = write_param(ser, addr, t_addr, time_raw, verify=False)
        writes.append({"index": i, "sp_addr": f"0x{sp_addr:02X}", "sp_raw": temp_raw,
                       "t_addr": f"0x{t_addr:02X}", "t_raw": time_raw,
                       "ok": bool(ok1 and ok2)})
        if not (ok1 and ok2):
            errors.append(f"第 {i} 段写入失败")

    # 6) 回读校验
    say("回读校验")
    check = read_program(ser, addr, max_segments=len(segments))
    mismatch = _diff_segments(check, segments)

    # 逐段写的时候没回读（省通讯），这里读回对不上就重写一遍（这次带校验）
    if mismatch and not errors:
        say("回读不一致，重写一次")
        for i, seg in enumerate(segments, 1):
            sp_addr = SEG_BASE + (i - 1) * 2
            write_param(ser, addr, sp_addr, int(round(seg["temp"] * scale)))
            write_param(ser, addr, sp_addr + 1, int(round(seg["minutes"] * 10)))
        check = read_program(ser, addr, max_segments=len(segments))
        mismatch = _diff_segments(check, segments)

    return {"ok": not errors and not mismatch, "backup": backup,
            "writes": writes, "errors": errors, "mismatch": mismatch,
            "readback": check}


# ---------------------------------------------------------------- 运行控制

def control(ser, addr, action):
    """action: start / pause / stop → 0x1B 写 0 / 2 / 1"""
    mapping = {"start": 0, "pause": 2, "stop": 1}
    if action not in mapping:
        raise ValueError("action 必须是 start / pause / stop")
    ok = write_param(ser, addr, PARAM_SRUN, mapping[action])
    # 只回读 Srun 一个参数就够了（read_status 要读 6 个参数，慢）
    rn = read_param(ser, addr, PARAM_SRUN)
    run = rn["param"] if rn else None
    return {"ok": ok, "action": action, "run": run,
            "run_text": RUN_TEXT.get(run, "?"), "status": None}
