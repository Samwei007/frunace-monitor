#!/usr/bin/env python3
"""逐门排查：找出每个炉门对应哪一组继电器

背景
----
254 板有 8 路继电器。已知在"自动档"下：
    继电器 1+2 → 开   (掩码 0x03)
    继电器 3+4 → 关   (掩码 0x0C)
剩下 5-8（掩码 0x30 / 0xC0）未验证——它们可能是第二、第三个门的控制组。

每个门有一个三档选择开关（中间=自动，左右=手动）。所以可以【一次只放开一个门】，
逐组试探，看哪一组能让这个门动。

用法
----
    python door_survey.py --dry-run          # 只看计划，不动作
    python door_survey.py --yes              # 交互式排查
    python door_survey.py --yes --groups A,B # 只测前两组
    python door_survey.py --yes --auto       # 不问问题，全部脉冲一遍（自己看）

流程
----
1. 工具提示你把「第 N 号门」拨到中间（自动），其余拨到手动
2. 依次脉冲各组继电器（每组 5 秒，自动复位）
3. 每轮问你「门动了吗」
4. 记录到 data/survey/YYYYMMDD.csv
5. 最后打印"门 → 继电器组"的映射表
"""

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime

import serial

import door_ctl as dc
import furnace_id as fid

MAP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "address_map.json")


def load_map():
    try:
        with open(MAP_FILE, encoding="utf-8") as f:
            return json.load(f).get("furnace_to_addr", {})
    except Exception:
        return {}

GROUPS = {
    "A": (0x03, "继电器 1+2"),   # 已验证：开
    "B": (0x0C, "继电器 3+4"),   # 已验证：关
    "C": (0x30, "继电器 5+6"),
    "D": (0xC0, "继电器 7+8"),
}


def mask_to_bits(mask):
    return [(mask >> i) & 1 for i in range(8)]


def pulse(ser, slave, mask, seconds, label):
    bits = mask_to_bits(mask)
    ok, frame, resp, tries = dc.write_coils(ser, slave, bits)
    state = dc.read_coils(ser, slave)
    print(f"    {label}  掩码=0x{mask:02X}  写入{'OK' if ok else '失败'}  回读={state}")
    if state != bits:
        print("    ⚠ 状态未生效，跳过")
        dc.write_coils(ser, slave, [0] * 8)
        return False
    t0 = time.time()
    try:
        while time.time() - t0 < seconds:
            time.sleep(0.1)
    finally:
        dc.write_coils(ser, slave, [0] * 8)
    print(f"    保持 {seconds}s 后已断开")
    return True


def ask(prompt):
    try:
        return input(prompt).strip().lower()
    except EOFError:
        return "n"


def main():
    ap = argparse.ArgumentParser(description="逐门排查继电器映射")
    ap.add_argument("--port", default=dc.DEFAULT_PORT)
    ap.add_argument("--slave", type=int, default=dc.DEFAULT_SLAVE)
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--groups", default="A,B,C,D")
    ap.add_argument("--doors", default="1,2,3,4,5,6,7,8")
    ap.add_argument("--yes", action="store_true", help="真正动作")
    ap.add_argument("--auto", action="store_true", help="不询问，全部脉冲一遍")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--wait", type=float, default=30)
    ap.add_argument("--force", action="store_true", help="跳过高温保护（任一炉 ≥80℃ 时）")
    a = ap.parse_args()

    groups = [g.strip().upper() for g in a.groups.split(",") if g.strip()]
    doors = [int(x) for x in a.doors.split(",")]

    print("=" * 64)
    print("逐门排查：找出每个炉门对应哪组继电器")
    print("=" * 64)
    fmap = load_map()
    if fmap:
        print("炉号 → 地址:", "  ".join(f"{k}={v}" for k, v in sorted(fmap.items(), key=lambda x: int(x[0][:-1]))))
    print(f"待测门（按炉号顺序）: {sorted(doors)}")
    print(f"待测组: " + "  ".join(f"{g}={GROUPS[g][1]}(0x{GROUPS[g][0]:02X})" for g in groups))
    print(f"每组脉冲 {a.seconds:.0f} 秒")

    if a.dry_run:
        print("\n[dry-run] 计划如下，不执行：")
        for d in doors:
            print(f"  门 {d}: " + " | ".join(f"{g}(0x{GROUPS[g][0]:02X})" for g in groups))
        return 0

    if not a.yes:
        print("\n[提示] 未加 --yes，不动作。确认后重跑。")
        return 0

    ser = dc.open_port(a.port, a.wait)
    if ser is None:
        return 2

    # 安全：任一炉子 ≥80℃ 时，开门会把它也打开（8 门联动）
    temps = dc.check_temps(ser)
    hot = [(i, t) for i, t in temps if t is not None and t >= dc.SAFE_TEMP]
    print("\n当前温度: " + "  ".join(
        f"{i}号={('%.1f' % t) if t is not None else '--'}" for i, t in temps))
    if hot:
        print(f"[拒绝] 有炉子 ≥ {dc.SAFE_TEMP}℃: " +
              ", ".join(f"{i}号={t:.1f}℃" for i, t in hot))
        print("       8 个门是共用的，开门会把这台热炉的门也打开。")
        print("       确认空炉可加 --force 强制。")
        ser.close()
        return 3
    print("全部低于 80℃，可以开始。\n")

    os.makedirs(os.path.join("data", "survey"), exist_ok=True)
    path = os.path.join("data", "survey", datetime.now().strftime("%Y%m%d_%H%M") + ".csv")
    out = open(path, "w", newline="", encoding="utf-8")
    w = csv.writer(out)
    w.writerow(["door", "group", "mask", "moved"])

    results = {}
    try:
        for door in doors:
            addr = fmap.get(f"{door}号")
            extra = ""
            if addr:
                st = fid.read_state(ser, addr)
                if st:
                    extra = f"（温控地址 {addr}，当前 PV {st['pv']:.1f}℃）"
                else:
                    extra = f"（温控地址 {addr}，离线）"
            print(f"\n{'='*64}")
            print(f"【第 {door} 号门】{extra}")
            print(f"  请把 {door} 号门的选择开关拨到【中间 / 自动】")
            print(f"  其余门全部拨到【手动】（左或右均可）")
            if not a.auto:
                ask("  拨好后按回车继续（直接回车 = 继续）...")

            for g in groups:
                mask, desc = GROUPS[g]
                print(f"\n  测试 {g} 组：{desc}")
                if not pulse(ser, a.slave, mask, a.seconds, g):
                    continue
                if a.auto:
                    moved = "?"
                else:
                    ans = ask(f"    {door} 号门动了吗？(y/n): ")
                    moved = "y" if ans.startswith("y") else "n"
                w.writerow([door, g, f"0x{mask:02X}", moved])
                out.flush()
                results[(door, g)] = moved
                time.sleep(0.8)

            print(f"\n  —— 第 {door} 号门测试结束 ——")
            if not a.auto:
                ask("  按回车进入下一个门...")
    except KeyboardInterrupt:
        print("\n[中断]")
    finally:
        dc.write_coils(ser, a.slave, [0] * 8)
        ser.close()
        out.close()

    print(f"\n结果已写入 {path}")
    print("\n" + "=" * 64)
    print("映射推测")
    print("=" * 64)
    for door in doors:
        hit = [f"{g}(0x{GROUPS[g][0]:02X})" for g in groups if results.get((door, g)) == "y"]
        print(f"  门 {door}: {', '.join(hit) if hit else '无反应'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
