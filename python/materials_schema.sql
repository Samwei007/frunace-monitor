-- 功能陶瓷研发数据库（SQLite）
--
-- 设计目标：任意一条性能数据都能回溯到「配方 + 全部工艺参数」，
--          任一配方也能反查它的全部性能数据（可跨批次统计）。
--
-- 用法：
--   sqlite3 data/materials.db < python/materials_schema.sql
--   python python/materials_demo.py          （建演示库并验证查询）
--
-- ⚠️ 外键默认是关闭的：程序每次连库都要执行
--      PRAGMA foreign_keys = ON;
--    否则不存在的 batch_id 也能插进去，数据变孤儿。
--
-- 核心链路：
--   formula ─→ formula_version ─→ formula_item ─→ material
--                     ↑
--                   batch（一次实验，追溯锚点）
--                     │
--     ┌───────────────┼────────────────┬──────────────┐
--  mill_run      calcine_run       press_run      sinter_run
--   （球磨）        （预烧）          （压片）        （终烧）
--                                     │               │
--                                     ↓               ↓
--                                   sample ←──────────┘
--                                     │
--                                   test ─→ test_value ─→ metric
--
-- 外键说明（全部用表级 FOREIGN KEY 写法，集中在每张表末尾）：
--   · ON DELETE CASCADE  父批次删除时，子记录一起删（慎用，建议改 status）
--   · ON UPDATE NO ACTION 主键不允许改（默认）
--   · 每个外键列都建了索引，否则级联删除会全表扫描

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- ================================================================ 字典

-- 原料：同一物质只有一个 id，避免「BaCO3」「碳酸钡」各建一条
CREATE TABLE IF NOT EXISTS material (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL,                 -- 常用名：碳酸钡
    formula  TEXT,                          -- 化学式：BaCO3
    supplier TEXT,                          -- 供应商
    grade    TEXT,                          -- 纯度/规格：99.9%
    cas      TEXT,
    note     TEXT,
    CONSTRAINT uq_material UNIQUE (name, supplier)
);

-- 性能指标字典：d33、kp、ε33、tanδ、密度……
CREATE TABLE IF NOT EXISTS metric (
    id            INTEGER PRIMARY KEY,
    code          TEXT NOT NULL,            -- d33
    name          TEXT NOT NULL,            -- 压电常数
    unit          TEXT,                     -- pC/N
    higher_better INTEGER DEFAULT 1,        -- 1=越大越好, 0=越小越好
    note          TEXT,
    CONSTRAINT uq_metric_code UNIQUE (code)
);

-- ================================================================ 配方

-- 配方（逻辑分组，不含具体配比）
CREATE TABLE IF NOT EXISTS formula (
    id         INTEGER PRIMARY KEY,
    code       TEXT NOT NULL,               -- PZT-5A
    name       TEXT NOT NULL,               -- 锆钛酸铅-5A
    system     TEXT,                        -- 材料体系：PZT / BT / KNN
    owner      TEXT,                        -- 负责人
    note       TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    CONSTRAINT uq_formula_code UNIQUE (code)
);

-- 配方版本：同一配方调整配比时新增版本，历史数据仍指向旧版本
CREATE TABLE IF NOT EXISTS formula_version (
    id         INTEGER PRIMARY KEY,
    formula_id INTEGER NOT NULL,
    version    INTEGER NOT NULL DEFAULT 1,
    basis      TEXT DEFAULT 'wt%',          -- 计量基准：wt% / mol%
    note       TEXT,                        -- 本次调整说明
    created_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    CONSTRAINT uq_formula_version UNIQUE (formula_id, version),
    CONSTRAINT fk_fv_formula FOREIGN KEY (formula_id)
        REFERENCES formula (id) ON DELETE CASCADE
);

-- 配方组分：一行一个原料
CREATE TABLE IF NOT EXISTS formula_item (
    id                 INTEGER PRIMARY KEY,
    formula_version_id INTEGER NOT NULL,
    material_id        INTEGER NOT NULL,
    amount             REAL NOT NULL DEFAULT 0,
    unit               TEXT NOT NULL DEFAULT 'wt%',
    role               TEXT DEFAULT '主料',  -- 主料 / 掺杂 / 助剂 / 溶剂
    note               TEXT,
    CONSTRAINT fk_fi_version  FOREIGN KEY (formula_version_id)
        REFERENCES formula_version (id) ON DELETE CASCADE,
    CONSTRAINT fk_fi_material FOREIGN KEY (material_id)
        REFERENCES material (id)
);

-- ================================================================ 批次

-- 批次 = 一次实际实验（配方版本 + 一整套工艺），所有数据的追溯锚点
CREATE TABLE IF NOT EXISTS batch (
    id                 INTEGER PRIMARY KEY,
    batch_code         TEXT NOT NULL,       -- FP-20261209-01，人工可读
    formula_version_id INTEGER NOT NULL,
    operator           TEXT,                -- 操作人（姓名，不是用户 id）
    purpose            TEXT,                -- 实验目的
    status             TEXT NOT NULL DEFAULT '进行中',
                                            -- 进行中 / 已完成 / 已废弃
    started_at         TEXT,                -- 实验实际开始时间（可补录）
    note               TEXT,
    created_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    CONSTRAINT uq_batch_code UNIQUE (batch_code),
    CONSTRAINT ck_batch_status CHECK (status IN ('进行中', '已完成', '已废弃')),
    CONSTRAINT fk_batch_fv FOREIGN KEY (formula_version_id)
        REFERENCES formula_version (id)
);

-- ================================================================ 工艺

-- 球磨（一个批次可能球磨多次，用 seq 区分）
CREATE TABLE IF NOT EXISTS mill_run (
    id            INTEGER PRIMARY KEY,
    batch_id      INTEGER NOT NULL,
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
    note          TEXT,
    CONSTRAINT fk_mill_batch FOREIGN KEY (batch_id)
        REFERENCES batch (id) ON DELETE CASCADE
);

-- 预烧（煅烧合成）
CREATE TABLE IF NOT EXISTS calcine_run (
    id            INTEGER PRIMARY KEY,
    batch_id      INTEGER NOT NULL,
    seq           INTEGER NOT NULL DEFAULT 1,
    furnace       TEXT,
    temp_c        REAL,
    rate_c_min    REAL,
    hold_min      REAL,
    atmosphere    TEXT,                     -- 空气 / 氧气 / 氮气
    crucible      TEXT,                     -- 坩埚材质
    curve_task_id INTEGER,                  -- 关联本系统烧结任务（看曲线）
    note          TEXT,
    CONSTRAINT fk_calcine_batch FOREIGN KEY (batch_id)
        REFERENCES batch (id) ON DELETE CASCADE
);

-- 压片 / 成型
CREATE TABLE IF NOT EXISTS press_run (
    id            INTEGER PRIMARY KEY,
    batch_id      INTEGER NOT NULL,
    seq           INTEGER NOT NULL DEFAULT 1,
    method        TEXT,                     -- 干压 / 等静压
    die_mm        REAL,                     -- 模具直径
    pressure_mpa  REAL,
    hold_s        REAL,
    binder        TEXT,                     -- 粘结剂：PVA
    binder_wt_pct REAL,
    green_density REAL,                     -- 生坯密度 g/cm³
    note          TEXT,
    CONSTRAINT fk_press_batch FOREIGN KEY (batch_id)
        REFERENCES batch (id) ON DELETE CASCADE
);

-- 终烧（烧结成瓷）
CREATE TABLE IF NOT EXISTS sinter_run (
    id            INTEGER PRIMARY KEY,
    batch_id      INTEGER NOT NULL,
    seq           INTEGER NOT NULL DEFAULT 1,
    furnace       TEXT,
    temp_c        REAL,
    rate_c_min    REAL,
    hold_min      REAL,
    atmosphere    TEXT,
    cooling       TEXT,                     -- 随炉冷 / 程序控温降
    curve_task_id INTEGER,                  -- 关联 sinter_tasks.id → 温度曲线
    note          TEXT,
    CONSTRAINT fk_sinter_batch FOREIGN KEY (batch_id)
        REFERENCES batch (id) ON DELETE CASCADE
);

-- ================================================================ 样品

CREATE TABLE IF NOT EXISTS sample (
    id               INTEGER PRIMARY KEY,
    sample_code      TEXT NOT NULL,         -- S-20261209-01-A
    batch_id         INTEGER NOT NULL,
    press_run_id     INTEGER,               -- 这一次压片（可空：直接买的片）
    sinter_run_id    INTEGER,               -- 这一次终烧
    parent_sample_id INTEGER,               -- 切片/研磨前的母样
    shape            TEXT,                  -- 圆片 / 方片 / 条状
    diameter_mm      REAL,
    length_mm        REAL,
    width_mm         REAL,
    thickness_mm     REAL,
    mass_g           REAL,
    density          REAL,                  -- g/cm³（阿基米德法实测）
    note             TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    CONSTRAINT uq_sample_code UNIQUE (sample_code),
    CONSTRAINT fk_sample_batch  FOREIGN KEY (batch_id)
        REFERENCES batch (id) ON DELETE CASCADE,
    CONSTRAINT fk_sample_press  FOREIGN KEY (press_run_id)
        REFERENCES press_run (id),
    CONSTRAINT fk_sample_sinter FOREIGN KEY (sinter_run_id)
        REFERENCES sinter_run (id),
    CONSTRAINT fk_sample_parent FOREIGN KEY (parent_sample_id)
        REFERENCES sample (id)
);

-- ================================================================ 测试

-- 一次测试（一台仪器、一组条件），可包含多个指标
CREATE TABLE IF NOT EXISTS test (
    id         INTEGER PRIMARY KEY,
    sample_id  INTEGER NOT NULL,
    test_type  TEXT,                        -- 介电 / 压电 / 铁电 / 机械
    test_date  TEXT,
    lab        TEXT,                        -- 本实验室 / 第三方机构
    instrument TEXT,
    operator   TEXT,
    conditions TEXT,                        -- JSON：{"freq_Hz":1000,"temp_C":25}
    note       TEXT,
    CONSTRAINT fk_test_sample FOREIGN KEY (sample_id)
        REFERENCES sample (id) ON DELETE CASCADE
);

-- 测试值：一行一个指标
CREATE TABLE IF NOT EXISTS test_value (
    id        INTEGER PRIMARY KEY,
    test_id   INTEGER NOT NULL,
    metric_id INTEGER NOT NULL,
    value     REAL,
    unit      TEXT,
    CONSTRAINT uq_test_metric UNIQUE (test_id, metric_id),
    CONSTRAINT fk_tv_test   FOREIGN KEY (test_id)
        REFERENCES test (id) ON DELETE CASCADE,
    CONSTRAINT fk_tv_metric FOREIGN KEY (metric_id)
        REFERENCES metric (id)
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

-- ================================================================ 索引

-- 外键列索引：没有它，删除父行时级联删除要全表扫描
CREATE INDEX IF NOT EXISTS idx_fv_formula     ON formula_version (formula_id);
CREATE INDEX IF NOT EXISTS idx_fi_version     ON formula_item (formula_version_id);
CREATE INDEX IF NOT EXISTS idx_fi_material    ON formula_item (material_id);
CREATE INDEX IF NOT EXISTS idx_batch_formula  ON batch (formula_version_id);
CREATE INDEX IF NOT EXISTS idx_mill_batch     ON mill_run (batch_id);
CREATE INDEX IF NOT EXISTS idx_calcine_batch  ON calcine_run (batch_id);
CREATE INDEX IF NOT EXISTS idx_press_batch    ON press_run (batch_id);
CREATE INDEX IF NOT EXISTS idx_sinter_batch   ON sinter_run (batch_id);
CREATE INDEX IF NOT EXISTS idx_sample_batch   ON sample (batch_id);
CREATE INDEX IF NOT EXISTS idx_sample_press   ON sample (press_run_id);
CREATE INDEX IF NOT EXISTS idx_sample_sinter  ON sample (sinter_run_id);
CREATE INDEX IF NOT EXISTS idx_test_sample    ON test (sample_id);
CREATE INDEX IF NOT EXISTS idx_tv_test        ON test_value (test_id);
CREATE INDEX IF NOT EXISTS idx_tv_metric      ON test_value (metric_id, value);

-- 注：batch_code / sample_code / formula.code 已有 UNIQUE 约束，
--     SQLite 会自动建唯一索引，不需要再手工建一遍。

-- ================================================================ 视图

-- 样品全貌：样品 + 批次 + 配方 + 终烧参数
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
JOIN batch b             ON b.id = s.batch_id
JOIN formula_version fv  ON fv.id = b.formula_version_id
JOIN formula f           ON f.id = fv.formula_id
LEFT JOIN sinter_run sr  ON sr.id = s.sinter_run_id;

-- 性能长表：每行 = 一个样品的一个指标，带全部上下文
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
JOIN test t       ON t.id = tv.test_id
JOIN metric m     ON m.id = tv.metric_id
JOIN v_sample vs  ON vs.sample_id = t.sample_id;
