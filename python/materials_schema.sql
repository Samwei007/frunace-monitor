-- 功能陶瓷研发数据库（SQLite）
--
-- 设计目标：任意一条性能数据都能回溯到「配方 + 全部工艺参数」，
--          任一配方也能反查它的全部性能数据（可跨批次统计）。
--
-- 用法：
--   sqlite3 data/materials.db < python/materials_schema.sql
--   python materials_db.py --init      （若提供该脚本）
--
-- 核心链路：
--   formula → formula_version → formula_item(material)
--                                  ↓
--                                batch（一次实验，贯穿标识 batch_code）
--                    ┌─────────────┼──────────────┬──────────────┐
--                 mill_run     calcine_run     press_run      sinter_run
--                                  （预烧）        ↓              （终烧）
--                                              sample ────────────┘
--                                                ↓
--                                              test → test_value(metric)
--
-- 冗余说明：
--   sample 同时记 batch_id / press_run_id / sinter_run_id，
--   是为了「不经过工艺表也能直接查样品属于哪个批次」，查询更快。

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- ---------------------------------------------------------------- 字典

-- 原料：同一物质只有一个 id，避免「BaCO3」「碳酸钡」各建一条
CREATE TABLE IF NOT EXISTS material (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,              -- 常用名：碳酸钡
    formula     TEXT,                       -- 化学式：BaCO3
    supplier    TEXT,                       -- 供应商
    grade       TEXT,                       -- 纯度/规格：99.9%
    cas         TEXT,
    note        TEXT,
    UNIQUE (name, supplier)
);

-- 性能指标字典：d33、kp、ε33、tanδ、密度……
CREATE TABLE IF NOT EXISTS metric (
    id            INTEGER PRIMARY KEY,
    code          TEXT NOT NULL UNIQUE,     -- d33
    name          TEXT NOT NULL,            -- 压电常数
    unit          TEXT,                     -- pC/N
    higher_better INTEGER DEFAULT 1,        -- 越大越好=1，越小越好=0
    note          TEXT
);

-- ---------------------------------------------------------------- 配方

-- 配方（逻辑分组，不含具体配比）
CREATE TABLE IF NOT EXISTS formula (
    id         INTEGER PRIMARY KEY,
    code       TEXT NOT NULL UNIQUE,        -- PZT-5A
    name       TEXT NOT NULL,               -- 铌镁酸铅-钛酸铅
    system     TEXT,                        -- 材料体系：PZT / BT / KNN
    owner      TEXT,                        -- 负责人
    note       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 配方版本：同一配方调整配比时新增版本，历史数据仍指向旧版本
CREATE TABLE IF NOT EXISTS formula_version (
    id         INTEGER PRIMARY KEY,
    formula_id INTEGER NOT NULL REFERENCES formula(id) ON DELETE CASCADE,
    version    INTEGER NOT NULL DEFAULT 1,
    basis      TEXT DEFAULT 'wt%',          -- 计量基准：wt% / mol%
    note       TEXT COMMENT '本次调整说明',
    created_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (formula_id, version)
);

-- 配方组分：一行一个原料
CREATE TABLE IF NOT EXISTS formula_item (
    id                 INTEGER PRIMARY KEY,
    formula_version_id INTEGER NOT NULL REFERENCES formula_version(id) ON DELETE CASCADE,
    material_id        INTEGER NOT NULL REFERENCES material(id),
    amount             REAL NOT NULL DEFAULT 0,
    unit               TEXT NOT NULL DEFAULT 'wt%',
    role               TEXT DEFAULT '主料',  -- 主料 / 掺杂 / 助剂 / 溶剂
    note               TEXT
);

-- ---------------------------------------------------------------- 批次

-- 批次 = 一次实际实验（配方 + 一整套工艺），所有数据的追溯锚点
CREATE TABLE IF NOT EXISTS batch (
    id                 INTEGER PRIMARY KEY,
    batch_code         TEXT NOT NULL UNIQUE,   -- FP-20261209-01，人工可读
    formula_version_id INTEGER NOT NULL REFERENCES formula_version(id),
    operator           TEXT,
    purpose            TEXT,                   -- 实验目的
    status             TEXT DEFAULT '进行中',   -- 进行中 / 已完成 / 已废弃
    started_at         TEXT,
    note               TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------------------------------------------------------------- 工艺

-- 球磨（一次批次可能球磨多次，用 seq 区分）
CREATE TABLE IF NOT EXISTS mill_run (
    id            INTEGER PRIMARY KEY,
    batch_id      INTEGER NOT NULL REFERENCES batch(id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL DEFAULT 1,
    method        TEXT,                     -- 行星球磨 / 滚筒球磨
    jar           TEXT,                     -- 球磨罐材质：氧化锆
    media         TEXT,                     -- 磨球材质
    media_size_mm REAL,
    powder_g      REAL,
    media_g       REAL,
    solvent       TEXT,                     -- 介质：无水乙醇
    solvent_g     REAL,
    rpm           REAL,
    duration_h    REAL,
    note          TEXT
);

-- 预烧（煅烧合成）
CREATE TABLE IF NOT EXISTS calcine_run (
    id            INTEGER PRIMARY KEY,
    batch_id      INTEGER NOT NULL REFERENCES batch(id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL DEFAULT 1,
    furnace       TEXT,
    temp_c        REAL,
    rate_c_min    REAL,
    hold_min      REAL,
    atmosphere    TEXT,                     -- 空气 / 氧气 / 氮气
    crucible      TEXT,                     -- 坩埚材质
    curve_task_id INTEGER,                  -- 关联本系统烧结任务（可看曲线）
    note          TEXT
);

-- 压片 / 成型
CREATE TABLE IF NOT EXISTS press_run (
    id             INTEGER PRIMARY KEY,
    batch_id       INTEGER NOT NULL REFERENCES batch(id) ON DELETE CASCADE,
    seq            INTEGER NOT NULL DEFAULT 1,
    method         TEXT,                    -- 干压 / 等静压
    die_mm         REAL,                    -- 模具直径
    pressure_mpa   REAL,
    hold_s         REAL,
    binder         TEXT,                    -- 粘结剂：PVA
    binder_wt_pct  REAL,
    green_density  REAL,                    -- 生坯密度 g/cm³
    note           TEXT
);

-- 终烧（烧结成瓷）
CREATE TABLE IF NOT EXISTS sinter_run (
    id            INTEGER PRIMARY KEY,
    batch_id      INTEGER NOT NULL REFERENCES batch(id) ON DELETE CASCADE,
    seq           INTEGER NOT NULL DEFAULT 1,
    furnace       TEXT,
    temp_c        REAL,
    rate_c_min    REAL,
    hold_min      REAL,
    atmosphere    TEXT,
    cooling       TEXT,                     -- 随炉冷 / 程序控温降
    curve_task_id INTEGER,                  -- 关联 sinter_tasks.id → 温度曲线
    note          TEXT
);

-- ---------------------------------------------------------------- 样品

CREATE TABLE IF NOT EXISTS sample (
    id               INTEGER PRIMARY KEY,
    sample_code      TEXT NOT NULL UNIQUE,  -- S-20261209-01-A
    batch_id         INTEGER NOT NULL REFERENCES batch(id) ON DELETE CASCADE,
    press_run_id     INTEGER REFERENCES press_run(id),
    sinter_run_id    INTEGER REFERENCES sinter_run(id),
    parent_sample_id INTEGER REFERENCES sample(id),  -- 切片/研磨前的母样
    shape            TEXT,                  -- 圆片 / 方片 / 条状
    diameter_mm      REAL,
    length_mm        REAL,
    width_mm         REAL,
    thickness_mm     REAL,
    mass_g           REAL,
    density          REAL,                  -- g/cm³（阿基米德法实测）
    note             TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------------------------------------------------------------- 测试

-- 一次测试（一台仪器、一组条件），可包含多个指标
CREATE TABLE IF NOT EXISTS test (
    id         INTEGER PRIMARY KEY,
    sample_id  INTEGER NOT NULL REFERENCES sample(id) ON DELETE CASCADE,
    test_type  TEXT,                        -- 介电 / 压电 / 铁电 / 机械
    test_date  TEXT,
    lab        TEXT,                        -- 本实验室 / 第三方机构
    instrument TEXT,
    operator   TEXT,
    conditions TEXT,                        -- JSON：{"freq_Hz":1000,"temp_C":25}
    note       TEXT
);

-- 测试值：一行一个指标
CREATE TABLE IF NOT EXISTS test_value (
    id        INTEGER PRIMARY KEY,
    test_id   INTEGER NOT NULL REFERENCES test(id) ON DELETE CASCADE,
    metric_id INTEGER NOT NULL REFERENCES metric(id),
    value     REAL,
    unit      TEXT,
    UNIQUE (test_id, metric_id)
);

-- 附件：原始数据文件（阻抗谱、XRD、SEM 图）
CREATE TABLE IF NOT EXISTS attachment (
    id          INTEGER PRIMARY KEY,
    entity_type TEXT NOT NULL,              -- batch / sample / test
    entity_id   INTEGER NOT NULL,
    kind        TEXT,                       -- csv / xlsx / png / pdf
    path        TEXT NOT NULL,
    note        TEXT
);

-- ---------------------------------------------------------------- 索引

CREATE INDEX IF NOT EXISTS idx_batch_formula   ON batch(formula_version_id);
CREATE INDEX IF NOT EXISTS idx_batch_code      ON batch(batch_code);
CREATE INDEX IF NOT EXISTS idx_fv_formula      ON formula_version(formula_id);
CREATE INDEX IF NOT EXISTS idx_sample_batch    ON sample(batch_id);
CREATE INDEX IF NOT EXISTS idx_sample_sinter   ON sample(sinter_run_id);
CREATE INDEX IF NOT EXISTS idx_test_sample     ON test(sample_id);
CREATE INDEX IF NOT EXISTS idx_tv_metric       ON test_value(metric_id, value);
CREATE INDEX IF NOT EXISTS idx_mill_batch      ON mill_run(batch_id);
CREATE INDEX IF NOT EXISTS idx_calcine_batch   ON calcine_run(batch_id);
CREATE INDEX IF NOT EXISTS idx_press_batch     ON press_run(batch_id);
CREATE INDEX IF NOT EXISTS idx_sinter_batch    ON sinter_run(batch_id);

-- ---------------------------------------------------------------- 视图

-- 样品全貌：一条 SQL 拿到样品 + 批次 + 配方 + 版本
CREATE VIEW IF NOT EXISTS v_sample AS
SELECT
    s.id            AS sample_id,
    s.sample_code,
    s.shape, s.diameter_mm, s.thickness_mm, s.mass_g, s.density,
    b.id            AS batch_id,
    b.batch_code,
    b.operator,
    b.status        AS batch_status,
    f.id            AS formula_id,
    f.code          AS formula_code,
    f.name          AS formula_name,
    f.system,
    fv.version      AS formula_version,
    sr.temp_c       AS sinter_temp_c,
    sr.hold_min     AS sinter_hold_min
FROM sample s
JOIN batch b          ON b.id = s.batch_id
JOIN formula_version fv ON fv.id = b.formula_version_id
JOIN formula f        ON f.id = fv.formula_id
LEFT JOIN sinter_run sr ON sr.id = s.sinter_run_id;

-- 性能长表：每行 = 一个样品的一个指标，带全部上下文，直接用于筛选/对比
CREATE VIEW IF NOT EXISTS v_result AS
SELECT
    tv.value,
    tv.unit,
    m.code          AS metric_code,
    m.name          AS metric_name,
    m.higher_better,
    t.test_date,
    t.lab,
    t.test_type,
    vs.sample_code,
    vs.batch_code,
    vs.formula_code,
    vs.formula_version,
    vs.system,
    vs.sinter_temp_c,
    vs.sinter_hold_min,
    vs.density,
    vs.thickness_mm
FROM test_value tv
JOIN test t        ON t.id = tv.test_id
JOIN metric m      ON m.id = tv.metric_id
JOIN v_sample vs   ON vs.sample_id = t.sample_id;
