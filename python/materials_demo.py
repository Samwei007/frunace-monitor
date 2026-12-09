#!/usr/bin/env python3
"""材料数据库建库演示 / 冒烟测试

建一个演示库，写入 1 个配方（2 个版本）、2 个批次、2 个样品、8 条性能值，
然后跑 5 条关键查询，验证「性能 ↔ 配方/工艺」双向追溯是通的。

用法：
    python materials_demo.py                  # 生成 data/materials-demo.db
    python materials_demo.py --db 自定义.db
"""

import argparse
import io
import os
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = os.path.join(HERE, "materials_schema.sql")

parser = argparse.ArgumentParser()
parser.add_argument("--db", default=None)
args = parser.parse_args()

DB = args.db or os.path.join(os.path.dirname(HERE), "data", "materials-demo.db")
os.makedirs(os.path.dirname(DB), exist_ok=True)
if os.path.exists(DB):
    os.remove(DB)

c = sqlite3.connect(DB)
c.executescript(io.open(SCHEMA, encoding="utf-8").read())


def last_id():
    return c.execute("SELECT last_insert_rowid()").fetchone()[0]


# ---------------- 字典 ----------------
for name, formula in [("氧化铅", "PbO"), ("二氧化锆", "ZrO2"),
                      ("二氧化钛", "TiO2"), ("五氧化二铌", "Nb2O5")]:
    c.execute("INSERT INTO material(name, formula) VALUES (?,?)", (name, formula))

for code, name, unit, hb in [
    ("d33", "压电常数 d33", "pC/N", 1),
    ("kp", "平面机电耦合系数 kp", "", 1),
    ("eps33", "相对介电常数 ε33", "", 0),
    ("tand", "介质损耗 tanδ", "%", 0),
    ("density", "体积密度", "g/cm3", 1),
]:
    c.execute("INSERT INTO metric(code,name,unit,higher_better) VALUES (?,?,?,?)",
              (code, name, unit, hb))

# ---------------- 配方 PZT-5A（两个版本） ----------------
c.execute("INSERT INTO formula(code,name,system,owner) "
          "VALUES ('PZT-5A','锆钛酸铅-5A','PZT','张三')")
fid = c.execute("SELECT id FROM formula WHERE code='PZT-5A'").fetchone()[0]


def mat_id(name):
    return c.execute("SELECT id FROM material WHERE name=?", (name,)).fetchone()[0]


c.execute("INSERT INTO formula_version(formula_id,version,basis,note) "
          "VALUES (?,1,'wt%','初版')", (fid,))
fv1 = last_id()
for name, amt, role in [("氧化铅", 68.5, "主料"), ("二氧化锆", 17.0, "主料"),
                        ("二氧化钛", 12.5, "主料"), ("五氧化二铌", 2.0, "掺杂")]:
    c.execute("INSERT INTO formula_item(formula_version_id,material_id,amount,role) "
              "VALUES (?,?,?,?)", (fv1, mat_id(name), amt, role))

c.execute("INSERT INTO formula_version(formula_id,version,basis,note) "
          "VALUES (?,2,'wt%','Nb 增到 2.5%')", (fid,))
fv2 = last_id()
for name, amt, role in [("氧化铅", 68.0, "主料"), ("二氧化锆", 17.0, "主料"),
                        ("二氧化钛", 12.5, "主料"), ("五氧化二铌", 2.5, "掺杂")]:
    c.execute("INSERT INTO formula_item(formula_version_id,material_id,amount,role) "
              "VALUES (?,?,?,?)", (fv2, mat_id(name), amt, role))

# ---------------- 两个批次：工艺 + 样品 + 测试 ----------------
BATCHES = [
    # code, 配方版本, 终烧温度, 保温, 开始时间, d33, kp, eps, tand
    ("FP-20261201-01", fv1, 1250, 120, "2026-12-01T09:00:00", 395, 0.59, 1840, 1.7),
    ("FP-20261205-01", fv2, 1280, 120, "2026-12-05T09:00:00", 410, 0.60, 1880, 1.6),
]
UNIT = {"d33": "pC/N", "kp": "", "eps33": "", "tand": "%"}

for code, fv, temp, hold, started, d33, kp, eps, tand in BATCHES:
    c.execute("INSERT INTO batch(batch_code,formula_version_id,operator,purpose,status,started_at) "
              "VALUES (?,?,?,?,?,?)", (code, fv, "张三", "掺杂量对比", "已完成", started))
    bid = last_id()

    c.execute("INSERT INTO mill_run(batch_id,method,media,solvent,rpm,duration_h) "
              "VALUES (?,?,?,?,?,?)", (bid, "行星球磨", "氧化锆球", "无水乙醇", 300, 12))
    c.execute("INSERT INTO calcine_run(batch_id,temp_c,hold_min,atmosphere) "
              "VALUES (?,?,?,?)", (bid, 850, 120, "空气"))
    c.execute("INSERT INTO press_run(batch_id,method,die_mm,pressure_mpa,hold_s) "
              "VALUES (?,?,?,?,?)", (bid, "干压", 10, 200, 60))
    pr = last_id()
    c.execute("INSERT INTO sinter_run(batch_id,temp_c,hold_min,atmosphere) "
              "VALUES (?,?,?,?)", (bid, temp, hold, "空气"))
    srid = last_id()

    c.execute("INSERT INTO sample(sample_code,batch_id,press_run_id,sinter_run_id,shape,"
              "diameter_mm,thickness_mm,density) VALUES (?,?,?,?,?,?,?,?)",
              (f"S-{code}", bid, pr, srid, "圆片", 10, 1.2, 7.75))
    sid = last_id()

    c.execute("INSERT INTO test(sample_id,test_type,test_date,lab,instrument,conditions) "
              "VALUES (?,?,?,?,?,?)",
              (sid, "压电", "2026-12-08", "本实验室", "ZJ-3A", '{"freq_Hz":1000}'))
    tid = last_id()
    for mcode, val in [("d33", d33), ("kp", kp), ("eps33", eps), ("tand", tand)]:
        mid = c.execute("SELECT id FROM metric WHERE code=?", (mcode,)).fetchone()[0]
        c.execute("INSERT INTO test_value(test_id,metric_id,value,unit) VALUES (?,?,?,?)",
                  (tid, mid, val, UNIT[mcode]))

c.commit()
c.row_factory = sqlite3.Row

print("① 性能 → 配方与工艺（d33 > 390）")
for r in c.execute("""
    SELECT sample_code, formula_code, formula_version, value, unit,
           batch_code, sinter_temp_c, sinter_hold_min
    FROM v_result WHERE metric_code='d33' AND value > 390
    ORDER BY value DESC"""):
    print(f"   {r['sample_code']}  {r['formula_code']} v{r['formula_version']}"
          f"  d33={r['value']}{r['unit']}  批次={r['batch_code']}"
          f"  终烧={r['sinter_temp_c']}℃/{r['sinter_hold_min']}min")

print("\n② 配方 → 性能分布（PZT-5A）")
for r in c.execute("""
    SELECT metric_code, COUNT(*) n, ROUND(AVG(value),2) avg_v, MIN(value) min_v, MAX(value) max_v
    FROM v_result WHERE formula_code='PZT-5A'
    GROUP BY metric_code ORDER BY metric_code"""):
    print(f"   {r['metric_code']:<9} n={r['n']}  均值={r['avg_v']}  范围={r['min_v']}~{r['max_v']}")

print("\n③ 同一配方不同版本对比（d33）")
for r in c.execute("""
    SELECT formula_version, batch_code, value FROM v_result
    WHERE metric_code='d33' AND formula_code='PZT-5A'
    ORDER BY formula_version"""):
    print(f"   v{r['formula_version']}  批次 {r['batch_code']}  d33={r['value']}")

print("\n④ 样品 → 完整工艺链")
r = c.execute("""
    SELECT s.sample_code, b.batch_code, f.code AS formula,
           mi.method || ' ' || mi.rpm || 'rpm ' || mi.duration_h || 'h' AS mill,
           ca.temp_c AS calcine_c, ca.hold_min AS calcine_min,
           pr.method || ' ' || pr.pressure_mpa || 'MPa' AS press,
           sr.temp_c AS sinter_c, sr.hold_min AS sinter_min,
           s.diameter_mm, s.thickness_mm, s.density
    FROM sample s
    JOIN batch b ON b.id = s.batch_id
    JOIN formula_version fv ON fv.id = b.formula_version_id
    JOIN formula f ON f.id = fv.formula_id
    LEFT JOIN mill_run mi ON mi.batch_id = b.id
    LEFT JOIN calcine_run ca ON ca.batch_id = b.id
    LEFT JOIN press_run pr ON pr.id = s.press_run_id
    LEFT JOIN sinter_run sr ON sr.id = s.sinter_run_id
    WHERE s.sample_code = 'S-FP-20261205-01'""").fetchone()
for k in r.keys():
    print(f"   {k:<14} {r[k]}")

print("\n⑤ 配方组分（v2）")
for r in c.execute("""
    SELECT m.name, fi.amount, fi.unit, fi.role
    FROM formula_item fi
    JOIN material m ON m.id = fi.material_id
    JOIN formula_version fv ON fv.id = fi.formula_version_id
    WHERE fv.formula_id = ? AND fv.version = 2
    ORDER BY fi.amount DESC""", (fid,)):
    print(f"   {r['name']:<9} {r['amount']}{r['unit']}  {r['role']}")

tables = [x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
print(f"\n数据库: {DB}")
print(f"表数: {len(tables)}   大小: {os.path.getsize(DB) / 1024:.0f} KB")
