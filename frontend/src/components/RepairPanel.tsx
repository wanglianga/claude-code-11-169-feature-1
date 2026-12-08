import { useCallback, useEffect, useState } from 'react'
import {
  api, fmtTime, REPAIR_STATUS_LABEL, REPAIR_PROTOCOL_LABEL, REPAIR_PHASE_LABEL,
  REPAIR_DISPUTE_LABEL, REPAIR_FUND_LABEL, ApiError,
} from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, Empty, Field, Loading, Modal, StatusBadge, useToast } from './ui'

// 剧本/页面通用的脚本时间快捷（与后端 scn_ts 锚点一致：2026-12-01 起）
const nowLocal = () => {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:00+08:00`
}

export default function RepairPanel({ repairId, onChanged }: { repairId: string; onChanged?: () => void }) {
  const { user } = useAuth()
  const toast = useToast()
  const [rep, setRep] = useState<any | null>(null)
  const [modules, setModules] = useState<any[]>([])
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState('')
  const [note, setNote] = useState('')
  const [diag, setDiag] = useState<any>({ phenomenon_code: 'CLIP_LOOSE', wanted_sku: '', image_note: '', findings: {} as Record<string, string> })
  const [supp, setSupp] = useState({ description: '', image_note: '' })
  const [capable, setCapable] = useState(false)
  const [tsInput, setTsInput] = useState<any>({})
  const [installResults, setInstallResults] = useState<Record<string, string>>({})
  const [disputeOpen, setDisputeOpen] = useState(false)
  const [dispute, setDispute] = useState({ dispute_type: 'SELF_INSTALL_FAIL', report: '' })
  const [claimText, setClaimText] = useState('')
  const [compatList, setCompatList] = useState<any[]>([])
  const [skuList, setSkuList] = useState<any[]>([])

  const load = useCallback(async () => {
    setErr('')
    try {
      const [d, ms, cp, inv] = await Promise.all([
        api.repair.detail(repairId), api.repair.modules(), api.repair.compatibility(), api.inventory()])
      setRep(d); setModules(ms); setCompatList(cp)
      setSkuList((inv || []).filter((p: any) => p.is_repair_module))
    } catch (e: any) { setErr(e.message) }
  }, [repairId])

  useEffect(() => { load() }, [load])

  const run = async (key: string, fn: () => Promise<any>, okMsg?: string) => {
    setBusy(key)
    try { await fn(); if (okMsg) toast('success', okMsg); await load(); onChanged?.() }
    catch (e) { toast('error', (e as ApiError).message || '操作失败') }
    finally { setBusy('') }
  }

  if (err && !rep) return <div className="error-box">{err}</div>
  if (!rep) return <Loading />

  const role = user?.role
  const isOwner = role === 'customer' && rep.customer_id === user?.id
  const isStaff = role !== 'customer'
  const t = (k: string) => tsInput[k] || nowLocal()
  const moduleDef = modules.find((m) => m.module_id === rep.diagnoses?.[0]?.module_id)
  const checkSteps = moduleDef?.check_steps || []

  return (
    <div>
      <Card>
        <div className="spread">
          <div className="row">
            <h2 style={{ fontSize: 18 }}>🔧 保内维修单 {rep.id}</h2>
            <StatusBadge map={REPAIR_STATUS_LABEL} code={rep.status} />
            {rep.delivery_protocol && <Badge tone="blue">{REPAIR_PROTOCOL_LABEL[rep.delivery_protocol] || rep.delivery_protocol}</Badge>}
            <StatusBadge map={REPAIR_FUND_LABEL} code={rep.fund_state} />
          </div>
          <div className="tiny">创建 {fmtTime(rep.created_at)}</div>
        </div>
        <dl className="kv mt-12">
          <dt>原商品/本体编号</dt><dd>{rep.unit?.unit_no} · <span className="mono">{rep.product_serial}</span>（{rep.sku_key}）</dd>
          <dt>顾客/订单</dt><dd>{rep.customer?.name || rep.customer_id} · <span className="mono">{rep.order_id}</span></dd>
          <dt>主要维修组织</dt><dd>{rep.repair_org}（一个主要组织，两种交付方式共用同一路线）</dd>
          {rep.rma_id && <><dt>关联原售后案件</dt><dd><span className="mono">{rep.rma_id}</span>（实物/修复/保障与原案件彼此可解释）</dd></>}
          <dt>责任技师</dt><dd>{rep.technician_id || '尚未指派'}</dd>
          {rep.completed_at && <><dt>修复确认时刻</dt><dd><b>{fmtTime(rep.completed_at)}</b>（保障自此起算，不是寄出日）</dd></>}
        </dl>
        <div className="row mt-12 gap-8">
          <Badge tone="cyan">累计运输本体 {rep.totals.transit_weight_gram}g</Badge>
          <Badge tone="cyan">包装另记 {rep.totals.packaging_gram}g</Badge>
          <Badge tone="violet">顾客实际工时 {rep.totals.customer_labor_hours}h（非零成本）</Badge>
          <Badge tone={rep.totals.checks_all_pass ? 'green' : 'amber'}>检查 {rep.totals.checks_total} 项{rep.totals.checks_all_pass ? '·全 PASS' : ''}</Badge>
        </div>
        {rep.image_note && <div className="tiny mt-8">顾客图片说明：{rep.image_note}</div>}
      </Card>

      {/* 角色操作区 */}
      <Card title="处理操作（按角色与状态开放；诊断、配件身份、操作、检查、拒绝/补修、完成说明均留痕）">
        {/* 客服核购买/本体编号 */}
        {role === 'cs' && rep.status === 'DIAGNOSIS_PENDING' && (
          <div className="row" style={{ alignItems: 'flex-end' }}>
            <div style={{ flex: 1 }}><Field label="客服核验备注（购买关系 + 本体编号一致）"><input value={note} onChange={(e) => setNote(e.target.value)} placeholder="核验说明" /></Field></div>
            <Button variant="primary" disabled={busy === 'csp'} onClick={() => run('csp', () => api.repair.csCheck(rep.id, 'PASS', note || '购买与本体编号核验通过'), '已通过，转技师诊断')}>核验通过</Button>
            <Button variant="danger" disabled={busy === 'csr'} onClick={() => run('csr', () => api.repair.csCheck(rep.id, 'REJECT', note), '已驳回')}>驳回</Button>
          </div>
        )}

        {/* 技师诊断（结构化现象+图片+检查，不全须补证不猜故障）*/}
        {role === 'technician' && rep.status === 'AWAIT_TECH_DIAGNOSIS' && moduleDef && (
          <div className="mt-8">
            <div className="section-title">技师据顾客结构化现象确认待修模块（确认不全只能退回补证，不得自动猜故障）</div>
            <Field label="故障现象（须来自顾客结构化现象码）">
              <select value={diag.phenomenon_code} onChange={(e) => setDiag({ ...diag, phenomenon_code: e.target.value })}>
                {moduleDef.diagnosis_phenomena.map((p: any) => <option key={p.code} value={p.code}>{p.code} · {p.desc}</option>)}
              </select>
            </Field>
            <Field label="图片说明（必填）"><input value={diag.image_note} onChange={(e) => setDiag({ ...diag, image_note: e.target.value })} placeholder="对故障位照片所见的文字说明" /></Field>
            <Field label="拟用替换模块批次（默认批次；选其他批次须存在已获批兼容关系，否则后端拒绝）">
              <select value={diag.wanted_sku} onChange={(e) => setDiag({ ...diag, wanted_sku: e.target.value })}>
                <option value="">默认批次（按模块目录）</option>
                {skuList.filter((p: any) => p.module_id === moduleDef.module_id).map((p: any) => {
                  const approved = compatList.some((cp: any) => cp.to_sku_key === p.sku_key && cp.status === 'APPROVED')
                  return <option key={p.sku_key} value={p.sku_key}>
                    {p.sku_key}（批次 {p.batch_no} · {p.spec_name}）{approved ? ' · 已获批兼容' : ' · 未获批'}
                  </option>
                })}
              </select>
            </Field>
            <div className="section-title mt-8">必填检查步骤（逐项 PASS/FAIL）</div>
            {checkSteps.map((st: any) => (
              <div key={st.code} className="row gap-8">
                <Badge tone={st.required ? 'red' : 'gray'}>{st.code}{st.required ? ' *' : ''}</Badge>
                <span style={{ flex: 1 }} className="tiny">{st.desc}</span>
                <select value={diag.findings[st.code] || 'PASS'} onChange={(e) => setDiag({ ...diag, findings: { ...diag.findings, [st.code]: e.target.value } })}>
                  <option value="PASS">PASS</option><option value="FAIL">FAIL</option>
                </select>
              </div>
            ))}
            <Button variant="primary" className="mt-8" disabled={busy === 'dg'} onClick={() => run('dg', async () => {
              const check_findings = checkSteps.map((st: any) => ({ step_code: st.code, result: diag.findings[st.code] || 'PASS' }))
              return api.repair.diagnose(rep.id, [{
                module_id: moduleDef.module_id, phenomenon_code: diag.phenomenon_code,
                phenomenon_desc: moduleDef.diagnosis_phenomena.find((p: any) => p.code === diag.phenomenon_code)?.desc || diag.phenomenon_code,
                image_note: diag.image_note || '技师图片说明', check_findings, wanted_sku: diag.wanted_sku || undefined,
              }])
            }, '诊断已提交；不完整将退回顾客补证')}>提交诊断确认</Button>
          </div>
        )}

        {/* 顾客补证 */}
        {isOwner && rep.status === 'NEED_SUPPLEMENT' && (
          <div className="notice notice-warn mt-8">
            技师认为现象/图片/检查不完整，<b>请补证后重新诊断，系统不会自动猜故障</b>。
            <Field label="补充现象描述"><input value={supp.description} onChange={(e) => setSupp({ ...supp, description: e.target.value })} /></Field>
            <Field label="补充图片说明"><input value={supp.image_note} onChange={(e) => setSupp({ ...supp, image_note: e.target.value })} /></Field>
            <Button variant="primary" disabled={busy === 'sup'} onClick={() => run('sup',
              () => api.repair.supplement(rep.id, [{ phenomenon_code: rep.diagnoses?.[0]?.phenomenon_code || 'CLIP_LOOSE', description: supp.description }], supp.image_note || '补充图片说明'),
              '补证已提交，等待技师重新诊断')}>提交补证</Button>
          </div>
        )}

        {/* 协议选择（顾客或客服；自助须确认愿意且有能力）*/}
        {(isOwner || role === 'cs') && rep.status === 'DIAGNOSED_READY' && (
          <div className="mt-8">
            <div className="notice notice-info">两种交付方式共用一个主要维修组织，不另做一套可切换路线。</div>
            <label className="field"><input type="checkbox" checked={capable} onChange={(e) => setCapable(e.target.checked)} />
              <span style={{ marginLeft: 8 }}>我明确愿意且有能力按无工具指引自助更换（仅寄模块协议需要）</span></label>
            <div className="row gap-8 mt-8">
              <Button variant="primary" disabled={busy === 'p1'} onClick={() => run('p1', () => api.repair.protocol(rep.id, { protocol: 'RETURN_TO_SHOP', capability_confirmed: false }), '已选整件寄回')}>整件寄回（技师拆装检查）</Button>
              <Button variant="success" disabled={busy === 'p2' || !capable} onClick={() => run('p2', () => api.repair.protocol(rep.id, { protocol: 'MODULE_SELF_SERVICE', capability_confirmed: capable, capability_note: '顾客确认愿意且有能力' }), '已选寄模块自助，模块预留中')}>寄获批模块·我自助更换</Button>
            </div>
          </div>
        )}

        {/* 整件寄回：顾客登记交寄/到场时间 */}
        {isOwner && rep.status === 'AWAIT_RETURN' && (
          <div className="row mt-8" style={{ alignItems: 'flex-end' }}>
            <Field label="交寄时间"><input value={t('hand')} onChange={(e) => setTsInput({ ...tsInput, hand: e.target.value })} /></Field>
            <Field label="到店时间"><input value={t('arr')} onChange={(e) => setTsInput({ ...tsInput, arr: e.target.value })} /></Field>
            <Button variant="primary" disabled={busy === 'ret'} onClick={() => run('ret', () => api.repair.shopReturn(rep.id, { handed_ts: t('hand'), arrive_ts: t('arr') }), '整件已交寄，运输本体按整件重量记账')}>登记整件寄回</Button>
          </div>
        )}

        {/* 店内修 + 寄回 + 确认（技师）*/}
        {role === 'technician' && rep.status === 'SHOP_REPAIRING' && (
          <div className="mt-8">
            <div className="row gap-8" style={{ flexWrap: 'wrap' }}>
              <Field label="店内修开始"><input value={t('rs')} onChange={(e) => setTsInput({ ...tsInput, rs: e.target.value })} /></Field>
              <Field label="店内修完成"><input value={t('re')} onChange={(e) => setTsInput({ ...tsInput, re: e.target.value })} /></Field>
              <Field label="寄回交承运"><input value={t('sh')} onChange={(e) => setTsInput({ ...tsInput, sh: e.target.value })} /></Field>
              <Field label="顾客收到"><input value={t('dl')} onChange={(e) => setTsInput({ ...tsInput, dl: e.target.value })} /></Field>
            </div>
            <Button variant="primary" className="mt-8" disabled={busy === 'sr'} onClick={() => run('sr', () => api.repair.shopRepair(rep.id, { repair_start_ts: t('rs'), repair_end_ts: t('re'), ship_handoff_ts: t('sh'), delivered_ts: t('dl') }), '店内用件、检查并整件寄回')}>店内修并寄回</Button>
          </div>
        )}
        {role === 'technician' && rep.status === 'SHOP_REPAIR_DONE' && (
          <Button variant="success" disabled={busy === 'cf'} onClick={() => run('cf', () => api.repair.confirm(rep.id, t('cf'), note || '技师确认恢复使用'), '修复确认，30 日保障起算')}>确认修复完成（起算保障）</Button>
        )}

        {/* 寄模块：补发岗/技师出库 */}
        {(role === 'dispatch' || role === 'technician') && rep.status === 'AWAIT_MODULE_SHIP' && (
          <div className="row mt-8" style={{ alignItems: 'flex-end' }}>
            <Field label="模块交承运"><input value={t('mh')} onChange={(e) => setTsInput({ ...tsInput, mh: e.target.value })} /></Field>
            <Field label="顾客签收"><input value={t('md')} onChange={(e) => setTsInput({ ...tsInput, md: e.target.value })} /></Field>
            <Button variant="primary" disabled={busy === 'ms'} onClick={() => run('ms', () => api.repair.moduleShip(rep.id, { handoff_ts: t('mh'), delivered_ts: t('md') }), '模块已出库（仅模块重量，包装另记）；签收≠完成')}>寄出获批模块</Button>
          </div>
        )}

        {/* 顾客自助安装检查（实际动作，半日工时）*/}
        {isOwner && rep.status === 'MODULE_DELIVERED_PENDING_INSTALL' && (
          <div className="mt-8">
            <div className="notice notice-warn">配件签收不等于完成。请按指引实际更换并逐项回填安装检查；你的半日操作会如实记为工时。</div>
            <div className="row gap-8">
              <Field label="安装开始"><input value={t('is')} onChange={(e) => setTsInput({ ...tsInput, is: e.target.value })} /></Field>
              <Field label="安装完成"><input value={t('ie')} onChange={(e) => setTsInput({ ...tsInput, ie: e.target.value })} /></Field>
            </div>
            {checkSteps.map((st: any) => (
              <div key={st.code} className="row gap-8">
                <Badge tone="blue">{st.code}</Badge><span style={{ flex: 1 }} className="tiny">{st.desc}</span>
                <select value={installResults[st.code] || 'PASS'} onChange={(e) => setInstallResults({ ...installResults, [st.code]: e.target.value })}>
                  <option value="PASS">PASS</option><option value="FAIL">FAIL</option>
                </select>
              </div>
            ))}
            <Button variant="primary" className="mt-8" disabled={busy === 'si'} onClick={() => run('si', () => api.repair.selfInstall(rep.id, {
              install_start_ts: t('is'), install_end_ts: t('ie'),
              checks: checkSteps.map((st: any) => ({ step_code: st.code, result: installResults[st.code] || 'PASS' })),
            }), '安装检查已回填，等待技师远程核验')}>提交安装检查</Button>
          </div>
        )}

        {/* 技师远程核验 */}
        {role === 'technician' && rep.status === 'AWAIT_REMOTE_VERIFY' && (
          <div className="row gap-8 mt-8">
            <Button variant="success" disabled={busy === 'rvp'} onClick={() => run('rvp', () => api.repair.remoteVerify(rep.id, { ts: t('rv'), passed: true, note: '远程核验照片/检查通过' }), '核验通过，修复确认并起算保障')}>远程核验通过</Button>
            <Button variant="danger" disabled={busy === 'rvf'} onClick={() => run('rvf', () => api.repair.remoteVerify(rep.id, { ts: t('rv'), passed: false, note: '核验不通过，转技师接管' }), '核验不通过，转接管')}>核验不通过</Button>
          </div>
        )}

        {/* 顾客提异议 */}
        {isOwner && ['MODULE_DELIVERED_PENDING_INSTALL', 'AWAIT_REMOTE_VERIFY', 'SELF_CHECK_FAILED', 'TAKEN_OVER'].includes(rep.status) && (
          <div className="mt-8">
            <Button variant="warn" onClick={() => setDisputeOpen(true)}>装不上 / 配件错号 / 本体损坏？提异议（资金保护）</Button>
          </div>
        )}

        {/* 技师接管（非原经办）*/}
        {role === 'technician' && (rep.status === 'SELF_CHECK_FAILED' || rep.disputes?.some((d: any) => d.status === 'PENDING')) && (
          <div className="notice notice-red mt-8">
            存在自助失败/异议。原经办技师不能接管或自审；请用非原技师账号处理。
            <Button variant="danger" className="mt-8" disabled={busy === 'tk'} onClick={() => run('tk', () => api.repair.takeover(rep.id, '非原技师接管，保留顾客原始反馈'), '已接管并生成返店维修单')}>技师接管（返店处理）</Button>
          </div>
        )}
        {role === 'technician' && rep.status === 'SHOP_REPAIRING' && rep.takeover_from_repair_id && (
          <Button variant="primary" className="mt-8" disabled={busy === 'ar'} onClick={() => run('ar', () => api.repair.approveReturn(rep.id, '经批准返店，不再向顾客扣款'), '返店处理已批准')}>登记经批准返店</Button>
        )}
        {(role === 'technician' || role === 'cs') && rep.disputes?.some((d: any) => ['PENDING', 'TAKEN_OVER'].includes(d.status)) && (
          <Button variant="success" className="mt-8" disabled={busy === 'rd'} onClick={() => run('rd', () => api.repair.resolveDispute(rep.id, 'RESOLVED', note || '核查完成，解除资金保护，顾客反馈原样留存'), '异议核查完成，解除资金保护')}>核查并解除资金保护</Button>
        )}
      </Card>

      {/* 诊断 / 用件 / 日历 / 检查 / 异议 / 保障 */}
      <div className="grid grid-2">
        <Card title={`诊断与待修模块（${rep.diagnoses?.length || 0}）`}>
          {(rep.diagnoses || []).length === 0 ? <Empty text="尚无诊断" /> : rep.diagnoses.map((d: any) => (
            <div key={d.id} className="check-row">
              <span className="check-icon" style={{ background: d.status === 'CONFIRMED' ? 'var(--green)' : 'var(--amber)' }}>●</span>
              <div>
                <b>{d.module_id}</b> · {d.phenomenon_code} <Badge tone={d.status === 'CONFIRMED' ? 'green' : 'amber'}>{d.status === 'CONFIRMED' ? '已确认' : '待补证'}</Badge>
                <div className="tiny">拟用批次：{d.expected_sku_key || '待定'}{d.compatibility_id ? ` · 兼容批准 ${d.compatibility_id}` : ' · 同批次'}</div>
                {d.supplement_reason && <div className="tiny" style={{ color: 'var(--red)' }}>{d.supplement_reason}</div>}
              </div>
            </div>
          ))}
        </Card>

        <Card title={`实际用件 / 模块履历（${rep.parts?.length || 0}）`}>
          {(rep.parts || []).length === 0 ? <Empty text="尚无实际用件（配件身份随用件落账）" /> : rep.parts.map((p: any) => (
            <div key={p.id} className="check-row">
              <span className="check-icon" style={{ background: 'var(--violet)' }}>●</span>
              <div>
                <b>{p.module_id}</b> · <span className="mono">{p.sku_key}</span> · 批次 {p.batch_no || '—'}
                <div className="tiny">{p.install_type === 'CUSTOMER_SELF' ? '顾客自助更换' : '店内技师更换'} · {p.installer_id} · {fmtTime(p.used_at)}</div>
              </div>
            </div>
          ))}
        </Card>
      </div>

      <div className="grid grid-2">
        <Card title="推进日历（真实时长 / 运输重量 / 顾客工时）">
          {(rep.calendar || []).length === 0 ? <Empty text="暂无日历" /> : (
            <div className="table-wrap"><table className="tbl">
              <thead><tr><th>程</th><th>时长(日)</th><th>运输(g)</th><th>包装(g)</th><th>顾客工时(h)</th></tr></thead>
              <tbody>{rep.calendar.map((c: any) => (
                <tr key={c.id}><td>{c.label}<div className="tiny">{c.leg}</div></td><td>{c.duration_days}</td><td>{c.weight_gram}</td><td>{c.packaging_gram}</td><td>{c.customer_labor_hours}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>

        <Card title="实际检查动作（签收不等于完成）">
          {(rep.checks || []).length === 0 ? <Empty text="尚无检查动作" /> : rep.checks.map((c: any) => (
            <div key={c.id} className="check-row">
              <span className="check-icon" style={{ background: c.result === 'PASS' ? 'var(--green)' : c.result === 'FAIL' ? 'var(--red)' : 'var(--ink-3)' }}>{c.result === 'PASS' ? '✓' : c.result === 'FAIL' ? '✗' : '○'}</span>
              <div><b>{REPAIR_PHASE_LABEL[c.phase] || c.phase}</b> · {c.step_code}
                <div className="tiny">{c.step_desc} · {c.actor_id}（{c.actor_role}）· {fmtTime(c.ts)}</div>
                {c.evidence_note && <div className="tiny">{c.evidence_note}</div>}
              </div>
            </div>
          ))}
        </Card>
      </div>

      <div className="grid grid-2">
        <Card title="异议与资金保护">
          {(rep.disputes || []).length === 0 ? <Empty text="无异议" /> : rep.disputes.map((d: any) => (
            <div key={d.id} className="notice notice-red">
              <b>{REPAIR_DISPUTE_LABEL[d.dispute_type] || d.dispute_type}</b> · <Badge tone={d.status === 'PENDING' ? 'red' : d.status === 'TAKEN_OVER' ? 'orange' : 'green'}>{d.status}</Badge>
              <div className="tiny mt-8">顾客反馈（原样留存）：{d.customer_report}</div>
              <div className="tiny">原技师 {d.original_technician_id} · 处理人 {d.handler_id || '—'}{d.resolution_note ? ` · ${d.resolution_note}` : ''}</div>
            </div>
          ))}
        </Card>

        <Card title="30 日修复保障（自确认时刻起算）">
          {(rep.guarantees || []).length === 0 ? <Empty text="未确认修复，尚无保障单" /> : rep.guarantees.map((g: any) => (
            <div key={g.id} className="check-row">
              <span className="check-icon" style={{ background: 'var(--green)' }}>●</span>
              <div style={{ flex: 1 }}>
                <b>{g.module_id}</b> · 同症状 {g.phenomenon_code}
                <div className="tiny">起算 {fmtTime(g.confirmed_at)} → 截止 {fmtTime(g.expire_at)}（不重置整件原购买期限）</div>
                {isOwner && <div className="row mt-8">
                  <input style={{ flex: 1 }} placeholder="再次报修：描述当前现象（同症状仅是候选）" value={claimText} onChange={(e) => setClaimText(e.target.value)} />
                  <Button size="sm" variant="primary" disabled={busy === 'cl' + g.id} onClick={() => run('cl' + g.id, () => api.repair.fileClaim(g.id, claimText), '复核申请已提交，技师须核实际问题')}>申请复核</Button>
                </div>}
              </div>
            </div>
          ))}
        </Card>
      </div>

      <Card title="完整事件时间线（历史只追加）">
        <ul className="timeline">
          {(rep.events || []).map((e: any) => (
            <li key={e.id}>
              <span className="dot" />
              <div className="t-head">
                <span className="t-action">{e.action}</span>
                <span className="t-time">{fmtTime(e.ts)} · {e.actor_id}（{e.role}）</span>
              </div>
              {e.detail && <div className="t-detail">{JSON.stringify(e.detail)}</div>}
            </li>
          ))}
        </ul>
      </Card>

      <Modal open={disputeOpen} title="提交维修异议（未核前资金保持保护）" onClose={() => setDisputeOpen(false)}>
        <Field label="异议类型">
          <select value={dispute.dispute_type} onChange={(e) => setDispute({ ...dispute, dispute_type: e.target.value })}>
            {Object.entries(REPAIR_DISPUTE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </Field>
        <Field label="具体情况（保留原尝试与原因，原技师不能修改）"><textarea value={dispute.report} onChange={(e) => setDispute({ ...dispute, report: e.target.value })} placeholder="如：按指引装不上、收到配件编号不符、本体卡槽损坏…" /></Field>
        <div className="row right">
          <Button onClick={() => setDisputeOpen(false)}>取消</Button>
          <Button variant="warn" disabled={busy === 'dp'} onClick={() => run('dp', async () => { const r = await api.repair.openDispute(rep.id, dispute.dispute_type, dispute.report); setDisputeOpen(false); return r }, '异议已登记，资金保护中，等待非原技师核查')}>提交异议</Button>
        </div>
      </Modal>
    </div>
  )
}
