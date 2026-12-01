#!/usr/bin/env python3
"""历史回放的 SQLite 索引层

CSV 仍是原始归档（可追溯、Excel 能打开），数据库只是索引：
  · runs   —— 一次烧结一条（对应一个 CSV）
  · points —— 每个采样点

数据库坏了可以随时从 CSV 重建：
    python histdb.py --rebuild
"""

import os
import re
import sqlite3
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(HERE), "data")
RUN_DIR = os.path.join(DATA, "runs")
DB_FILE = os.path.join(DATA, "history.db")

REC_RE = re.compile(r"^(\d{8}_\d{6})_(task(\d+))_f(\d+)_(.+)\.csv$", re.UNICODE)

_lock = threading.Lock()
_conn = None


def connect():
    global _conn
    if _conn is not None:
        return _conn
    os.makedirs(DATA, exist_ok=True)
    c = sqlite3.connect(DB_FILE, check_same_thread=False, timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA temp_store=MEMORY")
    c.row_factory = sqlite3.Row
    _conn = c
    return c


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY,
    file        TEXT UNIQUE NOT NULL,
    addr        INTEGER NOT NULL,
    furnace     TEXT,
    task_id     INTEGER,
    started_ms  INTEGER,
    ended_ms    INTEGER,
    samples     INTEGER DEFAULT 0,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_addr  ON runs(addr, started_ms DESC);
CREATE INDEX IF NOT EXISTS idx_runs_start ON runs(started_ms DESC);

CREATE TABLE IF NOT EXISTS points (
    run_id  INTEGER NOT NULL,
    ts      INTEGER NOT NULL,
    pv      REAL,
    sv      REAL,
    mv      INTEGER,
    step    INTEGER,
    run     INTEGER,
    PRIMARY KEY (run_id, ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_points_ts ON points(ts);
"""


def init():
    c = connect()
    with _lock:
        c.executescript(SCHEMA)
        c.commit()
    return c


# ------------------------------------------------------------------ 写入

def upsert_run(file, addr, furnace, task_id, started_ms=None, ended_ms=None,
               samples=None):
    c = connect()
    with _lock:
        cur = c.execute("SELECT id FROM runs WHERE file = ?", (file,))
        row = cur.fetchone()
        if row:
            sets, args = [], []
            if started_ms is not None:
                sets.append("started_ms = ?")
                args.append(started_ms)
            if ended_ms is not None:
                sets.append("ended_ms = ?")
                args.append(ended_ms)
            if samples is not None:
                sets.append("samples = ?")
                args.append(samples)
            if sets:
                args.append(row["id"])
                c.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id = ?", args)
            c.commit()
            return row["id"]
        cur = c.execute(
            "INSERT INTO runs(file, addr, furnace, task_id, started_ms, ended_ms, "
            "samples, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (file, addr, furnace, task_id, started_ms, ended_ms,
             samples or 0, time.strftime("%Y-%m-%d %H:%M:%S")))
        c.commit()
        return cur.lastrowid


def insert_point(run_id, ts, pv, sv, mv=None, step=None, run=None):
    """写一个采样点（记录线程调用，单条插入微秒级）"""
    c = connect()
    try:
        with _lock:
            c.execute(
                "INSERT OR IGNORE INTO points(run_id, ts, pv, sv, mv, step, run) "
                "VALUES (?,?,?,?,?,?,?)",
                (run_id, ts, pv, sv, mv, step, run))
            c.commit()
    except Exception as e:  # noqa: BLE001
        print(f"[索引] 写入失败: {e}")


def insert_points(run_id, rows):
    """批量写入（导入 CSV 用）"""
    c = connect()
    with _lock:
        c.executemany(
            "INSERT OR IGNORE INTO points(run_id, ts, pv, sv, mv, step, run) "
            "VALUES (?,?,?,?,?,?,?)",
            [(run_id,) + tuple(r) for r in rows])
        c.commit()


def bump_samples(run_id, total):
    c = connect()
    with _lock:
        c.execute("UPDATE runs SET samples = ? WHERE id = ?", (total, run_id))
        c.commit()


# ------------------------------------------------------------------ 查询

def list_runs(addr=None):
    """{file: row} —— 记录清单，毫秒级"""
    c = connect()
    with _lock:
        if addr is None:
            cur = c.execute(
                "SELECT id, file, addr, furnace, task_id, started_ms, ended_ms, samples "
                "FROM runs ORDER BY started_ms DESC")
        else:
            cur = c.execute(
                "SELECT id, file, addr, furnace, task_id, started_ms, ended_ms, samples "
                "FROM runs WHERE addr = ? ORDER BY started_ms DESC", (int(addr),))
        return {r["file"]: dict(r) for r in cur.fetchall()}


def query_points(addr, frm, to, step_s=0):
    """按时间范围取点；step_s>0 时在 SQL 里按桶取平均"""
    c = connect()
    with _lock:
        if step_s and step_s > 0:
            bucket = int(step_s) * 1000
            cur = c.execute(
                "SELECT (p.ts / ?) * ? AS b, AVG(p.pv) AS pv, AVG(p.sv) AS sv, MIN(p.ts) AS ts "
                "FROM points p JOIN runs r ON r.id = p.run_id "
                "WHERE r.addr = ? AND p.ts BETWEEN ? AND ? "
                "GROUP BY b ORDER BY b",
                (bucket, bucket, int(addr), int(frm), int(to)))
            return [{"ts": r["ts"], "pv": round(r["pv"], 1) if r["pv"] is not None else None,
                     "sv": round(r["sv"], 1) if r["sv"] is not None else None}
                    for r in cur.fetchall()]
        cur = c.execute(
            "SELECT p.ts, p.pv, p.sv FROM points p JOIN runs r ON r.id = p.run_id "
            "WHERE r.addr = ? AND p.ts BETWEEN ? AND ? ORDER BY p.ts",
            (int(addr), int(frm), int(to)))
        return [{"ts": r["ts"], "pv": r["pv"], "sv": r["sv"]} for r in cur.fetchall()]


def run_count():
    c = connect()
    with _lock:
        return c.execute("SELECT COUNT(*) FROM runs").fetchone()[0], \
               c.execute("SELECT COUNT(*) FROM points").fetchone()[0]


# ------------------------------------------------------------------ 导入 / 重建

def read_csv(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            next(f, None)
            for line in f:
                p = line.strip().split(",")
                if len(p) < 5:
                    continue
                try:
                    rows.append((
                        int(p[0]),
                        float(p[2]),
                        float(p[3]),
                        int(p[4]) if p[4] else None,
                        int(p[5]) if len(p) > 5 and p[5] else None,
                        int(p[6]) if len(p) > 6 and p[6] else None,
                    ))
                except ValueError:
                    continue
    except FileNotFoundError:
        pass
    return rows


def index_file(fn, path=None, force=False):
    """把一个 CSV 导入索引；已存在且点数一致就跳过"""
    m = REC_RE.match(fn)
    if not m:
        return None
    path = path or os.path.join(RUN_DIR, fn)
    addr = int(m.group(4))
    furnace = m.group(5)
    task_id = int(m.group(3))

    rows = read_csv(path)
    if not rows:
        return None

    c = connect()
    with _lock:
        cur = c.execute("SELECT id, samples FROM runs WHERE file = ?", (fn,))
        exist = cur.fetchone()

    if exist and not force and exist["samples"] == len(rows):
        return exist["id"]

    run_id = upsert_run(fn, addr, furnace, task_id,
                        started_ms=rows[0][0], ended_ms=rows[-1][0],
                        samples=len(rows))
    insert_points(run_id, rows)
    return run_id


def reconcile(verbose=False):
    """把 RUN_DIR 里还没进索引的 CSV 补进来"""
    os.makedirs(RUN_DIR, exist_ok=True)
    known = list_runs()
    added = 0
    for fn in sorted(os.listdir(RUN_DIR)):
        if not REC_RE.match(fn) or fn in known:
            continue
        try:
            if index_file(fn):
                added += 1
                if verbose:
                    print(f"  索引 {fn}")
        except Exception as e:  # noqa: BLE001
            print(f"[索引] {fn} 导入失败: {e}")
    return added


def rebuild():
    c = connect()
    with _lock:
        c.execute("DELETE FROM points")
        c.execute("DELETE FROM runs")
        c.commit()
    return reconcile(verbose=True)


# ------------------------------------------------------------------ CLI

def main():
    init()
    if "--rebuild" in sys.argv:
        n = rebuild()
        print(f"重建完成：导入 {n} 个文件")
    elif "--reconcile" in sys.argv:
        n = reconcile(verbose=True)
        print(f"对账完成：新增 {n} 个文件")
    runs, pts = run_count()
    size = os.path.getsize(DB_FILE) / 1024 / 1024 if os.path.exists(DB_FILE) else 0
    print(f"索引统计：{runs} 次烧结，{pts} 个采样点，数据库 {size:.2f} MB")
    print(f"数据库位置：{DB_FILE}")


if __name__ == "__main__":
    main()
