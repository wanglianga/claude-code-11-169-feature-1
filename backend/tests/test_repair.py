"""保内维修 / 修复保障领域不变量测试（复用 repair_scenarios 的自包含剧本数据辅助）。"""
import pytest

from app import db, domain, repair, repair_scenarios as rs


def _run(tag: str):
    return rs.REPAIR_RUNNERS[tag]()


def test_repair_scenarios_all_pass():
    for key in rs.REPAIR_SCENARIO_KEYS:
        r = _run(key)
        assert r["ok"], (key, r.get("error"), [c for c in r.get("checks", []) if not c["ok"]])


def test_incomplete_diagnosis_must_supplement_not_guess():
    tag = "unit-supplement"
    rs.purge_repair_tag(tag)
    c = rs.ctx(tag)
    rs.make_module_dir(tag, c["module_id"])
    rs.make_whole_product(tag, c["whole"])
    rs.make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    rs.ensure_users([("u_sup", "u_sup", "补证顾客")])
    rs.make_sb_order(tag, "O-SUP-1", "u_sup", "SN-SUP-0001", domain.scn_ts(-6, 10), c["whole"])
    repair.apply_repair("u_sup", "O-SUP-1", "U-O-SUP-1", "SN-SUP-0001",
                        [{"phenomenon_code": "CLIP_LOOSE", "description": "松动"}], "图片",
                        run_id=tag, repair_id="RP-SUP-1")
    repair.cs_check_repair("RP-SUP-1", "PASS", "u_chen", "ok", domain.scn_ts(0, 10))
    # 只做一个检查步骤（必填 4 个）→ 退回补证，且不产生预留
    repair.technician_diagnose("RP-SUP-1", "u_zhou", [{
        "module_id": c["module_id"], "phenomenon_code": "CLIP_LOOSE", "phenomenon_desc": "松动",
        "image_note": "图", "check_findings": [{"step_code": "LOOK", "result": "PASS"}]}], domain.scn_ts(0, 14))
    d = repair.repair_detail("RP-SUP-1")
    assert d["status"] == "NEED_SUPPLEMENT"
    assert d["reservations"] == []
    # 补证后可重新确认
    repair.customer_supplement("RP-SUP-1", "u_sup",
                               [{"phenomenon_code": "CLIP_LOOSE", "description": "补充完整现象"}], "补充图片",
                               domain.scn_ts(1, 9))
    repair.technician_diagnose("RP-SUP-1", "u_zhou", [{
        "module_id": c["module_id"], "phenomenon_code": "CLIP_LOOSE", "phenomenon_desc": "松动",
        "image_note": "图", "check_findings": rs.CLIP_PASS}], domain.scn_ts(1, 10))
    assert repair.repair_detail("RP-SUP-1")["status"] == "DIAGNOSED_READY"


def test_unapproved_compatibility_rejected():
    tag = "unit-compat"
    rs.purge_repair_tag(tag)
    c = rs.ctx(tag)
    rs.make_module_dir(tag, c["module_id"])
    rs.make_whole_product(tag, c["whole"])
    rs.make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    rs.make_module_sku(tag, c["clip_x"], c["module_id"], "B-NOPE", stock=5)
    rs.ensure_users([("u_cp", "u_cp", "兼容顾客")])
    rs.make_sb_order(tag, "O-CP-1", "u_cp", "SN-CP-0001", domain.scn_ts(-6, 10), c["whole"])
    repair.apply_repair("u_cp", "O-CP-1", "U-O-CP-1", "SN-CP-0001",
                        [{"phenomenon_code": "CLIP_LOOSE", "description": "松动"}], "图片",
                        run_id=tag, repair_id="RP-CP-1")
    repair.cs_check_repair("RP-CP-1", "PASS", "u_chen", "ok", domain.scn_ts(0, 10))
    with pytest.raises(repair.RepairError) as ei:
        repair.technician_diagnose("RP-CP-1", "u_zhou", [{
            "module_id": c["module_id"], "phenomenon_code": "CLIP_LOOSE", "phenomenon_desc": "松动",
            "image_note": "图", "check_findings": rs.CLIP_PASS, "wanted_sku": c["clip_x"]}], domain.scn_ts(0, 14))
    assert ei.value.code == "COMPAT_NOT_APPROVED"
    assert repair.repair_detail("RP-CP-1")["reservations"] == []


def test_serial_mismatch_rejected_at_apply():
    tag = "unit-serial"
    rs.purge_repair_tag(tag)
    c = rs.ctx(tag)
    rs.make_module_dir(tag, c["module_id"])
    rs.make_whole_product(tag, c["whole"])
    rs.make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    rs.ensure_users([("u_sr", "u_sr", "本体编号顾客")])
    rs.make_sb_order(tag, "O-SR-1", "u_sr", "SN-SR-0001", domain.scn_ts(-6, 10), c["whole"])
    with pytest.raises(repair.RepairError) as ei:
        repair.apply_repair("u_sr", "O-SR-1", "U-O-SR-1", "SN-WRONG",
                            [{"phenomenon_code": "CLIP_LOOSE", "description": "松动"}], "图片", run_id=tag)
    assert ei.value.code == "SERIAL_MISMATCH"


def test_self_service_requires_capability_confirm():
    tag = "unit-cap"
    rs.purge_repair_tag(tag)
    c = rs.ctx(tag)
    rs.make_module_dir(tag, c["module_id"])
    rs.make_whole_product(tag, c["whole"])
    rs.make_module_sku(tag, c["clip_a"], c["module_id"], "B2026A", stock=5)
    rs.ensure_users([("u_cap", "u_cap", "能力确认顾客")])
    rid = rs.open_clip_repair(tag, "RP-CAP-1", "u_cap", "O-CAP-1", "SN-CAP-0001", c["module_id"], c["whole"])
    with pytest.raises(repair.RepairError) as ei:
        repair.choose_protocol(rid, "MODULE_SELF_SERVICE", "u_cap", False, None, domain.scn_ts(0, 16))
    assert ei.value.code == "CAPABILITY_REQUIRED"


def test_guarantee_window_day30_accepted_day31_rejected():
    r = _run("repair-day30")
    assert r["ok"]
    assert r["final"]["day30"] == "ACCEPTED"
    assert r["final"]["day31"] == "OUT_OF_WINDOW"
    assert r["final"]["other_module"] == "OTHER_SCOPE"


def test_dispute_original_technician_conflict_and_fund_held():
    r = _run("repair-dispute")
    assert r["ok"]
    # 原技师接管/自审冲突、资金保护、非原技师接管均在剧本断言内；这里复核最终资金解除
    assert r["final"]["fund_final"] == "RELEASED"


def test_20_clip_exact_weight_labor_and_no_false_completion():
    r = _run("repair-20-clip")
    f = r["final"]
    # 整件 10 人半组 20000g（题目 20 人口径 40000g）；自助半组 100g（题目 20 枚口径 200g）
    assert f["shop_path"]["transit_gram"] == 20000
    assert f["self_path"]["transit_gram"] == 100
    assert f["self_path"]["packaging_gram"] == 60          # 包装另记
    assert f["self_path"]["customer_labor_hours"] == 32.0  # 8 人 × 4h，非零成本
    assert f["self_path"]["done"] == 8
    assert len(f["self_path"]["not_repaired_pending"]) == 2  # 未反馈 2 人不标修好


def test_reconcile_includes_repair_checks_and_passes():
    _run("repair-20-clip")
    rep = repair.repair_reconcile()
    assert rep["ok"], [x for x in rep["checks"] if not x["ok"]]
    # 主对账已并入维修域检查
    full = domain.reconcile()
    names = [x["name"] for x in full["checks"]]
    assert any("保障30日窗口" in n for n in names)
    assert full["ok"]
