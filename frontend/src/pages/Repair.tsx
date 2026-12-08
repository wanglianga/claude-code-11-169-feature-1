import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, fmtTime, REPAIR_STATUS_LABEL, REPAIR_PROTOCOL_LABEL, REPAIR_FUND_LABEL } from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, Empty, Field, Loading, StatusBadge, useToast } from '../components/ui'

const TABS = [
  { key: 'list', label: '维修单' },
  { key: 'apply', label: '申请保内维修' },
  { key: 'guarantee', label: '保障/再次报修' },
  { key: 'history', label: '模块履历' },
  { key: 'catalog', label: '模块清单/兼容' },
]

export default function Repair() {
  const { user } = useAuth()
  const toast = useToast()
  const nav = useNavigate()
  const [tab, setTab] = useState('list')
  const [repairs, setRepairs] = useState<any[]>([])
  const [orders, setOrders] = useState<any[]>([])
  const [modules, setModules] = useState<any[]>([])
  const [guarantees, setGuarantees] = useState<any[]>([])
  const [history, setHistory] = useState<any[]>([])
  const [compat, setCompat] = useState<any[]>([])
  const [wb, setWb] = useState<any>(null)
  const [loading, setLoading] = useState(true)

  // 申请表单
  const [orderId, setOrderId] = useState('')
  const [unitId, setUnitId] = useState('')
  const [serial, setSerial] = useState('')
  const [phenCode, setPhenCode] = useState('CLIP_LOOSE')
  const [phenDesc, setPhenDesc] = useState('')
  const [imageNote, setImageNote] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const load = () => Promise.all([
    api.repair.list(), api.orders(), api.repair.modules(),
    api.repair.guarantees(), api.repair.compatibility(), api.repair.workbench(),
  ]).then(([rs, os, ms, gs, cs2, w]) => {
    setRepairs(rs); setOrders(os); setModules(ms); setGuarantees(gs); setCompat(cs2); setWb(w)
  }).finally(() => setLoading(false))
  useEffect(() => { load() }, [])

  const myOrders = useMemo(
    () => (user?.role === 'customer' ? orders.filter((o) => o.customer_id === user.id) : orders),
    [orders, user])
  const selectedOrder = myOrders.find((o) => o.id === orderId)
  const clipModule = modules.find((m) => m.category === 'CLIP')

  const submitApply = async () => {
    setSubmitting(true)
    try {
      const r = await api.repair.apply({
        order_id: orderId, unit_id: unitId, product_serial: serial,
        symptoms: [{ phenomenon_code: phenCode, description: phenDesc }], image_note: imageNote,
      })
      toast('success', `维修单 ${r.id} 已提交，等待客服核购买与本体编号`)
      setTab('list'); nav(`/repair/${r.id}`)
    } catch (e: any) { toast('error', e.message) } finally { setSubmitting(false) }
  }

  const loadHistory = async (moduleId: string) => {
    const h = await api.repair.moduleHistory(moduleId)
    setHistory(h)
  }

  if (loading) return <Loading />
  const counts = wb?.counts || {}

  return (
    <>
      <div className="page-head">
        <h1>保内维修 / 修复保障</h1>
        <p>
          仅承接<b>无电、无工具、非安全敏感</b>的机械模块更换（小收纳盒卡扣）；不处理电器或安全敏感维修。
          客服核购买与本体编号，技师凭结构化现象与图片说明确认待修模块，<b>确认不全须补证而非自动猜故障</b>；
          模块替代须有获批兼容关系。两种交付方式共用一个主要维修组织。
        </p>
      </div>

      <div className="stat-grid" style={{ gridTemplateColumns: 'repeat(4,1fr)' }}>
        <div className="stat tone-blue"><div className="num">{counts.diagnosis_queue ?? 0}</div><div className="lbl">待技师诊断</div></div>
        <div className="stat tone-amber"><div className="num">{counts.supplement_queue ?? 0}</div><div className="lbl">待补证</div></div>
        <div className="stat tone-red"><div className="num">{counts.self_failed ?? 0}</div><div className="lbl">自助失败/接管</div></div>
        <div className="stat tone-violet"><div className="num">{counts.claim_queue ?? 0}</div><div className="lbl">保障复核待核</div></div>
      </div>

      <div className="tabs">
        {TABS.map((t) => <button key={t.key} className={`tab ${tab === t.key ? 'active' : ''}`} onClick={() => setTab(t.key)}>{t.label}</button>)}
      </div>

      {tab === 'list' && (
        <Card className="mb-0">
          {repairs.length === 0 ? <Empty text="暂无维修单。可在「申请保内维修」发起，或到演练中心运行维修剧本。" /> : (
            <div className="table-wrap"><table className="tbl">
              <thead><tr><th>维修单</th><th>本体编号</th><th>协议</th><th>状态</th><th>资金</th><th>用件</th><th>更新</th><th></th></tr></thead>
              <tbody>{repairs.map((r) => (
                <tr key={r.id} className="clickable" onClick={() => nav(`/repair/${r.id}`)}>
                  <td className="mono">{r.id}{r.takeover_from_repair_id && <div className="tiny">接管自 {r.takeover_from_repair_id}</div>}</td>
                  <td className="mono tiny">{r.product_serial}</td>
                  <td className="tiny">{r.delivery_protocol ? REPAIR_PROTOCOL_LABEL[r.delivery_protocol] : '—'}</td>
                  <td><StatusBadge map={REPAIR_STATUS_LABEL} code={r.status} /></td>
                  <td><StatusBadge map={REPAIR_FUND_LABEL} code={r.fund_state} /></td>
                  <td>{r.part_count}{r.open_dispute ? <Badge tone="red">异议{r.open_dispute}</Badge> : null}</td>
                  <td className="tiny">{fmtTime(r.updated_at)}</td>
                  <td onClick={(e) => e.stopPropagation()}><Button size="sm">打开</Button></td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>
      )}

      {tab === 'apply' && (
        <Card title="发起保内维修（结构化现象 + 图片说明）">
          <div className="notice notice-info">
            客服会核对<b>购买关系与机身本体编号</b>；请准确填写本体编号（订单具体件上有登记）。
            现象需结构化描述并附图片说明，信息不全技师会退回补证，不会替你猜故障。
          </div>
          <Field label="选择已购商品（订单）" required>
            <select value={orderId} onChange={(e) => { setOrderId(e.target.value); setUnitId(''); setSerial('') }}>
              <option value="">请选择订单</option>
              {myOrders.map((o) => <option key={o.id} value={o.id}>{o.id} · {o.lines?.[0]?.product_title || ''}</option>)}
            </select>
          </Field>
          {selectedOrder && (
            <Field label="选择具体件（带本体编号）" required>
              <select value={unitId} onChange={(e) => {
                setUnitId(e.target.value)
                const u = selectedOrder.units?.find((x: any) => x.id === e.target.value)
                setSerial(u?.serial_no || '')
              }}>
                <option value="">请选择具体件</option>
                {selectedOrder.units?.map((u: any) => <option key={u.id} value={u.id}>{u.unit_no} · 本体编号 {u.serial_no || '未登记'}</option>)}
              </select>
            </Field>
          )}
          <Field label="本体编号（须与机身/订单登记一致）" required><input value={serial} onChange={(e) => setSerial(e.target.value)} placeholder="如 SN-SBMINI-0001" /></Field>
          <Field label="结构化故障现象" required>
            <select value={phenCode} onChange={(e) => setPhenCode(e.target.value)}>
              {clipModule?.diagnosis_phenomena?.map((p: any) => <option key={p.code} value={p.code}>{p.code} · {p.desc}</option>)}
            </select>
          </Field>
          <Field label="现象描述" required><textarea value={phenDesc} onChange={(e) => setPhenDesc(e.target.value)} placeholder="如：左上卡扣扣合后自行弹开，轻按无回弹" /></Field>
          <Field label="图片说明（无真实文件时用文字描述照片所见）" required><input value={imageNote} onChange={(e) => setImageNote(e.target.value)} placeholder="如：照片显示左上卡扣位缺角，其余三个完好" /></Field>
          <div className="row right mt-12">
            <Button variant="primary" disabled={submitting || !orderId || !unitId || !serial || !phenDesc || !imageNote} onClick={submitApply}>
              {submitting ? '提交中…' : '提交维修申请'}
            </Button>
          </div>
        </Card>
      )}

      {tab === 'guarantee' && (
        <Card className="mb-0" title="30 日修复保障与再次报修（自修复确认起算，不重置原购买期限）">
          {guarantees.length === 0 ? <Empty text="暂无保障单（完成一次修复确认后生成）" /> : (
            <div className="table-wrap"><table className="tbl">
              <thead><tr><th>保障单</th><th>维修单/本体</th><th>模块/同症状</th><th>起算→截止</th><th>状态</th><th>复核申请</th></tr></thead>
              <tbody>{guarantees.map((g) => (
                <tr key={g.id}>
                  <td className="mono tiny">{g.id}</td>
                  <td className="tiny">{g.repair_id}<div className="mono">{g.product_serial}</div></td>
                  <td>{g.module_id}<div className="tiny">{g.phenomenon_code}</div></td>
                  <td className="tiny">{fmtTime(g.confirmed_at)}<br />→ {fmtTime(g.expire_at)}</td>
                  <td><Badge tone={g.status === 'ACTIVE' ? 'green' : 'amber'}>{g.status}</Badge></td>
                  <td className="tiny">{(g.claims || []).map((c: any) => (
                    <div key={c.id}>{c.reported_symptom.slice(0, 12)}… · 候选{c.same_symptom_candidate ? '是' : '否'} · {c.status}{c.verdict ? `·${c.verdict}` : ''}</div>
                  ))}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
          <p className="tiny mt-12">同症状仅是候选，技师须核实际问题；其他模块故障另认范围。第 30 日当天仍可受理，次日超窗。</p>
        </Card>
      )}

      {tab === 'history' && (
        <Card className="mb-0" title="模块履历（配件身份可追溯：实际用件绑定维修单与安装人）">
          <div className="row gap-8 mb-0">
            {modules.map((m) => <Button key={m.module_id} size="sm" onClick={() => loadHistory(m.module_id)}>{m.title}</Button>)}
          </div>
          {history.length === 0 ? <Empty text="选择上方模块查看履历" /> : (
            <div className="table-wrap mt-12"><table className="tbl">
              <thead><tr><th>用件</th><th>批次 SKU</th><th>安装类型/人</th><th>维修单</th><th>本体编号</th><th>时间</th></tr></thead>
              <tbody>{history.map((h) => (
                <tr key={h.id} className="clickable" onClick={() => nav(`/repair/${h.repair_id}`)}>
                  <td>{h.module_id}</td><td className="mono tiny">{h.sku_key} · {h.batch_no}</td>
                  <td className="tiny">{h.install_type === 'CUSTOMER_SELF' ? '顾客自助' : '店内技师'} · {h.installer_id}</td>
                  <td className="mono tiny">{h.repair_id}</td><td className="mono tiny">{h.product_serial}</td><td className="tiny">{fmtTime(h.used_at)}</td>
                </tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>
      )}

      {tab === 'catalog' && (
        <div className="grid grid-2">
          <Card title="可维修模块清单 / 诊断现象 / 检查步骤">
            {modules.map((m) => (
              <div key={m.module_id} className="check-row">
                <span className="check-icon" style={{ background: m.self_service_allowed ? 'var(--green)' : 'var(--ink-3)' }}>●</span>
                <div>
                  <b>{m.title}</b>（{m.module_id}）· {m.applies_model}
                  <div className="tiny">无电 {m.needs_power ? '是' : '否'} · 无需工具 {m.needs_tools ? '否' : '是'} · 安全敏感 {m.safety_sensitive ? '是' : '否'} · 单件 {m.weight_gram}g · 自助 {m.self_service_allowed ? '允许' : '不允许'}</div>
                  <div className="tiny">现象：{m.diagnosis_phenomena?.map((p: any) => p.code).join('、')}</div>
                  <div className="tiny">检查：{m.check_steps?.map((s: any) => s.code + (s.required ? '*' : '')).join('、')}</div>
                  <div className="tiny">{m.note}</div>
                </div>
              </div>
            ))}
          </Card>
          <Card title="获批模块兼容关系（未经批准不得替代）">
            {compat.length === 0 ? <Empty text="暂无兼容关系" /> : compat.map((c) => (
              <div key={c.id} className="check-row">
                <span className="check-icon" style={{ background: 'var(--violet)' }}>●</span>
                <div>
                  <span className="mono">{c.from_sku_key}</span> → <span className="mono">{c.to_sku_key}</span>
                  <Badge tone={c.status === 'APPROVED' ? 'green' : 'gray'}>{c.status}</Badge>
                  <div className="tiny">{c.scope_note} · {c.approver_id} · {fmtTime(c.approved_at)}</div>
                </div>
              </div>
            ))}
          </Card>
        </div>
      )}
    </>
  )
}
