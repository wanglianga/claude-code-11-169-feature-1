"""保内维修 / 修复保障演练剧本。

全部调用 repair 领域服务（与 HTTP 端点同一条代码路径），按真实维修单、模块出入、推进日历与
安装检查动作演算；时间由 scn_ts 注入。确定性 ID + run_id 标记，重跑前按 tag 自清。
每个剧本用 tag 唯一的 module_id / SKU 自包含，避免与种子或其他剧本冲突。
"""
from __future__ import annotations

import json
from datetime import timedelta

from . import db, domain, repair
from .scenario_common import Script, ensure_users, _shipment_id

CLIP_STEPS = ["LOOK", "PRESS", "CLOSE", "PHOTO"]
CLIP_PASS = [{"step_code": x, "result": "PASS"} for x in CLIP_STEPS]
INSTALL_PASS = [{"step_code": x, "result": "PASS", "evidence_note": f"{x} 检查通过"} for x in CLIP_STEPS]


# ---------------------------------------------------------------- 剧本数据辅助

def purge_repair_tag(tag: str) -> None:
    """重跑前清理该 tag 的全部演算数据。用独立连接临时关闭外键，避免 RMA/维修子表删除顺序导致父表删不掉。"""
    tables = ["repair_events", "repair_diagnoses", "repair_reservations", "repair_parts",
              "repair_calendar_entries", "repair_checks", "repair_disputes", "repair_guarantee_claims",
              "repair_guarantees", "repairs", "module_compatibility", "stock_ledger", "waitlist",
              "shipments", "adjustments", "money_ledger", "order_units", "order_lines", "orders", "products",
              # 退款后保修场景会产生完整 RMA 域数据，一并按 run_id 清理
              "rma_items", "rma_events", "refunds", "review_cases", "reservations", "rmas"]
    conn = db.connect()
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")
        for t in tables:
            try:
                conn.execute(f"DELETE FROM {t} WHERE run_id=?", (tag,))
            except Exception:
                pass
        # repair_modules 无 run_id 列，按本剧本 tag 唯一的 module_id 清理
        try:
            conn.execute("DELETE FROM repair_modules WHERE module_id=?", (f"M-CLIP-{tag}",))
        except Exception:
            pass
        try:
            conn.execute("DELETE FROM drill_runs WHERE scenario_key=?", (tag,))
        except Exception:
            pass
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.close()


def ctx(tag: str) -> dict[str, str]:
    """每个剧本自包含的模块/SKU 命名。"""
    return {
        "module_id": f"M-CLIP-{tag}",
        "whole": f"P-SB-{tag}",
        "clip_a": f"MC-A-{tag}",
        "clip_b": f"MC-B-{tag}",
        "clip_x": f"MC-X-{tag}",
    }


def make_module_dir(tag: str, module_id: str) -> None:
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO repair_modules(module_id,title,category,applies_model,needs_power,needs_tools,safety_sensitive,"
            "self_service_allowed,weight_gram,diagnosis_phenomena,check_steps,install_steps,note,status)"
            " VALUES(?, '替换卡扣模块','CLIP','SB-MINI',0,0,0,1,10,?,?,?,?,'ACTIVE')",
            (module_id,
             json.dumps([{"code": "CLIP_LOOSE", "desc": "松动"}, {"code": "CLIP_BROKEN", "desc": "断裂"},
                          {"code": "CLIP_MISSING", "desc": "缺失"}], ensure_ascii=False),
             json.dumps([{"code": x, "desc": x, "required": 1} for x in CLIP_STEPS], ensure_ascii=False),
             json.dumps([{"seq": 1, "text": "徒手推出旧卡扣并装入新卡扣"}], ensure_ascii=False),
             "无电无工具机械更换"))


def make_whole_product(tag: str, sku: str, weight: int = 1000, packaging: int = 120) -> None:
    ts = domain.scn_ts(0, 8)
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,stock_on_hand,stock_reserved,"
            "stock_quarantine,is_repair_module,module_id,batch_no,weight_gram,packaging_gram,run_id)"
            " VALUES(?,?,?,?,?,?,0,0,0,0,NULL,NULL,?,?,?)",
            (sku, "P-" + sku, "SB-MINI", "巧纳小收纳盒", "标准款·雾蓝", 6900, weight, packaging, tag))
        conn.execute(
            "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,balance_on_hand,"
            "balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
            " VALUES(?,?,0,0,0,0,0,0,'OPENING_BALANCE','scenario',?,'drill','剧本整件期初',?)",
            (ts, sku, tag + "-" + sku, tag))


def make_module_sku(tag: str, sku: str, module_id: str, batch: str, stock: int,
                    weight: int = 10, packaging: int = 6) -> None:
    ts = domain.scn_ts(0, 8)
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO products(sku_key,product_id,model,title,spec_name,list_price_fen,stock_on_hand,stock_reserved,"
            "stock_quarantine,is_repair_module,module_id,batch_no,weight_gram,packaging_gram,run_id)"
            " VALUES(?,?,'SB-MINI','替换卡扣模块',?,400,?,0,0,1,?,?,?,?,?)",
            (sku, module_id, f"批次 {batch}", stock, module_id, batch, weight, packaging, tag))
        conn.execute(
            "INSERT INTO stock_ledger(ts,sku_key,delta_on_hand,delta_reserved,delta_quarantine,balance_on_hand,"
            "balance_reserved,balance_quarantine,reason,ref_type,ref_id,actor_id,note,run_id)"
            " VALUES(?,?,?,0,0,?,0,0,'OPENING_BALANCE','scenario',?,'drill','剧本模块期初',?)",
            (ts, sku, stock, stock, tag + "-" + sku, tag))


def make_sb_order(tag: str, oid: str, customer: str, serial: str, delivered_ts: str, whole_sku: str) -> tuple[str, str]:
    created = domain.parse_ts(delivered_ts).isoformat(timespec="seconds")
    line_id = "L-" + oid
    unit_id = "U-" + oid
    with db.txn() as conn:
        conn.execute(
            "INSERT INTO orders(id,customer_id,payer_user_id,payment_no,status,total_fen,created_at,paid_at,"
            "delivered_at,delivery_proof,run_id) VALUES(?,?,?,?,'DELIVERED',6900,?,?,?,NULL,?)",
            (oid, customer, customer, "PAY-" + oid, created, created, delivered_ts, tag))
        p = conn.execute("SELECT title,model,spec_name FROM products WHERE sku_key=?", (whole_sku,)).fetchone()
        conn.execute(
            "INSERT INTO order_lines(id,order_id,sku_key,product_title,model,spec_name,unit_price_fen,qty,delivered_qty,run_id)"
            " VALUES(?,?,?,?,?,?,6900,1,1,?)",
            (line_id, oid, whole_sku, p["title"], p["model"], p["spec_name"], tag))
        conn.execute(
            "INSERT INTO order_units(id,line_id,order_id,sku_key,unit_no,status,current_rma_id,serial_no,run_id)"
            " VALUES(?,?,?,?,?,'DELIVERED',NULL,?,?)",
            (unit_id, line_id, oid, whole_sku, f"SB-{oid[-4:]}-0001", serial, tag))
    return oid, unit_id


def open_clip_repair(tag: str, rid: str, customer: str, oid: str, serial: str, module_id: str, whole_sku: str,
                     phenomenon: str = "CLIP_LOOSE", wanted_sku: str | None = None, n_modules: int = 1) -> str:
    """从申请到诊断确认的标准前置，返回维修单 id。"""
    make_sb_order(tag, oid, customer, serial, domain.scn_ts(-6, 10), whole_sku)
    symptoms = [{"phenomenon_code": phenomenon, "description": f"{phenomenon} 现象描述（位{i + 1}）"} for i in range(n_modules)]
    repair.apply_repair(customer, oid, "U-" + oid, serial, symptoms, f"图片说明：{phenomenon} 故障位特写",
                        run_id=tag, repair_id=rid)
    repair.cs_check_repair(rid, "PASS", "u_chen", "客服核购买与本体编号一致", domain.scn_ts(0, 10))
    diagnoses = [{
        "module_id": module_id, "phenomenon_code": phenomenon, "phenomenon_desc": f"位{i + 1} {phenomenon}",
        "image_note": f"位{i + 1} 图片说明", "check_findings": CLIP_PASS, "wanted_sku": wanted_sku,
    } for i in range(n_modules)]
    repair.technician_diagnose(rid, "u_zhou", diagnoses, domain.scn_ts(0, 14))
    return rid


# ================================================================ 1. 20 个卡扣故障·双路径对照

def scenario_repair_20_clip() -> dict[str, Any]:
    tag = "repair-20-clip"
    purge_repair_tag(tag)
    c = ctx(tag)
    make_module_dir(tag, c["module_id"])
    make_whole_product(tag, c["whole"])
    make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=40)
    s = Script(
        tag, "20 个相同卡扣故障：整件寄回 vs 寄模块自助（真实日历/重量/工时）",
        "同 20 个卡扣故障分别走两种交付协议；完成时刻、累计运输重量、顾客工时由真实日历与检查动作算出，"
        "未回填安装检查/未核验者一律不标修好。")

    # ---- 组 A：10 人整件寄回（运大件、等往返，顾客少动手）----
    for i in range(1, 11):
        cust, oid, rid = f"scn_rp_a{i:02d}", f"O-RPA-{i:02d}", f"RP-RPA-{i:02d}"
        ensure_users([(cust, cust, f"顾客A{i:02d}")])
        open_clip_repair(tag, rid, cust, oid, f"SN-RPA-{i:04d}", c["module_id"], c["whole"])
        repair.choose_protocol(rid, "RETURN_TO_SHOP", cust, False, ts=domain.scn_ts(0, 16))
        repair.register_shop_return(rid, cust, domain.scn_ts(1, 9), domain.scn_ts(4, 9))      # 去程 3 日
        repair.shop_repair_and_ship_back(rid, "u_zhou", domain.scn_ts(4, 14), domain.scn_ts(5, 14),
                                         domain.scn_ts(5, 16), domain.scn_ts(8, 16))            # 店内 1 日 + 回程 3 日
        repair.confirm_shop_repair(rid, "u_zhou", domain.scn_ts(8, 17), "技师确认恢复使用")

    # ---- 组 B：10 人寄模块自助；最后 2 人只签收未反馈，不得标修好 ----
    for i in range(1, 11):
        cust, oid, rid = f"scn_rp_b{i:02d}", f"O-RPB-{i:02d}", f"RP-RPB-{i:02d}"
        ensure_users([(cust, cust, f"顾客B{i:02d}")])
        open_clip_repair(tag, rid, cust, oid, f"SN-RPB-{i:04d}", c["module_id"], c["whole"])
        repair.choose_protocol(rid, "MODULE_SELF_SERVICE", cust, True, "明确愿意且有能力，按无工具指引更换",
                               ts=domain.scn_ts(0, 16))
        repair.ship_module_to_customer(rid, "u_zhao", domain.scn_ts(2, 9), domain.scn_ts(4, 9))  # 单程 2 日
        if i <= 8:
            repair.submit_self_install_checks(rid, cust, domain.scn_ts(4, 13), domain.scn_ts(4, 17), INSTALL_PASS)
            repair.remote_verify(rid, "u_zhou", domain.scn_ts(4, 18), True, "远程核验照片/检查通过")

    with db.txn() as conn:
        a_repairs = conn.execute("SELECT * FROM repairs WHERE id LIKE 'RP-RPA-%'").fetchall()
        b_repairs = conn.execute("SELECT * FROM repairs WHERE id LIKE 'RP-RPB-%'").fetchall()
        a_weight = conn.execute(
            "SELECT COALESCE(SUM(weight_gram),0) n FROM repair_calendar_entries WHERE repair_id LIKE 'RP-RPA-%'").fetchone()["n"]
        b_weight = conn.execute(
            "SELECT COALESCE(SUM(weight_gram),0) n FROM repair_calendar_entries WHERE repair_id LIKE 'RP-RPB-%'").fetchone()["n"]
        b_pack = conn.execute(
            "SELECT COALESCE(SUM(packaging_gram),0) n FROM repair_calendar_entries WHERE repair_id LIKE 'RP-RPB-%'").fetchone()["n"]
        b_labor = conn.execute(
            "SELECT COALESCE(SUM(customer_labor_hours),0) n FROM repair_calendar_entries WHERE repair_id LIKE 'RP-RPB-%'").fetchone()["n"]
        a_done = sum(1 for r in a_repairs if r["status"] == "REPAIRED")
        b_done = sum(1 for r in b_repairs if r["status"] == "REPAIRED")
        b_pending = [r["id"] for r in b_repairs if r["status"] == "MODULE_DELIVERED_PENDING_INSTALL"]

    s.log(domain.scn_ts(8, 17), "20 人双路径演算完成",
          {"整件组完成": a_done, "自助组完成": b_done, "自助组待反馈(不算修好)": b_pending})
    s.check("整件寄回组 10 人全部 REPAIRED", a_done == 10, a_done)
    s.check("寄模块组仅 8 人完成；2 人只签收未反馈，不标修好", b_done == 8 and len(b_pending) == 2,
            {"done": b_done, "pending": b_pending})
    # 题目 20 人口径：整件 20 件 × 1000g × 2 程 = 40000g；本半组 10 人即 20000g
    s.check("整件组累计运输本体 20000g（10人×1000g×2程；20人口径即题目 40000g）", a_weight == 20000, a_weight)
    # 题目 20 枚卡扣口径：20×10g=200g；本半组寄出 10 枚 = 100g
    s.check("寄模块组累计运输本体 100g（10枚×10g 单程；20枚口径即题目 200g）", b_weight == 100, b_weight)
    s.check("包装重量另记（不计入运输本体）", b_pack == 60, b_pack)
    s.check("自助组顾客实际工时 8人×4小时=32 小时，不写成服务零成本", b_labor == 32.0, b_labor)
    a0 = repair.repair_detail("RP-RPA-01")
    legs = {cl["leg"]: cl["duration_days"] for cl in a0["calendar"]}
    s.check("整件路径时长=去程3+店内1+回程3=7日",
            legs["CUSTOMER_TO_SHOP"] == 3 and legs["SHOP_REPAIR"] == 1 and legs["SHOP_TO_CUSTOMER"] == 3, legs)
    b1 = repair.repair_detail("RP-RPB-01")
    blegs = {cl["leg"]: cl for cl in b1["calendar"]}
    s.check("自助路径=模块单程2日 + 顾客安装半日(4h)，无回程运整件",
            blegs["MODULE_OUTBOUND"]["duration_days"] == 2 and blegs["CUSTOMER_INSTALL"]["customer_labor_hours"] == 4.0
            and "SHOP_TO_CUSTOMER" not in blegs, blegs)
    sample = repair.repair_detail("RP-RPB-01")
    s.check("完成单绑定原商品本体编号、实际用件与检查全 PASS、30 日保障",
            sample["unit"]["serial_no"] == "SN-RPB-0001" and len(sample["parts"]) == 1
            and sample["totals"]["checks_all_pass"] and len(sample["guarantees"]) == 1,
            {"serial": sample["unit"]["serial_no"], "parts": len(sample["parts"])})
    s.check("未反馈单无保障单（未确认修复不起算保障）",
            all(len(repair.repair_detail(r)["guarantees"]) == 0 for r in b_pending), b_pending)
    rc = repair.repair_reconcile()
    s.check("维修域对账通过", rc["ok"], [x for x in rc["checks"] if not x["ok"]])
    return s.result({"shop_path": {"done": a_done, "transit_gram": a_weight, "days_each": 7},
                     "self_path": {"done": b_done, "not_repaired_pending": b_pending,
                                   "transit_gram": b_weight, "packaging_gram": b_pack,
                                   "customer_labor_hours": b_labor, "days_each": "2 运输 + 0.5 安装"}})


# ================================================================ 2. 同型号不同批次卡扣·获批兼容 vs 拒绝

def scenario_cross_batch() -> dict[str, Any]:
    tag = "repair-cross-batch"
    purge_repair_tag(tag)
    c = ctx(tag)
    make_module_dir(tag, c["module_id"])
    make_whole_product(tag, c["whole"])
    make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    make_module_sku(tag, c["clip_b"], c["module_id"], "B2026B", stock=5)
    make_module_sku(tag, c["clip_x"], c["module_id"], "B-NOPE", stock=5)
    ensure_users([("scn_cb", "actor_cb", "顾客·跨批次")])
    repair.approve_compatibility(c["clip_a"], c["clip_b"], "u_admin", "跨批次尺寸材质等效，批准",
                                 domain.scn_ts(0, 7), run_id=tag)
    s = Script(tag, "同型号不同批次卡扣：获批兼容可替代，未获批拒绝",
               "B2026A 原批次缺货时可用获批的 B2026B；未获批准的 B-NOPE 一律拒绝替代，不自动猜。")

    rid = open_clip_repair(tag, "RP-CB-1", "scn_cb", "O-CB-1", "SN-CB-0001",
                           c["module_id"], c["whole"], wanted_sku=c["clip_b"])
    d = repair.repair_detail(rid)
    s.check("B2026B 命中获批兼容关系", d["diagnoses"][0]["compatibility_id"] is not None
            and d["diagnoses"][0]["expected_sku_key"] == c["clip_b"], d["diagnoses"][0])
    repair.choose_protocol(rid, "MODULE_SELF_SERVICE", "scn_cb", True, "愿意自助", ts=domain.scn_ts(0, 16))
    repair.ship_module_to_customer(rid, "u_zhao", domain.scn_ts(1, 9), domain.scn_ts(3, 9))
    repair.submit_self_install_checks(rid, "scn_cb", domain.scn_ts(3, 13), domain.scn_ts(3, 17), INSTALL_PASS)
    out = repair.remote_verify(rid, "u_zhou", domain.scn_ts(3, 18), True, "跨批次卡扣安装合格")
    s.check("获批跨批次替代完成修复并出具保障",
            out["status"] == "REPAIRED" and out["parts"][0]["sku_key"] == c["clip_b"], out["parts"])

    # 未获批替代：诊断阶段直接抛 COMPAT_NOT_APPROVED
    make_sb_order(tag, "O-CB-2", "scn_cb", "SN-CB-0002", domain.scn_ts(-6, 10), c["whole"])
    repair.apply_repair("scn_cb", "O-CB-2", "U-O-CB-2", "SN-CB-0002",
                        [{"phenomenon_code": "CLIP_LOOSE", "description": "卡扣松动"}], "图片说明",
                        run_id=tag, repair_id="RP-CB-2")
    repair.cs_check_repair("RP-CB-2", "PASS", "u_chen", "通过", domain.scn_ts(0, 10))
    blocked = None
    try:
        repair.technician_diagnose("RP-CB-2", "u_zhou", [{
            "module_id": c["module_id"], "phenomenon_code": "CLIP_LOOSE", "phenomenon_desc": "松动",
            "image_note": "图", "check_findings": CLIP_PASS, "wanted_sku": c["clip_x"]}], domain.scn_ts(0, 14))
    except repair.RepairError as e:
        blocked = {"code": e.code}
    s.check("未获批准的 B-NOPE 替代被 COMPAT_NOT_APPROVED 拦截",
            blocked and blocked["code"] == "COMPAT_NOT_APPROVED", blocked)
    s.check("被拒替代没有产生任何模块预留",
            len(repair.repair_detail("RP-CB-2")["reservations"]) == 0,
            repair.repair_detail("RP-CB-2")["reservations"])
    rc = repair.repair_reconcile()
    s.check("维修域对账通过", rc["ok"], [x for x in rc["checks"] if not x["ok"]])
    return s.result({"approved_substitute": c["clip_b"], "rejected_substitute": c["clip_x"]})


# ================================================================ 3. 只收到半套模块

def scenario_half_packet() -> dict[str, Any]:
    tag = "repair-half-packet"
    purge_repair_tag(tag)
    c = ctx(tag)
    make_module_dir(tag, c["module_id"])
    make_whole_product(tag, c["whole"])
    make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    ensure_users([("scn_hp", "actor_hp", "顾客·半套")])
    s = Script(tag, "只收到半套模块：故障位未全部修复不能确认完成",
               "两个卡扣位故障、应寄两枚模块；实际只出库一枚（半套）。系统以齐套守卫拒绝确认完成。")
    rid = open_clip_repair(tag, "RP-HP-1", "scn_hp", "O-HP-1", "SN-HP-0001",
                           c["module_id"], c["whole"], n_modules=2)
    repair.choose_protocol(rid, "MODULE_SELF_SERVICE", "scn_hp", True, "愿意自助", ts=domain.scn_ts(0, 16))
    # 合规释放第二枚预留（同步库存桶+台账），仅寄出第一枚 → 半套
    with db.txn() as conn:
        rsvs = conn.execute("SELECT * FROM repair_reservations WHERE repair_id=? ORDER BY id", (rid,)).fetchall()
        second = rsvs[1]
        domain.stock_move(conn, second["sku_key"], d_reserved=-1, reason="REPAIR_RESERVE_RELEASE",
                          ref_type="repair_reservation", ref_id=second["id"], actor_id="u_zhao",
                          note="半套：第二枚模块本次不寄出，合规释放预留回可售",
                          ts=domain.scn_ts(1, 8), run_id=tag)
        conn.execute("UPDATE repair_reservations SET status='RELEASED', released_at=? WHERE id=?",
                     (domain.scn_ts(1, 8), second["id"]))
    repair.ship_module_to_customer(rid, "u_zhao", domain.scn_ts(1, 9), domain.scn_ts(3, 9))
    repair.submit_self_install_checks(rid, "scn_hp", domain.scn_ts(3, 13), domain.scn_ts(3, 17), INSTALL_PASS)
    blocked = None
    try:
        repair.remote_verify(rid, "u_zhou", domain.scn_ts(3, 18), True, "试图在半套情况下确认")
    except repair.RepairError as e:
        blocked = {"code": e.code, "extra": e.extra}
    s.check("半套模块确认完成被 MODULE_SET_INCOMPLETE 拦截",
            blocked is not None and blocked["code"] == "MODULE_SET_INCOMPLETE", blocked)
    s.check("半套情况下维修单不被标 REPAIRED", repair.repair_detail(rid)["status"] != "REPAIRED",
            repair.repair_detail(rid)["status"])
    rc = repair.repair_reconcile()
    s.check("维修域对账通过（未产生违规完成单）", rc["ok"], [x for x in rc["checks"] if not x["ok"]])
    return s.result({"blocked": blocked})


# ================================================================ 4. 模块已装但确认丢失

def scenario_confirmation_lost() -> dict[str, Any]:
    tag = "repair-confirm-lost"
    purge_repair_tag(tag)
    c = ctx(tag)
    make_module_dir(tag, c["module_id"])
    make_whole_product(tag, c["whole"])
    make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    ensure_users([("scn_cl", "actor_cl", "顾客·确认丢失")])
    s = Script(tag, "模块已装但确认丢失：用件已发生，未核验不得办结",
               "顾客已实际换装（用件落账）但远程核验动作缺失；补回核验后才确认修复并起算保障。")
    rid = open_clip_repair(tag, "RP-CL-1", "scn_cl", "O-CL-1", "SN-CL-0001", c["module_id"], c["whole"])
    repair.choose_protocol(rid, "MODULE_SELF_SERVICE", "scn_cl", True, "愿意", ts=domain.scn_ts(0, 16))
    repair.ship_module_to_customer(rid, "u_zhao", domain.scn_ts(1, 9), domain.scn_ts(3, 9))
    repair.submit_self_install_checks(rid, "scn_cl", domain.scn_ts(3, 13), domain.scn_ts(3, 17), INSTALL_PASS)
    mid = repair.repair_detail(rid)
    s.check("已安装有用件但缺远程核验时为 AWAIT_REMOTE_VERIFY（非 REPAIRED、无保障）",
            mid["status"] == "AWAIT_REMOTE_VERIFY" and len(mid["parts"]) == 1 and len(mid["guarantees"]) == 0,
            {"status": mid["status"], "parts": len(mid["parts"])})
    done = repair.remote_verify(rid, "u_zhou", domain.scn_ts(4, 10), True, "补回远程核验，确认到位")
    s.check("补回核验后才 REPAIRED 并自该时刻起算 30 日保障",
            done["status"] == "REPAIRED" and done["guarantees"][0]["confirmed_at"] == domain.scn_ts(4, 10),
            {"status": done["status"], "confirmed_at": done["guarantees"][0]["confirmed_at"]})
    rc = repair.repair_reconcile()
    s.check("维修域对账通过", rc["ok"], [x for x in rc["checks"] if not x["ok"]])
    return s.result({"completed_at": done["completed_at"]})


# ================================================================ 5. 原件已退款又申请保修

def scenario_refunded_then_warranty() -> dict[str, Any]:
    tag = "repair-refunded-warranty"
    purge_repair_tag(tag)
    c = ctx(tag)
    make_module_dir(tag, c["module_id"])
    make_whole_product(tag, c["whole"])
    make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    ensure_users([("scn_rw", "actor_rw", "顾客·退款后保修")])
    s = Script(tag, "原件已退款又申请保修：维修单与原售后案件彼此可解释",
               "先完成退货退款（原 RMA COMPLETED），再就同本体申请保内维修；维修单关联原 RMA，保障不重置原购买期限。")
    oid, uid = make_sb_order(tag, "O-RW-1", "scn_rw", "SN-RW-0001", domain.scn_ts(-20, 10), c["whole"])
    rma_id = "RMA-RW-1"
    domain.apply_rma("scn_rw", oid, [uid], "RETURN_REFUND", "原件故障申请退款",
                     ts=domain.scn_ts(-18, 9), run_id=tag, rma_id=rma_id)
    domain.cs_decide(rma_id, "APPROVE", "u_chen", "批准退款", domain.scn_ts(-18, 10))
    domain.register_return_handover(rma_id, "RT-RW-1", "scn_rw", domain.scn_ts(-17, 9))
    shp = _shipment_id(rma_id, "RT-RW-1")
    domain.arrive_return_shipment(shp, "u_wang", domain.scn_ts(-16, 9))
    iid = domain.rma_detail(rma_id)["items"][0]["id"]
    domain.submit_inspection(rma_id, [{"item_id": iid, "result": "PASS"}], "u_wang", domain.scn_ts(-16, 10))
    rf = domain.rma_detail(rma_id)["refunds"][0]["id"]
    domain.submit_refund(rf, "u_qian", "SUCCESS", domain.scn_ts(-16, 11))
    s.check("原售后案件已退款办结", domain.rma_detail(rma_id)["status"] == "COMPLETED",
            domain.rma_detail(rma_id)["status"])

    rid = "RP-RW-1"
    r = repair.apply_repair("scn_rw", oid, uid, "SN-RW-0001",
                            [{"phenomenon_code": "CLIP_BROKEN", "description": "退款换新后新件卡扣断裂"}],
                            "图片说明：断裂位", run_id=tag, repair_id=rid, rma_id=rma_id)
    s.check("维修单关联原售后案件，彼此可解释", r["rma_id"] == rma_id, {"rma_id": r["rma_id"]})
    repair.cs_check_repair(rid, "PASS", "u_chen", "核验本体编号与原案件一致，受理保内维修", domain.scn_ts(-15, 9))
    repair.technician_diagnose(rid, "u_zhou", [{
        "module_id": c["module_id"], "phenomenon_code": "CLIP_BROKEN", "phenomenon_desc": "断裂",
        "image_note": "图", "check_findings": CLIP_PASS}], domain.scn_ts(-15, 10))
    repair.choose_protocol(rid, "MODULE_SELF_SERVICE", "scn_rw", True, "愿意", ts=domain.scn_ts(-15, 11))
    repair.ship_module_to_customer(rid, "u_zhao", domain.scn_ts(-14, 9), domain.scn_ts(-12, 9))
    repair.submit_self_install_checks(rid, "scn_rw", domain.scn_ts(-12, 13), domain.scn_ts(-12, 17), INSTALL_PASS)
    done = repair.remote_verify(rid, "u_zhou", domain.scn_ts(-12, 18), True, "核验通过")
    g = done["guarantees"][0]
    s.check("保障自本次修复确认起算 30 日，且不重置整件原购买期限",
            g["confirmed_at"] == domain.scn_ts(-12, 18) and done["order"]["created_at"] < g["confirmed_at"],
            {"confirmed_at": g["confirmed_at"], "order_created": done["order"]["created_at"]})
    rc = repair.repair_reconcile()
    s.check("维修域对账通过", rc["ok"], [x for x in rc["checks"] if not x["ok"]])
    return s.result({"rma_id": rma_id, "repair_id": rid, "guarantee_confirmed_at": g["confirmed_at"]})


# ================================================================ 6. 第 30 日边界 + 其他模块另认范围

def scenario_day30_boundary() -> dict[str, Any]:
    tag = "repair-day30"
    purge_repair_tag(tag)
    c = ctx(tag)
    make_module_dir(tag, c["module_id"])
    make_whole_product(tag, c["whole"])
    make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=8)
    ensure_users([("scn_d30", "actor_d30", "顾客·第30日")])
    s = Script(tag, "修复保障第 30 日边界：当天可受理，次日超窗；其他模块另认范围",
               "保障自修复确认起算 30 日（含第 30 日）。同症状当天受理、第 31 日拒绝；不同模块故障另认范围。")
    rid = open_clip_repair(tag, "RP-D30-1", "scn_d30", "O-D30-1", "SN-D30-0001",
                           c["module_id"], c["whole"], phenomenon="CLIP_LOOSE")
    repair.choose_protocol(rid, "MODULE_SELF_SERVICE", "scn_d30", True, "愿意", ts=domain.scn_ts(0, 16))
    repair.ship_module_to_customer(rid, "u_zhao", domain.scn_ts(1, 9), domain.scn_ts(3, 9))
    repair.submit_self_install_checks(rid, "scn_d30", domain.scn_ts(3, 13), domain.scn_ts(3, 17), INSTALL_PASS)
    done = repair.remote_verify(rid, "u_zhou", domain.scn_ts(3, 18), True, "确认")
    g = done["guarantees"][0]
    confirm_dt, expire_dt = domain.parse_ts(g["confirmed_at"]), domain.parse_ts(g["expire_at"])
    s.check("expire = 确认时刻 + 30 日", (expire_dt - confirm_dt).days == 30,
            {"confirmed": g["confirmed_at"], "expire": g["expire_at"]})

    c1 = repair.file_guarantee_claim(g["id"], "scn_d30", "CLIP_LOOSE 同症状再次出现", ts=g["expire_at"])
    s.check("同症状标记为候选", c1["same_symptom_candidate"] == 1, c1)
    v1 = repair.decide_guarantee_claim(c1["id"], "u_zhou", "SAME_SYMPTOM_CONFIRMED", "第30日核实同症状", g["expire_at"])
    s.check("第 30 日当天受理复核", v1["status"] == "ACCEPTED_RECHECK", v1["status"])

    day31 = (expire_dt + timedelta(days=1)).isoformat(timespec="seconds")
    c2 = repair.file_guarantee_claim(g["id"], "scn_d30", "CLIP_LOOSE 又松了", ts=day31)
    blocked = None
    try:
        repair.decide_guarantee_claim(c2["id"], "u_zhou", "SAME_SYMPTOM_CONFIRMED", "超窗仍想认保", day31)
    except repair.RepairError as e:
        blocked = {"code": e.code}
    s.check("第 31 日同症状被 OUT_OF_WINDOW 拦截", blocked and blocked["code"] == "OUT_OF_WINDOW", blocked)
    v2 = repair.decide_guarantee_claim(c2["id"], "u_zhou", "OUT_OF_WINDOW", "已超 30 日窗口，转常规维修", day31)
    s.check("超窗申请以 OUT_OF_WINDOW 结案", v2["verdict"] == "OUT_OF_WINDOW", v2["verdict"])

    c3 = repair.file_guarantee_claim(g["id"], "scn_d30", "盒体铰链 HINGE 故障（非卡扣）", ts=g["expire_at"])
    s.check("非卡扣症状不作为同症状候选", c3["same_symptom_candidate"] == 0, c3)
    v3 = repair.decide_guarantee_claim(c3["id"], "u_zhou", "OTHER_MODULE_FAULT", "铰链属其他模块，另认维修范围",
                                       g["expire_at"])
    s.check("其他模块故障标记 OTHER_SCOPE，不占卡扣保障", v3["status"] == "OTHER_SCOPE", v3)
    rc = repair.repair_reconcile()
    s.check("维修域对账通过", rc["ok"], [x for x in rc["checks"] if not x["ok"]])
    return s.result({"day30": "ACCEPTED", "day31": "OUT_OF_WINDOW", "other_module": "OTHER_SCOPE"})


# ================================================================ 7. 自助失败·异议·技师接管·获批返店

def scenario_dispute_takeover() -> dict[str, Any]:
    tag = "repair-dispute"
    purge_repair_tag(tag)
    c = ctx(tag)
    make_module_dir(tag, c["module_id"])
    make_whole_product(tag, c["whole"])
    make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    ensure_users([("scn_dp", "actor_dp", "顾客·异议")])
    s = Script(tag, "装不上/配件错号/本体损坏：异议保护与非原技师接管返店",
               "顾客自助装不上并报配件错号；原技师不能自审或改反馈，资金核查前保持保护；非原技师接管并经批准返店。")
    rid = open_clip_repair(tag, "RP-DP-1", "scn_dp", "O-DP-1", "SN-DP-0001", c["module_id"], c["whole"])
    repair.choose_protocol(rid, "MODULE_SELF_SERVICE", "scn_dp", True, "愿意", ts=domain.scn_ts(0, 16))
    repair.ship_module_to_customer(rid, "u_zhao", domain.scn_ts(1, 9), domain.scn_ts(3, 9))
    fail_checks = [{"step_code": "LOOK", "result": "PASS"},
                   {"step_code": "PRESS", "result": "FAIL", "evidence_note": "推不到位"},
                   {"step_code": "CLOSE", "result": "FAIL", "evidence_note": "无法扣合"},
                   {"step_code": "PHOTO", "result": "PASS"}]
    repair.submit_self_install_checks(rid, "scn_dp", domain.scn_ts(3, 13), domain.scn_ts(3, 17), fail_checks)
    r = repair.open_dispute(rid, "scn_dp", "WRONG_MODULE",
                            "收到的卡扣编号与指引不符，按指引装不上，本体卡槽未见损坏", domain.scn_ts(3, 18))
    s.check("异议开启后资金保持 HELD（未核不结束退款占用/不扣款）", r["fund_state"] == "HELD", r["fund_state"])
    b1 = b2 = None
    try:
        repair.takeover_self_failure(rid, "u_zhou", domain.scn_ts(4, 9))
    except repair.RepairError as e:
        b1 = e.code
    try:
        repair.resolve_dispute(rid, "u_zhou", "RESOLVED", "原技师想自行改掉顾客反馈", domain.scn_ts(4, 9))
    except repair.RepairError as e:
        b2 = e.code
    s.check("原技师接管与自审均被 HANDLER_CONFLICT 拦截",
            b1 == "HANDLER_CONFLICT" and b2 == "HANDLER_CONFLICT", {"takeover": b1, "resolve": b2})

    new = repair.takeover_self_failure(rid, "u_wu", domain.scn_ts(4, 10), "非原技师接管，保留顾客原始反馈")
    s.check("非原技师接管生成返店维修单且资金仍 HELD",
            new["takeover_from_repair_id"] == rid and new["fund_state"] == "HELD",
            {"from": new["takeover_from_repair_id"], "fund": new["fund_state"]})
    appr = repair.approve_return_to_shop(new["id"], "u_chen", domain.scn_ts(4, 11), "经批准返店，不再向顾客扣款")
    s.check("返店处理经批准留痕", appr["adjustment_id"] is not None, appr["adjustment_id"])
    taken = repair.complete_takeover_in_shop(new["id"], "u_wu", domain.scn_ts(5, 9), domain.scn_ts(6, 9),
                                             domain.scn_ts(6, 14), domain.scn_ts(9, 14), domain.scn_ts(9, 15))
    s.check("接管返店单实际用件并确认修复，出具新保障",
            taken["status"] == "REPAIRED" and len(taken["parts"]) == 1 and len(taken["guarantees"]) == 1,
            {"status": taken["status"], "parts": len(taken["parts"])})
    resolved = repair.resolve_dispute(rid, "u_wu", "RESOLVED",
                                      "核查为配件批次公差导致错号，返店更换合格卡扣，不再扣款，原尝试与反馈留存",
                                      domain.scn_ts(9, 16))
    s.check("核查后才解除资金保护，顾客反馈原样保留",
            resolved["fund_state"] == "RELEASED"
            and resolved["disputes"][0]["customer_report"].startswith("收到的卡扣"),
            {"fund": resolved["fund_state"]})
    rc = repair.repair_reconcile()
    s.check("维修域对账通过", rc["ok"], [x for x in rc["checks"] if not x["ok"]])
    return s.result({"takeover_repair": new["id"], "fund_final": resolved["fund_state"]})


REPAIR_SCENARIO_KEYS = [
    "repair-20-clip", "repair-cross-batch", "repair-half-packet", "repair-confirm-lost",
    "repair-refunded-warranty", "repair-day30", "repair-dispute",
]

REPAIR_RUNNERS = {
    "repair-20-clip": scenario_repair_20_clip,
    "repair-cross-batch": scenario_cross_batch,
    "repair-half-packet": scenario_half_packet,
    "repair-confirm-lost": scenario_confirmation_lost,
    "repair-refunded-warranty": scenario_refunded_then_warranty,
    "repair-day30": scenario_day30_boundary,
    "repair-dispute": scenario_dispute_takeover,
}

REPAIR_META = {
    "repair-20-clip": ("20 卡扣双路径（7日/40000g 对照 2.5日/200g）", "真实日历、运输重量、顾客工时；未反馈不标修好"),
    "repair-cross-batch": ("跨批次卡扣兼容", "获批 B2026B 可替代，未获批 B-NOPE 拒绝"),
    "repair-half-packet": ("只收到半套模块", "齐套守卫：故障位未全修不能确认"),
    "repair-confirm-lost": ("模块已装但确认丢失", "用件已发生，缺核验不办结，补核验才起保障"),
    "repair-refunded-warranty": ("原件退款后又申请保修", "维修单关联原 RMA，保障不重置原购买期限"),
    "repair-day30": ("第30日保障边界", "当天受理/次日超窗/其他模块另认范围"),
    "repair-dispute": ("自助失败异议与接管", "原技师冲突、资金保护、非原技师获批返店"),
}
