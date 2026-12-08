"""保内维修 / 修复保障领域服务。

与退换货域（domain.py）共用同一库存三桶（on_hand/reserved/quarantine）、同一写事务协议
（BEGIN IMMEDIATE）与 append-only 事件/台账，但维修模块有独立的预留、用件、检查与保障账。

落实的关键约束（对应题目）：
- 只承接无电、无工具、非安全敏感的机械模块更换（本演练为收纳盒卡扣）；电器/安全敏感维修不处理。
- 客服核购买与本体编号；技师凭顾客提供的「结构化现象 + 图片说明」确认待修模块；
  确认不全只能退回补证（NEED_SUPPLEMENT），不得自动猜故障。
- 模块替代必须存在「已获批」兼容关系；未获批准的 SKU 一律拒绝替代。
- 两种交付协议共用一个主要维修组织、同一条状态路线，不另建第二套流程：
  RETURN_TO_SHOP（整件寄回，技师拆装检查）/ MODULE_SELF_SERVICE（寄获批模块，顾客按指引换）。
- 配件签收不等于完成：必须有实际安装检查动作且全部 PASS，由技师（店内）或远程核验（自助）确认。
- 自助失败必须能由技师接管，并可走「经批准的返店处理」。
- 完成时刻、累计运输重量、顾客工时全部由真实日历/用件/检查动作算出，不预填、不把未反馈者标修好。
- 保障：同一模块自「修复确认时刻」起 30 日内同症状可申请复核；起算不是寄出日、不重置整件原购买期限；
  同症状仅是候选，技师须核实际问题；其他模块故障另认范围。
- 装不上/错号/本体已损坏：先保护原尝试与原因，未核前不提前结束退款占用、不向顾客再扣款；
  店内检查与顾客体验相反时开异议，原技师不得自行改掉顾客反馈，必须他人处理。
"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from . import db, domain

# 平台唯一主要维修组织（一个主要维修组织，不做多组织切换路线）
PRIMARY_REPAIR_ORG = "REPAIR-ORG-CENTRAL-V1"
GUARANTEE_WINDOW_DAYS = 30

# 维修单状态（一条主路线，两种交付协议只是其中的分支，不是两套可切换路线）
REPAIR_TERMINAL = {"REPAIRED", "CANCELLED", "REJECTED", "CLOSED_OUT_OF_SCOPE"}

# 检查动作相位
CHECK_PHASES = ("DIAGNOSIS", "SHOP_INBOUND", "SHOP_REPAIR", "CUSTOMER_INSTALL", "REMOTE_VERIFY")


class RepairError(domain.BusinessError):
    """维修域业务错误，复用 BusinessError 的 HTTP 形状。"""


# ---------------------------------------------------------------- 基础辅助

def _event(conn, repair_id: str, action: str, ts: str, actor_id: str | None = "system",
           role: str | None = "system", detail: Any = None, run_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO repair_events(repair_id,ts,actor_id,role,action,detail,run_id) VALUES(?,?,?,?,?,?,?)",
        (repair_id, ts, actor_id, role, action,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None, run_id),
    )


def _get_repair(conn, repair_id: str) -> dict:
    r = conn.execute("SELECT * FROM repairs WHERE id=?", (repair_id,)).fetchone()
    if r is None:
        raise RepairError(404, "REPAIR_NOT_FOUND", f"维修单不存在: {repair_id}")
    return dict(r)


def _load_json(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def repair_detail(repair_id: str) -> dict[str, Any]:
    with db.txn() as conn:
        return repair_detail_conn(conn, repair_id)


def repair_detail_conn(conn, repair_id: str) -> dict[str, Any]:
    rep = _get_repair(conn, repair_id)
    rep["symptoms"] = _load_json(rep.pop("customer_symptoms", None), [])
    rep["events"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_events WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    for e in rep["events"]:
        e["detail"] = _load_json(e.get("detail"), {})
    rep["diagnoses"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_diagnoses WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    for d in rep["diagnoses"]:
        d["check_findings"] = _load_json(d.get("check_findings"), [])
    rep["reservations"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_reservations WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    rep["parts"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_parts WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    rep["calendar"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_calendar_entries WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    rep["checks"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_checks WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    rep["disputes"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_disputes WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    rep["guarantees"] = db.rows_to_dicts(conn.execute(
        "SELECT * FROM repair_guarantees WHERE repair_id=? ORDER BY id", (repair_id,)).fetchall())
    rep["claims"] = db.rows_to_dicts(conn.execute(
        "SELECT gc.* FROM repair_guarantee_claims gc JOIN repair_guarantees g ON g.id=gc.guarantee_id "
        "WHERE g.repair_id=? ORDER BY gc.id", (repair_id,)).fetchall())
    order = conn.execute("SELECT * FROM orders WHERE id=?", (rep["order_id"],)).fetchone()
    rep["order"] = dict(order) if order else None
    unit = conn.execute("SELECT * FROM order_units WHERE id=?", (rep["unit_id"],)).fetchone()
    rep["unit"] = dict(unit) if unit else None
    cust = conn.execute("SELECT id,username,name,role FROM users WHERE id=?", (rep["customer_id"],)).fetchone()
    rep["customer"] = dict(cust) if cust else {"id": rep["customer_id"], "name": rep["customer_id"]}
    # 汇总：完成时刻、累计运输重量、包装重量、顾客工时（全部由真实记录算出）
    rep["totals"] = _compute_totals(conn, repair_id)
    return rep


def _compute_totals(conn, repair_id: str) -> dict[str, Any]:
    cal = conn.execute("SELECT * FROM repair_calendar_entries WHERE repair_id=?", (repair_id,)).fetchall()
    transit_gram = sum(r["weight_gram"] for r in cal)
    packaging_gram = sum(r["packaging_gram"] for r in cal)
    customer_hours = sum(r["customer_labor_hours"] for r in cal)
    legs = sorted([r for r in cal if r["end_ts"]], key=lambda r: r["end_ts"])
    last_end = legs[-1]["end_ts"] if legs else None
    checks = conn.execute("SELECT result FROM repair_checks WHERE repair_id=?", (repair_id,)).fetchall()
    all_pass = bool(checks) and all(r["result"] == "PASS" for r in checks)
    return {
        "transit_weight_gram": transit_gram,
        "packaging_gram": packaging_gram,
        "customer_labor_hours": customer_hours,
        "last_calendar_end": last_end,
        "checks_total": len(checks),
        "checks_all_pass": all_pass,
    }


# ---------------------------------------------------------------- 模块目录与兼容关系

def list_modules() -> list[dict[str, Any]]:
    with db.txn() as conn:
        rows = db.rows_to_dicts(conn.execute("SELECT * FROM repair_modules ORDER BY module_id").fetchall())
        for m in rows:
            for k in ("diagnosis_phenomena", "check_steps", "install_steps"):
                m[k] = _load_json(m.get(k), [])
        return rows


def get_module(conn, module_id: str) -> dict:
    r = conn.execute("SELECT * FROM repair_modules WHERE module_id=? AND status='ACTIVE'", (module_id,)).fetchone()
    if r is None:
        raise RepairError(404, "MODULE_NOT_FOUND", f"维修模块目录不存在或已停用: {module_id}")
    m = dict(r)
    m["diagnosis_phenomena"] = _load_json(m.get("diagnosis_phenomena"), [])
    m["check_steps"] = _load_json(m.get("check_steps"), [])
    m["install_steps"] = _load_json(m.get("install_steps"), [])
    return m


def assert_module_in_scope(module: dict) -> None:
    """平台边界：不处理电器或安全敏感维修；自助还须无电、无工具且允许自助。"""
    if module["needs_power"]:
        raise RepairError(422, "OUT_OF_SCOPE_POWER", "该模块需通电/属电器类，本平台不承接电器维修")
    if module["safety_sensitive"]:
        raise RepairError(422, "OUT_OF_SCOPE_SAFETY", "该模块属安全敏感维修，本平台不承接")


def find_compatibility(conn, from_sku_key: str, to_sku_key: str) -> dict | None:
    r = conn.execute(
        "SELECT * FROM module_compatibility WHERE from_sku_key=? AND to_sku_key=? AND status='APPROVED' LIMIT 1",
        (from_sku_key, to_sku_key)).fetchone()
    return dict(r) if r else None


def list_compatibility() -> list[dict[str, Any]]:
    with db.txn() as conn:
        return db.rows_to_dicts(conn.execute(
            "SELECT * FROM module_compatibility ORDER BY approved_at DESC").fetchall())


def approve_compatibility(from_sku_key: str, to_sku_key: str, approver_id: str,
                          scope_note: str | None, ts: str | None = None, run_id: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    with db.txn() as conn:
        for sku in (from_sku_key, to_sku_key):
            p = conn.execute("SELECT * FROM products WHERE sku_key=?", (sku,)).fetchone()
            if p is None or not p["is_repair_module"]:
                raise RepairError(404, "SKU_NOT_MODULE", f"目标不是维修模块 SKU: {sku}")
        if find_compatibility(conn, from_sku_key, to_sku_key):
            raise RepairError(409, "COMPAT_EXISTS", "该兼容替代关系已获批，勿重复登记")
        cid = domain.new_id("MC")
        conn.execute(
            "INSERT INTO module_compatibility(id,run_id,from_module_id,from_sku_key,to_module_id,to_sku_key,"
            "scope_note,approver_id,approved_at,status) VALUES(?,?,?,?,?,?,?,?,?,'APPROVED')",
            (cid, run_id, conn.execute("SELECT module_id FROM products WHERE sku_key=?", (from_sku_key,)).fetchone()["module_id"],
             from_sku_key,
             conn.execute("SELECT module_id FROM products WHERE sku_key=?", (to_sku_key,)).fetchone()["module_id"],
             to_sku_key, scope_note, approver_id, ts))
        return dict(conn.execute("SELECT * FROM module_compatibility WHERE id=?", (cid,)).fetchone())


def resolve_module_sku(conn, module_id: str, wanted_sku: str | None) -> tuple[str, dict | None]:
    """返回最终可出库的模块批次 SKU；跨批次替代必须命中获批兼容关系，否则拒绝（不自动猜）。"""
    product = conn.execute(
        "SELECT * FROM products WHERE module_id=? AND is_repair_module=1 ORDER BY "
        "CASE WHEN batch_no='B2026A' THEN 0 ELSE 1 END", (module_id,)).fetchone()
    if product is None:
        raise RepairError(404, "MODULE_SKU_NOT_FOUND", f"模块 {module_id} 没有可用批次 SKU")
    default_sku = product["sku_key"]
    if not wanted_sku or wanted_sku == default_sku:
        return default_sku, None
    compat = find_compatibility(conn, default_sku, wanted_sku)
    if compat is None:
        raise RepairError(409, "COMPAT_NOT_APPROVED",
                          f"模块替代未获批准：{default_sku} → {wanted_sku} 不存在已获批兼容关系，禁止替代",
                          {"from_sku_key": default_sku, "wanted_sku_key": wanted_sku})
    return wanted_sku, compat


# ---------------------------------------------------------------- 顾客提交维修申请

REQUIRED_SYMPTOM_FIELDS = ("phenomenon_code", "description")


def apply_repair(customer_id: str, order_id: str, unit_id: str, product_serial: str,
                 symptoms: list[dict[str, Any]], image_note: str | None,
                 title: str | None = None, *, ts: str | None = None, run_id: str | None = None,
                 repair_id: str | None = None, rma_id: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    if not symptoms:
        raise RepairError(400, "NO_SYMPTOM", "必须提供结构化故障现象（不能只说坏了）")
    for i, sym in enumerate(symptoms):
        for f in REQUIRED_SYMPTOM_FIELDS:
            if not str(sym.get(f, "")).strip():
                raise RepairError(400, "SYMPTOM_INCOMPLETE", f"第 {i + 1} 条现象缺少字段 {f}")
    if not (image_note and image_note.strip()):
        raise RepairError(400, "IMAGE_NOTE_REQUIRED", "必须提供图片说明（无真实文件时用文字描述故障位照片所见）")
    with db.txn() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if order is None:
            raise RepairError(404, "ORDER_NOT_FOUND", f"订单不存在: {order_id}")
        if order["customer_id"] != customer_id:
            raise RepairError(403, "NOT_OWNER", "只能为本人订单的商品申请维修")
        unit = conn.execute("SELECT * FROM order_units WHERE id=?", (unit_id,)).fetchone()
        if unit is None or unit["order_id"] != order_id:
            raise RepairError(404, "UNIT_NOT_FOUND", "具体件不存在或不属于该订单")
        if not product_serial or product_serial.strip() != (unit["serial_no"] or "").strip():
            raise RepairError(400, "SERIAL_MISMATCH",
                              "本体编号与订单具体件登记不一致，客服无法核购买；请核对机身上的本体编号",
                              {"given": product_serial, "expected": unit["serial_no"]})
        open_rep = conn.execute(
            "SELECT id FROM repairs WHERE unit_id=? AND status NOT IN ('REPAIRED','CANCELLED','REJECTED','CLOSED_OUT_OF_SCOPE')",
            (unit_id,)).fetchone()
        if open_rep:
            raise RepairError(409, "UNIT_IN_REPAIR", f"该本体已有未结束维修单 {open_rep['id']}，不能重复开单",
                              {"repair_id": open_rep["id"]})
        rid = repair_id or domain.new_id("RP")
        conn.execute(
            "INSERT INTO repairs(id,run_id,customer_id,order_id,unit_id,product_serial,sku_key,rma_id,repair_org,"
            "warranty_scope,title,status,customer_symptoms,image_note,proof_complete,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, run_id, customer_id, order_id, unit_id, product_serial, unit["sku_key"], rma_id,
             PRIMARY_REPAIR_ORG, "IN_WARRANTY", title or "保内维修申请", "DIAGNOSIS_PENDING",
             json.dumps(symptoms, ensure_ascii=False), image_note, 0, ts, ts))
        _event(conn, rid, "REPAIR_APPLY", ts, customer_id, "customer",
               {"order_id": order_id, "unit_id": unit_id, "serial": product_serial,
                "symptoms": symptoms, "image_note": image_note}, run_id)
    return repair_detail(rid)


# ---------------------------------------------------------------- 客服核购买 / 本体编号

def cs_check_repair(repair_id: str, decision: str, actor_id: str, note: str | None = None,
                    ts: str | None = None) -> dict[str, Any]:
    if decision not in ("PASS", "REJECT"):
        raise RepairError(400, "BAD_DECISION", "decision 必须为 PASS/REJECT")
    ts = ts or db.now_iso()
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "DIAGNOSIS_PENDING":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，客服不能再核购买")
        order = rep and conn.execute("SELECT * FROM orders WHERE id=?", (rep["order_id"],)).fetchone()
        unit = conn.execute("SELECT * FROM order_units WHERE id=?", (rep["unit_id"],)).fetchone()
        if decision == "REJECT":
            conn.execute(
                "UPDATE repairs SET status='REJECTED', cs_actor_id=?, cs_checked_at=?, cs_note=?, closed_at=?, updated_at=? WHERE id=?",
                (actor_id, ts, note, ts, ts, repair_id))
            _event(conn, repair_id, "CS_REPAIR_REJECT", ts, actor_id, "cs", {"note": note}, rep["run_id"])
            return repair_detail_conn(conn, repair_id)
        # 核购买：订单归属 + 本体编号一致（申请时已强校验，这里二次核验并留痕）
        if order["customer_id"] != rep["customer_id"] or (unit["serial_no"] or "") != rep["product_serial"]:
            raise RepairError(409, "CS_VERIFY_FAILED", "客服核验失败：购买关系或本体编号不一致")
        conn.execute(
            "UPDATE repairs SET status='AWAIT_TECH_DIAGNOSIS', cs_actor_id=?, cs_checked_at=?, cs_note=?, updated_at=? WHERE id=?",
            (actor_id, ts, note, ts, repair_id))
        _event(conn, repair_id, "CS_REPAIR_PASS", ts, actor_id, "cs",
               {"note": note, "verified": {"order_id": rep["order_id"], "serial": rep["product_serial"]}}, rep["run_id"])
        return repair_detail_conn(conn, repair_id)


# ---------------------------------------------------------------- 技师诊断（不全须补证，不猜故障）

def technician_diagnose(repair_id: str, technician_id: str, diagnoses: list[dict[str, Any]],
                        ts: str | None = None) -> dict[str, Any]:
    """diagnoses: [{module_id, phenomenon_code, phenomenon_desc, image_note, check_findings:[{step_code,result,note}],
                    wanted_sku?}]。任一现象/图片/检查不完整 → 该诊断 NEED_SUPPLEMENT 并退回补证。"""
    ts = ts or db.now_iso()
    if not diagnoses:
        raise RepairError(400, "NO_DIAGNOSIS", "技师必须至少确认一个待修模块")
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "AWAIT_TECH_DIAGNOSIS":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，不能做诊断确认")
        customer_symptoms = _load_json(rep["customer_symptoms"], [])
        customer_codes = {s.get("phenomenon_code") for s in customer_symptoms}
        all_complete = True
        confirmed_any = False
        for d in diagnoses:
            module = get_module(conn, d["module_id"])
            assert_module_in_scope(module)
            valid_codes = {p["code"] for p in module["diagnosis_phenomena"]}
            findings = d.get("check_findings") or []
            required_steps = {st["code"] for st in module["check_steps"] if st.get("required")}
            done_required = {f.get("step_code") for f in findings if f.get("result") == "PASS"}
            # 完整性：现象码合法且来自顾客结构化现象、有图片说明、必填检查步骤全做
            complete = (
                d.get("phenomenon_code") in valid_codes
                and d.get("phenomenon_code") in customer_codes
                and bool(str(d.get("phenomenon_desc", "")).strip())
                and bool(str(d.get("image_note", "")).strip())
                and required_steps.issubset(done_required)
            )
            status = "CONFIRMED" if complete else "NEED_SUPPLEMENT"
            if not complete:
                all_complete = False
            # 仅在完整时解析兼容替代（不完整不预占、不猜 SKU）
            compat_id = None
            expected_sku = None
            if complete:
                expected_sku, compat = resolve_module_sku(conn, d["module_id"], d.get("wanted_sku"))
                compat_id = compat["id"] if compat else None
                confirmed_any = True
            did = domain.new_id("DG")
            conn.execute(
                "INSERT INTO repair_diagnoses(id,run_id,repair_id,module_id,expected_sku_key,phenomenon_code,"
                "phenomenon_desc,image_note,check_findings,compatibility_id,status,technician_id,created_at,confirmed_at,supplement_reason)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (did, rep["run_id"], repair_id, d["module_id"], expected_sku, d.get("phenomenon_code"),
                 d.get("phenomenon_desc"), d.get("image_note"),
                 json.dumps(findings, ensure_ascii=False), compat_id, status, technician_id, ts,
                 ts if complete else None,
                 None if complete else "结构化现象/图片说明/必填检查不完整，须顾客补证，技师不得自动猜故障"))
            _event(conn, repair_id, "TECH_DIAGNOSE", ts, technician_id, "technician",
                   {"diagnosis_id": did, "module": d["module_id"], "phenomenon": d.get("phenomenon_code"),
                    "status": status, "expected_sku": expected_sku}, rep["run_id"])
        if not all_complete or not confirmed_any:
            conn.execute(
                "UPDATE repairs SET status='NEED_SUPPLEMENT', technician_id=?, diagnosis_note=?, proof_complete=0, updated_at=? WHERE id=?",
                (technician_id, "存在待补证诊断项", ts, repair_id))
            _event(conn, repair_id, "DIAGNOSIS_NEED_SUPPLEMENT", ts, technician_id, "technician",
                   {"note": "确认不全，退回顾客补证，不自动猜故障、不预留模块"}, rep["run_id"])
            return repair_detail_conn(conn, repair_id)
        conn.execute(
            "UPDATE repairs SET status='DIAGNOSED_READY', technician_id=?, diagnosed_at=?, diagnosis_note=?, proof_complete=1, updated_at=? WHERE id=?",
            (technician_id, ts, "待修模块与现象已结构化确认", ts, repair_id))
        _event(conn, repair_id, "DIAGNOSIS_CONFIRMED", ts, technician_id, "technician",
               {"modules": [d["module_id"] for d in diagnoses]}, rep["run_id"])
        return repair_detail_conn(conn, repair_id)


def customer_supplement(repair_id: str, customer_id: str, symptoms: list[dict[str, Any]],
                        image_note: str, ts: str | None = None) -> dict[str, Any]:
    ts = ts or db.now_iso()
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["customer_id"] != customer_id:
            raise RepairError(403, "NOT_OWNER", "只能为本人维修单补证")
        if rep["status"] != "NEED_SUPPLEMENT":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，无需补证")
        if not symptoms or not image_note or not all(str(s.get("description", "")).strip() for s in symptoms):
            raise RepairError(400, "SUPPLEMENT_INCOMPLETE", "补证仍需完整结构化现象与图片说明")
        merged = _load_json(rep["customer_symptoms"], [])
        existing = {s.get("phenomenon_code") for s in merged}
        for s in symptoms:
            if s.get("phenomenon_code") not in existing:
                merged.append(s)
        conn.execute(
            "UPDATE repairs SET customer_symptoms=?, image_note=?, status='AWAIT_TECH_DIAGNOSIS', updated_at=? WHERE id=?",
            (json.dumps(merged, ensure_ascii=False), image_note, ts, repair_id))
        _event(conn, repair_id, "CUSTOMER_SUPPLEMENT", ts, customer_id, "customer",
               {"symptoms": symptoms, "image_note": image_note}, rep["run_id"])
        return repair_detail_conn(conn, repair_id)


# ---------------------------------------------------------------- 协议选择（同一组织、一条路线的两个分支）

def choose_protocol(repair_id: str, protocol: str, actor_id: str, capability_confirmed: bool,
                    capability_note: str | None = None, ts: str | None = None) -> dict[str, Any]:
    if protocol not in ("RETURN_TO_SHOP", "MODULE_SELF_SERVICE"):
        raise RepairError(400, "BAD_PROTOCOL", "协议必须为 RETURN_TO_SHOP / MODULE_SELF_SERVICE")
    ts = ts or db.now_iso()
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "DIAGNOSED_READY":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，须诊断确认后才能定交付协议")
        # 自助协议边界：模块必须允许自助、无电、无工具；顾客必须明确愿意且有能力
        if protocol == "MODULE_SELF_SERVICE":
            for d in conn.execute("SELECT * FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'",
                                  (repair_id,)).fetchall():
                module = get_module(conn, d["module_id"])
                if not module["self_service_allowed"] or module["needs_power"] or module["needs_tools"]:
                    raise RepairError(422, "SELF_SERVICE_NOT_ALLOWED",
                                      f"模块 {d['module_id']} 不满足无电/无工具/可自助条件，只能整件寄回")
            if not capability_confirmed:
                raise RepairError(400, "CAPABILITY_REQUIRED",
                                  "寄模块自助须由明确愿意且有能力的顾客确认；未确认不能选自助协议")
        conn.execute(
            "UPDATE repairs SET delivery_protocol=?, protocol_decided_at=?, protocol_decided_by=?, "
            "capability_confirmed=?, capability_note=?, status=?, updated_at=? WHERE id=?",
            (protocol, ts, actor_id, 1 if capability_confirmed else 0, capability_note,
             "AWAIT_RETURN" if protocol == "RETURN_TO_SHOP" else "MODULE_RESERVING", ts, repair_id))
        _event(conn, repair_id, "PROTOCOL_CHOSEN", ts, actor_id,
               "customer" if rep["customer_id"] == actor_id else "cs",
               {"protocol": protocol, "capability_confirmed": capability_confirmed,
                "org": PRIMARY_REPAIR_ORG, "note": "同一主要维修组织下的两种交付方式，不另建路线"}, rep["run_id"])
        if protocol == "MODULE_SELF_SERVICE":
            _reserve_repair_modules(conn, rep, ts)
        return repair_detail_conn(conn, repair_id)


def _reserve_repair_modules(conn, rep: dict, ts: str) -> None:
    """对每个已确认诊断预留模块批次；可售不足 → WAITING + 等待队列（承诺未形成）。"""
    for d in conn.execute("SELECT * FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'",
                          (rep["id"],)).fetchall():
        sku = d["expected_sku_key"]
        rsv_id = domain.new_id("RR")
        conn.execute(
            "INSERT INTO repair_reservations(id,run_id,repair_id,diagnosis_id,module_id,sku_key,qty,status,created_at)"
            " VALUES(?,?,?,?,?,?,1,'WAITING',?)",
            (rsv_id, rep["run_id"], rep["id"], d["id"], d["module_id"], sku, ts))  # 6? + 1 + WAITING + ? = 9
        p = conn.execute("SELECT stock_on_hand, stock_reserved FROM products WHERE sku_key=?", (sku,)).fetchone()
        if p["stock_on_hand"] - p["stock_reserved"] >= 1:
            domain.stock_move(conn, sku, d_reserved=1, reason="REPAIR_RESERVE", ref_type="repair_reservation",
                              ref_id=rsv_id, actor_id=rep["technician_id"] or "system",
                              note="维修模块预留（承诺形成）；预留≠出库", ts=ts, run_id=rep["run_id"])
            conn.execute("UPDATE repair_reservations SET status='ACTIVE', activated_at=? WHERE id=?", (ts, rsv_id))
            _event(conn, rep["id"], "REPAIR_RESERVE_ACTIVE", ts, "system", "system",
                   {"reservation_id": rsv_id, "sku": sku, "module": d["module_id"]}, rep["run_id"])
        else:
            wid = domain.new_id("WL")
            conn.execute(
                "INSERT INTO waitlist(id,run_id,sku_key,kind,ref_id,rma_id,qty,status,created_at)"
                " VALUES(?,?, 'REPAIR',?, ?,1,'WAITING',?)",
                (wid, rep["run_id"], rsv_id, rep["id"], ts))
            _event(conn, rep["id"], "REPAIR_RESERVE_WAITING", ts, "system", "system",
                   {"reservation_id": rsv_id, "sku": sku, "meaning": "模块库存承诺尚未形成，进入等待队列"}, rep["run_id"])
    waiting = conn.execute(
        "SELECT COUNT(*) n FROM repair_reservations WHERE repair_id=? AND status='WAITING'", (rep["id"],)).fetchone()["n"]
    new_status = "AWAIT_MODULE_SHIP" if waiting == 0 else "WAIT_MODULE_STOCK"
    conn.execute("UPDATE repairs SET status=?, updated_at=? WHERE id=?", (new_status, ts, rep["id"]))


# 补货后为维修等待队列分配（由 domain.allocate_waitlist 之外的维修专属分配）
def allocate_repair_waitlist(conn, sku_key: str, ts: str, run_id: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    entries = conn.execute(
        "SELECT * FROM waitlist WHERE sku_key=? AND status='WAITING' AND kind='REPAIR' ORDER BY created_at ASC, id ASC",
        (sku_key,)).fetchall()
    for w in entries:
        p = conn.execute("SELECT stock_on_hand, stock_reserved FROM products WHERE sku_key=?", (sku_key,)).fetchone()
        if p["stock_on_hand"] - p["stock_reserved"] < 1:
            continue
        rsv = conn.execute("SELECT * FROM repair_reservations WHERE id=?", (w["ref_id"],)).fetchone()
        if rsv is None or rsv["status"] != "WAITING":
            conn.execute("UPDATE waitlist SET status='CANCELLED' WHERE id=?", (w["id"],))
            continue
        domain.stock_move(conn, sku_key, d_reserved=1, reason="REPAIR_RESERVE", ref_type="repair_reservation",
                          ref_id=rsv["id"], note="补货后按维修等待队列形成模块预留", ts=ts, run_id=run_id)
        conn.execute("UPDATE repair_reservations SET status='ACTIVE', activated_at=? WHERE id=?", (ts, rsv["id"]))
        conn.execute("UPDATE waitlist SET status='ALLOCATED', allocated_at=? WHERE id=?", (ts, w["id"]))
        rep = _get_repair(conn, rsv["repair_id"])
        still_waiting = conn.execute(
            "SELECT COUNT(*) n FROM repair_reservations WHERE repair_id=? AND status='WAITING'", (rep["id"],)).fetchone()["n"]
        if still_waiting == 0 and rep["status"] == "WAIT_MODULE_STOCK":
            conn.execute("UPDATE repairs SET status='AWAIT_MODULE_SHIP', updated_at=? WHERE id=?", (ts, rep["id"]))
        _event(conn, rep["id"], "REPAIR_RESERVE_ALLOCATED", ts, "system", "system",
               {"reservation_id": rsv["id"], "sku": sku_key}, run_id)
        out.append({"waitlist_id": w["id"], "repair_id": rep["id"], "reservation_id": rsv["id"]})
    return out


# ---------------------------------------------------------------- 日历与运单（真实时长/重量）

def _add_calendar(conn, rep: dict, leg: str, label: str, start_ts: str, end_ts: str,
                  weight_gram: int, packaging_gram: int, customer_hours: float, actor_id: str,
                  note: str | None, run_id: str | None) -> str:
    cid = domain.new_id("CL")
    duration = (domain.parse_ts(end_ts) - domain.parse_ts(start_ts)).total_seconds() / 86400.0
    conn.execute(
        "INSERT INTO repair_calendar_entries(id,run_id,repair_id,leg,label,start_ts,end_ts,duration_days,"
        "weight_gram,packaging_gram,customer_labor_hours,actor_id,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, run_id, rep["id"], leg, label, start_ts, end_ts, round(duration, 4),
         weight_gram, packaging_gram, customer_hours, actor_id, note))
    return cid


def _add_shipment(conn, rep: dict, kind: str, tracking_no: str, status: str, ts: str,
                  weight_gram: int, packaging_gram: int, transit_days: int, actor_id: str,
                  note: str, handed_at: str | None = None) -> dict:
    sid = domain.new_id("SHP")
    conn.execute(
        "INSERT INTO shipments(id,run_id,kind,rma_id,order_id,carrier,tracking_no,status,item_ids,qty,"
        "created_at,handed_at,arrived_at,delivered_at,actor_id,note,repair_id,weight_gram,packaging_gram,transit_days)"
        " VALUES(?,?,?,NULL,NULL,?,?,?, '[]',1,?,?,NULL,NULL,?,?,?,?,?,?)",
        (sid, rep["run_id"], kind, "本地演练承运（无真实快递）", tracking_no, status, ts,
         handed_at or ts, actor_id, note, rep["id"], weight_gram, packaging_gram, transit_days))
    return dict(conn.execute("SELECT * FROM shipments WHERE id=?", (sid,)).fetchone())


# ---- 路径 A：整件寄回（顾客少动手，运大件、等往返）----

def register_shop_return(repair_id: str, customer_id: str, handed_ts: str, arrive_ts: str,
                         tracking_no: str | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["customer_id"] != customer_id:
            raise RepairError(403, "NOT_OWNER", "只能为本人维修单登记寄回")
        if rep["delivery_protocol"] != "RETURN_TO_SHOP" or rep["status"] != "AWAIT_RETURN":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，不能登记整件寄回")
        product = conn.execute("SELECT weight_gram, packaging_gram FROM products WHERE sku_key=?",
                               (rep["sku_key"],)).fetchone()
        weight, pack = product["weight_gram"] or 1000, product["packaging_gram"] or 0
        transit = round((domain.parse_ts(arrive_ts) - domain.parse_ts(handed_ts)).total_seconds() / 86400.0)
        tracking = tracking_no or ("RT-RP-" + domain.new_id("RT")[-8:])
        shp = _add_shipment(conn, rep, "REPAIR_RETURN", tracking, "ARRIVED", handed_ts, weight, pack,
                            int(transit), customer_id, "顾客整件寄回（去程，运输本体按整件重量）", handed_at=handed_ts)
        conn.execute("UPDATE shipments SET arrived_at=? WHERE id=?", (arrive_ts, shp["id"]))
        _add_calendar(conn, rep, "CUSTOMER_TO_SHOP", "顾客→店·整件去程", handed_ts, arrive_ts,
                      weight, pack, 0.0, customer_id, "整件往返去程", rep["run_id"])
        # 到场检查动作（店内收件核验）
        _add_check(conn, rep, "SHOP_INBOUND", "INBOUND_SERIAL", "核对到店本体编号与申请一致", "PASS",
                   rep["technician_id"] or "u_zhou", "technician", arrive_ts,
                   f"到店本体 {rep['product_serial']} 与申请一致")
        conn.execute("UPDATE repairs SET status='SHOP_REPAIRING', updated_at=? WHERE id=?", (arrive_ts, rep["id"]))
        _event(conn, rep["id"], "REPAIR_RETURN_ARRIVED", arrive_ts, customer_id, "customer",
               {"shipment_id": shp["id"], "weight_gram": weight, "transit_days": transit}, rep["run_id"])
        return repair_detail_conn(conn, rep["id"])


def shop_repair_and_ship_back(repair_id: str, technician_id: str, repair_start_ts: str,
                              repair_end_ts: str, ship_handoff_ts: str, delivered_ts: str) -> dict[str, Any]:
    """技师店内拆装、实际用件、检查 PASS，再整件寄回；完成时刻以顾客收件后的检查/确认为准在 confirm 里闭合。"""
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "SHOP_REPAIRING":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，不能店内修")
        if technician_id == rep["customer_id"]:
            raise RepairError(403, "BAD_ACTOR", "店内修必须由技师执行")
        # 实际用件：从模块库存真实出库（没有预留也要现场留痕，正常路径预留已在诊断后建立）
        for d in conn.execute("SELECT * FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'",
                              (repair_id,)).fetchall():
            _consume_module(conn, rep, d, technician_id, "SHOP_TECHNICIAN", repair_end_ts, "店内技师拆装更换")
            _add_check(conn, rep, "SHOP_REPAIR", "REPAIR_FUNCTION",
                       "店内更换后功能/扣合检查", "PASS", technician_id, "technician", repair_end_ts,
                       "更换后开合测试合格")
        _add_calendar(conn, rep, "SHOP_REPAIR", "店内维修（技师拆装检查）", repair_start_ts, repair_end_ts,
                      0, 0, 0.0, technician_id, "店内作业 1 日", rep["run_id"])
        product = conn.execute("SELECT weight_gram, packaging_gram FROM products WHERE sku_key=?",
                               (rep["sku_key"],)).fetchone()
        weight, pack = product["weight_gram"] or 1000, product["packaging_gram"] or 0
        transit = round((domain.parse_ts(delivered_ts) - domain.parse_ts(ship_handoff_ts)).total_seconds() / 86400.0)
        tracking = "SF-RP-" + domain.new_id("SF")[-8:]
        shp = _add_shipment(conn, rep, "REPAIR_DELIVERY", tracking, "DELIVERED", ship_handoff_ts, weight, pack,
                            int(transit), technician_id, "修好整件寄回（回程，运输本体按整件重量）",
                            handed_at=ship_handoff_ts)
        conn.execute("UPDATE shipments SET delivered_at=? WHERE id=?", (delivered_ts, shp["id"]))
        _add_calendar(conn, rep, "SHOP_TO_CUSTOMER", "店→顾客·整件回程", ship_handoff_ts, delivered_ts,
                      weight, pack, 0.0, technician_id, "整件往返回程", rep["run_id"])
        conn.execute("UPDATE repairs SET status='SHOP_REPAIR_DONE', updated_at=? WHERE id=?", (delivered_ts, rep["id"]))
        _event(conn, rep["id"], "SHOP_REPAIR_SHIPPED_BACK", delivered_ts, technician_id, "technician",
               {"shipment_id": shp["id"], "weight_gram": weight}, rep["run_id"])
        return repair_detail_conn(conn, rep["id"])


def confirm_shop_repair(repair_id: str, technician_id: str, ts: str, note: str | None = None) -> dict[str, Any]:
    """店内路径的修复确认：收件 + 店内检查全部 PASS 后，由技师确认完成（保障从此刻起算）。"""
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "SHOP_REPAIR_DONE":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，尚不能确认修复")
        _fail_if_checks_incomplete(conn, rep)
        return _complete_repair(conn, rep, technician_id, "technician", ts, note or "整件寄回修复确认")


# ---- 路径 B：寄获批模块，顾客按指引自助更换 ----

def ship_module_to_customer(repair_id: str, actor_id: str, handoff_ts: str, delivered_ts: str,
                            tracking_no: str | None = None) -> dict[str, Any]:
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["delivery_protocol"] != "MODULE_SELF_SERVICE":
            raise RepairError(409, "BAD_PROTOCOL", "该维修单不是寄模块自助协议")
        if rep["status"] != "AWAIT_MODULE_SHIP":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，模块未就绪不能寄出")
        rsvs = conn.execute("SELECT * FROM repair_reservations WHERE repair_id=? AND status='ACTIVE'",
                            (repair_id,)).fetchall()
        if not rsvs:
            raise RepairError(409, "NO_ACTIVE_MODULE_RESERVATION", "没有可出库的有效模块预留")
        total_weight = total_pack = 0
        for rsv in rsvs:
            p = conn.execute("SELECT * FROM products WHERE sku_key=?", (rsv["sku_key"],)).fetchone()
            domain.stock_move(conn, rsv["sku_key"], d_on_hand=-1, d_reserved=-1, reason="REPAIR_MODULE_OUT",
                              ref_type="shipment", ref_id=rsv["id"], actor_id=actor_id,
                              note="维修模块真实出库：扣在库与预留，预留转消耗", ts=handoff_ts, run_id=rep["run_id"])
            conn.execute("UPDATE repair_reservations SET status='CONSUMED', consumed_at=? WHERE id=?",
                         (handoff_ts, rsv["id"]))
            total_weight += p["weight_gram"] or 10
            total_pack += p["packaging_gram"] or 0
        transit = round((domain.parse_ts(delivered_ts) - domain.parse_ts(handoff_ts)).total_seconds() / 86400.0)
        tracking = tracking_no or ("PK-RP-" + domain.new_id("PK")[-8:])
        shp = _add_shipment(conn, rep, "MODULE_PACK", tracking, "DELIVERED", handoff_ts, total_weight, total_pack,
                            int(transit), actor_id, "获批模块寄出（仅模块重量，包装另记）", handed_at=handoff_ts)
        conn.execute("UPDATE shipments SET delivered_at=? WHERE id=?", (delivered_ts, shp["id"]))
        _add_calendar(conn, rep, "MODULE_OUTBOUND", "店→顾客·模块寄出", handoff_ts, delivered_ts,
                      total_weight, total_pack, 0.0, actor_id, "模块单程，不含整件", rep["run_id"])
        conn.execute("UPDATE repairs SET status='MODULE_DELIVERED_PENDING_INSTALL', updated_at=? WHERE id=?",
                     (delivered_ts, rep["id"]))
        _event(conn, rep["id"], "MODULE_SHIPPED", delivered_ts, actor_id, "dispatch",
               {"shipment_id": shp["id"], "module_weight_gram": total_weight,
                "note": "模块签收不等于完成，须顾客实际安装并通过检查/远程核验"}, rep["run_id"])
        return repair_detail_conn(conn, rep["id"])


def submit_self_install_checks(repair_id: str, customer_id: str, install_start_ts: str,
                               install_end_ts: str, checks: list[dict[str, Any]]) -> dict[str, Any]:
    """顾客回填实际安装检查动作；顾客的半日操作如实记工时，不写成服务零成本。配件签收不在此冒充完成。"""
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["customer_id"] != customer_id:
            raise RepairError(403, "NOT_OWNER", "只能由本人回填安装检查")
        if rep["status"] != "MODULE_DELIVERED_PENDING_INSTALL":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，尚不能回填安装检查")
        module_rows = conn.execute(
            "SELECT DISTINCT module_id FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'",
            (repair_id,)).fetchall()
        required_codes: set[str] = set()
        for mr in module_rows:
            module = get_module(conn, mr["module_id"])
            required_codes |= {st["code"] for st in module["check_steps"] if st.get("required")}
        given = {c["step_code"]: c for c in checks}
        missing = required_codes - set(given)
        if missing:
            raise RepairError(400, "INSTALL_CHECK_INCOMPLETE", f"安装检查不完整，缺少步骤: {sorted(missing)}")
        for code in required_codes:
            c = given[code]
            if c.get("result") not in ("PASS", "FAIL"):
                raise RepairError(400, "BAD_CHECK_RESULT", f"检查 {code} 结果必须为 PASS/FAIL")
            _add_check(conn, rep, "CUSTOMER_INSTALL", code,
                       next((st["desc"] for mr in module_rows for st in get_module(conn, mr["module_id"])["check_steps"]
                             if st["code"] == code), code),
                       c["result"], customer_id, "customer", install_end_ts, c.get("evidence_note"))
        labor_hours = round((domain.parse_ts(install_end_ts) - domain.parse_ts(install_start_ts)).total_seconds() / 3600.0, 2)
        _add_calendar(conn, rep, "CUSTOMER_INSTALL", "顾客自助安装（实际操作工时）", install_start_ts, install_end_ts,
                      0, 0, labor_hours, customer_id, "顾客半日操作是真实成本，不得记为服务零成本", rep["run_id"])
        # 实际用件落账（顾客自装）：仅对已真实出库（预留 CONSUMED）的模块记用件，未寄出的模块不产生幻影用件
        for d in conn.execute("SELECT * FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'",
                              (repair_id,)).fetchall():
            consumed = conn.execute(
                "SELECT 1 FROM repair_reservations WHERE diagnosis_id=? AND status='CONSUMED'",
                (d["id"],)).fetchone()
            if consumed:
                _record_part_only(conn, rep, d, customer_id, "CUSTOMER_SELF", install_end_ts, "顾客按指引自行更换")
        any_fail = any(given[c]["result"] == "FAIL" for c in given)
        conn.execute("UPDATE repairs SET status=?, updated_at=? WHERE id=?",
                     ("SELF_CHECK_FAILED" if any_fail else "AWAIT_REMOTE_VERIFY", install_end_ts, repair_id))
        _event(conn, rep["id"], "SELF_INSTALL_CHECK", install_end_ts, customer_id, "customer",
               {"results": {c: given[c]["result"] for c in given}, "customer_labor_hours": labor_hours,
                "any_fail": any_fail}, rep["run_id"])
        if any_fail:
            _event(conn, rep["id"], "SELF_CHECK_FAIL_FLAGGED", install_end_ts, customer_id, "customer",
                   {"note": "顾客自检存在 FAIL，不得按配件签收判完成，进入技师接管"}, rep["run_id"])
        return repair_detail_conn(conn, repair_id)


def remote_verify(repair_id: str, technician_id: str, ts: str, passed: bool, note: str | None = None) -> dict[str, Any]:
    """技师远程核验顾客安装：核验通过才确认修复；不通过则转自助失败接管。"""
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "AWAIT_REMOTE_VERIFY":
            raise RepairError(409, "BAD_STATE", f"维修单状态 {rep['status']}，不能远程核验")
        _add_check(conn, rep, "REMOTE_VERIFY", "REMOTE_CONFIRM", "技师远程核验安装照片/视频说明与检查结果",
                   "PASS" if passed else "FAIL", technician_id, "technician", ts, note)
        if not passed:
            conn.execute("UPDATE repairs SET status='SELF_CHECK_FAILED', updated_at=? WHERE id=?", (ts, repair_id))
            _event(conn, rep["id"], "REMOTE_VERIFY_FAILED", ts, technician_id, "technician",
                   {"note": note or "远程核验不通过，转技师接管"}, rep["run_id"])
            return repair_detail_conn(conn, repair_id)
        _fail_if_checks_incomplete(conn, rep)
        return _complete_repair(conn, rep, technician_id, "technician", ts, note or "远程核验通过，修复确认")


def _add_check(conn, rep: dict, phase: str, step_code: str, step_desc: str, result: str,
               actor_id: str, actor_role: str, ts: str, evidence_note: str | None) -> None:
    conn.execute(
        "INSERT INTO repair_checks(id,run_id,repair_id,phase,step_code,step_desc,result,evidence_note,actor_id,actor_role,ts)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (domain.new_id("RC"), rep["run_id"], rep["id"], phase, step_code, step_desc, result,
         evidence_note, actor_id, actor_role, ts))


def _fail_if_checks_incomplete(conn, rep: dict) -> None:
    rows = conn.execute("SELECT result FROM repair_checks WHERE repair_id=?", (rep["id"],)).fetchall()
    if not rows:
        raise RepairError(409, "NO_CHECK_ACTION", "没有任何实际检查动作，不能确认修复（配件签收不等于完成）")
    failed = [r["result"] for r in rows if r["result"] != "PASS"]
    pending = [r["result"] for r in rows if r["result"] == "PENDING"]
    if failed or pending:
        raise RepairError(409, "CHECK_NOT_ALL_PASS",
                          "存在未通过/待完成的检查项，不能确认修复", {"failed": len(failed), "pending": len(pending)})
    # 齐套守卫：每个已确认诊断（每个故障模块位）都必须已有实际用件，半套模块不得判完成
    diag_n = conn.execute(
        "SELECT COUNT(*) n FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'", (rep["id"],)).fetchone()["n"]
    part_n = conn.execute(
        "SELECT COUNT(*) n FROM repair_parts WHERE repair_id=?", (rep["id"],)).fetchone()["n"]
    if part_n < diag_n:
        raise RepairError(409, "MODULE_SET_INCOMPLETE",
                          "只收到/使用了部分模块（半套），故障模块位未全部修复，不能以配件签收代替完成",
                          {"confirmed_diagnoses": diag_n, "used_parts": part_n})


def _consume_module(conn, rep: dict, diagnosis: dict, installer_id: str, install_type: str,
                    used_ts: str, note: str) -> None:
    sku = diagnosis["expected_sku_key"]
    rsv = conn.execute(
        "SELECT * FROM repair_reservations WHERE diagnosis_id=? AND status IN ('ACTIVE','WAITING')",
        (diagnosis["id"],)).fetchone()
    if rsv is not None:
        if rsv["status"] == "ACTIVE":
            domain.stock_move(conn, sku, d_on_hand=-1, d_reserved=-1, reason="REPAIR_MODULE_OUT",
                              ref_type="repair_part", ref_id=rsv["id"], actor_id=installer_id,
                              note="店内修真实用件出库", ts=used_ts, run_id=rep["run_id"])
        conn.execute("UPDATE repair_reservations SET status='CONSUMED', consumed_at=? WHERE id=?",
                     (used_ts, rsv["id"]))
        reservation_id = rsv["id"]
    else:
        # 兜底：无预留时直接出库（不应在正常路径发生，保持台账完整）
        domain.stock_move(conn, sku, d_on_hand=-1, reason="REPAIR_MODULE_OUT", ref_type="repair_part",
                          ref_id=diagnosis["id"], actor_id=installer_id, note=note, ts=used_ts, run_id=rep["run_id"])
        reservation_id = None
    _insert_part(conn, rep, diagnosis, reservation_id, installer_id, install_type, used_ts, note)


def _record_part_only(conn, rep: dict, diagnosis: dict, installer_id: str, install_type: str,
                      used_ts: str, note: str) -> None:
    rsv = conn.execute(
        "SELECT * FROM repair_reservations WHERE diagnosis_id=? AND status='CONSUMED'", (diagnosis["id"],)).fetchone()
    _insert_part(conn, rep, diagnosis, rsv["id"] if rsv else None, installer_id, install_type, used_ts, note)


def _insert_part(conn, rep: dict, diagnosis: dict, reservation_id: str | None, installer_id: str,
                 install_type: str, used_ts: str, note: str) -> None:
    sku = diagnosis["expected_sku_key"]
    product = conn.execute("SELECT batch_no FROM products WHERE sku_key=?", (sku,)).fetchone()
    conn.execute(
        "INSERT INTO repair_parts(id,run_id,repair_id,reservation_id,module_id,sku_key,batch_no,qty,"
        "install_type,installer_id,used_at,note) VALUES(?,?,?,?,?,?,?,1,?,?,?,?)",
        (domain.new_id("RPART"), rep["run_id"], rep["id"], reservation_id, diagnosis["module_id"], sku,
         product["batch_no"] if product else None, install_type, installer_id, used_ts, note))


# ---------------------------------------------------------------- 完成 + 30 日保障起算

def _complete_repair(conn, rep: dict, confirmer_id: str, confirmer_role: str, ts: str, note: str) -> dict[str, Any]:
    conn.execute(
        "UPDATE repairs SET status='REPAIRED', completed_at=?, completion_note=?, closed_at=?, updated_at=? WHERE id=?",
        (ts, note, ts, ts, rep["id"]))
    _event(conn, rep["id"], "REPAIR_CONFIRMED", ts, confirmer_id, confirmer_role,
           {"note": note, "guarantee_start": "修复确认时刻（非寄出日）", "totals": _compute_totals(conn, rep["id"])},
           rep["run_id"])
    # 每个实际修复模块出具一张 30 日保障（同症状候选指纹）
    for part in conn.execute("SELECT DISTINCT module_id, sku_key FROM repair_parts WHERE repair_id=?",
                             (rep["id"],)).fetchall():
        diag = conn.execute(
            "SELECT phenomenon_code FROM repair_diagnoses WHERE repair_id=? AND module_id=? LIMIT 1",
            (rep["id"], part["module_id"])).fetchone()
        confirmed_dt = domain.parse_ts(ts)
        expire = (confirmed_dt + timedelta(days=GUARANTEE_WINDOW_DAYS)).isoformat(timespec="seconds")
        gid = domain.new_id("GT")
        conn.execute(
            "INSERT INTO repair_guarantees(id,run_id,repair_id,customer_id,unit_id,product_serial,module_id,"
            "sku_key,phenomenon_code,confirmed_at,window_days,expire_at,status) VALUES(?,?,?,?,?,?,?,?,?,?,30,?, 'ACTIVE')",
            (gid, rep["run_id"], rep["id"], rep["customer_id"], rep["unit_id"], rep["product_serial"],
             part["module_id"], part["sku_key"], diag["phenomenon_code"] if diag else "UNKNOWN", ts, expire))
        _event(conn, rep["id"], "GUARANTEE_ISSUED", ts, "system", "system",
               {"guarantee_id": gid, "module": part["module_id"], "confirmed_at": ts,
                "expire_at": expire, "rule": "自修复确认起30日；不重置整件原购买期限"}, rep["run_id"])
    return repair_detail_conn(conn, rep["id"])


# ---------------------------------------------------------------- 自助失败 → 技师接管 → 获批返店

def open_dispute(repair_id: str, customer_id: str, dispute_type: str, report: str,
                 ts: str | None = None) -> dict[str, Any]:
    if dispute_type not in ("SELF_INSTALL_FAIL", "WRONG_MODULE", "BODY_DAMAGED",
                            "SHOP_VS_CUSTOMER", "CONFIRMATION_LOST"):
        raise RepairError(400, "BAD_DISPUTE_TYPE", "非法异议类型")
    ts = ts or db.now_iso()
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["customer_id"] != customer_id:
            raise RepairError(403, "NOT_OWNER", "只能对本人维修单提异议")
        did = domain.new_id("DSP")
        # 资金保护：未核前不提前结束退款占用、不再扣款（状态置 HELD 仅在原非 NORMAL 时有意义，默认即保护）
        conn.execute(
            "INSERT INTO repair_disputes(id,run_id,repair_id,dispute_type,customer_report,report_ts,"
            "original_technician_id,status,fund_protected,created_at) VALUES(?,?,?,?,?,?,?,'PENDING',1,?)",
            (did, rep["run_id"], repair_id, dispute_type, report, ts, rep["technician_id"], ts))
        conn.execute(
            "UPDATE repairs SET fund_state='HELD', fund_note=?, updated_at=? WHERE id=? AND fund_state='NORMAL'",
            ("异议未核：冻结退款占用与再扣款，保留原尝试与原因", ts, repair_id))
        _event(conn, repair_id, "DISPUTE_OPENED", ts, customer_id, "customer",
               {"dispute_id": did, "type": dispute_type, "report": report,
                "fund_protected": True, "note": "顾客反馈原样留存，原技师不得自行修改"}, rep["run_id"])
        return repair_detail_conn(conn, repair_id)


def takeover_self_failure(repair_id: str, handler_id: str, ts: str | None = None,
                          note: str | None = None) -> dict[str, Any]:
    """技师接管自助失败；接管人不得是原经办技师。生成接管维修单指向原单，原单证据保留。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        dispute = conn.execute(
            "SELECT * FROM repair_disputes WHERE repair_id=? AND status='PENDING' ORDER BY id LIMIT 1",
            (repair_id,)).fetchone()
        if dispute is None:
            raise RepairError(409, "NO_PENDING_DISPUTE", "没有待处理的异议/失败，不能接管")
        if handler_id == (rep["technician_id"] or dispute["original_technician_id"]):
            raise RepairError(403, "HANDLER_CONFLICT",
                              "自助失败接管必须由非原经办技师处理，原技师不能自行改掉顾客反馈")
        new_id = domain.new_id("RP")
        conn.execute(
            "INSERT INTO repairs(id,run_id,customer_id,order_id,unit_id,product_serial,sku_key,rma_id,repair_org,"
            "warranty_scope,title,status,technician_id,diagnosed_at,proof_complete,fund_state,fund_note,"
            "takeover_from_repair_id,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id, rep["run_id"], rep["customer_id"], rep["order_id"], rep["unit_id"], rep["product_serial"],
             rep["sku_key"], rep["rma_id"], PRIMARY_REPAIR_ORG, "IN_WARRANTY",
             "技师接管自助失败（返店处理）", "SHOP_REPAIRING", handler_id, ts, 1, "HELD",
             "沿用原诊断，资金保持保护待核", repair_id, ts, ts))
        # 复制已确认诊断到接管单，沿用获批模块 SKU/兼容关系
        for d in conn.execute("SELECT * FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'",
                              (repair_id,)).fetchall():
            conn.execute(
                "INSERT INTO repair_diagnoses(id,run_id,repair_id,module_id,expected_sku_key,phenomenon_code,"
                "phenomenon_desc,image_note,check_findings,compatibility_id,status,technician_id,created_at,confirmed_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,'CONFIRMED',?,?,?)",
                (domain.new_id("DG"), rep["run_id"], new_id, d["module_id"], d["expected_sku_key"],
                 d["phenomenon_code"], d["phenomenon_desc"], d["image_note"], d["check_findings"],
                 d["compatibility_id"], handler_id, ts, ts))
        conn.execute("UPDATE repair_disputes SET status='TAKEN_OVER', handler_id=?, resolution_note=?, resolved_at=? WHERE id=?",
                     (handler_id, note or "技师已接管，转返店处理", ts, dispute["id"]))
        conn.execute("UPDATE repairs SET status='TAKEN_OVER', updated_at=? WHERE id=?", (ts, repair_id))
        _event(conn, repair_id, "TECH_TAKEOVER", ts, handler_id, "technician",
               {"new_repair_id": new_id, "original_technician": rep["technician_id"],
                "note": "原单顾客反馈与证据保留，不由原技师改写"}, rep["run_id"])
        _event(conn, new_id, "TAKEOVER_CREATED", ts, handler_id, "technician",
               {"from_repair_id": repair_id, "dispute_id": dispute["id"]}, rep["run_id"])
        return repair_detail_conn(conn, new_id)


def approve_return_to_shop(repair_id: str, approver_id: str, ts: str | None = None,
                           note: str | None = None) -> dict[str, Any]:
    """经批准的返店处理（自助失败的正式路由，不要求另做一整套路线）。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "SHOP_REPAIRING":
            raise RepairError(409, "BAD_STATE", f"接管单状态 {rep['status']}，须先接管进入店内修")
        adj_id = domain.new_id("ADJ")
        conn.execute(
            "INSERT INTO adjustments(id,run_id,kind,ref_type,ref_id,payload,status,proposer_id,proposed_at,approver_id,approved_at,note)"
            " VALUES(?,?,'REPAIR_RETURN_APPROVAL','repair',?,?,'APPROVED',?,?,?,?,?)",
            (adj_id, rep["run_id"], repair_id,
             json.dumps({"reason": "自助失败，经批准返店处理", "fund_protected": True}, ensure_ascii=False),
             approver_id, ts, approver_id, ts, note or "批准返店，不再向顾客扣款，原尝试保留"))
        _event(conn, repair_id, "RETURN_TO_SHOP_APPROVED", ts, approver_id, "cs",
               {"adjustment_id": adj_id, "note": "经批准的返店处理"}, rep["run_id"])
        return {"adjustment_id": adj_id, "repair": repair_detail_conn(conn, repair_id)}


def complete_takeover_in_shop(repair_id: str, technician_id: str, repair_start_ts: str,
                              repair_end_ts: str, ship_handoff_ts: str, delivered_ts: str,
                              confirm_ts: str) -> dict[str, Any]:
    """自助失败接管单的店内闭环：技师用新模块实际更换、检查、整件寄回并确认（资金保护由异议解除另行处理）。"""
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        if rep["status"] != "SHOP_REPAIRING":
            raise RepairError(409, "BAD_STATE", f"接管单状态 {rep['status']}，不能店内闭环")
        for d in conn.execute("SELECT * FROM repair_diagnoses WHERE repair_id=? AND status='CONFIRMED'",
                              (repair_id,)).fetchall():
            _consume_module(conn, rep, d, technician_id, "SHOP_TECHNICIAN", repair_end_ts,
                            "接管返店：技师用合格新模块更换")
            _add_check(conn, rep, "SHOP_REPAIR", "REPAIR_FUNCTION", "店内更换后扣合/功能检查",
                       "PASS", technician_id, "technician", repair_end_ts, "更换后开合测试合格")
        _add_calendar(conn, rep, "SHOP_REPAIR", "接管店内维修", repair_start_ts, repair_end_ts,
                      0, 0, 0.0, technician_id, "店内作业", rep["run_id"])
        product = conn.execute("SELECT weight_gram, packaging_gram FROM products WHERE sku_key=?",
                               (rep["sku_key"],)).fetchone()
        weight, pack = product["weight_gram"] or 1000, product["packaging_gram"] or 0
        shp = _add_shipment(conn, rep, "REPAIR_DELIVERY", "SF-TAKE-" + domain.new_id("TK")[-6:],
                            "DELIVERED", ship_handoff_ts, weight, pack,
                            max(1, round((domain.parse_ts(delivered_ts) - domain.parse_ts(ship_handoff_ts)).total_seconds() / 86400.0)),
                            technician_id, "接管修好整件寄回", handed_at=ship_handoff_ts)
        conn.execute("UPDATE shipments SET delivered_at=? WHERE id=?", (delivered_ts, shp["id"]))
        _add_calendar(conn, rep, "SHOP_TO_CUSTOMER", "店→顾客·整件回程", ship_handoff_ts, delivered_ts,
                      weight, pack, 0.0, technician_id, "接管回程", rep["run_id"])
        _fail_if_checks_incomplete(conn, rep)
        return _complete_repair(conn, rep, technician_id, "technician", confirm_ts,
                                "接管返店修复确认（原自助失败，店内更换合格）")


def resolve_dispute(repair_id: str, handler_id: str, decision: str, note: str,
                    ts: str | None = None) -> dict[str, Any]:
    """异议核查结论：解除资金保护或维持；处理人不得是原技师。"""
    if decision not in ("RESOLVED", "REJECTED"):
        raise RepairError(400, "BAD_DECISION", "decision 必须为 RESOLVED/REJECTED")
    ts = ts or db.now_iso()
    with db.txn() as conn:
        rep = _get_repair(conn, repair_id)
        dispute = conn.execute(
            "SELECT * FROM repair_disputes WHERE repair_id=? AND status IN ('PENDING','TAKEN_OVER') ORDER BY id LIMIT 1",
            (repair_id,)).fetchone()
        if dispute is None:
            raise RepairError(409, "NO_OPEN_DISPUTE", "没有未结异议")
        if handler_id == dispute["original_technician_id"]:
            raise RepairError(403, "HANDLER_CONFLICT", "异议必须由非原经办技师/人员处理，不能自审")
        conn.execute("UPDATE repair_disputes SET status=?, handler_id=?, resolution_note=?, resolved_at=? WHERE id=?",
                     (decision, handler_id, note, ts, dispute["id"]))
        # 核查后才允许解除资金保护；未核前始终 HELD
        conn.execute("UPDATE repairs SET fund_state='RELEASED', fund_note=?, updated_at=? WHERE id=?",
                     (f"异议核查 {decision}：{note}", ts, repair_id))
        _event(conn, repair_id, "DISPUTE_RESOLVED", ts, handler_id, "technician",
               {"dispute_id": dispute["id"], "decision": decision, "note": note,
                "fund_state": "RELEASED", "customer_report_kept": True}, rep["run_id"])
        return repair_detail_conn(conn, repair_id)


# ---------------------------------------------------------------- 30 日保障复核（再次报修页面）

def guarantee_list(customer_id: str | None = None) -> list[dict[str, Any]]:
    with db.txn() as conn:
        if customer_id:
            rows = conn.execute("SELECT * FROM repair_guarantees WHERE customer_id=? ORDER BY confirmed_at DESC",
                                (customer_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM repair_guarantees ORDER BY confirmed_at DESC").fetchall()
        out = []
        for g in rows:
            d = dict(g)
            d["claims"] = db.rows_to_dicts(conn.execute(
                "SELECT * FROM repair_guarantee_claims WHERE guarantee_id=? ORDER BY id", (g["id"],)).fetchall())
            out.append(d)
        return out


def file_guarantee_claim(guarantee_id: str, customer_id: str, reported_symptom: str,
                         ts: str | None = None) -> dict[str, Any]:
    """顾客在再次报修页就保障单申请复核；同症状仅标记为候选，不自动认定。"""
    ts = ts or db.now_iso()
    with db.txn() as conn:
        g = conn.execute("SELECT * FROM repair_guarantees WHERE id=?", (guarantee_id,)).fetchone()
        if g is None:
            raise RepairError(404, "GUARANTEE_NOT_FOUND", "保障单不存在")
        if g["customer_id"] != customer_id:
            raise RepairError(403, "NOT_OWNER", "只能对本人保障单申请复核")
        same_candidate = reported_symptom.strip() == g["phenomenon_code"] or g["phenomenon_code"] in reported_symptom
        cid = domain.new_id("GC")
        conn.execute(
            "INSERT INTO repair_guarantee_claims(id,run_id,guarantee_id,repair_id,reported_symptom,same_symptom_candidate,"
            "status,created_at) VALUES(?,?,?,NULL,?,?,'PENDING',?)",
            (cid, g["run_id"], guarantee_id, reported_symptom, 1 if same_candidate else 0, ts))
        _event(conn, g["repair_id"], "GUARANTEE_CLAIM_FILED", ts, customer_id, "customer",
               {"claim_id": cid, "guarantee_id": guarantee_id, "same_symptom_candidate": bool(same_candidate),
                "note": "同症状仅是候选，技师须核实际问题"}, g["run_id"])
        return dict(conn.execute("SELECT * FROM repair_guarantee_claims WHERE id=?", (cid,)).fetchone())


def decide_guarantee_claim(claim_id: str, technician_id: str, verdict: str, note: str,
                           ts: str | None = None, new_repair_id: str | None = None) -> dict[str, Any]:
    if verdict not in ("SAME_SYMPTOM_CONFIRMED", "OTHER_MODULE_FAULT", "OUT_OF_WINDOW", "NOT_RELATED"):
        raise RepairError(400, "BAD_VERDICT", "非法核查结论")
    ts = ts or db.now_iso()
    with db.txn() as conn:
        claim = conn.execute("SELECT * FROM repair_guarantee_claims WHERE id=?", (claim_id,)).fetchone()
        if claim is None:
            raise RepairError(404, "CLAIM_NOT_FOUND", "复核申请不存在")
        if claim["status"] != "PENDING":
            raise RepairError(409, "CLAIM_DECIDED", "该复核申请已处理")
        g = conn.execute("SELECT * FROM repair_guarantees WHERE id=?", (claim["guarantee_id"],)).fetchone()
        in_window = domain.parse_ts(ts) <= domain.parse_ts(g["expire_at"])
        if verdict == "SAME_SYMPTOM_CONFIRMED":
            if not in_window:
                raise RepairError(409, "OUT_OF_WINDOW",
                                  "已超过自修复确认起 30 日窗口，不能认定为保内同症状复核",
                                  {"expire_at": g["expire_at"], "now": ts})
            if not claim["same_symptom_candidate"]:
                raise RepairError(409, "NOT_SAME_SYMPTOM", "申报现象与保障模块症状不一致，不能认定同症状")
            status = "ACCEPTED_RECHECK"
            conn.execute("UPDATE repair_guarantees SET status='CLAIMED' WHERE id=?", (g["id"],))
        else:
            status = "OTHER_SCOPE" if verdict == "OTHER_MODULE_FAULT" else "REJECTED"
        conn.execute(
            "UPDATE repair_guarantee_claims SET status=?, technician_id=?, verdict=?, verdict_note=?, "
            "repair_id=?, decided_at=? WHERE id=?",
            (status, technician_id, verdict, note, new_repair_id, ts, claim_id))
        _event(conn, g["repair_id"], "GUARANTEE_CLAIM_DECIDED", ts, technician_id, "technician",
               {"claim_id": claim_id, "verdict": verdict, "in_window": in_window,
                "new_repair_id": new_repair_id, "note": "其他模块故障另认范围，不占本保障"}, g["run_id"])
        return dict(conn.execute("SELECT * FROM repair_guarantee_claims WHERE id=?", (claim_id,)).fetchone())


# ---------------------------------------------------------------- 模块履历（配件身份可追溯）

def module_history(module_id: str | None = None, sku_key: str | None = None) -> list[dict[str, Any]]:
    with db.txn() as conn:
        sql = ("SELECT rp.*, r.product_serial, r.customer_id, r.unit_id FROM repair_parts rp "
               "JOIN repairs r ON r.id=rp.repair_id WHERE 1=1")
        args: list[Any] = []
        if module_id:
            sql += " AND rp.module_id=?"; args.append(module_id)
        if sku_key:
            sql += " AND rp.sku_key=?"; args.append(sku_key)
        sql += " ORDER BY rp.used_at"
        return db.rows_to_dicts(conn.execute(sql, args).fetchall())


# ---------------------------------------------------------------- 列表 / 工作台 / 对账

def list_repairs(customer_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    with db.txn() as conn:
        q = "SELECT * FROM repairs WHERE 1=1"
        args: list[Any] = []
        if customer_id:
            q += " AND customer_id=?"; args.append(customer_id)
        if status:
            q += " AND status=?"; args.append(status)
        q += " ORDER BY created_at DESC"
        rows = db.rows_to_dicts(conn.execute(q, args).fetchall())
        for r in rows:
            r["totals"] = _compute_totals(conn, r["id"])
            r["part_count"] = conn.execute("SELECT COUNT(*) n FROM repair_parts WHERE repair_id=?", (r["id"],)).fetchone()["n"]
            r["open_dispute"] = conn.execute(
                "SELECT COUNT(*) n FROM repair_disputes WHERE repair_id=? AND status IN ('PENDING','TAKEN_OVER')",
                (r["id"],)).fetchone()["n"]
        return rows


def repair_workbench() -> dict[str, Any]:
    with db.txn() as conn:
        def q(sql, args=()):
            return db.rows_to_dicts(conn.execute(sql, args).fetchall())
        queues = {
            "cs_queue": q("SELECT * FROM repairs WHERE status='DIAGNOSIS_PENDING' ORDER BY created_at"),
            "diagnosis_queue": q("SELECT * FROM repairs WHERE status='AWAIT_TECH_DIAGNOSIS' ORDER BY created_at"),
            "supplement_queue": q("SELECT * FROM repairs WHERE status='NEED_SUPPLEMENT' ORDER BY updated_at"),
            "protocol_queue": q("SELECT * FROM repairs WHERE status='DIAGNOSED_READY' ORDER BY diagnosed_at"),
            "return_in_progress": q("SELECT * FROM repairs WHERE status IN ('AWAIT_RETURN','SHOP_REPAIRING','SHOP_REPAIR_DONE') ORDER BY updated_at"),
            "module_wait": q("SELECT * FROM repairs WHERE status='WAIT_MODULE_STOCK' ORDER BY updated_at"),
            "module_to_ship": q("SELECT * FROM repairs WHERE status='AWAIT_MODULE_SHIP' ORDER BY updated_at"),
            "install_pending": q("SELECT * FROM repairs WHERE status IN ('MODULE_DELIVERED_PENDING_INSTALL','AWAIT_REMOTE_VERIFY') ORDER BY updated_at"),
            "self_failed": q("SELECT * FROM repairs WHERE status IN ('SELF_CHECK_FAILED','TAKEN_OVER') ORDER BY updated_at"),
            "dispute_queue": q("SELECT * FROM repair_disputes WHERE status IN ('PENDING','TAKEN_OVER') ORDER BY created_at"),
            "claim_queue": q("SELECT gc.* FROM repair_guarantee_claims gc WHERE gc.status='PENDING' ORDER BY gc.created_at"),
        }
        counts = {k: len(v) for k, v in queues.items()}
        return {"counts": counts, **queues}


def repair_reconcile() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: Any):
        checks.append({"key": name, "name": name, "ok": bool(ok), "detail": detail})

    with db.txn() as conn:
        # 1. 维修模块预留合计 = products.reserved 中归属维修的部分（与换货预留相加等于总 reserved）
        for p in conn.execute("SELECT * FROM products WHERE is_repair_module=1").fetchall():
            active_repair = conn.execute(
                "SELECT COALESCE(SUM(qty),0) n FROM repair_reservations WHERE sku_key=? AND status='ACTIVE'",
                (p["sku_key"],)).fetchone()["n"]
            active_exchange = conn.execute(
                "SELECT COALESCE(SUM(qty),0) n FROM reservations WHERE sku_key=? AND status='ACTIVE'",
                (p["sku_key"],)).fetchone()["n"]
            add(f"模块预留与总reserved一致·{p['sku_key']}", active_repair + active_exchange == p["stock_reserved"],
                {"repair_active": active_repair, "exchange_active": active_exchange, "stock_reserved": p["stock_reserved"]})
            ledger = conn.execute(
                "SELECT COALESCE(SUM(delta_on_hand),0) a, COALESCE(SUM(delta_reserved),0) r, "
                "COALESCE(SUM(delta_quarantine),0) q FROM stock_ledger WHERE sku_key=?", (p["sku_key"],)).fetchone()
            add(f"模块台账重算一致·{p['sku_key']}",
                ledger["a"] == p["stock_on_hand"] and ledger["r"] == p["stock_reserved"] and ledger["q"] == p["stock_quarantine"],
                dict(ledger))

        # 2. 每个 REPAIRED 单必有实际用件、检查全 PASS、有完成时刻与保障
        for rep in conn.execute("SELECT * FROM repairs WHERE status='REPAIRED'").fetchall():
            parts = conn.execute("SELECT COUNT(*) n FROM repair_parts WHERE repair_id=?", (rep["id"],)).fetchone()["n"]
            add(f"已修复单有用件·{rep['id']}", parts >= 1, {"parts": parts})
            checks_rows = conn.execute("SELECT result FROM repair_checks WHERE repair_id=?", (rep["id"],)).fetchall()
            add(f"已修复单检查全PASS·{rep['id']}", bool(checks_rows) and all(r["result"] == "PASS" for r in checks_rows),
                {"checks": len(checks_rows)})
            g = conn.execute("SELECT COUNT(*) n, MIN(confirmed_at) ca, MIN(expire_at) ex FROM repair_guarantees WHERE repair_id=?",
                             (rep["id"],)).fetchone()
            add(f"已修复单保障起算=完成时刻·{rep['id']}",
                g["n"] >= 1 and g["ca"] == rep["completed_at"] and domain.parse_ts(g["ex"]) > domain.parse_ts(g["ca"]),
                dict(g))
            add(f"完成时刻=最晚日历/检查动作·{rep['id']}",
                rep["completed_at"] is not None and rep["completed_at"] >= _compute_totals(conn, rep["id"])["last_calendar_end"],
                {"completed_at": rep["completed_at"], "last_calendar_end": _compute_totals(conn, rep["id"])["last_calendar_end"]})

        # 3. 模块签收未完成防护：处于安装待办的单不得被标 REPAIRED
        bad = conn.execute(
            "SELECT id FROM repairs WHERE status='REPAIRED' AND id IN "
            "(SELECT DISTINCT repair_id FROM shipments WHERE kind='MODULE_PACK' AND status='DELIVERED') "
            "AND NOT EXISTS (SELECT 1 FROM repair_checks WHERE repair_id=repairs.id AND phase='CUSTOMER_INSTALL')").fetchall()
        add("模块签收不等于完成（自装必有安装检查）", len(bad) == 0, db.rows_to_dicts(bad))

        # 4. 异议处理人不得是原技师；未结异议资金必须 HELD
        for dsp in conn.execute("SELECT * FROM repair_disputes").fetchall():
            if dsp["status"] in ("RESOLVED", "REJECTED"):
                add(f"异议非原技师处理·{dsp['id']}", dsp["handler_id"] != dsp["original_technician_id"],
                    {"handler": dsp["handler_id"], "original": dsp["original_technician_id"]})
            rep = conn.execute("SELECT fund_state FROM repairs WHERE id=?", (dsp["repair_id"],)).fetchone()
            if dsp["status"] in ("PENDING", "TAKEN_OVER"):
                add(f"未结异议资金保护·{dsp['id']}", rep["fund_state"] == "HELD", {"fund_state": rep["fund_state"]})

        # 5. 保障窗口：expire = confirmed + 30 天；同症状候选与结论留痕
        for g in conn.execute("SELECT * FROM repair_guarantees").fetchall():
            expect = (domain.parse_ts(g["confirmed_at"]) + timedelta(days=GUARANTEE_WINDOW_DAYS)).isoformat(timespec="seconds")
            add(f"保障30日窗口正确·{g['id']}", g["expire_at"] == expect,
                {"confirmed_at": g["confirmed_at"], "expire_at": g["expire_at"], "expected": expect})

        # 6. 兼容替代：所有用件 SKU 要么是模块默认批次，要么存在 APPROVED 兼容关系
        for part in conn.execute("SELECT DISTINCT sku_key, module_id FROM repair_parts").fetchall():
            default_p = conn.execute(
                "SELECT sku_key FROM products WHERE module_id=? AND is_repair_module=1 ORDER BY "
                "CASE WHEN batch_no='B2026A' THEN 0 ELSE 1 END LIMIT 1", (part["module_id"],)).fetchone()
            ok = default_p and (part["sku_key"] == default_p["sku_key"]
                                or find_compatibility(conn, default_p["sku_key"], part["sku_key"]) is not None)
            add(f"用件替代均已获批·{part['module_id']}/{part['sku_key']}", bool(ok),
                {"module": part["module_id"], "used_sku": part["sku_key"]})

    ok_all = all(c["ok"] for c in checks)
    return {"ok": ok_all, "checks": checks,
            "summary": {"total": len(checks), "passed": sum(1 for c in checks if c["ok"]),
                        "failed": sum(1 for c in checks if not c["ok"])}}
