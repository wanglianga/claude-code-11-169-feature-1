#!/usr/bin/env python3
"""对正在运行的服务做端到端验证：静态 SPA、账号登录、全部演练剧本 API、
以及一条真实 HTTP 角色协作流程（顾客补证申请→客服批准预留→交寄→到场→验收→补发→妥投）。

用法：
    cd backend
    .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000   # 另开终端
    .venv/bin/python scripts/verify_e2e.py
"""
import re
import sys

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
PW = "demo123"
ACCOUNTS = {
    "lin": "customer", "he": "customer", "cs01": "cs", "wh01": "warehouse",
    "wh02": "warehouse", "fin01": "finance", "dp01": "dispatch",
    "tech01": "technician", "tech02": "technician", "admin": "admin",
}
failures: list[str] = []


def check(name: str, ok: bool, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail if not ok else ''}")
    if not ok:
        failures.append(f"{name}: {detail}")


def login(c: httpx.Client, username: str) -> str:
    r = c.post(f"{BASE}/api/auth/login", json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def main() -> int:
    with httpx.Client(timeout=60) as c:
        # 1. 健康检查
        r = c.get(f"{BASE}/api/health")
        check("health", r.status_code == 200 and r.json()["ok"] is True, r.text)

        # 2. 前端静态托管与 SPA 深链接回退
        r = c.get(f"{BASE}/")
        check("GET / 返回 SPA index.html", r.status_code == 200 and 'id="root"' in r.text, f"{r.status_code}")
        m = re.search(r'src="(/assets/[^"]+\.js)"', r.text)
        check("index.html 引用构建 JS", bool(m), r.text[:200])
        if m:
            rj = c.get(f"{BASE}{m.group(1)}")
            check("构建资源 /assets/*.js 可访问", rj.status_code == 200 and len(rj.content) > 50000,
                  f"{rj.status_code} len={len(rj.content)}")
        r = c.get(f"{BASE}/drill")
        check("深链接 /drill 回退 index.html", r.status_code == 200 and 'id="root"' in r.text, str(r.status_code))
        r = c.get(f"{BASE}/cs")
        check("深链接 /cs 回退 index.html", r.status_code == 200 and 'id="root"' in r.text, str(r.status_code))

        # 3. 全部演示账号可登录且角色正确
        for username, role in ACCOUNTS.items():
            r = c.post(f"{BASE}/api/auth/login", json={"username": username, "password": PW})
            ok = r.status_code == 200 and r.json()["user"]["role"] == role
            check(f"账号 {username} 登录角色 {role}", ok, r.text[:200])
        r = c.post(f"{BASE}/api/auth/login", json={"username": "lin", "password": "wrong"})
        check("错误密码 401", r.status_code == 401, str(r.status_code))
        r = c.get(f"{BASE}/api/rmas")
        check("无令牌访问受保护 API 返回 401", r.status_code == 401, str(r.status_code))

        admin = auth(login(c, "admin"))

        # 4. 通过 HTTP 运行全部演练剧本
        r = c.post(f"{BASE}/api/drill/run-all", headers=admin)
        check("run-all 200", r.status_code == 200, r.text[:300])
        summaries = r.json().get("summaries", [])
        check("17 个剧本全部运行（10 退换货 + 7 保内维修）", len(summaries) == 17, f"n={len(summaries)}")
        for s in summaries:
            check(f"剧本通过 {s['key']} ({s['checks_passed']}/{s['checks_total']})", s["ok"], s.get("error") or "")

        # 5. 经典五日样例最终状态（经 HTTP 再跑一次，验证响应序列化）
        r = c.post(f"{BASE}/api/drill/run/canonical-five-days", headers=admin)
        body = r.json()
        f = body.get("final", {})
        check("五日样例 A 完成补发", f.get("rma_A") == "COMPLETED", str(f))
        check("五日样例 B 撤销", f.get("rma_B") == "CANCELLED", str(f))
        check("五日样例 C/D 均交付", f.get("order_C") == "DELIVERED" and f.get("order_D") == "DELIVERED", str(f))
        check("五日样例最终库存 1/0/1", f.get("inventory") == {"on_hand": 1, "reserved": 0, "quarantine": 1, "available": 1}, str(f.get("inventory")))

        # 6. 真实 HTTP 角色协作：lin 对未知交付日期订单补证申请换货
        lin = auth(login(c, "lin"))
        cs = auth(login(c, "cs01"))
        wh = auth(login(c, "wh01"))
        dp = auth(login(c, "dp01"))

        r = c.post(f"{BASE}/api/rmas", headers=lin, json={
            "order_id": "O-SEED-004", "unit_ids": ["U-L-SEED-004-1"], "type": "EXCHANGE"})
        check("未知交付日期无补证被 400 PROOF_REQUIRED",
              r.status_code == 400 and r.json().get("code") == "PROOF_REQUIRED", r.text[:200])

        r = c.post(f"{BASE}/api/rmas", headers=lin, json={
            "order_id": "O-SEED-004", "unit_ids": ["U-L-SEED-004-1"], "type": "EXCHANGE",
            "proof_text": "HTTP 验证补证：顺丰 SF-HTTP-004 于 2026-11-17 签收"})
        check("带补证申请成功", r.status_code == 200, r.text[:300])
        rid = r.json()["id"]
        item_id = r.json()["items"][0]["id"]

        r = c.post(f"{BASE}/api/rmas/{rid}/cs-decision", headers=lin, json={"decision": "APPROVE"})
        check("顾客调用客服端点被 403", r.status_code == 403, str(r.status_code))

        r = c.post(f"{BASE}/api/rmas/{rid}/cs-decision", headers=cs,
                   json={"decision": "APPROVE", "note": "HTTP 验证：补证有效，同款规格"})
        check("客服批准并预留", r.status_code == 200 and r.json()["reservations"][0]["status"] == "ACTIVE", r.text[:300])

        r = c.post(f"{BASE}/api/rmas/{rid}/return-handover", headers=lin, json={"tracking_no": "RT-HTTP-004"})
        check("顾客登记交寄", r.status_code == 200, r.text[:200])
        sid = r.json()["id"]

        r = c.post(f"{BASE}/api/sim/return-shipments/{sid}/arrive", headers=wh)
        check("仓管登记到场", r.status_code == 200, r.text[:200])

        r = c.post(f"{BASE}/api/rmas/{rid}/inspect", headers=wh,
                   json={"results": [{"item_id": item_id, "result": "PASS", "note": "HTTP 验证合格"}]})
        check("逐件验收合格 → REPLACEMENT_READY", r.status_code == 200 and r.json()["status"] == "REPLACEMENT_READY", r.text[:300])

        r = c.post(f"{BASE}/api/rmas/{rid}/ship-replacement", headers=dp, json={"tracking_no": "SF-HTTP-OUT-004"})
        check("补发岗真实发货", r.status_code == 200, r.text[:200])
        out_sid = r.json()["id"]
        r = c.post(f"{BASE}/api/sim/shipments/{out_sid}/deliver", headers=dp)
        check("承运妥投", r.status_code == 200, r.text[:200])

        r = c.get(f"{BASE}/api/rmas/{rid}", headers=lin)
        check("换货单最终 COMPLETED 且预留 CONSUMED",
              r.json()["status"] == "COMPLETED" and r.json()["reservations"][0]["status"] == "CONSUMED",
              r.text[:300])

        # 7. 保内维修 / 修复保障 HTTP 角色协作（lin 的小收纳盒 O-SEED-006，卡扣自助路径）
        tech = auth(login(c, "tech01"))
        tech2 = auth(login(c, "tech02"))

        r = c.get(f"{BASE}/api/repair/modules", headers=lin)
        check("可维修模块清单含无电无工具卡扣 M-CLIP",
              r.status_code == 200 and any(m["module_id"] == "M-CLIP" and m["self_service_allowed"] for m in r.json()),
              r.text[:200])

        # 本体编号不一致应 400
        r = c.post(f"{BASE}/api/repair/repairs", headers=lin, json={
            "order_id": "O-SEED-006", "unit_id": "U-L-SEED-006-1", "product_serial": "SN-WRONG",
            "symptoms": [{"phenomenon_code": "CLIP_LOOSE", "description": "卡扣松动"}],
            "image_note": "图片说明"})
        check("本体编号不一致 400 SERIAL_MISMATCH",
              r.status_code == 400 and r.json().get("code") == "SERIAL_MISMATCH", r.text[:200])

        r = c.post(f"{BASE}/api/repair/repairs", headers=lin, json={
            "order_id": "O-SEED-006", "unit_id": "U-L-SEED-006-1", "product_serial": "SN-SBMINI-0001",
            "symptoms": [{"phenomenon_code": "CLIP_LOOSE", "description": "盒盖卡扣松动自行弹开"}],
            "image_note": "照片说明：左上卡扣位松动"})
        check("维修申请成功", r.status_code == 200, r.text[:300])
        rpid = r.json()["id"]

        # 顾客不能行使客服职权
        check("顾客调用客服核验 403",
              c.post(f"{BASE}/api/repair/repairs/{rpid}/cs-check", headers=lin,
                     json={"decision": "PASS"}).status_code == 403, "")
        r = c.post(f"{BASE}/api/repair/repairs/{rpid}/cs-check", headers=cs,
                   json={"decision": "PASS", "note": "核购买与本体编号一致"})
        check("客服核购买通过 → 待技师诊断", r.status_code == 200 and r.json()["status"] == "AWAIT_TECH_DIAGNOSIS", r.text[:200])

        clip_steps = ["LOOK", "PRESS", "CLOSE", "PHOTO"]
        r = c.post(f"{BASE}/api/repair/repairs/{rpid}/diagnose", headers=tech, json={"diagnoses": [{
            "module_id": "M-CLIP", "phenomenon_code": "CLIP_LOOSE", "phenomenon_desc": "卡扣松动",
            "image_note": "技师图片说明",
            "check_findings": [{"step_code": s, "result": "PASS"} for s in clip_steps]}]})
        check("技师诊断确认（结构化现象+图片+检查齐全）",
              r.status_code == 200 and r.json()["status"] == "DIAGNOSED_READY", r.text[:300])

        # 自助协议未确认能力应 400
        r = c.post(f"{BASE}/api/repair/repairs/{rpid}/protocol", headers=lin,
                   json={"protocol": "MODULE_SELF_SERVICE", "capability_confirmed": False})
        check("未确认自助能力 400 CAPABILITY_REQUIRED",
              r.status_code == 400 and r.json().get("code") == "CAPABILITY_REQUIRED", r.text[:200])

        r = c.post(f"{BASE}/api/repair/repairs/{rpid}/protocol", headers=lin,
                   json={"protocol": "MODULE_SELF_SERVICE", "capability_confirmed": True,
                         "capability_note": "明确愿意且有能力"})
        check("选择寄模块自助并形成模块预留",
              r.status_code == 200 and r.json()["reservations"][0]["status"] == "ACTIVE", r.text[:300])

        r = c.post(f"{BASE}/api/repair/repairs/{rpid}/module-ship", headers=dp,
                   json={"handoff_ts": "2026-12-02T09:00:00+08:00", "delivered_ts": "2026-12-04T09:00:00+08:00"})
        check("模块真实出库（仅模块 10g，包装另记），签收≠完成",
              r.status_code == 200 and r.json()["status"] == "MODULE_DELIVERED_PENDING_INSTALL", r.text[:300])

        r = c.post(f"{BASE}/api/repair/repairs/{rpid}/self-install", headers=lin, json={
            "install_start_ts": "2026-12-04T13:00:00+08:00", "install_end_ts": "2026-12-04T17:00:00+08:00",
            "checks": [{"step_code": s, "result": "PASS"} for s in clip_steps]})
        check("顾客回填安装检查（半日 4 小时工时如实记账）",
              r.status_code == 200 and r.json()["totals"]["customer_labor_hours"] == 4.0, r.text[:300])

        r = c.post(f"{BASE}/api/repair/repairs/{rpid}/remote-verify", headers=tech,
                   json={"ts": "2026-12-05T10:00:00+08:00", "passed": True, "note": "远程核验通过"})
        check("远程核验通过 → REPAIRED 并起算 30 日保障",
              r.status_code == 200 and r.json()["status"] == "REPAIRED"
              and len(r.json()["guarantees"]) == 1
              and r.json()["guarantees"][0]["confirmed_at"] == "2026-12-05T10:00:00+08:00", r.text[:300])
        # 运输重量：模块单程 10g；完成单有用件、检查全 PASS
        check("维修单累计运输本体 10g、有用件、检查全 PASS",
              r.json()["totals"]["transit_weight_gram"] == 10
              and len(r.json()["parts"]) == 1 and r.json()["totals"]["checks_all_pass"] is True,
              str(r.json()["totals"]))

        # 第 30 日保障复核受理 + 第 31 日超窗
        gid = r.json()["guarantees"][0]["id"]
        expire = r.json()["guarantees"][0]["expire_at"]
        cl = c.post(f"{BASE}/api/repair/guarantees/{gid}/claims", headers=lin,
                    json={"reported_symptom": "CLIP_LOOSE 同症状再次出现"})
        check("同症状复核申请标记为候选", cl.status_code == 200 and cl.json()["same_symptom_candidate"] == 1, cl.text[:200])
        v = c.post(f"{BASE}/api/repair/claims/{cl.json()['id']}/decide", headers=tech,
                   json={"verdict": "SAME_SYMPTOM_CONFIRMED", "note": "第30日核实同症状", "ts": expire})
        check("第 30 日当天受理复核", v.status_code == 200 and v.json()["status"] == "ACCEPTED_RECHECK", v.text[:200])

        # 维修域专项对账 + 模块履历可查
        rr = c.get(f"{BASE}/api/repair/reconcile", headers=admin)
        check("维修域对账通过", rr.json().get("ok") is True,
              str([x for x in rr.json().get("checks", []) if not x["ok"]])[:400])
        mh = c.get(f"{BASE}/api/repair/module-history?module_id=M-CLIP", headers=admin)
        check("模块履历含本次实际用件", mh.status_code == 200 and any(x["repair_id"] == rpid for x in mh.json()), mh.text[:200])

        # 8. 全局对账（已并入维修域检查）
        r = c.get(f"{BASE}/api/ops/reconcile", headers=admin)
        rep = r.json()
        check("全局对账通过（含维修/保障检查）", rep.get("ok") is True,
              str([x for x in rep.get("checks", []) if not x["ok"]])[:500])

    print("\n" + ("=" * 60))
    if failures:
        print(f"VERIFY_FAILED: {len(failures)} 项失败")
        for f in failures:
            print(" -", f)
        return 1
    print("VERIFY_OK: HTTP 端到端验证全部通过（静态托管/鉴权/17 剧本/退换货+维修角色流程/对账）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
