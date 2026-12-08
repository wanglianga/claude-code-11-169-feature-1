"""保内维修 / 修复保障 HTTP 路由。所有动作委托 repair 领域服务，与演练剧本同一条代码路径。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import repair
from ..auth import Actor, current_actor
from ..routers.api import biz_error

router = APIRouter(prefix="/api/repair")


# ---------------------------------------------------------------- 请求模型

class SymptomIn(BaseModel):
    phenomenon_code: str
    description: str


class ApplyRepairIn(BaseModel):
    order_id: str
    unit_id: str
    product_serial: str
    symptoms: list[SymptomIn]
    image_note: str
    title: str | None = None
    rma_id: str | None = None


class CsRepairIn(BaseModel):
    decision: str = Field(pattern="^(PASS|REJECT)$")
    note: str | None = None


class CheckFindingIn(BaseModel):
    step_code: str
    result: str = Field(pattern="^(PASS|FAIL)$")
    note: str | None = None
    evidence_note: str | None = None


class DiagnosisIn(BaseModel):
    module_id: str
    phenomenon_code: str
    phenomenon_desc: str
    image_note: str
    check_findings: list[CheckFindingIn]
    wanted_sku: str | None = None


class DiagnoseIn(BaseModel):
    diagnoses: list[DiagnosisIn]


class SupplementIn(BaseModel):
    symptoms: list[SymptomIn]
    image_note: str


class ProtocolIn(BaseModel):
    protocol: str = Field(pattern="^(RETURN_TO_SHOP|MODULE_SELF_SERVICE)$")
    capability_confirmed: bool = False
    capability_note: str | None = None


class ReturnIn(BaseModel):
    handed_ts: str
    arrive_ts: str
    tracking_no: str | None = None


class ShopRepairIn(BaseModel):
    repair_start_ts: str
    repair_end_ts: str
    ship_handoff_ts: str
    delivered_ts: str


class ConfirmIn(BaseModel):
    ts: str
    note: str | None = None


class ModuleShipIn(BaseModel):
    handoff_ts: str
    delivered_ts: str
    tracking_no: str | None = None


class InstallCheckIn(BaseModel):
    step_code: str
    result: str = Field(pattern="^(PASS|FAIL)$")
    evidence_note: str | None = None


class SelfInstallIn(BaseModel):
    install_start_ts: str
    install_end_ts: str
    checks: list[InstallCheckIn]


class RemoteVerifyIn(BaseModel):
    ts: str
    passed: bool
    note: str | None = None


class DisputeIn(BaseModel):
    dispute_type: str = Field(pattern="^(SELF_INSTALL_FAIL|WRONG_MODULE|BODY_DAMAGED|SHOP_VS_CUSTOMER|CONFIRMATION_LOST)$")
    report: str


class NoteIn(BaseModel):
    ts: str | None = None
    note: str | None = None


class ResolveDisputeIn(BaseModel):
    decision: str = Field(pattern="^(RESOLVED|REJECTED)$")
    note: str
    ts: str | None = None


class ClaimIn(BaseModel):
    reported_symptom: str


class ClaimVerdictIn(BaseModel):
    verdict: str = Field(pattern="^(SAME_SYMPTOM_CONFIRMED|OTHER_MODULE_FAULT|OUT_OF_WINDOW|NOT_RELATED)$")
    note: str
    ts: str | None = None
    new_repair_id: str | None = None


class CompatIn(BaseModel):
    from_sku_key: str
    to_sku_key: str
    scope_note: str | None = None


# ---------------------------------------------------------------- 目录 / 元信息

@router.get("/modules")
def modules(actor: Actor = Depends(current_actor)):
    return repair.list_modules()


@router.get("/compatibility")
def compatibility(actor: Actor = Depends(current_actor)):
    return repair.list_compatibility()


@router.post("/compatibility")
def add_compatibility(body: CompatIn, actor: Actor = Depends(current_actor)):
    actor.require("admin", "cs")
    try:
        return repair.approve_compatibility(body.from_sku_key, body.to_sku_key, actor.id, body.scope_note)
    except repair.RepairError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 申请 / 客服核 / 诊断

@router.post("/repairs")
def apply(body: ApplyRepairIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return repair.apply_repair(
            actor.id, body.order_id, body.unit_id, body.product_serial,
            [s.model_dump() for s in body.symptoms], body.image_note, body.title, rma_id=body.rma_id)
    except repair.RepairError as e:
        return biz_error(e)


@router.get("/repairs")
def list_repairs(status: str | None = Query(default=None), actor: Actor = Depends(current_actor)):
    cid = actor.id if actor.role == "customer" else None
    return repair.list_repairs(cid, status)


@router.get("/repairs/{repair_id}")
def detail(repair_id: str, actor: Actor = Depends(current_actor)):
    try:
        d = repair.repair_detail(repair_id)
    except repair.RepairError as e:
        return biz_error(e)
    if actor.role == "customer" and d["customer_id"] != actor.id:
        from fastapi import HTTPException
        raise HTTPException(403, "只能查看本人维修单")
    return d


@router.post("/repairs/{repair_id}/cs-check")
def cs_check(repair_id: str, body: CsRepairIn, actor: Actor = Depends(current_actor)):
    actor.require("cs")
    try:
        return repair.cs_check_repair(repair_id, body.decision, actor.id, body.note)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/supplement")
def supplement(repair_id: str, body: SupplementIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return repair.customer_supplement(repair_id, actor.id, [s.model_dump() for s in body.symptoms], body.image_note)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/diagnose")
def diagnose(repair_id: str, body: DiagnoseIn, actor: Actor = Depends(current_actor)):
    actor.require("technician")
    try:
        return repair.technician_diagnose(repair_id, actor.id, [
            {**d.model_dump(), "check_findings": [f.model_dump() for f in d.check_findings]}
            for d in body.diagnoses])
    except repair.RepairError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 协议 / 两条交付路径

@router.post("/repairs/{repair_id}/protocol")
def choose_protocol(repair_id: str, body: ProtocolIn, actor: Actor = Depends(current_actor)):
    try:
        return repair.choose_protocol(repair_id, body.protocol, actor.id,
                                      body.capability_confirmed, body.capability_note)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/shop-return")
def shop_return(repair_id: str, body: ReturnIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return repair.register_shop_return(repair_id, actor.id, body.handed_ts, body.arrive_ts, body.tracking_no)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/shop-repair")
def shop_repair(repair_id: str, body: ShopRepairIn, actor: Actor = Depends(current_actor)):
    actor.require("technician")
    try:
        return repair.shop_repair_and_ship_back(
            repair_id, actor.id, body.repair_start_ts, body.repair_end_ts,
            body.ship_handoff_ts, body.delivered_ts)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/confirm")
def confirm(repair_id: str, body: ConfirmIn, actor: Actor = Depends(current_actor)):
    actor.require("technician")
    try:
        return repair.confirm_shop_repair(repair_id, actor.id, body.ts, body.note)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/module-ship")
def module_ship(repair_id: str, body: ModuleShipIn, actor: Actor = Depends(current_actor)):
    actor.require("dispatch", "technician")
    try:
        return repair.ship_module_to_customer(repair_id, actor.id, body.handoff_ts, body.delivered_ts, body.tracking_no)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/self-install")
def self_install(repair_id: str, body: SelfInstallIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return repair.submit_self_install_checks(
            repair_id, actor.id, body.install_start_ts, body.install_end_ts,
            [c.model_dump() for c in body.checks])
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/remote-verify")
def remote_verify(repair_id: str, body: RemoteVerifyIn, actor: Actor = Depends(current_actor)):
    actor.require("technician")
    try:
        return repair.remote_verify(repair_id, actor.id, body.ts, body.passed, body.note)
    except repair.RepairError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 异议 / 接管 / 返店

@router.post("/repairs/{repair_id}/disputes")
def open_dispute(repair_id: str, body: DisputeIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return repair.open_dispute(repair_id, actor.id, body.dispute_type, body.report)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/takeover")
def takeover(repair_id: str, body: NoteIn, actor: Actor = Depends(current_actor)):
    actor.require("technician")
    try:
        return repair.takeover_self_failure(repair_id, actor.id, body.ts, body.note)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/approve-return")
def approve_return(repair_id: str, body: NoteIn, actor: Actor = Depends(current_actor)):
    actor.require("cs", "admin")
    try:
        return repair.approve_return_to_shop(repair_id, actor.id, body.ts, body.note)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/repairs/{repair_id}/resolve-dispute")
def resolve_dispute(repair_id: str, body: ResolveDisputeIn, actor: Actor = Depends(current_actor)):
    actor.require("technician", "cs")
    try:
        return repair.resolve_dispute(repair_id, actor.id, body.decision, body.note, body.ts)
    except repair.RepairError as e:
        return biz_error(e)


# ---------------------------------------------------------------- 保障 / 再次报修 / 履历 / 工作台

@router.get("/guarantees")
def guarantees(actor: Actor = Depends(current_actor)):
    cid = actor.id if actor.role == "customer" else None
    return repair.guarantee_list(cid)


@router.post("/guarantees/{guarantee_id}/claims")
def file_claim(guarantee_id: str, body: ClaimIn, actor: Actor = Depends(current_actor)):
    actor.require("customer")
    try:
        return repair.file_guarantee_claim(guarantee_id, actor.id, body.reported_symptom)
    except repair.RepairError as e:
        return biz_error(e)


@router.post("/claims/{claim_id}/decide")
def decide_claim(claim_id: str, body: ClaimVerdictIn, actor: Actor = Depends(current_actor)):
    actor.require("technician")
    try:
        return repair.decide_guarantee_claim(claim_id, actor.id, body.verdict, body.note, body.ts, body.new_repair_id)
    except repair.RepairError as e:
        return biz_error(e)


@router.get("/module-history")
def module_history(module_id: str | None = Query(default=None), sku_key: str | None = Query(default=None),
                   actor: Actor = Depends(current_actor)):
    return repair.module_history(module_id, sku_key)


@router.get("/workbench")
def workbench(actor: Actor = Depends(current_actor)):
    return repair.repair_workbench()


@router.get("/reconcile")
def reconcile(actor: Actor = Depends(current_actor)):
    return repair.repair_reconcile()
