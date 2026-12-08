"""SQLite 数据层：连接、事务、Schema 与演示种子数据。

所有金额均以「整数分」存储；所有库存数量按 SKU（商品+规格的精确键）记账。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("AFTERSALES_DB", str(PROJECT_ROOT / "data" / "aftersales.db")))
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

CST = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def iso_days_ago(days: int, hour: int = 10) -> str:
    return (datetime.now(CST) - timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


def hash_password(pw: str) -> str:
    return hashlib.sha256(("aftersales-demo-salt::" + pw).encode("utf-8")).hexdigest()


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    note TEXT
);

-- SKU = 商品型号 + 规格 的精确键；同型号不同规格是不同 SKU，库存绝不混用
CREATE TABLE IF NOT EXISTS products (
    sku_key TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    model TEXT NOT NULL,
    title TEXT NOT NULL,
    spec_name TEXT NOT NULL,
    list_price_fen INTEGER NOT NULL,
    stock_on_hand INTEGER NOT NULL DEFAULT 0,   -- 可售新件在库（含已预留部分）
    stock_reserved INTEGER NOT NULL DEFAULT 0,   -- 已形成承诺的换货替换预留（未出库）
    stock_quarantine INTEGER NOT NULL DEFAULT 0,  -- 退回合格件隔离保管桶（不可直接售）
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    payer_user_id TEXT NOT NULL,                  -- 原付款人快照
    payment_no TEXT,
    status TEXT NOT NULL,                         -- WAIT_STOCK|PAID|DELIVERED|CANCELLED
    total_fen INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    paid_at TEXT,
    delivered_at TEXT,                            -- 未知交付日期时为 NULL（须补证，禁止用下单日替代）
    delivery_proof TEXT,
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS order_lines (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    product_title TEXT NOT NULL,
    model TEXT NOT NULL,
    spec_name TEXT NOT NULL,
    unit_price_fen INTEGER NOT NULL,             -- 整数分实付单价快照
    qty INTEGER NOT NULL,
    delivered_qty INTEGER NOT NULL DEFAULT 0,    -- 已交付量
    run_id TEXT DEFAULT 'seed'
);

-- 同一具体件（实物单件）；售后占用以 unit 为粒度
CREATE TABLE IF NOT EXISTS order_units (
    id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DELIVERED',    -- DELIVERED|IN_RMA|RETURNED_QUARANTINE|PENDING_STOCK
    current_rma_id TEXT,
    run_id TEXT DEFAULT 'seed'
);

CREATE TABLE IF NOT EXISTS rmas (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    customer_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    payer_user_id TEXT NOT NULL,
    type TEXT NOT NULL,                          -- RETURN_REFUND | EXCHANGE
    reason TEXT,
    status TEXT NOT NULL,
    cs_actor_id TEXT,
    cs_decided_at TEXT,
    cs_note TEXT,
    delivery_known INTEGER DEFAULT 1,
    proof_text TEXT,
    proof_submitted_at TEXT,
    commitment_protocol TEXT DEFAULT 'APPROVE_RESERVE_V1',
    customer_decision TEXT,                       -- WAIT_RESTOCK | SWITCH_REFUND
    decision_at TEXT,
    converted_to_refund INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancelled_at TEXT,
    cancel_actor_id TEXT,
    cancel_reason TEXT,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS rma_items (
    id TEXT PRIMARY KEY,
    rma_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    unit_no TEXT NOT NULL,
    unit_price_fen INTEGER NOT NULL,
    inspect_status TEXT NOT NULL DEFAULT 'PENDING', -- PENDING|PASSED|WRONG_ITEM|MISSING|DAMAGED
    inspect_note TEXT,
    discrepancy_note TEXT,
    inspect_actor_id TEXT,
    inspected_at TEXT,
    refund_eligible INTEGER NOT NULL DEFAULT 0,
    review_status TEXT NOT NULL DEFAULT 'NONE',   -- NONE|PENDING|CONFIRMED|OVERTURNED
    reviewer_id TEXT,
    reviewed_at TEXT,
    review_note TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS rma_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rma_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor_id TEXT,
    role TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS shipments (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    kind TEXT NOT NULL,                          -- RETURN | REPLACEMENT | SALE_DELIVERY
    rma_id TEXT,
    order_id TEXT,
    carrier TEXT NOT NULL DEFAULT '本地演练承运（无真实快递）',
    tracking_no TEXT UNIQUE,
    status TEXT NOT NULL,                        -- CREATED|HANDED_OVER|ARRIVED|DELIVERED|CANCELLED
    item_ids TEXT,                               -- JSON 数组
    qty INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    handed_at TEXT,
    arrived_at TEXT,
    delivered_at TEXT,
    actor_id TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS reservations (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    rma_id TEXT NOT NULL,
    rma_item_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,                        -- ACTIVE|WAITING|RELEASED|CONSUMED
    created_at TEXT NOT NULL,
    activated_at TEXT,
    released_at TEXT,
    consumed_at TEXT
);

CREATE TABLE IF NOT EXISTS stock_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    delta_on_hand INTEGER NOT NULL DEFAULT 0,
    delta_reserved INTEGER NOT NULL DEFAULT 0,
    delta_quarantine INTEGER NOT NULL DEFAULT 0,
    balance_on_hand INTEGER NOT NULL,
    balance_reserved INTEGER NOT NULL,
    balance_quarantine INTEGER NOT NULL,
    reason TEXT NOT NULL,
    ref_type TEXT,
    ref_id TEXT,
    actor_id TEXT,
    note TEXT,
    run_id TEXT
);

CREATE TABLE IF NOT EXISTS waitlist (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    sku_key TEXT NOT NULL,
    kind TEXT NOT NULL,                          -- EXCHANGE | SALE
    ref_id TEXT NOT NULL,                        -- reservation.id 或 order.id
    rma_id TEXT,
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,                        -- WAITING|ALLOCATED|CANCELLED
    created_at TEXT NOT NULL,
    allocated_at TEXT
);

CREATE TABLE IF NOT EXISTS refunds (
    id TEXT PRIMARY KEY,                        -- 退款号（支付结果未知时按此号查询）
    run_id TEXT,
    rma_id TEXT NOT NULL,
    adjustment_id TEXT,
    payer_user_id TEXT NOT NULL,                -- 始终退给原付款人
    amount_fen INTEGER NOT NULL,
    status TEXT NOT NULL,                       -- DRAFT|PAYING|SUCCESS|UNKNOWN|FAILED|CANCELLED
    idempotency_key TEXT UNIQUE NOT NULL,
    gateway_ref TEXT,
    pay_mode TEXT,
    created_at TEXT NOT NULL,
    submitted_at TEXT,
    paid_at TEXT,
    query_count INTEGER NOT NULL DEFAULT 0,
    last_query_at TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS money_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    direction TEXT NOT NULL,                    -- IN | OUT
    amount_fen INTEGER NOT NULL,
    kind TEXT NOT NULL,                         -- PURCHASE|REFUND|ADJUST_REFUND
    ref_type TEXT,
    ref_id TEXT,
    payer_user_id TEXT,
    actor_id TEXT,
    note TEXT,
    idempotency_key TEXT UNIQUE,
    run_id TEXT
);

-- 本地支付演练网关的「网关侧」交易记录：模拟回执丢失但网关已实际处理
CREATE TABLE IF NOT EXISTS sim_gateway_txn (
    ref_no TEXT PRIMARY KEY,
    amount_fen INTEGER NOT NULL,
    state TEXT NOT NULL,                        -- SUCCESS|FAILED|PENDING
    mode TEXT NOT NULL,                         -- SUCCESS|LOST|FAILED
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_cases (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    rma_id TEXT NOT NULL,
    rma_item_id TEXT NOT NULL,
    discrepancy_type TEXT NOT NULL,
    original_actor_id TEXT NOT NULL,            -- 原经办（复核人不得为同一人）
    status TEXT NOT NULL,                       -- PENDING|REVIEWED
    decision TEXT,                             -- CONFIRM|OVERTURN
    reviewer_id TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);

-- 获准调整：真实付款/出库/库存更正只能经由审批后的调整执行，不覆写历史
CREATE TABLE IF NOT EXISTS adjustments (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    kind TEXT NOT NULL,                         -- RESHELF|INVENTORY_CORRECTION|MONEY_ADJUST|MISCOUNT_BLOCKED_DEMO
    ref_type TEXT,
    ref_id TEXT,
    payload TEXT,                               -- JSON
    status TEXT NOT NULL,                       -- PROPOSED|APPROVED|REJECTED|EXECUTED|BLOCKED
    proposer_id TEXT,
    proposed_at TEXT,
    approver_id TEXT,
    approved_at TEXT,
    execute_actor_id TEXT,
    executed_at TEXT,
    note TEXT,
    result TEXT
);

CREATE TABLE IF NOT EXISTS drill_runs (
    id TEXT PRIMARY KEY,
    scenario_key TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    ok INTEGER NOT NULL DEFAULT 0,
    trace TEXT,
    checks TEXT,
    summary TEXT
);

CREATE INDEX IF NOT EXISTS idx_rma_items_rma ON rma_items(rma_id);
CREATE INDEX IF NOT EXISTS idx_rma_items_unit ON rma_items(unit_id);
CREATE INDEX IF NOT EXISTS idx_events_rma ON rma_events(rma_id);
CREATE INDEX IF NOT EXISTS idx_ledger_sku ON stock_ledger(sku_key);
CREATE INDEX IF NOT EXISTS idx_waitlist_sku ON waitlist(sku_key, status);
CREATE INDEX IF NOT EXISTS idx_reservations_rma ON reservations(rma_id);
CREATE INDEX IF NOT EXISTS idx_refunds_rma ON refunds(rma_id);

-- ============================================================ 保内维修 / 修复保障域
-- 可拆换模块目录：模块清单、诊断现象、检查步骤、自助指引（无电无工具边界在此声明）
CREATE TABLE IF NOT EXISTS repair_modules (
    module_id TEXT PRIMARY KEY,                 -- 如 M-CLIP（卡扣）、M-BOX（收纳盒本体）
    title TEXT NOT NULL,
    category TEXT NOT NULL,                     -- CLIP|BOX|HINGE|ELECTRIC...
    applies_model TEXT NOT NULL,               -- 适用商品型号
    needs_power INTEGER NOT NULL DEFAULT 0,     -- 1=需通电/电器类，本平台不承接其维修
    needs_tools INTEGER NOT NULL DEFAULT 0,     -- 1=需专用工具，不支持无工具自助
    safety_sensitive INTEGER NOT NULL DEFAULT 0,-- 1=安全敏感，禁止自助、仅整件寄回评估
    self_service_allowed INTEGER NOT NULL DEFAULT 0, -- 是否允许顾客按指引自行更换
    weight_gram INTEGER NOT NULL DEFAULT 0,    -- 单个模块重量（卡扣 10g）
    diagnosis_phenomena TEXT,                   -- JSON：结构化诊断现象 [{code,desc}]
    check_steps TEXT,                           -- JSON：检查步骤 [{code,desc,required}]
    install_steps TEXT,                         -- JSON：自助安装指引 [{seq,text}]
    note TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE'      -- ACTIVE|DISCONTINUED
);

-- 模块替代的获批兼容关系（同型号不同批次/获准替代模块；未经批准不得替代）
CREATE TABLE IF NOT EXISTS module_compatibility (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    from_module_id TEXT NOT NULL,
    from_sku_key TEXT NOT NULL,                 -- 原待修模块批次 SKU
    to_module_id TEXT NOT NULL,
    to_sku_key TEXT NOT NULL,                   -- 获批用于替代的模块批次 SKU
    scope_note TEXT,
    approver_id TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'APPROVED'    -- APPROVED|REVOKED
);

-- 维修单：绑定原商品具体件与本体编号；一个主要维修组织，两种交付协议（非两套路线）
CREATE TABLE IF NOT EXISTS repairs (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    customer_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,                      -- 原商品具体件（每次修复绑定原商品）
    product_serial TEXT NOT NULL,               -- 客服核验的本体编号
    sku_key TEXT NOT NULL,                     -- 原商品 SKU
    rma_id TEXT,                                -- 关联原售后案件（如原件曾退款/退换）
    repair_org TEXT NOT NULL,                   -- 唯一主要维修组织
    warranty_scope TEXT NOT NULL DEFAULT 'IN_WARRANTY', -- IN_WARRANTY|OUT_OF_WARRANTY
    title TEXT,
    status TEXT NOT NULL,                       -- 见 repair.py REPAIR_STATES
    customer_symptoms TEXT,                     -- 顾客结构化现象 JSON
    image_note TEXT,                            -- 图片说明（无真实文件，演练用文字说明）
    proof_complete INTEGER NOT NULL DEFAULT 0, -- 结构化现象/图片说明是否齐全；不全须补证
    pending_proof_note TEXT,
    cs_actor_id TEXT,
    cs_checked_at TEXT,
    cs_note TEXT,
    technician_id TEXT,                         -- 责任技师（自助失败也由其接管）
    diagnosed_at TEXT,
    diagnosis_note TEXT,
    delivery_protocol TEXT,                     -- RETURN_TO_SHOP|MODULE_SELF_SERVICE
    protocol_decided_at TEXT,
    protocol_decided_by TEXT,
    capability_confirmed INTEGER NOT NULL DEFAULT 0, -- 顾客明确愿意且有能力自助
    capability_note TEXT,
    completed_at TEXT,                          -- 修复确认时刻（保障起算点，不是寄出日）
    completion_note TEXT,
    takeover_from_repair_id TEXT,               -- 自助失败后技师接管的新维修单指向原单
    fund_state TEXT NOT NULL DEFAULT 'NORMAL', -- NORMAL|HELD|RELEASED|CHARGED（未核前不结束退款占用/不扣款）
    fund_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closed_at TEXT
);

-- 技师据结构化现象确认的待修模块（确认不全须补证，不得自动猜故障）
CREATE TABLE IF NOT EXISTS repair_diagnoses (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    repair_id TEXT NOT NULL,
    module_id TEXT NOT NULL,                  -- 待修模块目录项
    expected_sku_key TEXT,                    -- 拟用替换模块 SKU（批次）
    phenomenon_code TEXT NOT NULL,
    phenomenon_desc TEXT,
    image_note TEXT,
    check_findings TEXT,                      -- JSON 检查所见
    compatibility_id TEXT,                    -- 使用替代时指向获批兼容关系
    status TEXT NOT NULL,                     -- PROPOSED|CONFIRMED|NEED_SUPPLEMENT
    technician_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    supplement_reason TEXT
);

CREATE TABLE IF NOT EXISTS repair_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repair_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor_id TEXT,
    role TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    run_id TEXT
);

-- 模块预留：维修模块从可售桶的承诺性占用（与换货预留同桶不同账，独立状态机）
CREATE TABLE IF NOT EXISTS repair_reservations (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    repair_id TEXT NOT NULL,
    diagnosis_id TEXT NOT NULL,
    module_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    qty INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,                     -- ACTIVE|WAITING|RELEASED|CONSUMED
    created_at TEXT NOT NULL,
    activated_at TEXT,
    released_at TEXT,
    consumed_at TEXT
);

-- 每次修复的实际用件（绑定维修单、模块、批次与实际安装人）
CREATE TABLE IF NOT EXISTS repair_parts (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    repair_id TEXT NOT NULL,
    reservation_id TEXT,
    module_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    batch_no TEXT,
    qty INTEGER NOT NULL DEFAULT 1,
    install_type TEXT NOT NULL,               -- SHOP_TECHNICIAN|CUSTOMER_SELF
    installer_id TEXT NOT NULL,
    used_at TEXT NOT NULL,
    note TEXT
);

-- 推进日历：每一程/店内修/顾客安装的真实时长与重量，完成时刻与累计运输重量据此算出
CREATE TABLE IF NOT EXISTS repair_calendar_entries (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    repair_id TEXT NOT NULL,
    leg TEXT NOT NULL,                        -- CUSTOMER_TO_SHOP|SHOP_REPAIR|SHOP_TO_CUSTOMER|MODULE_OUTBOUND|CUSTOMER_INSTALL
    label TEXT NOT NULL,
    start_ts TEXT,
    end_ts TEXT,
    duration_days REAL NOT NULL DEFAULT 0,    -- 顾客半日 = 0.5
    weight_gram INTEGER NOT NULL DEFAULT 0,  -- 该程实际运输本体/模块重量
    packaging_gram INTEGER NOT NULL DEFAULT 0,-- 包装另记，不计入运输本体重量
    customer_labor_hours REAL NOT NULL DEFAULT 0, -- 顾客操作工时（不得记为服务零成本）
    actor_id TEXT,
    note TEXT
);

-- 实际检查 / 安装检查动作：配件签收不等于完成，检查全部 PASS 才可确认修复
CREATE TABLE IF NOT EXISTS repair_checks (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    repair_id TEXT NOT NULL,
    phase TEXT NOT NULL,                      -- DIAGNOSIS|SHOP_INBOUND|SHOP_REPAIR|CUSTOMER_INSTALL|REMOTE_VERIFY
    step_code TEXT NOT NULL,
    step_desc TEXT,
    result TEXT NOT NULL DEFAULT 'PENDING',   -- PENDING|PASS|FAIL
    evidence_note TEXT,
    actor_id TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    ts TEXT NOT NULL
);

-- 异议：装不上/错号/本体损坏/店内检查与顾客体验相反；原技师不得自行改掉顾客反馈
CREATE TABLE IF NOT EXISTS repair_disputes (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    repair_id TEXT NOT NULL,
    dispute_type TEXT NOT NULL,               -- SELF_INSTALL_FAIL|WRONG_MODULE|BODY_DAMAGED|SHOP_VS_CUSTOMER|CONFIRMATION_LOST
    customer_report TEXT NOT NULL,
    report_ts TEXT NOT NULL,
    original_technician_id TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING',   -- PENDING|TAKEN_OVER|RETURN_APPROVED|RESOLVED|REJECTED
    handler_id TEXT,                          -- 必须不同于原技师
    resolution_note TEXT,
    fund_protected INTEGER NOT NULL DEFAULT 1,-- 未核前保护原尝试：不提前结束退款占用、不再扣款
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

-- 修复保障：同一模块自修复确认起 30 日内同症状可申请复核
CREATE TABLE IF NOT EXISTS repair_guarantees (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    repair_id TEXT NOT NULL,                  -- 出具保障的修复单
    customer_id TEXT NOT NULL,
    unit_id TEXT NOT NULL,
    product_serial TEXT NOT NULL,
    module_id TEXT NOT NULL,
    sku_key TEXT NOT NULL,
    phenomenon_code TEXT NOT NULL,            -- 同症状候选指纹
    confirmed_at TEXT NOT NULL,               -- 起算点 = 修复确认时刻
    window_days INTEGER NOT NULL DEFAULT 30,
    expire_at TEXT NOT NULL,                  -- 含第 30 日
    status TEXT NOT NULL DEFAULT 'ACTIVE'     -- ACTIVE|CLAIMED|CLOSED
);

-- 再次报修/复核申请：同症状仅是候选，技师须核实际问题；其他模块故障另认范围
CREATE TABLE IF NOT EXISTS repair_guarantee_claims (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    guarantee_id TEXT NOT NULL,
    repair_id TEXT,                           -- 受理后新开的维修单
    reported_symptom TEXT NOT NULL,
    same_symptom_candidate INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',   -- PENDING|ACCEPTED_RECHECK|OTHER_SCOPE|REJECTED
    technician_id TEXT,
    verdict TEXT,                             -- SAME_SYMPTOM_CONFIRMED|OTHER_MODULE_FAULT|OUT_OF_WINDOW|NOT_RELATED
    verdict_note TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_repairs_customer ON repairs(customer_id);
CREATE INDEX IF NOT EXISTS idx_repairs_status ON repairs(status);
CREATE INDEX IF NOT EXISTS idx_repair_events ON repair_events(repair_id);
CREATE INDEX IF NOT EXISTS idx_repair_parts ON repair_parts(repair_id);
CREATE INDEX IF NOT EXISTS idx_repair_checks ON repair_checks(repair_id);
CREATE INDEX IF NOT EXISTS idx_repair_guarantee_unit ON repair_guarantees(unit_id);
CREATE INDEX IF NOT EXISTS idx_repair_resv ON repair_reservations(repair_id);
"""


# 既有表的增量列（旧库轻量迁移；新库由 CREATE TABLE 后的 ALTER 兜底，IF NOT EXISTS 不支持列级判断）
_ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "products": [
        ("is_repair_module", "INTEGER NOT NULL DEFAULT 0"),
        ("module_id", "TEXT"),
        ("batch_no", "TEXT"),
        ("weight_gram", "INTEGER NOT NULL DEFAULT 0"),
        ("packaging_gram", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "order_units": [
        ("serial_no", "TEXT"),
    ],
    "shipments": [
        ("repair_id", "TEXT"),
        ("weight_gram", "INTEGER NOT NULL DEFAULT 0"),
        ("packaging_gram", "INTEGER NOT NULL DEFAULT 0"),
        ("transit_days", "INTEGER NOT NULL DEFAULT 0"),
    ],
}


def _migrate(c: sqlite3.Connection) -> None:
    for table, cols in _ADDED_COLUMNS.items():
        existing = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, decl in cols:
            if name not in existing:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


@contextmanager
def txn(conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
    own = conn is None
    c = conn or connect()
    try:
        c.execute("BEGIN IMMEDIATE")
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        if own:
            c.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = connect()
    try:
        c.executescript(SCHEMA)
        _migrate(c)
        c.commit()
        if c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0:
            seed(c)
            c.commit()
    finally:
        c.close()


def reset_database() -> None:
    """删除全部表并重新播种（管理员重置演练环境）。"""
    c = connect()
    try:
        c.execute("PRAGMA journal_mode=DELETE")
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        for t in tables:
            if t == "sqlite_sequence":
                continue
            c.execute(f"DROP TABLE IF EXISTS {t}")
        c.commit()
        c.executescript(SCHEMA)
        _migrate(c)
        seed(c)
        c.commit()
    finally:
        c.close()


def seed(c: sqlite3.Connection) -> None:
    """主演示数据集：账号、规格 SKU、已交付订单与具体件。"""
    ts = now_iso()
    pw = hash_password("demo123")
    users = [
        ("u_lin", "lin", pw, "林晓", "customer", "主顾客 / 原付款人"),
        ("u_he", "he", pw, "何雨", "customer", "第二位顾客"),
        ("u_chen", "cs01", pw, "陈静", "cs", "客服：核资格与约定"),
        ("u_wang", "wh01", pw, "王仓", "warehouse", "仓管：逐件验收（原经办）"),
        ("u_li", "wh02", pw, "李复核", "warehouse", "仓检争议复核（非原经办）"),
        ("u_qian", "fin01", pw, "钱进", "finance", "财务：退款"),
        ("u_zhao", "dp01", pw, "赵发", "dispatch", "补发岗：真实发货"),
        ("u_zhou", "tech01", pw, "周技师", "technician", "技师：诊断确认、店内修、安装检查、远程核验、自助失败接管"),
        ("u_wu", "tech02", pw, "吴复核", "technician", "技师·异议处理人（不得是原经办技师）"),
        ("u_admin", "admin", pw, "管理员", "admin", "演练管理 / 重置"),
    ]
    c.executemany("INSERT INTO users(id,username,password_hash,name,role,note) VALUES(?,?,?,?,?,?)", users)

    skus = [
        ("P-EP-X1-BLK", "P-EP-X1", "SoundPro X1", "SoundPro X1 真无线耳机", "曜石黑 · 标准版", 39900, 6),
        ("P-EP-X1-WHT", "P-EP-X1", "SoundPro X1", "SoundPro X1 真无线耳机", "珍珠白 · 标准版", 39900, 4),
        ("P-KB-K87-BLU", "P-KB-K87", "K87", "键界 K87 机械键盘", "87键 · 青轴 · 蓝光", 25900, 8),
        ("P-KB-K87-RED", "P-KB-K87", "K87", "键界 K87 机械键盘", "87键 · 红轴 · 白光", 25900, 5),
        ("P-MC-M2-BLK", "P-MC-M2", "M2", "微动 M2 无线鼠标", "石墨黑 · 2.4G", 12900, 10),
    ]
    for sku, pid, model, title, spec, price, stock in skus:
        c.execute(
            "INSERT INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,stock_on_hand,stock_reserved,stock_quarantine,run_id)"
            " VALUES(?,?,?,?,?,?,?,0,0,'seed')",
            (sku, pid, model, title, spec, price, stock),
        )
        c.execute(
            "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,"
            "balance_on_hand,balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
            " VALUES(?,?,?,0,0,?,?,0,'OPENING_BALANCE','seed',?,'system','期初可售库存','seed')",
            (ts, sku, stock, stock, stock, "seed:" + sku),
        )

    # ---- 保内维修商品：无电、无工具即可换卡扣的小收纳盒；整件 1000g，卡扣每个 10g ----
    sb_skus = [
        # sku_key, 模块/商品, 标题, 规格, 单价, 在库, module_id, 批次, 单件重, 包装重
        ("P-SB-MINI", "P-SB-MINI", "SB-MINI", "巧纳小收纳盒", "标准款 · 雾蓝（整件，含4枚卡扣）", 6900, 6,
         None, None, 1000, 120),
        ("M-CLIP-A", "M-CLIP", "SB-MINI", "替换卡扣模块", "批次 B2026A · 原批次卡扣（10g/枚）", 400, 40,
         "M-CLIP", "B2026A", 10, 6),
        ("M-CLIP-B", "M-CLIP", "SB-MINI", "替换卡扣模块", "批次 B2026B · 新批次卡扣（10g/枚，已获兼容批准）", 400, 30,
         "M-CLIP", "B2026B", 10, 6),
        ("M-CLIP-X", "M-CLIP", "SB-MINI", "卡扣（错号样例）", "规格不符卡扣·未获兼容批准（10g/枚，演练拒绝替代用）", 400, 8,
         "M-CLIP", "B-NOPE", 10, 6),
    ]
    for sku, pid, model, title, spec, price, stock, mod_id, batch, weight, pack in sb_skus:
        c.execute(
            "INSERT INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,stock_on_hand,stock_reserved,"
            "stock_quarantine,is_repair_module,module_id,batch_no,weight_gram,packaging_gram,run_id)"
            " VALUES(?,?,?,?,?,?,?,0,0,?,?,?,?,?,'seed')",
            (sku, pid, model, title, spec, price, stock, 1 if mod_id else 0, mod_id, batch, weight, pack),
        )
        c.execute(
            "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,"
            "balance_on_hand,balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
            " VALUES(?,?,?,0,0,?,?,0,'OPENING_BALANCE','seed',?,'system','期初库存（含维修模块）','seed')",
            (ts, sku, stock, stock, stock, "seed:" + sku),
        )

    # ---- 维修模块目录：模块清单、诊断现象、检查步骤、自助安装指引（无电无工具边界）----
    import json as _json
    clip_module = (
        "M-CLIP", "替换卡扣模块", "CLIP", "SB-MINI", 0, 0, 0, 1, 10,
        _json.dumps([
            {"code": "CLIP_LOOSE", "desc": "卡扣松动，盒盖扣合后自行弹开"},
            {"code": "CLIP_BROKEN", "desc": "卡扣断裂/缺角，无法扣合"},
            {"code": "CLIP_MISSING", "desc": "卡扣缺失，盒体上未见该卡扣"},
        ], ensure_ascii=False),
        _json.dumps([
            {"code": "LOOK", "desc": "肉眼检查四个卡扣位是否有断裂、缺角或缺失", "required": 1},
            {"code": "PRESS", "desc": "轻按每个卡扣确认回弹（无需工具、无需通电）", "required": 1},
            {"code": "CLOSE", "desc": "合上盒盖验证能否正常扣合保持", "required": 1},
            {"code": "PHOTO", "desc": "对故障卡扣位拍照并在申请中用文字说明现象", "required": 1},
        ], ensure_ascii=False),
        _json.dumps([
            {"seq": 1, "text": "打开盒盖，找到故障卡扣位，确认新卡扣编号与原卡扣一致"},
            {"seq": 2, "text": "徒手将旧卡扣沿卡槽向外推出取下（无工具、无电）"},
            {"seq": 3, "text": "把获批替换卡扣沿卡槽推入到底，听到轻响即到位"},
            {"seq": 4, "text": "开合盒盖三次确认扣合牢固，回填安装检查并上传/说明照片"},
        ], ensure_ascii=False),
        "仅承接无电、无工具的机械卡扣更换；电器或安全敏感维修不在本平台范围",
    )
    c.execute(
        "INSERT INTO repair_modules(module_id,title,category,applies_model,needs_power,needs_tools,safety_sensitive,"
        "self_service_allowed,weight_gram,diagnosis_phenomena,check_steps,install_steps,note,status)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?, 'ACTIVE')", clip_module)

    # 同型号不同批次卡扣的获批兼容关系（M-CLIP-A ⇄ M-CLIP-B）；M-CLIP-X 未获批准
    now = now_iso()
    c.execute(
        "INSERT INTO module_compatibility(id,run_id,from_module_id,from_sku_key,to_module_id,to_sku_key,scope_note,approver_id,approved_at,status)"
        " VALUES('MC-SEED-AB','seed','M-CLIP','M-CLIP-A','M-CLIP','M-CLIP-B',"
        "'同型号 SB-MINI 卡扣跨批次 B2026A→B2026B，材质与尺寸经质检等效，批准替代','u_admin',?, 'APPROVED')", (now,))
    c.execute(
        "INSERT INTO module_compatibility(id,run_id,from_module_id,from_sku_key,to_module_id,to_sku_key,scope_note,approver_id,approved_at,status)"
        " VALUES('MC-SEED-BA','seed','M-CLIP','M-CLIP-B','M-CLIP','M-CLIP-A',"
        "'同型号跨批次反向替代同样获批','u_admin',?, 'APPROVED')", (now,))

    def order(oid, uid, payment_no, created, paid, delivered, proof, lines):
        total = sum(price * qty for _, _, price, qty, _ in lines)
        c.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,paid_at,delivered_at,delivery_proof,run_id)"
            " VALUES(?,?,?,?, 'DELIVERED',?,?,?,?,?,'seed')",
            (oid, uid, uid, payment_no, total, created, paid, delivered, proof),
        )
        c.execute(
            "INSERT INTO money_ledger(ts,direction,amount_fen,kind,ref_type,ref_id,payer_user_id,actor_id,note,idempotency_key,run_id)"
            " VALUES(?, 'IN', ?, 'PURCHASE','order',?,?,'system','订单实付（本地演练支付）',?,'seed')",
            (paid or created, total, oid, uid, "money:seed:" + oid),
        )
        for line_id, sku, price, qty, unit_prefix in lines:
            p = c.execute("SELECT title,model,spec_name FROM products WHERE sku_key=?", (sku,)).fetchone()
            c.execute(
                "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,qty,delivered_qty,run_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,'seed')",
                (line_id, oid, sku, p["title"], p["model"], p["spec_name"], price, qty, qty),
            )
            for i in range(1, qty + 1):
                uid_unit = f"U-{line_id}-{i}"
                c.execute(
                    "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,serial_no,run_id)"
                    " VALUES(?,?,?,?,?, 'DELIVERED',NULL,?, 'seed')",
                    (uid_unit, line_id, oid, sku, f"{unit_prefix}-{i:04d}", f"SN-{unit_prefix}-{i:04d}"),
                )

    order(
        "O-SEED-001", "u_lin", "PAY-SEED-001", iso_days_ago(14, 9), iso_days_ago(14, 9), iso_days_ago(12, 15), None,
        [("L-SEED-001", "P-EP-X1-BLK", 39900, 2, "EPX1BK")],
    )
    order(
        "O-SEED-002", "u_lin", "PAY-SEED-002", iso_days_ago(27, 9), iso_days_ago(27, 9), iso_days_ago(25, 11), None,
        [("L-SEED-002", "P-KB-K87-BLU", 25900, 1, "K87BLU")],
    )
    order(
        "O-SEED-003", "u_lin", "PAY-SEED-003", iso_days_ago(47, 9), iso_days_ago(47, 9), iso_days_ago(45, 10), None,
        [("L-SEED-003", "P-KB-K87-RED", 25900, 2, "K87RED")],
    )
    # 未知交付日期：delivered_at 为空，且尚无补证 —— 申请时必须补证
    order(
        "O-SEED-004", "u_lin", "PAY-SEED-004", iso_days_ago(20, 9), iso_days_ago(20, 9), None, None,
        [("L-SEED-004", "P-EP-X1-WHT", 39900, 1, "EPX1WHT")],
    )
    order(
        "O-SEED-005", "u_he", "PAY-SEED-005", iso_days_ago(8, 9), iso_days_ago(8, 9), iso_days_ago(5, 16), None,
        [("L-SEED-005", "P-MC-M2-BLK", 12900, 1, "M2BLK")],
    )
    # 保内维修入口商品：林晓的小收纳盒（无电、无工具换卡扣），已交付 6 天，在 30 日保障/保内范围
    order(
        "O-SEED-006", "u_lin", "PAY-SEED-006", iso_days_ago(8, 9), iso_days_ago(8, 9), iso_days_ago(6, 10), None,
        [("L-SEED-006", "P-SB-MINI", 6900, 1, "SBMINI")],
    )
    # 何雨的收纳盒：交付已久（超整件保内窗口的边界样例，但模块保障按各次修复确认起算）
    order(
        "O-SEED-007", "u_he", "PAY-SEED-007", iso_days_ago(40, 9), iso_days_ago(40, 9), iso_days_ago(38, 10), None,
        [("L-SEED-007", "P-SB-MINI", 6900, 1, "SBMINI2")],
    )


def row_to_dict(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
