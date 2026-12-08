// 统一 API 客户端：令牌存 localStorage，错误归一化为 ApiError。
const TOKEN_KEY = 'aftersales_token'
const USER_KEY = 'aftersales_user'

export interface UserInfo {
  id: string
  username: string
  name: string
  role: 'customer' | 'cs' | 'warehouse' | 'finance' | 'dispatch' | 'technician' | 'admin'
  note?: string
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY)
}
export function saveAuth(token: string, user: UserInfo) {
  localStorage.setItem(TOKEN_KEY, token)
  localStorage.setItem(USER_KEY, JSON.stringify(user))
}
export function getUser(): UserInfo | null {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
  } catch {
    return null
  }
}
export function clearAuth() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export class ApiError extends Error {
  status: number
  code?: string
  extra?: any
  constructor(status: number, message: string, code?: string, extra?: any) {
    super(message)
    this.status = status
    this.code = code
    this.extra = extra
  }
}

async function request<T = any>(method: string, path: string, body?: any): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  const resp = await fetch(`/api${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await resp.text()
  let data: any = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = { detail: text }
  }
  if (!resp.ok) {
    const detail = data?.detail
    const message = typeof detail === 'string' ? detail : detail?.message || `请求失败 (${resp.status})`
    throw new ApiError(resp.status, message, data?.code, data?.extra)
  }
  return data as T
}

export const api = {
  get: <T = any>(path: string) => request<T>('GET', path),
  post: <T = any>(path: string, body?: any) => request<T>('POST', path, body ?? {}),
  login: (username: string, password: string) =>
    request<{ token: string; user: UserInfo }>('POST', '/auth/login', { username, password }),
  demoAccounts: () => api.get<{ password: string; accounts: any[] }>('/meta/demo-accounts'),
  protocol: () => api.get<any>('/meta/protocol'),
  skus: () => api.get<any[]>('/catalog/skus'),
  purchase: (sku_key: string, qty = 1) => api.post('/shop/orders', { sku_key, qty }),
  orders: () => api.get<any[]>('/orders'),
  rmas: (status?: string) => api.get<any[]>(`/rmas${status ? `?status=${encodeURIComponent(status)}` : ''}`),
  rma: (id: string) => api.get<any>(`/rmas/${id}`),
  apply: (body: any) => api.post('/rmas', body),
  proof: (id: string, proof_text: string) => api.post(`/rmas/${id}/proof`, { proof_text }),
  cancel: (id: string, reason?: string) => api.post(`/rmas/${id}/cancel`, { reason }),
  decision: (id: string, decision: 'WAIT_RESTOCK' | 'SWITCH_REFUND') =>
    api.post(`/rmas/${id}/decision`, { decision }),
  requestRefund: (id: string) => api.post(`/rmas/${id}/request-refund`),
  handover: (id: string, tracking_no?: string) => api.post(`/rmas/${id}/return-handover`, { tracking_no }),
  csDecision: (id: string, decision: 'APPROVE' | 'REJECT', note?: string) =>
    api.post(`/rmas/${id}/cs-decision`, { decision, note }),
  csProofRequest: (id: string, note: string) => api.post(`/rmas/${id}/cs-proof-request`, { note }),
  inspect: (id: string, results: any[]) => api.post(`/rmas/${id}/inspect`, { results }),
  review: (caseId: string, decision: 'CONFIRM' | 'OVERTURN', note?: string) =>
    api.post(`/reviews/${caseId}/decide`, { decision, note }),
  returnArrive: (sid: string) => api.post(`/sim/return-shipments/${sid}/arrive`),
  shipmentDeliver: (sid: string) => api.post(`/sim/shipments/${sid}/deliver`),
  refunds: (status?: string) => api.get<any[]>(`/finance/refunds${status ? `?status=${status}` : ''}`),
  refundSubmit: (id: string, pay_mode: string) => api.post(`/finance/refunds/${id}/submit`, { pay_mode }),
  refundQuery: (id: string) => api.post(`/finance/refunds/${id}/query`),
  adjustments: (status?: string) => api.get<any[]>(`/adjustments${status ? `?status=${status}` : ''}`),
  moneyAdjustment: (rmaId: string, reason: string, amount_fen?: number) =>
    api.post(`/rmas/${rmaId}/money-adjustment`, { reason, amount_fen }),
  inventoryAdjustment: (kind: string, payload: any, note?: string) =>
    api.post('/ops/inventory-adjustments', { kind, payload, note }),
  reviewAdjustment: (id: string, decision: 'APPROVE' | 'REJECT', note?: string) =>
    api.post(`/adjustments/${id}/review`, { decision, note }),
  executeAdjustment: (id: string) => api.post(`/adjustments/${id}/execute`),
  shipReplacement: (id: string, body?: any) => api.post(`/rmas/${id}/ship-replacement`, body ?? {}),
  inventory: () => api.get<any[]>('/ops/inventory'),
  ledger: (sku?: string) => api.get<any[]>(`/ops/ledger${sku ? `?sku_key=${encodeURIComponent(sku)}` : ''}`),
  restock: (sku_key: string, qty: number, note?: string) => api.post('/ops/restock', { sku_key, qty, note }),
  waitlist: () => api.get<any[]>('/ops/waitlist'),
  reconcile: () => api.get<any>('/ops/reconcile'),
  workbench: () => api.get<any>('/workbench'),
  reset: () => api.post('/admin/reset'),
  scenarios: () => api.get<any[]>('/drill/scenarios'),
  runScenario: (key: string) => api.post<any>(`/drill/run/${key}`),
  runAll: () => api.post<any>('/drill/run-all'),
  drillRuns: () => api.get<any[]>('/drill/runs'),
  whatifB: () => api.get<any>('/drill/whatif/protocol-b'),

  // ------------------------------------------------------------ 保内维修 / 修复保障
  repair: {
    modules: () => api.get<any[]>('/repair/modules'),
    compatibility: () => api.get<any[]>('/repair/compatibility'),
    addCompatibility: (body: any) => api.post('/repair/compatibility', body),
    apply: (body: any) => api.post('/repair/repairs', body),
    list: (status?: string) => api.get<any[]>(`/repair/repairs${status ? `?status=${encodeURIComponent(status)}` : ''}`),
    detail: (id: string) => api.get<any>(`/repair/repairs/${id}`),
    csCheck: (id: string, decision: 'PASS' | 'REJECT', note?: string) =>
      api.post(`/repair/repairs/${id}/cs-check`, { decision, note }),
    supplement: (id: string, symptoms: any[], image_note: string) =>
      api.post(`/repair/repairs/${id}/supplement`, { symptoms, image_note }),
    diagnose: (id: string, diagnoses: any[]) => api.post(`/repair/repairs/${id}/diagnose`, { diagnoses }),
    protocol: (id: string, body: any) => api.post(`/repair/repairs/${id}/protocol`, body),
    shopReturn: (id: string, body: any) => api.post(`/repair/repairs/${id}/shop-return`, body),
    shopRepair: (id: string, body: any) => api.post(`/repair/repairs/${id}/shop-repair`, body),
    confirm: (id: string, ts: string, note?: string) => api.post(`/repair/repairs/${id}/confirm`, { ts, note }),
    moduleShip: (id: string, body: any) => api.post(`/repair/repairs/${id}/module-ship`, body),
    selfInstall: (id: string, body: any) => api.post(`/repair/repairs/${id}/self-install`, body),
    remoteVerify: (id: string, body: any) => api.post(`/repair/repairs/${id}/remote-verify`, body),
    openDispute: (id: string, dispute_type: string, report: string) =>
      api.post(`/repair/repairs/${id}/disputes`, { dispute_type, report }),
    takeover: (id: string, note?: string) => api.post(`/repair/repairs/${id}/takeover`, { note }),
    approveReturn: (id: string, note?: string) => api.post(`/repair/repairs/${id}/approve-return`, { note }),
    resolveDispute: (id: string, decision: 'RESOLVED' | 'REJECTED', note: string) =>
      api.post(`/repair/repairs/${id}/resolve-dispute`, { decision, note }),
    guarantees: () => api.get<any[]>('/repair/guarantees'),
    fileClaim: (guaranteeId: string, reported_symptom: string) =>
      api.post(`/repair/guarantees/${guaranteeId}/claims`, { reported_symptom }),
    decideClaim: (claimId: string, body: any) => api.post(`/repair/claims/${claimId}/decide`, body),
    moduleHistory: (module_id?: string, sku_key?: string) =>
      api.get(`/repair/module-history${module_id ? `?module_id=${encodeURIComponent(module_id)}` : sku_key ? `?sku_key=${encodeURIComponent(sku_key)}` : ''}`),
    workbench: () => api.get<any>('/repair/workbench'),
    reconcile: () => api.get<any>('/repair/reconcile'),
  },
}

// ------------------------------------------------------------ 格式化

export function fen(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  return `¥${(n / 100).toFixed(2)}`
}

export function fmtTime(ts?: string | null): string {
  if (!ts) return '—'
  return ts.replace('T', ' ').slice(0, 16)
}

export const RMA_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  SUBMITTED: { label: '待客服核资格', tone: 'blue' },
  NEED_PROOF: { label: '待顾客补交付凭证', tone: 'amber' },
  CS_REJECTED: { label: '客服驳回', tone: 'red' },
  AWAIT_RETURN: { label: '已批准·待顾客交寄', tone: 'blue' },
  RETURN_IN_TRANSIT: { label: '退件在途', tone: 'cyan' },
  RETURN_ARRIVED: { label: '包裹到场·待验收', tone: 'amber' },
  DISPUTE_REVIEW: { label: '仓检差异·复核中', tone: 'orange' },
  INSPECTED_PASSED: { label: '验收合格', tone: 'green' },
  REPLACEMENT_READY: { label: '替换待补发', tone: 'violet' },
  REPLACEMENT_SHIPPED: { label: '替换已发货', tone: 'cyan' },
  WAIT_REPLACEMENT_STOCK: { label: '替换缺货·待选择', tone: 'amber' },
  REFUND_PENDING: { label: '待财务退款', tone: 'violet' },
  COMPLETED: { label: '已办结', tone: 'green' },
  CANCELLED: { label: '已撤销', tone: 'gray' },
  DISPUTE_RESOLVED: { label: '差异处理完结', tone: 'gray' },
}

export const INSPECT_LABEL: Record<string, string> = {
  PENDING: '待验收', PASSED: '合格', WRONG_ITEM: '错物/规格不符', MISSING: '少件/未见', DAMAGED: '损坏',
}

export const REFUND_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  DRAFT: { label: '待发起', tone: 'gray' },
  PAYING: { label: '支付中', tone: 'blue' },
  SUCCESS: { label: '退款成功', tone: 'green' },
  UNKNOWN: { label: '回执未知·待查询', tone: 'orange' },
  FAILED: { label: '支付失败', tone: 'red' },
  CANCELLED: { label: '已取消', tone: 'gray' },
}

export const RSV_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  ACTIVE: { label: '已预留（承诺形成）', tone: 'violet' },
  WAITING: { label: '等待库存（未承诺）', tone: 'amber' },
  RELEASED: { label: '已释放', tone: 'gray' },
  CONSUMED: { label: '已出库消耗', tone: 'green' },
}

export const SHIP_STATUS_LABEL: Record<string, string> = {
  CREATED: '已建单', HANDED_OVER: '已交承运/揽收', ARRIVED: '已到场', DELIVERED: '已妥投', CANCELLED: '已取消',
}

export const ACTION_LABEL: Record<string, string> = {
  APPLY: '提交申请', PROOF_SUBMIT: '提交补证', CS_REQUEST_PROOF: '客服要求补证', CS_APPROVE: '客服批准',
  CS_REJECT: '客服驳回', RESERVE_ACTIVE: '替换件预留', RESERVE_WAITING: '登记库存等待', RESERVE_ALLOCATED: '等待队列分配预留',
  RETURN_HANDOVER: '顾客交寄', PACKAGE_ARRIVED: '包裹到场', INSPECT_PASS: '验收合格', INSPECT_DISCREPANCY: '验收不符',
  REVIEW_CONFIRM: '复核维持不符', REVIEW_OVERTURN: '复核改判合格', CANCEL: '撤销申请',
  CUSTOMER_WAIT_RESTOCK: '顾客选择等补货', SWITCH_TO_REFUND: '顾客选择改退款',
  REFUND_DRAFT: '生成退款单', REFUND_PAID: '退款成功', PAY_RESULT_UNKNOWN: '支付回执丢失',
  REFUND_PAID_VIA_QUERY: '按退款号查询确认', REFUND_PAY_FAILED: '退款失败',
  REPLACEMENT_SHIP: '替换件真实发货', REPLACEMENT_DELIVERED: '替换件妥投', RMA_COMPLETED: '售后办结',
  CUSTOMER_REQUEST_REFUND: '顾客请求退款', ADJUSTMENT_REVIEW: '调整审批', ADJUSTMENT_REFUND_PAID: '调整退款付款',
}

// ------------------------------------------------------------ 保内维修字典

export const REPAIR_STATUS_LABEL: Record<string, { label: string; tone: string }> = {
  DIAGNOSIS_PENDING: { label: '待客服核购买/本体编号', tone: 'blue' },
  AWAIT_TECH_DIAGNOSIS: { label: '待技师诊断确认', tone: 'blue' },
  NEED_SUPPLEMENT: { label: '待顾客补证（不猜故障）', tone: 'amber' },
  DIAGNOSED_READY: { label: '诊断确认·待定交付协议', tone: 'violet' },
  AWAIT_RETURN: { label: '整件寄回·待顾客交寄', tone: 'cyan' },
  SHOP_REPAIRING: { label: '店内维修中', tone: 'cyan' },
  SHOP_REPAIR_DONE: { label: '店内修完·待确认', tone: 'amber' },
  MODULE_RESERVING: { label: '模块预留处理中', tone: 'blue' },
  WAIT_MODULE_STOCK: { label: '模块缺货·等待队列', tone: 'amber' },
  AWAIT_MODULE_SHIP: { label: '模块待寄出', tone: 'violet' },
  MODULE_DELIVERED_PENDING_INSTALL: { label: '模块已签收·待安装检查', tone: 'amber' },
  AWAIT_REMOTE_VERIFY: { label: '待技师远程核验', tone: 'cyan' },
  SELF_CHECK_FAILED: { label: '自助失败·待技师接管', tone: 'red' },
  TAKEN_OVER: { label: '已技师接管', tone: 'orange' },
  REPAIRED: { label: '已修复确认（保障起算）', tone: 'green' },
  CANCELLED: { label: '已取消', tone: 'gray' },
  REJECTED: { label: '客服驳回', tone: 'red' },
  CLOSED_OUT_OF_SCOPE: { label: '超范围关闭', tone: 'gray' },
}

export const REPAIR_PROTOCOL_LABEL: Record<string, string> = {
  RETURN_TO_SHOP: '整件寄回·技师拆装检查',
  MODULE_SELF_SERVICE: '寄获批模块·顾客按指引自助更换',
}

export const REPAIR_PHASE_LABEL: Record<string, string> = {
  DIAGNOSIS: '诊断检查', SHOP_INBOUND: '到店核验', SHOP_REPAIR: '店内维修检查',
  CUSTOMER_INSTALL: '顾客安装检查', REMOTE_VERIFY: '远程核验',
}

export const REPAIR_DISPUTE_LABEL: Record<string, string> = {
  SELF_INSTALL_FAIL: '自助装不上', WRONG_MODULE: '配件错号', BODY_DAMAGED: '本体已损坏',
  SHOP_VS_CUSTOMER: '店内检查与顾客体验相反', CONFIRMATION_LOST: '确认丢失',
}

export const REPAIR_FUND_LABEL: Record<string, { label: string; tone: string }> = {
  NORMAL: { label: '正常', tone: 'gray' },
  HELD: { label: '资金保护中（未核不结束退款占用/不扣款）', tone: 'red' },
  RELEASED: { label: '已核查解除保护', tone: 'green' },
  CHARGED: { label: '已扣款', tone: 'orange' },
}
