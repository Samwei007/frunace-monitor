#!/usr/bin/env python3
"""烧结炉 HTTP 接口服务（Python 标准库，零依赖）

前端（React）通过 /api/* 调用。启动：

    python sinter_api.py --port 8010

接口一览
--------
GET  /api/health                  服务与串口状态
GET  /api/furnaces                所有炉子的实时状态
GET  /api/map                     地址↔炉号映射
POST /api/map                     保存映射 {"4": "1号", ...}
GET  /api/identify/plan           温度指纹计划（只读）
POST /api/identify/prepare        写入温度指纹 {"confirm": true}
POST /api/identify/restore        SV 归零 {"confirm": true}
GET  /api/tasks                   任务列表
POST /api/tasks                   发布烧结任务（默认只校验不执行）
GET  /api/tasks/{id}              任务详情

任务状态机
----------
    draft → planned → running → done / aborted

当前版本只实现到 planned（校验 + 存档），真正下发程序留了 upload_program() 接口，
等现场确认程序段参数（0x2B/0x2C/0x50）后再接上。
"""

import argparse
import hashlib
import atexit
import json
import re
import secrets
import socket
import os
import sys

# 服务模式下 stdout 是管道，编码跟系统区域（GBK）走，
# 打印 ✔ / → 这类字符会 UnicodeEncodeError，导致日志丢行甚至任务中断。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.parse
import urllib.request
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import furnace_id as fid
import histdb  # noqa: E402
import sinter_program as sp  # noqa: E402
import door_ctl as dctl  # noqa: E402

TASKS_FILE = os.path.join(HERE, "sinter_tasks.json")
PROFILES_FILE = os.path.join(HERE, "sinter_profiles.json")
MAP_FILE = fid.MAP_FILE

_tasks_lock = threading.RLock()        # 任务文件读-改-写
_task_action_lock = threading.RLock()  # 任务动作整体串行（检查抢占→执行→落库）
_lock = _tasks_lock                    # 兼容旧引用


# ---------------------------------------------------------------- 存储

def load_json(path, default):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_tasks():
    return load_json(TASKS_FILE, {"next_id": 1, "tasks": []})


def save_tasks(d):
    save_json(TASKS_FILE, d)


def load_profiles():
    return load_json(PROFILES_FILE, {"next_id": 1, "profiles": []})


def save_profiles(d):
    save_json(PROFILES_FILE, d)


# ---------------------------------------------------------------- 业务

def furnaces_from_cache():
    """从后台采样缓存组装 /api/furnaces 的返回

    原来每次请求都实时读 8 台温控表（约 700ms，还抢串口锁），
    现在直接用采样线程每秒更新的缓存，响应降到毫秒级。
    缓存为空（刚启动）时才回退到实时读。
    """
    samples = {x.get("addr"): x for x in (_live_cache.get("samples") or [])}
    if not samples:
        return read_furnaces()

    out = []
    for addr in furnace_order():
        smp = samples.get(addr)
        furnace = dctl.addr_to_furnace(addr)
        if smp and smp.get("ok"):
            run = smp.get("run")
            step = smp.get("step")
            rs = _run_cache.get(addr, {})
            if run is None:
                run = rs.get("run")
            if step is None:
                step = _step_cache.get(addr)
            out.append({
                "addr": addr,
                "furnace": furnace,
                "name": furnace,
                "pv": smp.get("pv"),
                "sv": smp.get("sv"),
                "mv": smp.get("mv"),
                "run": run,
                "run_text": smp.get("run_text") or rs.get("run_text"),
                "step": step,
                "online": True,
            })
        else:
            out.append({"addr": addr, "furnace": furnace, "name": furnace,
                        "online": False})
    return {"ok": True, "furnaces": out, "cached": True}


def _furnace_no(addr):
    """从炉号名里取数字：'1号' -> 1，取不到排最后"""
    m = re.search(r"(\d+)", dctl.addr_to_furnace(addr) or "")
    return int(m.group(1)) if m else 999


def furnace_order(addrs=None):
    """按炉号 1→8 排序（不是按地址）

    地址映射是乱的（addr1=6号、addr7=1号…），
    所以所有对外列表都走这个函数。
    """
    return sorted(addrs or fid.DEFAULT_ADDRS, key=lambda a: (_furnace_no(a), a))


def read_furnaces(addrs=None):
    addrs = furnace_order(addrs or fid.DEFAULT_ADDRS)

    def run(ser):
        out = []
        for a in addrs:
            st = fid.read_state(ser, a)
            if st:
                out.append({
                    "addr": a,
                    "furnace": dctl.addr_to_furnace(a),
                    "name": dctl.addr_to_furnace(a),
                    "pv": round(st["pv"], 1),
                    "sv": round(st["sv"], 1),
                    "run": st["run"],
                    "run_text": {0: "运行", 1: "停止", 2: "保持"}.get(st["run"], "?"),
                    "online": True,
                })
            else:
                out.append({"addr": a, "furnace": dctl.addr_to_furnace(a),
                            "name": dctl.addr_to_furnace(a), "online": False})
        return out

    try:
        res = with_serial(run, wait=8, lock_timeout=10)
    except SerialBusy:
        return {"ok": False, "busy": True, "error": SERIAL_BUSY_TEXT, "furnaces": []}
    if res is None:
        return {"ok": False, "error": "串口被占用或不可用", "furnaces": []}
    return {"ok": True, "furnaces": res}


END_MARK = -121.0   # 程序结束标记（写入时间寄存器，即 -1210 原始值）


def expand_profile(profile):
    """把"工艺参数"展开成温控表认识的"段起点 + 时长"序列。

    界面输入：  起始温度 / 升温速率(℃/min) / 目标温度 / 保温时间(分钟)
    设备需要：  段n = (SP_n, t_n)，SP_n 是本段起点，t_n 是走到下一段 SP 的时长

    每段工艺展开成两条：
        (起始温度, (目标-起始)/速率)      ← 升温
        (目标温度, 保温时间)              ← 保温（保温为 0 则省略）
    末尾补一条结束标记 (最后目标温度, -121)。
    """
    errors = []
    segs = []
    prev_target = None
    for i, s in enumerate(profile, 1):
        try:
            start = float(s.get("start"))
            rate = float(s.get("rate"))
            target = float(s.get("target"))
            hold = float(s.get("hold") or 0)
        except (TypeError, ValueError):
            errors.append(f"第 {i} 段参数缺失或非法")
            continue
        if rate <= 0:
            errors.append(f"第 {i} 段升温速率必须大于 0")
            continue
        if hold < 0:
            errors.append(f"第 {i} 段保温时间不能为负")
            continue
        if prev_target is not None and abs(start - prev_target) > 0.5:
            errors.append(f"第 {i} 段起始温度 {start} 与上一段目标温度 {prev_target} 不连续")

        ramp_min = abs(target - start) / rate
        segs.append({"temp": round(start, 1), "minutes": round(ramp_min, 1), "kind": "ramp"})
        if hold > 0:
            segs.append({"temp": round(target, 1), "minutes": round(hold, 1), "kind": "hold"})
        prev_target = target

    if segs:
        segs.append({"temp": round(prev_target, 1), "minutes": END_MARK, "kind": "end"})
    return segs, errors


def validate_task(spec):
    """校验任务参数，返回 (ok, errors, normalized)"""
    errors = []
    raw = spec.get("addrs")
    if raw is None:
        raw = [spec.get("addr")] if spec.get("addr") is not None else []
    addrs = []
    for a in raw:
        if not isinstance(a, int) or not (1 <= a <= 8):
            errors.append(f"地址 {a!r} 必须是 1-8 之间的整数")
        else:
            addrs.append(a)
    addrs = sorted(set(addrs))
    if not addrs:
        errors.append("至少选择一个炉子（addrs）")
    addr = addrs[0] if addrs else None

    profile = spec.get("profile")
    if profile:
        if not isinstance(profile, list) or not profile:
            errors.append("profile 不能为空")
            profile = []
        segs, perr = expand_profile(profile)
        errors.extend(perr)
        spec = dict(spec)
        spec["segments"] = segs
    else:
        segs = spec.get("segments")
        if not isinstance(segs, list) or not segs:
            errors.append("segments 或 profile 必须提供一个")
            segs = []

    norm = []
    for i, s in enumerate(segs):
        try:
            temp = float(s.get("temp"))
            minutes = float(s.get("minutes"))
        except (TypeError, ValueError):
            errors.append(f"第 {i+1} 段参数非法")
            continue
        if not (-50 <= temp <= 1400):
            errors.append(f"第 {i+1} 段温度 {temp} 超出范围 (-50~1400)")
        if minutes != END_MARK and not (0 <= minutes <= 6000):
            errors.append(f"第 {i+1} 段时间 {minutes} 超出范围 (0~6000 分钟)")
        norm.append({"index": i + 1, "temp": temp, "minutes": minutes})

    total = sum(s["minutes"] for s in norm if s["minutes"] != END_MARK)
    return (len(errors) == 0), errors, {
        "addr": addr,
        "addrs": addrs,
        "segments": norm,
        "total_minutes": total,
        "peak_temp": max((s["temp"] for s in norm), default=None),
    }


def upload_program(addr, segments):
    """把程序段下发到温控表（当前未启用）

    正确帧格式（依据 2026-11-15 实测确认，与官方 AIBUS V8.0 表一致）：
        0x2B  Pno  程序段数
        0x2C  PonP 上电行为
        0x50 + (i-1)*2   SP_i  （温度原始值，按 dPt 换算）
        0x51 + (i-1)*2   t_i   （时间，0.1 分钟）
        0x1B  Srun 0=运行 1=停止

    注意：网上的旧示例（sf.py）把 Pno 写成 0x2F、PonP 写成 0x30，那是错的
    （0x2F 是"已运行时间"，只读）。切勿照抄。
    """
    raise NotImplementedError("程序下发尚未启用，需现场确认后接入")


# ---------------------------------------------------------------- HTTP

_serial_lock = threading.RLock()
_persistent = {"ser": None}
_live_cache = {"ts": 0, "samples": []}
_run_cache = {}          # addr -> {"run": 0/1/2, "run_text": "运行/停止/保持"}
_step_cache = {}         # addr -> 当前程序段号


SERIAL_LOCK_TIMEOUT = 60      # 接口层等串口的最长时间（秒）
SERIAL_BUSY_TEXT = "设备正在执行其他操作（如批量下发程序），请稍后重试"


class SerialBusy(Exception):
    """等串口超时：有别的操作正在占用"""


def with_serial(fn, wait=10, lock_timeout=None):
    """在串口独占锁内执行 fn(ser)。

    整个进程只保持一个串口句柄：后台采样线程和所有接口共用它，
    避免"SSE 长期占用端口，导致门控/下发打不开串口"。

    lock_timeout：最多等多久拿锁；None 表示用 SERIAL_LOCK_TIMEOUT。
    超时抛 SerialBusy（接口层会转成 503，后台线程会跳过这一轮）。
    """
    t = SERIAL_LOCK_TIMEOUT if lock_timeout is None else lock_timeout
    if not _serial_lock.acquire(timeout=t):
        raise SerialBusy(SERIAL_BUSY_TEXT)
    try:
        ser = _persistent.get("ser")
        if ser is None or not getattr(ser, "is_open", False):
            ser = fid.open_port(fid.DEFAULT_PORT, wait)
            if ser is None:
                return None
            _persistent["ser"] = ser
        try:
            return fn(ser)
        except Exception:
            try:
                ser.close()
            except Exception:
                pass
            _persistent["ser"] = None
            raise
    finally:
        try:
            _serial_lock.release()
        except RuntimeError:
            pass


def _close_serial():
    """显式关闭串口，让 COM3 立刻释放"""
    with _serial_lock:
        ser = _persistent.get("ser")
        _persistent["ser"] = None
        if ser is not None:
            try:
                ser.close()
                print("[串口] 已关闭，COM3 释放")
            except Exception as e:  # noqa: BLE001
                print(f"[串口] 关闭异常: {e}")


atexit.register(_close_serial)


def with_port(fn, wait=8, lock_timeout=None):
    try:
        res = with_serial(fn, wait, lock_timeout)
    except SerialBusy:
        return {"ok": False, "busy": True, "error": SERIAL_BUSY_TEXT}
    if res is None:
        return {"ok": False, "error": "串口被占用或不可用"}
    return res


_sample_cycle = 0


def _sampler():
    """后台每秒采样一次 PV/SV；每 5 轮补一次段号/运行状态"""
    global _sample_cycle
    while True:
        _sample_cycle += 1
        want_detail = (_sample_cycle % 5 == 0)
        try:
            def run(ser):
                samples = []
                for a in fid.DEFAULT_ADDRS:
                    d = sp.read_param(ser, a, 0x00, retries=2)
                    if d:
                        dpl = sp.read_dpt(ser, a)
                        scale = 10.0 if dpl >= 128 else 1.0
                        item = {
                            "addr": a,
                            "pv": round(d["pv"] / scale, 1),
                            "sv": round(d["sv"] / scale, 1),
                            "mv": d["mv"],
                            "ok": True,
                        }
                        if want_detail:
                            st = sp.read_param(ser, a, sp.PARAM_STEP)
                            rn = sp.read_param(ser, a, sp.PARAM_SRUN)
                            if st:
                                item["step"] = st["param"]
                                _step_cache[a] = st["param"]
                            if rn:
                                item["run"] = rn["param"]
                                item["run_text"] = sp.RUN_TEXT.get(rn["param"], "?")
                                _run_cache[a] = {"run": rn["param"],
                                                 "run_text": sp.RUN_TEXT.get(rn["param"], "?")}
                        if not want_detail:
                            # 用上一轮的缓存补全，避免每 5 秒有 4 秒是空的
                            rs = _run_cache.get(a)
                            if rs:
                                item["run"] = rs.get("run")
                                item["run_text"] = rs.get("run_text")
                            st_cached = _step_cache.get(a)
                            if st_cached is not None:
                                item["step"] = st_cached
                        samples.append(item)
                    else:
                        samples.append({"addr": a, "ok": False})
                return samples

            try:
                samples = with_serial(run, wait=3, lock_timeout=2)
            except SerialBusy:
                samples = None      # 设备忙，跳过这一轮
            if samples:
                _live_cache["samples"] = samples
                _live_cache["ts"] = int(time.time() * 1000)
                try:
                    check_alerts(samples)
                except Exception:
                    pass
                if _sample_cycle % HEAT_CHECK_EVERY_CYCLES == 0:
                    try:
                        check_heat_stall(samples)
                    except Exception:
                        pass
                if _sample_cycle % 15 == 0:
                    try:
                        auto_release_occupancy()
                    except Exception:
                        pass
        except Exception:
            pass
        time.sleep(1)


def find_task(tid):
    d = load_tasks()
    for t in d["tasks"]:
        if str(t["id"]) == str(tid):
            return d, t
    return d, None


# ---------------------------------------------------------------- 炉门

DOOR_GANG = 254                      # 总控板：全开全关
MAX_CONCURRENT = 8                   # 同时最多允许几个门动作

_door_lock = threading.Lock()
_door_cache = {"gang": [0] * 8, "doors": {}, "ts": 0.0}
_door_offline = set()
_door_poll_count = 0
_door_ops = {}                       # addr -> {"action","started_at","hold"}
_gang_op = {"active": False, "action": None, "started_at": None, "hold": 0, "error": None}


def _bits(action):
    mask = dctl.MASK_OPEN if action == "open" else dctl.MASK_CLOSE
    return [(mask >> i) & 1 for i in range(8)]


def _set_coils(slaves, bits):
    """给若干从站写同一组线圈（串口锁内串行发送，几百毫秒内完成）"""
    def run(ser):
        out = []
        for slave in slaves:
            ok, frame, resp, tries = dctl.write_coils(ser, slave, bits)
            out.append({"slave": slave, "ok": ok, "tries": tries})
        return out

    try:
        return with_serial(run, wait=10, lock_timeout=15)
    except SerialBusy:
        return [{"slave": s, "ok": False, "tries": 0, "busy": True,
                 "error": SERIAL_BUSY_TEXT} for s in slaves]


def _door_worker_one(addr, action, hold, name):
    """单炉动作：只占用这一个地址，其它门可以同时动"""
    bits = _bits(action)
    try:
        res = _set_coils([addr], bits)
        if not res or not res[0]["ok"]:
            with _door_lock:
                _door_ops.pop(addr, None)
            _set_coils([addr], [0] * 8)
            return
        with _door_lock:
            _door_cache["doors"][addr] = list(bits)
        time.sleep(hold)
    finally:
        _set_coils([addr], [0] * 8)
        with _door_lock:
            _door_ops.pop(addr, None)
            _door_cache["doors"][addr] = [0] * 8


def _door_worker_all(action, hold):
    """总控动作：与单炉动作互斥（254 的触点与各模块并联，同时动会打架）"""
    bits = _bits(action)
    try:
        res = _set_coils([DOOR_GANG], bits)
        if not res or not res[0]["ok"]:
            with _door_lock:
                _gang_op.update(active=False, action=None, error="继电器写入未确认")
            _set_coils([DOOR_GANG], [0] * 8)
            return
        with _door_lock:
            _door_cache["gang"] = list(bits)
        time.sleep(hold)
    finally:
        _set_coils([DOOR_GANG], [0] * 8)
        with _door_lock:
            _gang_op.update(active=False, action=None, hold=0)
            _door_cache["gang"] = [0] * 8


def _door_poller():
    """后台轮询 8 个门控模块的线圈状态，HTTP 接口只读缓存"""
    global _door_poll_count
    while True:
        try:
            todo = [a for a in range(1, 9) if a not in _door_offline or _door_poll_count % 15 == 0]

            def run(ser):
                out = {}
                for a in todo:
                    out[a] = dctl.read_coils(ser, a, retries=2)
                gang = dctl.read_coils(ser, DOOR_GANG, retries=2)
                return out, gang

            try:
                res = with_serial(run, wait=3, lock_timeout=3)
            except SerialBusy:
                res = None
            _door_poll_count += 1
            if res:
                doors, gang = res
                with _door_lock:
                    for a, v in doors.items():
                        if v is None:
                            _door_offline.add(a)
                        else:
                            _door_offline.discard(a)
                            if a not in _door_ops:          # 动作中的门以 worker 为准
                                _door_cache["doors"][a] = v
                    if gang is not None and not _gang_op["active"]:
                        _door_cache["gang"] = gang
                    _door_cache["ts"] = time.time()
        except Exception:
            pass
        time.sleep(2)


def door_snapshot():
    """只读缓存，不碰串口"""
    with _door_lock:
        doors_raw = dict(_door_cache["doors"])
        gang = list(_door_cache["gang"])
        ts = _door_cache["ts"]
        ops = {a: dict(v) for a, v in _door_ops.items()}
        gop = dict(_gang_op)

    temps = {x["addr"]: x.get("pv") for x in _live_cache.get("samples", [])}
    now = time.time()
    out_doors = []
    for addr in furnace_order():
        r = doors_raw.get(addr)
        op = ops.get(addr)
        remain = max(0, int(op["hold"] - (now - op["started_at"]))) if op else 0
        rs = _run_cache.get(addr, {})
        out_doors.append({
            "addr": addr,
            "furnace": dctl.addr_to_furnace(addr),
            "run": rs.get("run"),
            "run_text": rs.get("run_text"),
            "online": r is not None,
            "relays": r,
            "open_active": bool(r and r[0] and r[1]),
            "close_active": bool(r and r[2] and r[3]),
            "moving": bool(op),
            "op_action": op["action"] if op else None,
            "op_remain": remain,
            "pv": temps.get(addr),
        })

    gang_remain = 0
    if gop["active"] and gop["started_at"]:
        gang_remain = max(0, int(gop["hold"] - (now - gop["started_at"])))

    return {
        "ok": True,
        "safe_temp": dctl.SAFE_TEMP,
        "stale": (now - ts) > 6 if ts else True,
        "gang": {"addr": DOOR_GANG, "relays": gang,
                 "open_active": bool(gang and gang[0] and gang[1]),
                 "close_active": bool(gang and gang[2] and gang[3]),
                 "moving": gop["active"], "op_action": gop["action"],
                 "op_remain": gang_remain},
        "doors": out_doors,
        "temps": [{"addr": a, "pv": t} for a, t in sorted(temps.items())],
        "running_count": len(ops),
    }


def _plan_all_open(snap):
    """「全部炉门打开」的逐台计划：返回 (opened, skipped)

    温度 ≥ SAFE_TEMP（150℃）或温度未知的跳过，其余打开。
    不能用 254 总控板：总控是一起通电，没法只开一部分。
    """
    temps = {t["addr"]: t.get("pv") for t in snap.get("temps", []) if t.get("addr") is not None}
    offline = {d["addr"] for d in (snap.get("doors") or []) if not d.get("online")}
    opened, skipped = [], []
    for addr in furnace_order():
        name = dctl.addr_to_furnace(addr)
        pv = temps.get(addr)
        if addr in offline:
            skipped.append({"addr": addr, "furnace": name, "pv": pv, "reason": "门控离线"})
            continue
        if pv is None:
            skipped.append({"addr": addr, "furnace": name, "pv": None, "reason": "温度未知"})
            continue
        if float(pv) >= dctl.SAFE_TEMP:
            skipped.append({"addr": addr, "furnace": name, "pv": pv,
                            "reason": f"≥{dctl.SAFE_TEMP:g}℃"})
            continue
        opened.append({"addr": addr, "furnace": name, "pv": pv})
    return opened, skipped


def _hot_addrs(snap, ignore=()):
    return [t for t in snap.get("temps", [])
            if t["pv"] is not None and t["pv"] >= dctl.SAFE_TEMP and t["addr"] not in ignore]


def live_stream(handler):
    """SSE：只推缓存，不碰串口"""
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "keep-alive")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()

    last_ts = 0
    try:
        while True:
            ts = _live_cache.get("ts") or 0
            if ts and ts != last_ts:
                last_ts = ts
                payload = json.dumps({"ts": ts, "samples": _live_cache.get("samples", [])},
                                     ensure_ascii=False)
                handler.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                handler.wfile.flush()
            time.sleep(0.4)
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass



# ---------------------------------------------------------------- 烧结温升记录

RUN_DIR = os.path.normpath(os.path.join(HERE, "..", "data", "runs"))
_rec_lock = threading.Lock()
_rec_active = {}          # addr -> session dict
REC_INTERVAL = 5          # 秒


def _rec_new_session(task, addr, action):
    os.makedirs(RUN_DIR, exist_ok=True)
    furnace = dctl.addr_to_furnace(addr)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    fn = f"{stamp}_task{task['id']}_f{addr}_{furnace}.csv"
    path = os.path.join(RUN_DIR, fn)
    fh = open(path, "w", encoding="utf-8", newline="")
    fh.write("ts,iso,pv,sv,mv,step,run\n")
    fh.flush()
    sess = {
        "task_id": task["id"],
        "addr": addr,
        "furnace": furnace,
        "file": fn,
        "path": path,
        "started_at": int(time.time() * 1000),
        "ended_at": None,
        "samples": 0,
        "fh": fh,
        "idle": 0,
    }
    with _rec_lock:
        old = _rec_active.get(addr)
        if old:
            _rec_close(old, "restart")
        _rec_active[addr] = sess
    try:
        sess["run_id"] = histdb.upsert_run(fn, addr, furnace, task["id"],
                                           started_ms=sess["started_at"], samples=0)
    except Exception as e:  # noqa: BLE001
        print(f"[索引] 建条目失败: {e}")
        sess["run_id"] = None
    print(f"[记录] 开始记录 {furnace}(地址{addr}) -> {fn}")
    return sess


def _finish_task_from_record(sess, reason="程序结束（温控表停止）"):
    """记录线程看到程序结束（run=1 连续 3 次）时，把任务标成 done

    之前只关了记录，任务状态一直挂着 running，
    导致面板重新启动后看板仍然显示这个旧任务（操作人/峰值都不对）。
    """
    tid = sess.get("task_id")
    if not tid:
        return
    now = datetime.now().isoformat(timespec="seconds")
    with _tasks_lock:
        d, t = find_task(tid)
        if not t:
            return
        if t.get("status") not in ACTIVE_STATUS:
            return
        t["status"] = "done"
        t["ended_at"] = now
        t["end_reason"] = reason
        save_tasks(d)
    print(f"[任务] #{tid} 程序结束 → done")


def _rec_close(sess, reason=""):
    if not sess or sess["ended_at"]:
        return
    sess["ended_at"] = int(time.time() * 1000)
    try:
        sess["fh"].close()
    except Exception:
        pass
    rid = sess.get("run_id")
    if rid:
        try:
            with open(sess["path"], encoding="utf-8") as f:
                last = None
                for line in f:
                    last = line
                if last:
                    last_ts = int(last.split(",")[0])
                    histdb.upsert_run(sess["file"], sess["addr"], sess["furnace"],
                                      sess["task_id"], ended_ms=last_ts,
                                      samples=sess["samples"])
        except Exception:
            pass
    print(f"[记录] 结束 {sess['furnace']}（{sess['samples']} 点，{reason}）")


def _rec_resume(task, addr):
    """续接该任务已有的 CSV（追加写，不新建文件）"""
    furnace = dctl.addr_to_furnace(addr)
    os.makedirs(RUN_DIR, exist_ok=True)

    best = None
    try:
        pat = re.compile(rf"^(\d{{8}}_\d{{6}})_task{task['id']}_f{addr}_.+\.csv$")
        for fn_ in os.listdir(RUN_DIR):
            if pat.match(fn_) and (best is None or fn_ > best):
                best = fn_
    except OSError:
        pass

    if not best:
        return _rec_new_session(task, addr, "resume")

    path = os.path.join(RUN_DIR, best)
    try:
        fh = open(path, "a", encoding="utf-8", newline="")
    except OSError as e:
        print(f"[记录] 续录失败 {best}: {e}")
        return _rec_new_session(task, addr, "resume")

    try:
        with open(path, encoding="utf-8") as f:
            samples = max(0, sum(1 for _ in f) - 1)
    except OSError:
        samples = 0

    sess = {
        "task_id": task["id"], "addr": addr, "furnace": furnace,
        "file": best, "path": path,
        "started_at": int(time.time() * 1000),
        "ended_at": None, "samples": samples, "fh": fh, "idle": 0,
    }
    with _rec_lock:
        old = _rec_active.get(addr)
        if old and not old.get("ended_at"):
            _rec_close(old, "restart")
        _rec_active[addr] = sess
    try:
        sess["run_id"] = histdb.upsert_run(best, addr, furnace, task["id"],
                                           samples=samples)
    except Exception:
        sess["run_id"] = None
    print(f"[记录] 续录 {furnace}(地址{addr}) -> {best}（已有 {samples} 点）")
    return sess


def rec_start(task, addrs):
    for a in addrs:
        _rec_new_session(task, a, "start")


def rec_stop(addrs=None):
    with _rec_lock:
        targets = list(_rec_active.values()) if addrs is None else [
            s for s in _rec_active.values() if s["addr"] in set(addrs)]
        for s in targets:
            _rec_close(s, "stop")
            _rec_active.pop(s["addr"], None)


def _recorder():
    """每 5 秒采一次 PV/SV，追加到对应的 CSV"""
    while True:
        try:
            with _rec_lock:
                sessions = [s for s in _rec_active.values() if not s["ended_at"]]
            if sessions:
                addrs = sorted({s["addr"] for s in sessions})

                def run(ser):
                    out = {}
                    for a in addrs:
                        d = sp.read_param(ser, a, 0x00, retries=2)
                        if not d:
                            out[a] = None
                            continue
                        dpl = sp.read_dpt(ser, a)
                        scale = 10.0 if dpl >= 128 else 1.0
                        st = sp.read_param(ser, a, sp.PARAM_STEP)
                        rn = sp.read_param(ser, a, sp.PARAM_SRUN)
                        out[a] = {
                            "pv": round(d["pv"] / scale, 1),
                            "sv": round(d["sv"] / scale, 1),
                            "mv": d["mv"],
                            "step": st["param"] if st else None,
                            "run": rn["param"] if rn else None,
                        }
                    return out

                try:
                    data = with_serial(run, wait=5, lock_timeout=3) or {}
                except SerialBusy:
                    data = {}
                now = int(time.time() * 1000)
                iso = time.strftime("%Y-%m-%d %H:%M:%S")
                with _rec_lock:
                    for s in sessions:
                        v = data.get(s["addr"])
                        if not v:
                            continue
                        try:
                            s["fh"].write(f"{now},{iso},{v['pv']},{v['sv']},{v['mv']},"
                                          f"{v['step'] if v['step'] is not None else ''},"
                                          f"{v['run'] if v['run'] is not None else ''}\n")
                            s["fh"].flush()
                            s["samples"] += 1
                            if s.get("run_id"):
                                histdb.insert_point(
                                    s["run_id"], now, v["pv"], v["sv"], v["mv"],
                                    v["step"], v["run"])
                        except Exception:
                            pass
                        # 表停了连续 3 次就自动收尾
                        if v["run"] == 1:
                            s["idle"] += 1
                            if s["idle"] >= 3:
                                _rec_close(s, "程序结束")
                                _rec_active.pop(s["addr"], None)
                                # 同一任务的其他炉子如果也都停了，就把任务标成 done
                                still = [x for x in _rec_active.values()
                                         if x.get("task_id") == s.get("task_id")
                                         and not x.get("ended_at")]
                                if not still:
                                    try:
                                        _finish_task_from_record(s)
                                    except Exception as e:  # noqa: BLE001
                                        print(f"[任务] 标 done 失败: {e}")
                        else:
                            s["idle"] = 0
        except Exception:
            pass
        time.sleep(REC_INTERVAL)


def _read_run_file(path, addr_furnace=None):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            next(f, None)
            for line in f:
                parts = line.strip().split(",")
                if len(parts) < 7:
                    continue
                try:
                    rows.append({
                        "ts": int(parts[0]),
                        "pv": float(parts[2]),
                        "sv": float(parts[3]),
                        "mv": int(parts[4]) if parts[4] else None,
                        "step": int(parts[5]) if parts[5] else None,
                        "run": int(parts[6]) if parts[6] else None,
                    })
                except ValueError:
                    continue
    except FileNotFoundError:
        pass
    return rows


REC_RE = re.compile(r"^(\d{8}_\d{6})_(task\d+)_f(\d+)_(.+)\.csv$", re.UNICODE)


def list_records(addr=None):
    """记录清单：优先读 SQLite 索引，缺的才回退扫 CSV"""
    os.makedirs(RUN_DIR, exist_ok=True)
    try:
        indexed = histdb.list_runs(addr)
    except Exception:
        indexed = {}

    out = []
    for fn in sorted(os.listdir(RUN_DIR), reverse=True):
        m = REC_RE.match(fn)
        if not m:
            continue
        stamp, task, faddr, furnace = m.group(1), m.group(2), int(m.group(3)), m.group(4)
        if addr is not None and faddr != addr:
            continue

        row = indexed.get(fn)
        if row and row.get("samples"):
            start_ts, end_ts, samples = row.get("started_ms"), row.get("ended_ms"), row["samples"]
        else:
            # 索引里没有（新文件或坏库）：读一次 CSV，顺手入库
            path = os.path.join(RUN_DIR, fn)
            rows = _read_run_file(path)
            start_ts = rows[0]["ts"] if rows else None
            end_ts = rows[-1]["ts"] if rows else None
            samples = len(rows)
            if not row:
                try:
                    histdb.index_file(fn, path)
                except Exception:
                    pass

        with _rec_lock:
            recording = any(s_["file"] == fn and not s_["ended_at"] for s_ in _rec_active.values())

        out.append({
            "file": fn,
            "addr": faddr,
            "furnace": furnace,
            "task_id": task,
            "started_at": start_ts,
            "ended_at": end_ts,
            "samples": samples,
            "duration_min": round((end_ts - start_ts) / 60000, 1) if start_ts and end_ts else 0,
            "recording": recording,
        })
    return out


def history_points(addr, frm, to, step_s):
    """曲线数据：优先查 SQLite 索引（走时间索引），没有才回退读 CSV"""
    try:
        pts = histdb.query_points(addr, frm, to, step_s)
        if pts:
            return pts
    except Exception as e:  # noqa: BLE001
        print(f"[索引] 查询失败，回退 CSV: {e}")

    rows = []
    for rec in list_records(addr):
        rows.extend(r for r in _read_run_file(os.path.join(RUN_DIR, rec["file"]))
                    if frm <= r["ts"] <= to)
    rows.sort(key=lambda r: r["ts"])
    if step_s and step_s > 0:
        bucket = step_s * 1000
        out, last = [], None
        for r in rows:
            b = r["ts"] // bucket
            if b != last:
                out.append({"ts": r["ts"], "pv": r["pv"], "sv": r["sv"]})
                last = b
        return out
    return [{"ts": r["ts"], "pv": r["pv"], "sv": r["sv"]} for r in rows]


# ---------------------------------------------------------------- 登录鉴权

AUTH_FILE = os.path.join(HERE, "auth.json")
SESSION_TTL = 0                 # 0 = 不再超时退出（一直保持登录，直到手动退出或后端重启）
COOKIE_MAX_AGE = 400 * 24 * 3600  # 浏览器对 Cookie 允许的最长有效期（400 天）
PBKDF2_ITER = 200_000

_sessions = {}                  # token(sha256) -> {"user","exp",...}
SESSIONS_FILE = os.path.join(HERE, "sessions.json")   # 会话落盘：重启/开机后不用重新登录
_fails = {}                     # ip -> {"count": int, "until": float}
_auth_lock = threading.Lock()

PUBLIC_PATHS = ("/api/health", "/api/auth/login", "/api/auth/me",
                "/api/auth/feishu/start", "/api/auth/feishu/callback",
                "/api/auth/feishu/status", "/api/auth/feishu/exchange",
                "/api/bootstrap")


def _hash_password(password, salt=None, iters=PBKDF2_ITER):
    import hashlib, secrets as _secrets
    salt = salt or _secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iters)
    return {"salt": salt, "hash": dk.hex(), "iterations": iters}


def _verify_password(password, rec):
    import hashlib, hmac
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             bytes.fromhex(rec["salt"]), rec["iterations"])
    return hmac.compare_digest(dk.hex(), rec["hash"])


def load_auth():
    return load_json(AUTH_FILE, None)


def ensure_auth(default_user="admin", default_pw=None):
    """首次启动时创建账号

    默认密码不再写死在代码里：没指定就随机生成并打印一次，
    避免仓库里出现「默认密码」这种公开后门。
    """
    if load_auth():
        return

    password = default_pw or secrets.token_urlsafe(9)
    rec = _hash_password(password)
    rec["username"] = default_user
    rec["role"] = "admin"
    rec["created_at"] = datetime.now().isoformat(timespec="seconds")
    save_json(AUTH_FILE, rec)

    print("=" * 56)
    print(f"[鉴权] 已创建账号 {default_user}")
    print(f"[鉴权] 初始密码：{password}")
    print("[鉴权] 请立即登录并修改，此密码只显示这一次")
    print("=" * 56)


def _sess_key(token):
    """会话里只存 token 的 sha256，文件里不落明文"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _save_sessions():
    """把当前所有会话写盘（调用时已持 _auth_lock）"""
    try:
        save_json(SESSIONS_FILE, {"sessions": _sessions})
    except Exception as e:  # noqa: BLE001
        print(f"[鉴权] 保存会话失败: {e}")


def _load_sessions():
    """启动时恢复会话：重启 / 关机开机后不用重新登录"""
    try:
        d = load_json(SESSIONS_FILE, {}) or {}
        items = d.get("sessions") or {}
    except Exception as e:  # noqa: BLE001
        print(f"[鉴权] 读取会话失败: {e}")
        return
    now = time.time()
    restored = 0
    with _auth_lock:
        for k, v in items.items():
            if not isinstance(v, dict) or not v.get("user"):
                continue
            exp = v.get("exp")
            if exp is not None and exp < now:
                continue
            _sessions[k] = v
            restored += 1
    if restored:
        print(f"[鉴权] 已恢复 {restored} 个登录会话", flush=True)


def _cookie_token(handler):
    raw = handler.headers.get("Cookie") or ""
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k == "sid":
                return v
    return None


def _sess_exp(now):
    """会话过期时间；SESSION_TTL=0 表示永不过期"""
    return now + SESSION_TTL if SESSION_TTL > 0 else None


def _current_user(handler):
    token = _cookie_token(handler)
    if not token:
        return None
    now = time.time()
    with _auth_lock:
        sess = _sessions.get(_sess_key(token))
        if not sess:
            return None
        exp = sess.get("exp")
        if exp is not None and exp < now:
            _sessions.pop(_sess_key(token), None)
            return None
        if SESSION_TTL > 0:
            sess["exp"] = now + SESSION_TTL      # 滑动续期
        return sess["user"]



# ---------------------------------------------------------------- 飞书通知

FEISHU_NOTIFY_URL = "http://127.0.0.1:8020/notify"
_alert_cd = {}          # (kind, addr) -> 上次发送时间
_offline_cnt = {}       # addr -> 连续离线次数
_ot_cnt = {}            # addr -> 连续超温次数
ALERT_OVERTEMP = 30     # PV 超过 SV 多少度算超温
ALERT_HOLD = 3          # 连续几次采样才报
ALERT_CD = 600          # 同一报警冷却 10 分钟


def notify_feishu(text=None, card=None):
    """发给本地飞书机器人进程（不阻塞、失败静默）"""
    payload = {}
    if text:
        payload["text"] = text
    if card:
        payload["card"] = card
    if not payload:
        return

    def _post():
        try:
            req = urllib.request.Request(
                FEISHU_NOTIFY_URL,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass

    threading.Thread(target=_post, daemon=True).start()


def _card(title, template, fields, note=""):
    els = [{
        "tag": "div",
        "fields": [{"is_short": True,
                    "text": {"tag": "lark_md", "content": f"**{k}**\n{v}"}}
                   for k, v in fields],
    }]
    if note:
        els += [{"tag": "hr"}, {"tag": "note",
                                "elements": [{"tag": "plain_text", "content": note}]}]
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": els,
    }


def _cool(kind, addr, sec=ALERT_CD):
    key = (kind, addr)
    now = time.time()
    if now - _alert_cd.get(key, 0) < sec:
        return False
    _alert_cd[key] = now
    return True


def _salute(name):
    """统一称呼：张三同学"""
    name = (name or "").strip()
    return f"{name}同学" if name and name not in ("未登记", "未登记（面板启动）") else ""


def push_feishu_async(**kw):
    """后台线程推送，不阻塞接口响应

    飞书接口一次要 0.4 秒以上（网络差时几秒），
    放在「启动/停止」的请求路径里会让按钮转圈很久。
    """
    def work():
        try:
            push_feishu(**kw)
        except Exception as e:  # noqa: BLE001
            print(f"[飞书] 异步推送失败: {e}")
    threading.Thread(target=work, daemon=True).start()


def push_feishu(text=None, card_obj=None, open_id=None, chat_id=None):
    """统一推送入口

    1) 优先直连飞书 API（需要 im:message:send_as_bot 权限）
    2) 失败则退回本地机器人 /notify（feishu_bot.py 在跑时可用）
    3) 都不行就只记日志，不影响主流程
    """
    cfg = feishu_conf()
    target_open = (open_id or "").strip()
    target_chat = (chat_id or cfg.get("default_chat_id") or "").strip()

    try:
        import feishu_notify as fn
        if target_open:
            fn.send_to_user(target_open, text=text, card_obj=card_obj)
            return True
        if target_chat:
            fn.send_to_chat(target_chat, text=text, card_obj=card_obj)
            return True
    except Exception as e:  # noqa: BLE001
        print(f"[飞书] 直连推送失败（{target_open or target_chat or '无接收人'}）: {e}")

    try:
        if text or card_obj:
            notify_feishu(text=text, card=card_obj)
            return True
    except Exception:
        pass
    return False


def _running_task_for(addr, tasks):
    """找某台炉子上正在跑的任务"""
    for t in tasks:
        if t.get("status") not in ACTIVE_STATUS:
            continue
        if addr in _task_addrs(t):
            return t
    return None


# 升温异常：SV 明显高于 PV，且加热输出很大，持续超过这个时间就告警
HEAT_CHECK_EVERY_CYCLES = 300   # 每 300 轮采样（约 5 分钟）检查一次升温情况
HEAT_STALL_SECONDS = 600        # 偏差持续多久才告警（配合上面的间隔，实际约 10 分钟）
HEAT_STALL_DIFF = 50.0        # SV - PV 至少差这么多度
HEAT_STALL_MV = 80            # 输出百分比至少这么高
_heat_stall_since = {}        # addr -> 起始时间


def check_heat_stall(samples):
    """升温异常告警：设定温度上不去、输出却很大

    典型原因：加热棒断、接触器不吸合、热电偶漂移、炉门没关严。
    """
    now = time.time()
    tasks = load_tasks().get("tasks", [])

    for s in samples:
        addr = s.get("addr")
        pv, sv, mv = s.get("pv"), s.get("sv"), s.get("mv")
        if not s.get("ok") or pv is None or sv is None or mv is None:
            _heat_stall_since.pop(addr, None)
            continue
        if s.get("run") not in (0,):        # 只在正式运行时判断，保持/停止不判断
            _heat_stall_since.pop(addr, None)
            continue

        gap = float(sv) - float(pv)
        if gap >= HEAT_STALL_DIFF and float(mv) >= HEAT_STALL_MV:
            since = _heat_stall_since.get(addr)
            if since is None:
                _heat_stall_since[addr] = now
            elif now - since >= HEAT_STALL_SECONDS and _cool("heat_stall", addr, 1800):
                task = _running_task_for(addr, tasks)
                furnace = dctl.addr_to_furnace(addr)
                card = _card(
                    f"🔥 {furnace} 升温异常", "orange",
                    [("设定温度", f"{sv}℃"), ("当前温度", f"{pv}℃"),
                     ("差距", f"{gap:.0f}℃"), ("加热输出", f"{mv}%")],
                    "{}已持续 {} 分钟没有拉近，请检查加热回路、炉门与传感器".format(
                        (_salute((task or {}).get("operator")) + "，") if task else "",
                        int((now - since) / 60)))
                push_feishu_async(card_obj=card,
                            open_id=(task or {}).get("operator_id"),
                            chat_id=feishu_conf().get("default_chat_id"))
                _heat_stall_since[addr] = now
        else:
            _heat_stall_since.pop(addr, None)


def check_alerts(samples):
    """在采样线程里调用：超温 / 离线告警"""
    now_s = {s["addr"]: s for s in samples}
    for addr, smp in now_s.items():
        furnace = dctl.addr_to_furnace(addr)
        if not smp.get("ok"):
            _offline_cnt[addr] = _offline_cnt.get(addr, 0) + 1
            _ot_cnt[addr] = 0
            if _offline_cnt[addr] == 3 and _cool("offline", addr, 1800):
                notify_feishu(card=_card(
                    f"⚠️ {furnace} 通讯中断", "red",
                    [("炉号", furnace), ("地址", addr), ("状态", "连续 3 次读不到数据")],
                    "请检查温控表电源和 485 接线"))
            continue

        _offline_cnt[addr] = 0
        pv, sv = smp.get("pv"), smp.get("sv")
        if pv is not None and sv is not None and sv > 0 and pv >= sv + ALERT_OVERTEMP:
            _ot_cnt[addr] = _ot_cnt.get(addr, 0) + 1
            if _ot_cnt[addr] == ALERT_HOLD and _cool("overtemp", addr):
                notify_feishu(card=_card(
                    f"🔥 {furnace} 温度超限", "red",
                    [("当前温度", f"{pv}℃"), ("设定温度", f"{sv}℃"),
                     ("超出", f"{round(pv - sv, 1)}℃"), ("炉号", furnace)]))
        else:
            _ot_cnt[addr] = 0



# ---------------------------------------------------------------- 静态文件（前端 dist）

DIST_DIR = os.path.normpath(os.path.join(HERE, "..", "web", "dist"))

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".map": "application/json",
}


def serve_static(handler, path):
    """返回 True 表示已经处理"""
    if not os.path.isdir(DIST_DIR):
        return False

    rel = path.lstrip("/") or "index.html"
    full = os.path.normpath(os.path.join(DIST_DIR, rel))

    # 防目录穿越
    if not full.startswith(DIST_DIR):
        return False

    if os.path.isdir(full):
        full = os.path.join(full, "index.html")

    # SPA 兜底：没有扩展名且文件不存在 → index.html
    if not os.path.isfile(full) and "." not in os.path.basename(rel):
        full = os.path.join(DIST_DIR, "index.html")

    if not os.path.isfile(full):
        return False

    ext = os.path.splitext(full)[1].lower()
    ctype = MIME.get(ext, "application/octet-stream")
    try:
        with open(full, "rb") as f:
            data = f.read()
    except OSError:
        return False

    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(data)))
    # index.html 不缓存，带 hash 的静态资源长期缓存
    if os.path.basename(full) == "index.html":
        handler.send_header("Cache-Control", "no-cache")
    else:
        handler.send_header("Cache-Control", "public, max-age=31536000")
    handler.end_headers()
    if not getattr(handler, "head_only", False):
        handler.wfile.write(data)
    return True




# ---------------------------------------------------------------- 飞书网页登录（SSO）

FEISHU_CONF = os.path.join(HERE, "feishu.json")
FEISHU_USERS = os.path.join(HERE, "feishu_users.json")
_oauth_states = {}      # state -> 过期时间
_state_lock = threading.Lock()


def feishu_conf():
    try:
        d = load_json(FEISHU_CONF, {}) or {}
    except Exception:
        return {}
    return d


def feishu_ready():
    c = feishu_conf()
    return bool(c.get("app_id") and c.get("app_secret"))


def _feishu_app_token(app_id, app_secret):
    body = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode()
    req = urllib.request.Request(
        "https://open.feishu.cn/open-apis/auth/v3/app_access_token/internal",
        data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    if d.get("code") != 0:
        raise RuntimeError(f"app_access_token 失败: {d.get('msg')}")
    return d["app_access_token"]


def _feishu_user_info(app_token, code):
    body = json.dumps({"grant_type": "authorization_code", "code": code}).encode()
    req = urllib.request.Request(
        "https://open.feishu.cn/open-apis/authen/v1/access_token",
        data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {app_token}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    if d.get("code") != 0:
        raise RuntimeError(f"换取用户信息失败: {d.get('msg')}")
    return d.get("data") or {}


def _remember_feishu_user(open_id, name, avatar=""):
    try:
        d = load_json(FEISHU_USERS, {}) or {}
    except Exception:
        d = {}
    rec = d.get(open_id) or {}
    rec.update({"name": name, "avatar": avatar,
                "last_login": datetime.now().isoformat(timespec="seconds")})
    if "role" not in rec:
        rec["role"] = "operator"
    d[open_id] = rec
    save_json(FEISHU_USERS, d)
    return rec


_feishu_tickets = {}          # ticket -> {"open_id","name","exp"}
_ticket_lock = threading.Lock()


def _new_ticket(open_id, name, ttl=120):
    tk = secrets.token_urlsafe(24)
    with _ticket_lock:
        now = time.time()
        for k, v in list(_feishu_tickets.items()):
            if v["exp"] < now:
                _feishu_tickets.pop(k, None)
        _feishu_tickets[tk] = {"open_id": open_id, "name": name, "exp": now + ttl}
    return tk


def _consume_ticket(tk):
    with _ticket_lock:
        v = _feishu_tickets.pop(tk or "", None)
    if not v or v["exp"] < time.time():
        return None
    return v


# 飞书登录后允许回跳的本站地址（局域网 / 本机 / 公网域名）
LAN_ORIGINS = (
    "https://matpilot.top",
    "https://www.matpilot.top",
    "https://v6.matpilot.top",
    "http://192.168.0.2:8010",
    "http://127.0.0.1:8010",
    "http://localhost:8010",
)


def _safe_return(url):
    """只允许回到白名单里的本站地址，防开放重定向"""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    for o in LAN_ORIGINS:
        if url == o:
            return url
    return ""


def _state_secret():
    """用 app_secret 派生签名密钥（改动配置即失效，符合预期）"""
    c = feishu_conf()
    sec = c.get("app_secret") or "furnace-default-secret"
    return sec.encode("utf-8")


def _new_state(return_to=""):
    """无状态 state：时间戳 + 签名 + 回跳地址

    return_to 用于局域网登录：飞书回调在公网域名上完成后，
    再带票据跳回 http://192.168.0.2:8010 建立内网会话。
    """
    import base64 as _b64
    import hashlib as _hl
    import hmac as _hm

    ts = int(time.time())
    ret = (return_to or "").strip()
    ret_b = _b64.urlsafe_b64encode(ret.encode()).decode().rstrip("=") if ret else ""
    msg = f"feishu:{ts}:{ret}".encode()
    sig = _hm.new(_state_secret(), msg, _hl.sha256).digest()
    return f"{ts}.{_b64.urlsafe_b64encode(sig).decode().rstrip('=')}.{ret_b}"


def _verify_state(st, ttl=1800):
    """校验 state，返回回跳地址（失败返回 None）"""
    import base64 as _b64
    import hashlib as _hl
    import hmac as _hm

    try:
        parts = (st or "").split(".")
        ts_s, sig_s = parts[0], parts[1]
        ret_b = parts[2] if len(parts) > 2 else ""
        ts = int(ts_s)
    except Exception:
        return None

    if time.time() - ts > ttl:
        return None
    if ts > time.time() + 60:
        return None

    ret = ""
    if ret_b:
        try:
            ret = _b64.urlsafe_b64decode(ret_b + "=" * (-len(ret_b) % 4)).decode()
        except Exception:
            return None

    pad = "=" * (-len(sig_s) % 4)
    try:
        got = _b64.urlsafe_b64decode(sig_s + pad)
    except Exception:
        return None

    msg = f"feishu:{ts}:{ret}".encode()
    expect = _hm.new(_state_secret(), msg, _hl.sha256).digest()
    if not _hm.compare_digest(got, expect):
        return None
    return ret



# ---------------------------------------------------------------- 占用与抢占

ACTIVE_STATUS = ("running", "paused")
FINISHED_STATUS = ("done", "stopped")
RELEASE_TEMP = 100.0        # 炉温降到这个值以下才解除占用（与开门联锁阈值一致）
AUTO_DONE_SECONDS = 600     # 任务显示运行中但炉子已停且低温超过这么久 → 自动收尾


def _task_addrs(t):
    return [int(x) for x in (t.get("addrs") or ([t["addr"]] if t.get("addr") else []))]


def _task_occupies(t, pv, run):
    """该任务是否仍占着这台炉子（以温控表实际状态为准）

    状态决定归属，温控表状态决定阶段：
      running/paused  表在跑 → 占用；表停了但炉温 >100℃ → 降温中（占用）
      done/stopped    只占"降温"：表停了且还热 → 占用
                      表又跑起来了 → 说明有人面板重新启动，不算这个任务
      superseded/preempted/uploaded/planned  → 不占用
    """
    if t.get("occupancy_released_at"):
        return False

    st = t.get("status")
    if st in ("superseded", "preempted", "planned", "uploaded"):
        return False
    if st not in ACTIVE_STATUS and st not in FINISHED_STATUS:
        return False

    if st in ACTIVE_STATUS:
        if run in (0, 2):
            return True
        return pv is not None and float(pv) > RELEASE_TEMP

    # 已结束的任务：只在降温阶段占着
    if run in (0, 2):
        return False
    return pv is not None and float(pv) > RELEASE_TEMP


def _occ_phase(t, pv, run):
    if t.get("occupancy_released_at"):
        return None
    if run in (0, 2):
        return "running"
    if pv is not None and float(pv) > RELEASE_TEMP:
        return "cooling"
    return None


def _phase_text(t, pv, run):
    return {"running": "运行中", "cooling": "降温中"}.get(_occ_phase(t, pv, run), "")


# ---------------------------------------------------------------- 面板程序

# 面板手工启动的炉子：从温控表把程序读回来，显示在实时看板上
_panel_prog = {}          # addr -> {"ts": float, "profile": [...], "raw": {...}}
_panel_try = {}           # addr -> 上次尝试读取的时间（失败也算）
PANEL_PROG_EVERY = 20     # 每 20 秒轮询一台
PANEL_PROG_TTL = 60       # 同一台炉子 60 秒内不重复读


def _raw_to_profile(segs):
    """把温控表里的「(温度, 时长) 段」还原成界面上的工艺段

    设备存法：每段是 (SP_i, t_i)，SP_i 是本段起点，t_i 是走到下一段 SP 的时长，
    最后一段的 t 是 -121（结束标记，它的温度就是最终目标温度）。

      设备  (0,160) (800,300) (800,-121)
      还原  0→800℃ 5℃/min，保温 300 分钟

      设备  (0,275) (550,240) (550,133) (950,240) (950,-121)
      还原  0→550℃ 2℃/min 保240；550→950℃ 3℃/min 保240
    """
    raw = [x for x in (segs or []) if x.get("temp") is not None
           and x.get("minutes") is not None]
    out = []
    i = 0
    while i < len(raw):
        cur = raw[i]
        # 结束标记（或者时间非法）
        if abs(cur["minutes"] + 121) < 0.5 or cur["minutes"] <= 0:
            break
        nxt = raw[i + 1] if i + 1 < len(raw) else None
        if nxt is not None and abs(nxt["temp"] - cur["temp"]) > 0.05:
            # 本段是升温：起点 cur.temp，走到 nxt.temp
            rate = (nxt["temp"] - cur["temp"]) / cur["minutes"]
            hold = 0
            # 下一段如果还是同一个温度，就是保温段
            nxt2 = raw[i + 2] if i + 2 < len(raw) else None
            if (nxt2 is not None and nxt["minutes"] > 0
                    and abs(nxt2["temp"] - nxt["temp"]) <= 0.05):
                hold = nxt["minutes"]
                i += 2
            else:
                i += 1
            out.append({"start": round(cur["temp"], 1),
                        "target": round(nxt["temp"], 1),
                        "rate": round(rate, 2), "hold": round(hold, 1)})
        else:
            # 温度没变 → 纯保温段
            out.append({"start": round(cur["temp"], 1),
                        "target": round(cur["temp"], 1),
                        "rate": 0, "hold": round(cur["minutes"], 1)})
            i += 1
    return out


def _probe_panel_program(addr):
    """读一台炉子当前的程序（只读，不改任何东西）"""
    def run(ser):
        return sp.read_program_brief(ser, addr)
    try:
        raw = with_serial(run, wait=5, lock_timeout=10)
    except SerialBusy:
        return None
    except Exception as e:  # noqa: BLE001
        print(f"[面板程序] 读 {addr} 失败: {e}")
        return None
    if not raw:
        return None
    return {"ts": time.time(), "raw": raw,
            "profile": _raw_to_profile(raw.get("segments"))}


def _program_poller():
    """后台读「面板启动」炉子的程序

    这 5 台面板炉（3/4/5/6/7号）按「最久没尝试过的优先」轮转——
    原来按固定顺序 + 60 秒 TTL，5 台 × 20 秒 = 100 秒才轮到一轮，
    第一台早就过期，永远轮不到后面两台（3号/4号读不到）。
    只读没有任务占用的炉子；每轮读一台，避免长时间占串口。
    """
    while True:
        try:
            samples = {x.get("addr"): x for x in (_live_cache.get("samples") or [])}
            tasks = load_tasks().get("tasks", [])
            busy = set()
            for t in tasks:
                if t.get("status") in ACTIVE_STATUS:
                    busy.update(_task_addrs(t))

            now = time.time()
            stale = []
            for a, smp in samples.items():
                if not smp.get("ok") or smp.get("run") not in (0, 2):
                    continue
                if a in busy:
                    continue
                last = _panel_try.get(a, 0)
                if now - last >= PANEL_PROG_TTL:
                    stale.append((last, a))
            stale.sort()

            if stale:
                _, a = stale[0]
                _panel_try[a] = now
                res = _probe_panel_program(a)
                if res:
                    _panel_prog[a] = res
                    n = len(res.get("profile") or [])
                    print(f"[面板程序] {dctl.addr_to_furnace(a)} 读到 {n} 段工艺", flush=True)
                else:
                    print(f"[面板程序] {dctl.addr_to_furnace(a)} 读取失败，稍后重试", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[面板程序] 轮询异常: {e}")
        time.sleep(PANEL_PROG_EVERY)


def build_occupancy():
    """每台炉子的占用情况：谁在用、处于什么阶段"""
    tasks = load_tasks().get("tasks", [])
    samples = {x.get("addr"): x for x in (_live_cache.get("samples") or [])}
    out = []

    for addr in furnace_order():
        smp = samples.get(addr) or {}
        pv = smp.get("pv")
        run = smp.get("run")

        holder = None
        for t in tasks:
            if addr not in _task_addrs(t):
                continue
            if not _task_occupies(t, pv, run):
                continue
            # 同一台炉子理论上只有一个占用者；有多个时取最新的任务
            if holder is None or (t.get("id") or 0) > (holder.get("id") or 0):
                holder = t

        phase = _occ_phase(holder, pv, run) if holder else None
        if not holder and run in (0, 2):
            phase = "panel"

        # 工艺：任务占用的用任务里的；面板启动的用刚从温控表读回来的
        profile = None
        program_source = None
        if holder:
            profile = holder.get("profile") or None
            program_source = "task" if profile else None
        elif phase == "panel":
            info = _panel_prog.get(addr)
            if info and info.get("profile"):
                profile = info["profile"]
                program_source = "panel"

        started = holder.get("started_at") if holder else None
        elapsed = None
        if started and phase == "running":
            try:
                elapsed = int((datetime.now() - datetime.fromisoformat(started)).total_seconds() // 60)
            except Exception:
                elapsed = None

        operator = None
        if holder:
            operator = holder.get("operator") or "未登记"
        elif phase == "panel":
            operator = "未登记（面板启动）"

        out.append({
            "addr": addr,
            "furnace": dctl.addr_to_furnace(addr),
            "pv": pv,
            "run": run,
            "run_text": smp.get("run_text"),
            "online": bool(smp.get("ok")),
            "occupied": bool(phase),
            "phase": phase,
            "task_id": holder.get("id") if holder else None,
            "task_status": holder.get("status") if holder else None,
            "operator": operator,
            "operator_id": (holder.get("operator_id") if holder else "") or "",
            "started_at": started,
            "elapsed_min": elapsed,
            "peak_temp": holder.get("peak_temp") if holder else None,
            "profile": profile,
            "program_source": program_source,
        })
    return out


def build_conflicts(addrs, exclude_id=None):
    """检查这些炉子当前是否被别人占用"""
    tasks = load_tasks().get("tasks", [])
    samples = {x.get("addr"): x for x in (_live_cache.get("samples") or [])}
    out = []

    for a in [int(x) for x in addrs]:
        smp = samples.get(a) or {}
        pv = smp.get("pv")
        run = smp.get("run")
        if run is None:
            continue
        if run not in (0, 2):
            continue

        holder = None
        for t in tasks:
            if exclude_id is not None and t.get("id") == exclude_id:
                continue
            if t.get("status") not in ACTIVE_STATUS:
                continue
            if a in _task_addrs(t):
                holder = t
                break

        if holder:
            out.append({
                "addr": a, "furnace": dctl.addr_to_furnace(a), "kind": "task",
                "phase": _occ_phase(holder, pv, run),
                "task_id": holder.get("id"), "task_status": holder.get("status"),
                "operator": holder.get("operator") or "未登记",
                "operator_id": holder.get("operator_id") or "",
                "started_at": holder.get("started_at"),
                "pv": pv, "run_text": smp.get("run_text"),
            })
        else:
            out.append({
                "addr": a, "furnace": dctl.addr_to_furnace(a), "kind": "panel",
                "phase": "running",
                "task_id": None, "task_status": None,
                "operator": "未登记（面板启动）", "operator_id": "",
                "started_at": None,
                "pv": pv, "run_text": smp.get("run_text"),
            })
    return out


def mark_preempted(conflicts, new_task, operator):
    """把被抢占的任务标为 preempted，记录到新任务，并通知"""
    with _tasks_lock:
        d = load_tasks()
        ids = []
        now = datetime.now().isoformat(timespec="seconds")
        for c in conflicts:
            tid = c.get("task_id")
            if not tid:
                continue
            for t in d.get("tasks", []):
                if t.get("id") == tid and t.get("status") in ACTIVE_STATUS:
                    t["status"] = "preempted"
                    t["occupancy_released_at"] = now
                    t["occupancy_release_reason"] = f"被 {operator} 抢占"
                    t["preempted_by"] = operator
                    t["preempted_at"] = now
                    t["end_reason"] = f"被 {operator} 抢占"
                    t["ended_at"] = now
                    ids.append(tid)
                    break
        if ids:
            for t in d.get("tasks", []):
                if t.get("id") == new_task.get("id"):
                    t["preempted_task_ids"] = ids
                    break
            save_tasks(d)
            cards = "、".join(c["furnace"] for c in conflicts if c.get("task_id"))
            try:
                push_feishu_async(card_obj=_card(
                    "⚠️ 炉子被抢占", "red",
                    [("被抢占的炉子", cards or "—"), ("接管人", operator),
                     ("原任务", "、".join(f"#{i}" for i in ids))],
                    "如需恢复工艺，请联系接管人"))
            except Exception:
                pass
        return ids


def auto_release_occupancy():
    """炉温降到 RELEASE_TEMP 以下时自动解除占用（采样线程定期调用）"""
    samples = {x.get("addr"): x for x in (_live_cache.get("samples") or [])}
    now = datetime.now().isoformat(timespec="seconds")
    changed = False
    to_sample = []

    with _tasks_lock:
        d = load_tasks()
        for t in d.get("tasks", []):
            if t.get("occupancy_released_at"):
                continue
            if t.get("status") not in FINISHED_STATUS:
                continue
            addrs = _task_addrs(t)
            if not addrs:
                continue
            temps = []
            still_running = False
            for a in addrs:
                smp = samples.get(a) or {}
                if not smp.get("ok"):
                    continue
                if smp.get("run") in (0, 2):
                    still_running = True
                if smp.get("pv") is not None:
                    temps.append(float(smp["pv"]))
            if still_running or not temps:
                continue
            if max(temps) <= RELEASE_TEMP:
                t["occupancy_released_at"] = now
                t["occupancy_release_reason"] = (
                    f"炉温降到 {max(temps):.1f}℃（阈值 {RELEASE_TEMP:.0f}℃）")
                changed = True
                to_sample.append({
                    "task": dict(t), "pv": max(temps),
                    "furnaces": [dctl.addr_to_furnace(a) for a in addrs],
                })
                print(f"[占用] 任务 #{t.get('id')} 自动释放：{t['occupancy_release_reason']}")

        # 自动收尾：任务还标运行中，但炉子已停且低温超时
        for t in d.get("tasks", []):
            if t.get("status") not in ACTIVE_STATUS:
                continue
            addrs = _task_addrs(t)
            if not addrs:
                continue

            stopped_cold = True
            for a in addrs:
                smp = samples.get(a) or {}
                if not smp.get("ok"):
                    stopped_cold = False
                    break
                if smp.get("run") in (0, 2):
                    stopped_cold = False
                    break
                pv = smp.get("pv")
                if pv is None or float(pv) > RELEASE_TEMP:
                    stopped_cold = False
                    break

            if stopped_cold:
                since = t.get("self_stopped_since")
                if not since:
                    t["self_stopped_since"] = now
                    changed = True
                else:
                    try:
                        elapsed = (datetime.now() - datetime.fromisoformat(since)).total_seconds()
                    except Exception:
                        elapsed = 0
                        t["self_stopped_since"] = now
                        changed = True
                    if elapsed >= AUTO_DONE_SECONDS:
                        t["status"] = "done"
                        t["ended_at"] = now
                        t["end_reason"] = (
                            f"炉子已停止且温度低于 {RELEASE_TEMP:.0f}℃ 超过 "
                            f"{AUTO_DONE_SECONDS // 60} 分钟，自动收尾")
                        t["occupancy_released_at"] = now
                        t["occupancy_release_reason"] = "自动收尾"
                        changed = True
                        print(f"[占用] 任务 #{t.get('id')} 自动收尾：{t['end_reason']}")
            else:
                if t.pop("self_stopped_since", None) is not None:
                    changed = True

        if changed:
            save_tasks(d)

    for item in to_sample:
        t = item["task"]
        try:
            salute = _salute(t.get("operator"))
            push_feishu_async(card_obj=_card(
                "✅ 烧结完成，可以取样", "green",
                [("炉号", "、".join(item["furnaces"])),
                 ("当前温度", f"{item['pv']:.1f}℃"),
                 ("峰值温度", f"{t.get('peak_temp')}℃"),
                 ("运行时长", f"{t.get('total_minutes')} 分钟"),
                 ("操作人", t.get("operator") or "未登记")],
                "{}已降到 {:.0f}℃ 以下，可以取样了".format(
                    (salute + "，") if salute else "", RELEASE_TEMP)),
                open_id=t.get("operator_id"),
                chat_id=feishu_conf().get("default_chat_id"))
        except Exception as e:  # noqa: BLE001
            print(f"[飞书] 取样通知发送失败: {e}")

    return changed


class Handler(BaseHTTPRequestHandler):
    head_only = False      # HEAD 请求：只发头不发体
    server_version = "FurnaceAPI/0.1"

    def log_message(self, fmt, *args):
        print(f"[{datetime.now():%H:%M:%S}] {fmt % args}")

    # ---- 工具
    def _send(self, code, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        if not getattr(self, "head_only", False):
            self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_DELETE(self):
        u = urlparse(self.path)
        p = u.path.rstrip("/") or "/"
        if p.startswith("/api/profiles/"):
            pid = p.rsplit("/", 1)[-1]
            with _lock:
                d = load_profiles()
                before = len(d["profiles"])
                d["profiles"] = [x for x in d["profiles"] if str(x["id"]) != pid]
                if len(d["profiles"]) == before:
                    return self._send(404, {"error": "profile not found"})
                save_profiles(d)
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})

    def do_OPTIONS(self):
        self._send(204, {})

    def _sess(self):
        tok = _cookie_token(self)
        if not tok:
            return {}
        with _auth_lock:
            return dict(_sessions.get(_sess_key(tok)) or {})

    def _sess_name(self):
        return self._sess().get("name") or ""

    def _sess_open_id(self):
        return self._sess().get("open_id") or ""

    def do_HEAD(self):
        self.head_only = True
        try:
            self.do_GET()
        finally:
            self.head_only = False

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path.rstrip("/") or "/"

        # 非接口路径 → 前端静态文件
        if not p.startswith("/api"):
            if serve_static(self, u.path):
                return
            return self._send(404, {"error": "not found", "path": p})

        if p not in PUBLIC_PATHS and not _current_user(self):
            return self._send(401, {"error": "未登录或会话已过期"})

        if p == "/api/health":
            return self._send(200, {"ok": True, "port": fid.DEFAULT_PORT,
                                    "time": datetime.now().isoformat(timespec="seconds")})

        if p == "/api/bootstrap":
            # 一次性返回首屏需要的全部数据，减少外网往返
            tok = _cookie_token(self)
            user = _current_user(self)
            with _auth_lock:
                sess = dict(_sessions.get(_sess_key(tok)) or {})
            cfg = feishu_conf()
            out = {
                "ok": True,
                "user": None,
                "feishu": {
                    "enabled": feishu_ready(),
                    "redirect_uri": cfg.get("redirect_uri") or "",
                },
            }
            if user:
                out["user"] = {
                    "user": user,
                    "name": sess.get("name") or user,
                    "open_id": sess.get("open_id") or "",
                    "source": sess.get("source") or "password",
                }
                try:
                    out["furnaces"] = furnaces_from_cache()
                except Exception:
                    out["furnaces"] = None
                try:
                    out["occupancy"] = build_occupancy()
                except Exception:
                    out["occupancy"] = None
                out["map"] = load_json(MAP_FILE, {"furnace_to_addr": {}, "addr_to_furnace": {}})
            return self._send(200, out)

        if p == "/api/live":
            return live_stream(self)

        # ---- 飞书网页登录
        if p == "/api/auth/feishu/status":
            c = feishu_conf()
            return self._send(200, {
                "ok": True,
                "enabled": feishu_ready(),
                "redirect_uri": c.get("redirect_uri") or "",
            })

        if p == "/api/auth/feishu/start":
            c = feishu_conf()
            if not feishu_ready():
                return self._send(503, {"error": "飞书登录未配置（需要在 python/feishu.json 填 app_id / app_secret）"})
            app_id = c["app_id"]
            redirect_uri = c.get("redirect_uri") or ""
            if not redirect_uri:
                return self._send(503, {"error": "feishu.json 缺少 redirect_uri"})
            q = parse_qs(u.query)
            back = _safe_return((q.get("return") or [""])[0])
            st = _new_state(back)
            url = (
                "https://open.feishu.cn/open-apis/authen/v1/authorize?"
                + urllib.parse.urlencode({
                    "app_id": app_id,
                    "redirect_uri": redirect_uri,
                    "state": st,
                })
            )
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if p == "/api/auth/feishu/callback":
            q = parse_qs(u.query)
            code = (q.get("code") or [""])[0]
            st = (q.get("state") or [""])[0]
            err = (q.get("error") or [""])[0]

            def back(reason):
                """失败时别甩 JSON，跳回登录页并带上原因"""
                self.send_response(302)
                self.send_header("Location", f"/?feishu_error={reason}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if err:
                print(f"[飞书] 授权被拒绝或出错: {err}")
                return back("denied")
            if not code:
                print("[飞书] 回调缺少 code")
                return back("nocode")
            back_to = _verify_state(st)
            if back_to is None:
                print("[飞书] state 校验失败（过期或被重复使用）")
                return back("state")

            c = feishu_conf()
            if not feishu_ready():
                print("[飞书] 未配置")
                return back("noconf")

            try:
                app_token = _feishu_app_token(c["app_id"], c["app_secret"])
                info = _feishu_user_info(app_token, code)
            except Exception as e:  # noqa: BLE001
                print(f"[飞书] 换取用户信息失败: {e}", flush=True)
                return back("code")

            open_id = info.get("open_id") or info.get("union_id") or ""
            name = info.get("name") or info.get("en_name") or open_id[:8]
            avatar = info.get("avatar_url") or ""
            _remember_feishu_user(open_id, name, avatar)

            now = time.time()
            token = secrets.token_urlsafe(32)
            with _auth_lock:
                _sessions[_sess_key(token)] = {"user": name, "exp": _sess_exp(now),
                                    "name": name, "open_id": open_id, "source": "feishu"}
                _save_sessions()

            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            secure = "; Secure" if proto == "https" else ""
            print(f"[飞书] 登录成功: {name} open_id={open_id[:16]} token={token[:10]}", flush=True)
            ticket = _new_ticket(open_id, name)
            # 局域网登录：带票据跳回内网地址，由内网页面同源换取会话
            target = (back_to or "").rstrip("/")
            loc = f"{target}/?feishu_ticket={ticket}" if target else f"/?feishu_ticket={ticket}"
            self.send_response(302)
            self.send_header("Location", loc)
            self.send_header("Set-Cookie",
                             f"sid={token}; Path=/; HttpOnly; SameSite=Lax; "
                             f"Max-Age={COOKIE_MAX_AGE}{secure}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if p == "/api/auth/me":
            tok = _cookie_token(self)
            user = _current_user(self)
            if not user:
                return self._send(401, {"error": "未登录"})
            with _auth_lock:
                sess = _sessions.get(_sess_key(tok)) or {}
            return self._send(200, {
                "ok": True,
                "user": user,
                "name": sess.get("name") or user,
                "open_id": sess.get("open_id") or "",
                "source": sess.get("source") or "password",
            })

        if p == "/api/furnaces":
            return self._send(200, furnaces_from_cache())

        if p == "/api/occupancy":
            return self._send(200, {"ok": True, "occupancy": build_occupancy()})

        if p == "/api/records":
            q = parse_qs(u.query)
            addr = int(q["addr"][0]) if q.get("addr") and q["addr"][0] else None
            return self._send(200, {"ok": True, "records": list_records(addr)})

        if p == "/api/history":
            q = parse_qs(u.query)
            try:
                addr = int(q["addr"][0])
                frm = int(q["from"][0])
                to = int(q["to"][0])
            except Exception:
                return self._send(400, {"error": "需要 addr / from / to（毫秒时间戳）"})
            step = int(q["step"][0]) if q.get("step") else 5
            pts = history_points(addr, frm, to, step)
            return self._send(200, {"ok": True, "points": pts})

        if p == "/api/profiles":
            return self._send(200, load_profiles())

        if p == "/api/door/raw":
            q = parse_qs(u.query)
            try:
                slave = int((q.get("slave") or ["1"])[0])
            except Exception:
                slave = 1

            def probe(ser):
                coils = dctl.read_coils(ser, slave, retries=3)
                ins = dctl.read_inputs(ser, slave)
                regs = dctl.read_input_regs_raw(ser, slave)
                return {
                    "slave": slave,
                    "coils": coils,
                    "inputs": ins,
                    "input_regs": regs,
                }

            res = with_port(probe, wait=8, lock_timeout=20)
            if isinstance(res, dict) and res.get("busy"):
                return self._send(503, res)
            if res is None:
                return self._send(500, {"error": "串口不可用"})
            return self._send(200, {"ok": True, **res})

        if p == "/api/door/status":
            return self._send(200, door_snapshot())

        if p == "/api/map":
            return self._send(200, load_json(MAP_FILE, {"furnace_to_addr": {}, "addr_to_furnace": {}}))

        if p == "/api/tasks":
            q = parse_qs(u.query)
            d = load_tasks()
            tasks = d.get("tasks", [])
            if q.get("operator_id"):
                oid = q["operator_id"][0]
                tasks = [t for t in tasks if t.get("operator_id") == oid]
            elif q.get("operator"):
                who = q["operator"][0]
                tasks = [t for t in tasks if t.get("operator") == who]
            if q.get("status"):
                st = q["status"][0]
                tasks = [t for t in tasks if t.get("status") == st]
            return self._send(200, {"next_id": d.get("next_id", 1), "tasks": tasks})

        if p.startswith("/api/tasks/"):
            parts = [x for x in p.strip("/").split("/") if x]
            # /api/tasks/24 或 /api/tasks/24/status
            if len(parts) >= 3:
                tid = parts[2]
                rest = parts[3] if len(parts) > 3 else ""
                d, task = find_task(tid)
                if not task:
                    return self._send(404, {"error": "task not found"})
                if rest == "status":
                    addrs = task.get("addrs") or [task["addr"]]
                    sts = with_port(lambda ser: [sp.read_status(ser, a) for a in addrs], wait=8)
                    if isinstance(sts, dict) and sts.get("busy"):
                        return self._send(503, sts)
                    return self._send(200, {"ok": True, "statuses": sts or []})
                if rest:
                    return self._send(404, {"error": "unknown task sub-resource"})
                return self._send(200, task)

    # ---------------------------------------------------------------- POST

    # ---------------------------------------------------------------- 任务动作

    def _task_action(self, tid, action, body):
        """执行任务动作（调用方需持有 _task_action_lock）"""
        if not body.get("confirm"):
            return self._send(400, {"error": "需要 confirm=true"})

        d, task = find_task(tid)
        if not task:
            return self._send(404, {"error": "task not found"})

        execute = bool(body.get("execute"))
        addrs = task.get("addrs") or [task["addr"]]

        # 可选：本次只对其中几台炉子操作（多炉任务逐台启动）
        # 先校验地址，参数错误优先于状态错误返回
        targets = list(addrs)
        sel = body.get("addrs")
        if sel:
            try:
                sel = [int(x) for x in sel]
            except (TypeError, ValueError):
                return self._send(400, {"error": "addrs 必须是地址数组"})
            bad = [a for a in sel if a not in addrs]
            if bad:
                names = "、".join(dctl.addr_to_furnace(a) for a in bad)
                return self._send(400, {
                    "error": f"{names} 不属于本任务（任务炉子："
                             + "、".join(dctl.addr_to_furnace(a) for a in addrs) + "）"})
            targets = [a for a in addrs if a in sel]
            if not targets:
                return self._send(400, {"error": "至少选一台炉子"})

        st_now = task.get("status")
        already_started = set(int(x) for x in (task.get("started_addrs") or []))

        # running 也允许 start —— 多炉任务可以先把一台跑起来，稍后再启动另一台
        if action == "start" and st_now not in ("uploaded", "paused", "running"):
            return self._send(409, {
                "error": "请先成功下发程序（upload），再启动",
                "status": st_now,
            })
        if action in ("pause", "stop") and st_now not in ("running", "paused"):
            return self._send(409, {
                "error": f"当前状态 {st_now}，只有运行中/已暂停的任务才能 {action}",
                "status": st_now,
            })

        # 启动时跳过已经在跑的，避免重复写 Srun 导致程序重启
        if action == "start" and already_started:
            skipped = [a for a in targets if a in already_started]
            targets = [a for a in targets if a not in already_started]
            if not targets:
                names = "、".join(dctl.addr_to_furnace(a) for a in skipped)
                return self._send(409, {
                    "error": f"{names} 已经在运行了",
                    "status": st_now,
                    "started_addrs": sorted(already_started),
                })

        # 抢占检查：下发/启动会停止别人正在跑的程序
        conflicts = []
        if execute and action in ("upload", "start"):
            conflicts = build_conflicts(targets, exclude_id=task.get("id"))
            if conflicts and not body.get("force"):
                names = "、".join(
                    f"{c['furnace']}（{c['operator']}）" for c in conflicts)
                return self._send(409, {
                    "error": f"这些炉子正在被别人使用：{names}",
                    "conflicts": conflicts,
                    "hint": "确认要抢占请带 force=true",
                })

        def run(ser):
            out = {"ok": True, "action": action, "task_id": task["id"],
                   "execute": execute, "addrs": targets, "results": []}
            for a in targets:
                r = {"addr": a, "ok": True}
                if action in ("upload", "start"):
                    res = sp.upload_program(ser, a, task["segments"],
                                            ponp=body.get("ponp"),
                                            paf=body.get("paf"),
                                            pno=body.get("pno"),
                                            dry_run=not execute)
                    r["upload_ok"] = res["ok"]
                    r["errors"] = res.get("errors") or []
                    r["mismatch"] = res.get("mismatch") or []
                    if res.get("dry_run"):
                        r["plan"] = res.get("plan")
                    r["ok"] = r["ok"] and res["ok"]
                if action in ("start", "pause", "stop"):
                    ctl = sp.control(ser, a, action)
                    r["control"] = ctl
                    r["run_text"] = ctl.get("run_text")
                    r["ok"] = r["ok"] and ctl["ok"]
                out["results"].append(r)
                out["ok"] = out["ok"] and r["ok"]
            out["upload"] = out["results"][0].get("plan") or {}
            return out

        _t0 = time.perf_counter()
        out = with_port(run, wait=10)
        print(f"[任务] #{task.get('id')} {action} 串口耗时 {time.perf_counter()-_t0:.1f}s", flush=True)
        if isinstance(out, dict) and out.get("busy"):
            return self._send(503, out)

        if conflicts and out.get("ok"):
            try:
                mark_preempted(conflicts, task, self._sess_name() or "未知用户")
            except Exception:
                pass

        ok_addrs = [r["addr"] for r in (out.get("results") or []) if r.get("ok")]

        # 通知
        if out.get("ok") and execute and action in ("start", "stop"):
            try:
                names = "、".join(dctl.addr_to_furnace(a) for a in targets)
                if action == "start":
                    push_feishu_async(card_obj=_card(
                        "▶️ 烧结开始", "blue",
                        [("炉子", names), ("程序段", f"{len(task['segments'])} 段"),
                         ("总时长", f"{task.get('total_minutes')} 分钟"),
                         ("峰值", f"{task.get('peak_temp')}℃")]),
                        open_id=task.get("operator_id"),
                        chat_id=feishu_conf().get("default_chat_id"))
                else:
                    push_feishu_async(card_obj=_card(
                        "⏹ 烧结停止", "grey",
                        [("炉子", names), ("任务", f"#{task['id']}")]),
                        open_id=task.get("operator_id"),
                        chat_id=feishu_conf().get("default_chat_id"))
            except Exception:
                pass

        # 记录：只为本次真正启动的炉子建记录
        if out.get("ok") and execute and action == "start":
            try:
                rec_start(task, ok_addrs or targets)
            except Exception:
                pass
        if execute and action == "stop":
            try:
                rec_stop(ok_addrs or targets)
            except Exception:
                pass

        # 同一台炉子只能有一份待启动程序：下发成功后把更早的 uploaded 任务作废
        if out.get("ok") and execute and action == "upload":
            try:
                with _tasks_lock:
                    d3 = load_tasks()
                    changed3 = False
                    now3 = datetime.now().isoformat(timespec="seconds")
                    for t3 in d3.get("tasks", []):
                        if t3.get("id") == task["id"]:
                            continue
                        if t3.get("status") != "uploaded":
                            continue
                        if set(_task_addrs(t3)) & set(targets):
                            t3["status"] = "superseded"
                            t3["ended_at"] = now3
                            t3["end_reason"] = f"被任务 #{task['id']} 覆盖（同一台炉子重新下发）"
                            changed3 = True
                    if changed3:
                        save_tasks(d3)
            except Exception as e:  # noqa: BLE001
                print(f"[任务] 作废旧下发失败: {e}")

        # 任务状态
        if out.get("ok") and execute:
            with _tasks_lock:
                d2, t2 = find_task(tid)
                if t2:
                    now_iso = datetime.now().isoformat(timespec="seconds")
                    t2["executed"] = action in ("start", "pause", "stop")

                    if action == "upload":
                        t2["status"] = "uploaded"
                    elif action == "start":
                        # 记录这台任务实际启动过哪些炉子（多炉任务可以逐台启动）
                        cur = set(int(x) for x in (t2.get("started_addrs") or []))
                        cur |= set(ok_addrs or targets)
                        t2["started_addrs"] = sorted(cur)
                        t2["status"] = "running"
                        t2["started_at"] = t2.get("started_at") or now_iso
                    elif action == "pause":
                        t2["status"] = "paused"
                    elif action == "stop":
                        cur = set(int(x) for x in (t2.get("started_addrs") or []))
                        cur -= set(ok_addrs or targets)
                        t2["started_addrs"] = sorted(cur)
                        # 还有别的炉子在跑就保持 running
                        t2["status"] = "running" if t2["started_addrs"] else "stopped"
                        t2["stopped_at"] = now_iso

                    save_tasks(d2)

        return self._send(200 if out.get("ok") else 500, out)

    def do_POST(self):
        u = urlparse(self.path)
        p = u.path.rstrip("/") or "/"
        body = self._body()

        # 非接口路径不处理
        if not p.startswith("/api"):
            return self._send(404, {"error": "not found", "path": p})

        if p not in PUBLIC_PATHS and not _current_user(self):
            return self._send(401, {"error": "未登录或会话已过期"})

        # ---- 登录相关
        if p == "/api/auth/login":
            ip = self.client_address[0]
            now = time.time()
            with _auth_lock:
                f = _fails.get(ip)
                if f and f["until"] > now:
                    return self._send(429, {
                        "error": f"失败次数过多，请 {int((f['until'] - now) / 60) + 1} 分钟后再试"})

            username = (body.get("username") or "").strip()
            password = body.get("password") or ""
            rec = load_auth()

            ok = bool(rec) and username == rec.get("username") and _verify_password(password, rec)
            if not ok:
                with _auth_lock:
                    f = _fails.setdefault(ip, {"count": 0, "until": 0})
                    f["count"] += 1
                    if f["count"] >= 5:
                        f["until"] = now + 15 * 60
                        f["count"] = 0
                with _auth_lock:
                    left = max(0, 5 - _fails.get(ip, {}).get("count", 0))
                return self._send(401, {"error": f"用户名或密码错误（剩余 {left} 次）"})

            with _auth_lock:
                _fails.pop(ip, None)
                token = secrets.token_urlsafe(32)
                _sessions[_sess_key(token)] = {"user": username, "exp": _sess_exp(now),
                                "name": username, "open_id": "", "source": "password"}
                _save_sessions()

            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            secure = "; Secure" if proto == "https" else ""
            return self._send(
                200,
                {"ok": True, "user": username, "role": rec.get("role", "admin")},
                headers=[("Set-Cookie",
                          f"sid={token}; Path=/; HttpOnly; SameSite=Lax; "
                          f"Max-Age={COOKIE_MAX_AGE}{secure}")],
            )

        if p == "/api/auth/logout":
            token = _cookie_token(self)
            with _auth_lock:
                _sessions.pop(_sess_key(token), None)
                _save_sessions()
            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            secure = "; Secure" if proto == "https" else ""
            return self._send(200, {"ok": True},
                              headers=[("Set-Cookie",
                                        f"sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{secure}")])

        # ---- 炉门：单炉 / 全部
        if p in ("/api/door/one", "/api/door/all") or (
                p.startswith("/api/door/") and p.count("/") == 3):
            if p == "/api/door/one":
                scope, action, furnace = "one", body.get("action"), body.get("furnace")
            elif p == "/api/door/all":
                scope, action, furnace = "all", body.get("action"), None
            else:
                scope, action, furnace = "all", p.rsplit("/", 1)[-1], None

            if action not in ("open", "close"):
                return self._send(400, {"error": "action 必须是 open 或 close"})
            if not body.get("confirm"):
                return self._send(400, {"error": "需要 confirm=true"})

            hold = float(body.get("hold") or (30 if action == "open" else 31))
            snap = door_snapshot()

            if scope == "one":
                if furnace is None:
                    return self._send(400, {"error": "需要 furnace"})
                addr = dctl.furnace_to_addr(furnace)
                if addr is None:
                    return self._send(404, {"error": f"炉号 {furnace} 没有对应地址"})

                with _door_lock:
                    if _gang_op["active"]:
                        return self._send(409, {"error": "总控动作进行中，请等待结束"})
                    if addr in _door_ops:
                        left = max(0, int(_door_ops[addr]["hold"] - (time.time() - _door_ops[addr]["started_at"])))
                        return self._send(409, {"error": f"{furnace} 号门正在动作，剩余 {left}s"})
                    if len(_door_ops) >= MAX_CONCURRENT:
                        return self._send(409, {"error": f"同时动作的门已达上限 {MAX_CONCURRENT}"})

                if action == "open" and not body.get("force"):
                    mine = [t for t in snap.get("temps", []) if t["addr"] == addr]
                    hot = [t for t in mine if t["pv"] is not None and t["pv"] >= dctl.SAFE_TEMP]
                    if hot:
                        return self._send(409, {
                            "error": f"{furnace} 号炉温度 {hot[0]['pv']}℃ ≥ {dctl.SAFE_TEMP}℃，拒绝开门",
                            "hot": hot,
                        })

                with _door_lock:
                    _door_ops[addr] = {"action": action, "started_at": time.time(), "hold": hold}
                threading.Thread(target=_door_worker_one,
                                 args=(addr, action, hold, f"{furnace} 号炉"), daemon=True).start()
                return self._send(202, {"ok": True, "scope": "one", "furnace": furnace,
                                        "addr": addr, "action": action, "hold": hold})

            # 总控
            with _door_lock:
                if _gang_op["active"]:
                    return self._send(409, {"error": "总控动作进行中"})
                if _door_ops:
                    left = max(0, int(max(op["hold"] - (time.time() - op["started_at"])
                                          for op in _door_ops.values())))
                    return self._send(409, {
                        "error": f"有 {len(_door_ops)} 个门正在单独动作（剩余约 {left}s），请等待或先停止"})

            if action == "open":
                # 全部打开：逐台检查温度，≥ SAFE_TEMP 的跳过，其余逐门打开。
                # 不能用 254 总控板——总控是一起通电，没法只开一部分。
                opened, skipped = _plan_all_open(snap)
                with _door_lock:
                    for o in opened:
                        _door_ops[o["addr"]] = {"action": "open",
                                                "started_at": time.time(), "hold": hold}
                if not opened:
                    return self._send(409, {
                        "error": f"所有炉子温度都 ≥ {dctl.SAFE_TEMP:g}℃ 或温度未知，没有可打开的门",
                        "skipped": skipped})
                for o in opened:
                    threading.Thread(target=_door_worker_one,
                                     args=(o["addr"], "open", hold, f"{o['furnace']} 号炉"),
                                     daemon=True).start()
                return self._send(202, {"ok": True, "scope": "all", "action": "open",
                                        "hold": hold, "opened": opened, "skipped": skipped})

            # 关门：全部一起关，仍用总控板
            with _door_lock:
                _gang_op.update(active=True, action=action, started_at=time.time(),
                                hold=hold, error=None)
            threading.Thread(target=_door_worker_all, args=(action, hold), daemon=True).start()
            return self._send(202, {"ok": True, "scope": "all", "action": action, "hold": hold})

        if p == "/api/feishu/test":
            if not body.get("confirm"):
                return self._send(400, {"error": "需要 confirm=true"})
            notify_feishu(card=_card(
                "🔔 测试消息", "blue",
                [("来源", "烧结炉监控系统"), ("时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))],
                "收到这条说明飞书推送配置正确"))
            return self._send(200, {"ok": True, "note": "已投递到本地飞书机器人"})

        if p == "/api/map":
            mapping = body.get("map") or {}
            data = {
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "furnace_to_addr": mapping,
                "addr_to_furnace": {str(v): k for k, v in mapping.items()},
            }
            save_json(MAP_FILE, data)
            return self._send(200, {"ok": True, "saved": data})

        if p == "/api/identify/prepare":
            if not body.get("confirm"):
                return self._send(400, {"error": "需要 confirm=true"})
            return self._send(501, {"error": "请用命令行: python furnace_id.py prepare --yes"})

        if p == "/api/identify/restore":
            if not body.get("confirm"):
                return self._send(400, {"error": "需要 confirm=true"})
            return self._send(501, {"error": "请用命令行: python furnace_id.py restore --yes"})

        # ---- 飞书票据兑换（同源请求，避免 webview 拦 Cookie）
        if p == "/api/auth/feishu/exchange":
            v = _consume_ticket((body.get("ticket") or "").strip())
            if not v:
                return self._send(400, {"ok": False, "error": "票据无效或已过期"})
            now = time.time()
            token = secrets.token_urlsafe(32)
            with _auth_lock:
                _sessions[_sess_key(token)] = {"user": v["name"], "exp": _sess_exp(now),
                                    "name": v["name"], "open_id": v["open_id"],
                                    "source": "feishu"}
                _save_sessions()
            proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
            secure = "; Secure" if proto == "https" else ""
            print(f"[飞书] 票据兑换成功: {v['name']}", flush=True)
            return self._send(
                200, {"ok": True, "name": v["name"]},
                headers=[("Set-Cookie",
                          f"sid={token}; Path=/; HttpOnly; SameSite=Lax; "
                          f"Max-Age={COOKIE_MAX_AGE}{secure}")])

        # ---- 任务动作：upload / start / pause / stop
        if p.startswith("/api/tasks/") and p.count("/") == 4:
            _, _, _, tid, action = p.split("/")
            if action in ("upload", "start", "pause", "stop"):
                # 抢占检查 + 执行 + 落库 必须整体串行，避免两人同时抢占同一台炉
                with _task_action_lock:
                    return self._task_action(tid, action, body)

        if p == "/api/profiles":
            name = (body.get("name") or "").strip()
            profile = body.get("profile")
            if not name:
                return self._send(400, {"error": "需要 name"})
            ok, errors, norm = validate_task({"addrs": [2], "profile": profile})
            if not ok:
                return self._send(400, {"ok": False, "errors": errors})
            with _lock:
                d = load_profiles()
                for item in d["profiles"]:
                    if item["name"] == name:      # 同名覆盖
                        item.update(profile=body.get("profile"),
                                    segments=norm["segments"],
                                    total_minutes=norm["total_minutes"],
                                    peak_temp=norm["peak_temp"],
                                    updated_at=datetime.now().isoformat(timespec="seconds"))
                        save_profiles(d)
                        return self._send(200, {"ok": True, "profile": item})
                item = {
                    "id": d["next_id"],
                    "name": name,
                    "profile": body.get("profile"),
                    "segments": norm["segments"],
                    "total_minutes": norm["total_minutes"],
                    "peak_temp": norm["peak_temp"],
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                }
                d["next_id"] += 1
                d["profiles"].append(item)
                save_profiles(d)
            return self._send(201, {"ok": True, "profile": item})

        if p == "/api/rec/resume":
            if not body.get("confirm"):
                return self._send(400, {"error": "需要 confirm=true"})
            tasks = load_tasks().get("tasks", [])
            resumed = []
            for t in tasks:
                if t.get("status") not in ACTIVE_STATUS:
                    continue
                for a in _task_addrs(t):
                    try:
                        sess = _rec_resume(t, a)
                        if sess:
                            resumed.append({"task_id": t["id"], "addr": a,
                                            "file": sess["file"]})
                    except Exception as e:  # noqa: BLE001
                        print(f"[记录] 续录异常: {e}")
            return self._send(200, {"ok": True, "resumed": resumed})

        if p == "/api/tasks":
            with _lock:
                ok, errors, norm = validate_task(body)
                if not ok:
                    return self._send(400, {"ok": False, "errors": errors})

                d = load_tasks()
                task = {
                    "id": d["next_id"],
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "operator": body.get("operator") or self._sess_name() or "web",
                    "operator_id": body.get("operator_id") or self._sess_open_id() or "",
                    "furnace": body.get("furnace") or f"{norm['addr']} 号",
                    "addr": norm["addr"],
                    "addrs": norm["addrs"],
                    "segments": norm["segments"],
                    "profile": body.get("profile") or None,
                    "total_minutes": norm["total_minutes"],
                    "peak_temp": norm["peak_temp"],
                    "status": "planned",
                    "note": body.get("note", ""),
                    "executed": False,
                }
                d["next_id"] += 1
                d["tasks"].append(task)
                save_tasks(d)
            return self._send(201, {"ok": True, "task": task})

        return self._send(404, {"error": "not found", "path": p})


def _histdb_boot():
    """启动时初始化索引，并在后台补齐还没入库的 CSV"""
    try:
        histdb.init()
    except Exception as e:  # noqa: BLE001
        print(f"[索引] 初始化失败（历史回放会走 CSV 兜底）: {e}")
        return

    def work():
        try:
            n = histdb.reconcile()
            runs, pts = histdb.run_count()
            print(f"[索引] 就绪：{runs} 次烧结 / {pts} 点" + (f"（新导入 {n} 个文件）" if n else ""))
        except Exception as e:  # noqa: BLE001
            print(f"[索引] 对账失败: {e}")

    threading.Thread(target=work, daemon=True).start()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--host", default="0.0.0.0")
    a = ap.parse_args()

    ensure_auth()
    _load_sessions()
    threading.Thread(target=_sampler, daemon=True).start()
    threading.Thread(target=_door_poller, daemon=True).start()
    threading.Thread(target=_recorder, daemon=True).start()
    threading.Thread(target=_program_poller, daemon=True).start()

    class DualStackServer(ThreadingHTTPServer):
        """同时监听 IPv4 和 IPv6（Windows 上需要显式关闭 V6ONLY）"""
        address_family = socket.AF_INET6

        def server_bind(self):
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
            super().server_bind()

    bind_host = "::" if a.host in ("0.0.0.0", "") else a.host
    srv = DualStackServer((bind_host, a.port), Handler)
    print(f"监听: {bind_host}:{a.port}（IPv4 + IPv6）")
    print(f"烧结炉接口服务已启动: http://127.0.0.1:{a.port}")
    print("接口文档见 docs/烧结任务接口.md")
    _histdb_boot()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[停止] 正在关闭 ...")
    finally:
        _close_serial()
        try:
            srv.server_close()
        except Exception:
            pass
        print("[停止] 服务已退出")


if __name__ == "__main__":
    sys.exit(main())
