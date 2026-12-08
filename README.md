# 网店售后退换货 + 保内维修演练平台（React + TypeScript + FastAPI + SQLite）

一个可一键启动的网店售后（退货退款 / 同款同价换货 / **保内维修与修复保障**）全流程演练应用，完整落实题目要求的
**库存承诺时点协议**、角色分工、逐件验收、差异复核、按合格件原实付退款、替换真实补发、
支付回执丢失查询、获准调整与逐项对账，以及**保内维修的诊断许可、两种交付协议、模块履历、实际安装检查、
自助失败技师接管、30 日修复保障与异议资金保护**。承运、库存、款项全部为**本地演练端**，不接真实商店、快递或银行。

- 前端：React 18 + TypeScript + Vite + React Router（中文界面，角色化工作台）
- 后端：FastAPI + Pydantic + 原生 sqlite3（WAL，`BEGIN IMMEDIATE` 写事务保证竞争安全）
- 数据库：SQLite（文件 `data/aftersales.db`，首次启动自动建表并播种）
- 部署：根目录多阶段 `Dockerfile` + `docker-compose.yml`，单容器同时提供 API 与前端构建产物

> 本项目是**全栈应用**（含供用户完成业务操作的前端页面）；FastAPI 仍自带 OpenAPI/Swagger：
> 启动后访问 <http://localhost:8000/docs>。

---

## 1. 核心决策：换货替换件何时形成库存承诺？

题目给出两种商家都认可的承诺时点，并要求「落实一套库存协议，不要求两个库存引擎」。
本平台**选定并实现协议一：`APPROVE_RESERVE_V1` —— 客服批准换货申请的同一数据库事务内，
把同款同规格替换件从可售库存原子转为「预留」**。承诺说明页（`/commitment`）同时用纯计算轨迹
对照协议二（验收入仓后才预留）在题目五日样例下的不同结果，但不实现第二套库存引擎。

精确规则（后端 `backend/app/domain.py`）：

1. 库存按 **SKU（商品型号 + 规格的精确键）** 分三个桶记账：
   `stock_on_hand`（可售在库，含已预留）、`stock_reserved`（换货预留）、`stock_quarantine`（退回合格件隔离保管）；
   `available = on_hand - reserved`。所有变动追加 `stock_ledger`（append-only）。
2. 客服「批准换货」与预留处于**同一事务**：`available ≥ 1` 时生成 `ACTIVE` 预留、`reserved + 1`，
   **库存承诺此刻形成**；`available = 0` 时生成 `WAITING` 预留并进入 FIFO 等待队列，
   页面明确提示「承诺尚未形成」，顾客必须**明确选择继续等补货或改退款**，不假称批准保证现货。
3. **预留 ≠ 出库**。顾客撤销只释放本申请、本具体件名下未消耗的预留（`ACTIVE→RELEASED`）并解锁具体件，
   释放/补货触发等待队列 FIFO 分配（销售等待→出库交付；换货等待→激活预留）。
4. 补发岗真实发货时才同时 `on_hand -1, reserved -1`（`EXCHANGE_OUT`），预留转 `CONSUMED`；
   **已发出的预留不可能再释放回可售**。
5. 同型号不同规格是不同 SKU，库存与预留绝不按型号名混用；一张申请只能含同一精确规格的具体件。
6. **同一具体件任一时刻只能占用一张未结束售后申请**（申请即置 `IN_RMA + current_rma_id`，
   并有跨单重复校验）；并发争用由 SQLite 写锁 + 读-改-写守卫保证「两人争最后件只许一人取得有效占用」。

题目五日样例在本协议下的真实演算结果（剧本 `canonical-five-days`，13 项断言全过）：

| 时间 | 动作 | 本协议演算结果 |
| --- | --- | --- |
| 第0日 | A/B 获准换货 | 各预留 1 件，`reserved=2, available=0`，承诺形成 |
| 第1日 | C/D 依序各买1件 | 无现货，进入销售等待队列 |
| 第2日 | B 未寄并撤销 | 仅释放 B 自己的预留 → FIFO 分给 C，C 当日交付 |
| 第3日 | A 退物验收合格 | A 的预留早已有效 → 当日真实补发并妥投；A 原物入隔离桶 |
| 第5日 | 补货 2 件到仓 | D 按队列取得 1 件；最终 `on_hand=1, reserved=0, quarantine=1` |

协议二的对照（C/D 第1日买走两件、A 第3日无替换件只能等第5日或明确改退款）由
`GET /api/drill/whatif/protocol-b` 纯函数生成、在承诺说明页与演练中心展示，**不写库**。

---

## 2. 页面与交付物地图

| 题目要求的页面 | 路由 | 说明 |
| --- | --- | --- |
| 顾客申请与承诺说明 | `/apply`、`/commitment` | 选订单→勾选具体件→退货退款/同款换货；未知交付日期强制补证；两种承诺时点对照 |
| 客服处理 | `/cs` | 资格/30日期限/规格/补证核验，批准（同事务预留）/驳回/要求补证 |
| 仓检差异 | `/warehouse` | 包裹到场登记、逐件验收（合格/错物/少件/损坏）、差异由**非原经办**复核 |
| 替换库存与真实补发 | `/dispatch` | 三桶库存、台账、等待队列、补货分配、补发发货、承运妥投、末件竞争、对账 |
| 退款及未完事项 | `/finance`、`/pending` | 退款发起/回执丢失按号查询/幂等；资金调整审批付款；九类待办聚合 |
| 我的售后与详情 | `/my-rmas`、`/rma/:id` | 时间线、预留状态、运单、退款、按角色开放的全部操作 |
| **保内维修/修复保障** | `/repair`、`/repair/:id` | 维修申请、客服核购买/本体编号、技师结构化诊断、两种交付协议、模块履历、安装检查、异议接管、30 日保障复核 |
| 演练中心 | `/drill` | 17 个可重复运行的剧本（10 退换货 + 7 保内维修），含轨迹与逐项断言 |
| 登录 | `/login` | 10 个测试账号一键填充登录 |

每个售后单详情页（`/rma/:id`，组件 `src/components/RmaPanel.tsx`）按登录角色内联开放
补证、批准、交寄、到场、验收、复核、撤销、等待/改退款选择、退款发起与查询、调整申请、
补发与妥投等全部操作，并展示 append-only 事件时间线。

---

## 2.5 保内维修 / 修复保障（本次新增子域，`backend/app/repair.py` + `repair_scenarios.py`）

只承接**无电、无工具、非安全敏感**的机械模块更换——演练商品为「巧纳小收纳盒」的**替换卡扣（M-CLIP，10g/枚，
整件 1000g）**；电器或安全敏感维修明确不在平台范围（模块目录以 `needs_power / needs_tools /
safety_sensitive / self_service_allowed` 声明边界）。

### 2.5.1 维修组织、诊断与配件身份

- **一个主要维修组织**（`REPAIR-ORG-CENTRAL-V1`）。两种交付方式共用同一条状态路线，不另做一套可切换路线：
  - `RETURN_TO_SHOP` 整件寄回：技师拆装检查、修复证据集中，但要运大件、等往返；
  - `MODULE_SELF_SERVICE` 寄获批模块：由**明确愿意且有能力**（后端强校验 `capability_confirmed`）的顾客按无工具指引更换，
    少运整件、较早恢复，但增加顾客操作与远程核验；**配件签收不等于完成**。
- **客服核购买与本体编号**：申请即校验订单归属与机身本体编号（`SERIAL_MISMATCH` 拒绝），客服二次核验留痕。
- **技师据结构化现象 + 图片说明确认待修模块**：现象码必须来自顾客提供的结构化现象、必填检查步骤全部 PASS；
  确认不全只能 `NEED_SUPPLEMENT` 退回补证，**不自动猜故障、不预占模块**。
- **模块替代须有获批兼容关系**：`module_compatibility` 登记跨批次批准（如 B2026A→B2026B）；
  未获批准的 SKU 一律 `COMPAT_NOT_APPROVED` 拒绝。
- 每次修复把**原商品具体件、实际用件（模块/批次/安装人）、检查结果**绑定落 `repair_parts`，
  模块履历（`/repair` 模块履历 tab、`GET /api/repair/module-history`）可按模块/批次追溯配件身份。

### 2.5.2 完成时刻、运输重量、顾客工时（真实日历算出，不预填）

推进日历 `repair_calendar_entries` 逐程记录时长、运输本体重量、包装重量（**包装另记**）与顾客工时；
完成时刻与累计量由真实运单/用件/检查动作计算。题目 20 个相同卡扣故障由剧本 `repair-20-clip` 分两组各 10 人演算：

| 口径 | 整件寄回（每顾客） | 寄模块自助（每顾客） |
| --- | --- | --- |
| 运输本体 | 1000g × 去程 + 回程 | 10g 卡扣 × 单程 |
| 时长组成 | 去程 3 日 + 店内修 1 日 + 回程 3 日 = **7 日** | 模块单程 2 日 + 顾客安装**半日** = **2.5 日** |
| 题目 20 人口径 | 累计 **40000g**（剧本半组 10 人 = 20000g） | 累计 **200g**（剧本半组 10 枚 = 100g），包装另记 |
| 顾客操作 | 少动手 | **半日（4 小时）如实记工时，不写成服务零成本** |

剧本中自助组 10 人只有 8 人回填安装检查并通过远程核验；**另外 2 人仅模块签收、未反馈，系统保持
「模块已签收·待安装检查」，绝不标为已修好、也不起算保障**。

### 2.5.3 自助失败、异议与资金保护

- 顾客自检任一 FAIL 或远程核验不通过 → `SELF_CHECK_FAILED`；顾客可就「装不上 / 配件错号 / 本体损坏 /
  店内检查与体验相反 / 确认丢失」开异议。
- 异议开启即 `fund_state=HELD`：**未核前不提前结束退款占用、不向顾客再扣款**，并保留原尝试与原因。
- **原技师不能接管或自审、不能自行修改顾客反馈**（`HANDLER_CONFLICT` 403）；须由非原技师 `tech02` 接管，
  生成指向原单的返店维修单，再经「批准返店」调整（`REPAIR_RETURN_APPROVAL`）走店内闭环，核查后才解除资金保护。

### 2.5.4 30 日修复保障与再次报修

- 每个实际修复模块出具一张保障单：**自「修复确认时刻」起 30 日（含第 30 日）**，起算点不是寄出日，
  也**不重置整件原购买期限**。
- 再次报修时「同症状」仅标记为**候选**，技师须核实际问题：同症状且在窗内 → `SAME_SYMPTOM_CONFIRMED` 受理复核；
  第 31 日 → `OUT_OF_WINDOW`；其他模块故障 → `OTHER_MODULE_FAULT` 另认范围，不占本保障。
- 已退款原件再申请保修时，维修单通过 `rma_id` 关联原售后案件，使实物、修复事实、保障期限与原案件彼此可解释。

### 2.5.5 维修演练剧本（`backend/app/repair_scenarios.py`，并入统一 `run-all`）

| 剧本 key | 对应题目验证点 | 断言 |
| --- | --- | --- |
| `repair-20-clip` | **20 卡扣双路径**：7 日/40000g 对照 2.5 日/200g；未反馈 2 人不标修好、顾客工时非零 | 11 |
| `repair-cross-batch` | **同型号不同批次卡扣**：获批 B2026B 可替代，未获批 B-NOPE 拒绝 | 5 |
| `repair-half-packet` | **只收到半套模块**：齐套守卫，故障位未全修不能确认完成 | 3 |
| `repair-confirm-lost` | **模块已装但确认丢失**：用件已发生，缺核验不办结，补核验才起保障 | 3 |
| `repair-refunded-warranty` | **原件已退款又申请保修**：关联原 RMA，保障不重置原购买期限 | 4 |
| `repair-day30` | **第 30 日边界**：当天受理、次日超窗、其他模块另认范围 | 8 |
| `repair-dispute` | **自助失败/异议/接管**：原技师冲突、资金保护、非原技师获批返店 | 7 |


### 演练剧本（`backend/app/scenarios.py`，均调用与 HTTP 相同的领域服务）

| 剧本 key | 对应题目演示点 | 断言 |
| --- | --- | --- |
| `canonical-five-days` | 五日样例（批准即预留协议完整演算） | 13 |
| `short-pack` | **拆包少件**：两件各实付50、合格退1件只退50；原经办不能自审 | 6 |
| `wrong-extra` | **错物/多塞一件独立核查**，不按整单退款、不混规格库存 | 4 |
| `duplicate-unit` | **跨申请重复退同一具体件**被 `UNIT_OCCUPIED` 拦截，撤销后恢复 | 5 |
| `cancel-race` | **撤销与收货同刻**：8 轮真实线程竞争，唯一生效且账目一致 | 9 |
| `last-unit-race` | **旧库存页抢末件**：并发购买仅一人出库，另一人排队 | 4 |
| `payment-lost` | **支付回执丢失**：UNKNOWN→按原退款号查询→幂等唯一钱账 | 6 |
| `miscount-stock` | **换货后原物被误计销售库存**：错误更正 422 拦截，RESHELF 获批后才转可售 | 6 |
| `post-exchange-adjust` | **换货已发后又请求退钱**：直接退款被拒，走获准调整单独付款、不双履约 | 6 |
| `stockout-choice` | 无库存时顾客**明确选择继续等补货 / 改退款**两条路径 | 7 |

---

## 3. 技术栈与目录

```
/workspace/169
├── Dockerfile                 # 多阶段：node 构建前端 → python:3.12-slim 运行
├── docker-compose.yml         # 一键启动，SQLite 数据卷持久化
├── .dockerignore
├── README.md
├── data/                      # 运行时 SQLite（首次启动自动生成，已 gitignore）
├── backend/
│   ├── requirements.txt
│   ├── pytest.ini
│   ├── scripts/verify_e2e.py  # 对运行中服务的 HTTP 端到端验证（退换货 + 保内维修角色流程）
│   ├── tests/                 # 22 个 pytest（13 退换货 + 9 维修；剧本断言 + 领域不变量 + HTTP 流程）
│   └── app/
│       ├── main.py            # FastAPI、CORS、SPA 托管与深链接回退
│       ├── db.py              # SQLite schema、轻量列迁移、事务、种子数据、密码哈希
│       ├── auth.py            # HMAC 令牌与角色依赖
│       ├── domain.py          # 退换货领域服务/状态机/库存台账/退款/调整/对账（含维修等待分配钩子）
│       ├── repair.py          # 保内维修/修复保障领域服务（诊断、双协议、检查、异议、30日保障、对账）
│       ├── scenarios.py       # 10 个退换货剧本与协议二纯算对照（末尾并入 7 个维修剧本）
│       ├── repair_scenarios.py# 7 个保内维修/保障演练剧本
│       ├── scenario_common.py# 剧本共享基元（Script/ensure_users/_shipment_id），避免循环导入
│       └── routers/
│           ├── api.py         # 退换货 /api 路由
│           └── repair_api.py  # 保内维修 /api/repair/* 路由（26 个端点）
└── frontend/
    ├── package.json / vite.config.ts / tsconfig.json
    └── src/
        ├── api.ts             # 类型化 API 客户端、金额/状态字典（含维修命名空间与字典）
        ├── auth.tsx           # 登录态 Context
        ├── App.tsx            # 路由与角色化导航（含 /repair、/repair/:id）
        ├── styles.css
        ├── components/        # ui.tsx、RmaPanel.tsx、RepairPanel.tsx、ScenarioView.tsx
        └── pages/             # Login/Shop/Apply/Commitment/MyRmas/RmaDetail/Repair/RepairDetail
                               # CsWorkspace/Warehouse/Finance/Dispatch/Drill/Pending
```

金额一律以**整数分**存储与计算（前端显示元）；订单行快照保存商品规格、整数分实付单价、
已交付量与原付款人；售后退款始终回到订单 `payer_user_id`。

---

## 4. 本地启动

> 容器内已预装运行时：Python 3.12.10（`/opt/python-3.12/bin/python3`）、Node 22.14 / npm 10.9
> （`/opt/node-22/bin/node`、`/opt/node-22/bin/npm`）。下列命令在本工作区已实际执行通过。

### 方式 A：Docker Compose 一键启动（推荐交付方式）

```bash
cd /workspace/169
docker compose up --build
# 打开 http://localhost:8000 （前端与 API 同源；Swagger 在 /docs）
# 数据持久化在命名卷 aftersales-data（容器内 /app/data/aftersales.db）
docker compose logs -f
docker compose down          # 停止；加 -v 同时删除数据卷
```

Dockerfile 内 pip 使用清华镜像、npm 使用 npmmirror（均带官方源回退）。
当前验证容器内无 Docker 守护进程，故镜像构建未在本环境执行；应用本身已用下述本机方式完整验证。

### 方式 B：本机单进程（后端托管已构建的前端）

```bash
# 1) 后端依赖（工作区已创建 backend/.venv 并安装好依赖）
cd /workspace/169/backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt \
  -i https://pypi.tuna.tsinghua.edu.cn/simple

# 2) 前端构建（依赖已安装在 frontend/node_modules）
cd /workspace/169/frontend
/opt/node-22/bin/npm install --registry=https://registry.npmmirror.com
./node_modules/.bin/npm run build        # 产物 frontend/dist

# 3) 启动后端（会自动托管 frontend/dist，并把 /cs 等深链接回退到 index.html）
cd /workspace/169/backend
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

打开 <http://localhost:8000>。删除 `data/aftersales.db*` 后重启即恢复初始种子。

### 方式 C：前后端开发模式（热更新）

```bash
# 终端 1：后端
cd /workspace/169/backend && .venv/bin/uvicorn app.main:app --reload --port 8000

# 终端 2：前端（Vite 5173，/api 代理到 127.0.0.1:8000）
cd /workspace/169/frontend && /opt/node-22/bin/npm run dev
# 打开 http://localhost:5173
```

### 重置演示数据

- 界面：用 `admin` 登录 → 调用 `POST /api/admin/reset`（管理员工具，或在演练页重新运行剧本，剧本按 tag 自清重跑）。
- 命令行：`rm -f /workspace/169/data/aftersales.db*` 后重启后端。

---

## 5. 测试账号（密码均为 `demo123`）

登录页提供一键填充按钮；也可直接在登录表单输入。

| 账号 | 姓名 | 角色 | 用途 |
| --- | --- | --- | --- |
| `lin` | 林晓 | 顾客 | 主顾客：订单含 14/25 天内交付、45 天超 30 日期限、**交付日期未知需补证**等样例；原付款人 |
| `he` | 何雨 | 顾客 | 第二位顾客 |
| `cs01` | 陈静 | 客服 | 核资格、批准换货（形成预留）、要求补证、调整审批 |
| `wh01` | 王仓 | 仓管 | 到场登记、逐件验收（差异原经办） |
| `wh02` | 李复核 | 仓管 | **仓检争议非原经办复核**（wh01 不能自审，后端 403） |
| `fin01` | 钱进 | 财务 | 退款发起 / 按原退款号查询 / 调整付款 |
| `dp01` | 赵发 | 补发岗 | 替换件真实出库发货、模拟妥投、维修模块寄出 |
| `tech01` | 周技师 | 技师 | 维修诊断确认、店内修、安装检查、远程核验、自助失败接管（原经办） |
| `tech02` | 吴复核 | 技师 | **异议/接管处理人（非原经办）**：原技师不能自审，须由此账号接管核查 |
| `admin` | 管理员 | admin | 全部权限（仍受职责分离业务校验约束）、补货、重置、运行演练 |

建议体验路径：`admin` 登录 → 演练中心「一键运行全部剧本」查看 10 个剧本轨迹与断言；
或用 `lin` 登录 → 商城/订单对 `O-SEED-001`（两件耳机）发起申请，再依次切换
`cs01 → wh01/wh02 → dp01 → fin01` 完成协作闭环。

---

## 6. 验证方式与已实际执行的结果

以下验证均在本工作区真实执行（2026-12-08 复核），结论只记录实际输出：

1. **后端单元/集成测试**：`cd backend && .venv/bin/python -m pytest tests/ -p no:warnings`
   → **`22 passed`**。在原 13 项（退换货剧本断言、具体件唯一占用、部分合格只退 5000 分、争议复核非原经办 403、
   回执丢失幂等、并发竞争、FastAPI HTTP 流程）之上，新增 `tests/test_repair.py` 9 项，覆盖：7 个维修剧本全过、
   诊断不全须补证不猜故障、未获批兼容替代拒绝、本体编号不一致拒绝、自助能力确认强制、第 30 日边界、
   异议原技师冲突与资金保护、20 卡扣精确重量/工时/未反馈不标修好、维修对账并入全局对账。
2. **剧本演算**：`scenarios.run_all()` → **17/17 剧本 `ok=True`**（10 退换货 + 7 保内维修），
   断言合计 **107/107 通过**（退换货 66 + 维修 41：11+5+3+3+4+8+7）。
3. **真实 HTTP 端到端**：启动 `uvicorn app.main:app --port 8000` 后运行
   `.venv/bin/python scripts/verify_e2e.py` → **`VERIFY_OK`，全部检查 PASS**（脚本内 44 个 `check` 断言点）：
   健康检查、`/` 与 `/drill`、`/cs`、`/repair` 深链接 SPA 回退、构建 JS 资源、10 个账号登录角色、
   错误密码/无令牌 401、`run-all` 十七剧本、五日样例最终状态、lin 退换货完整角色协作，以及一条**保内维修
   HTTP 角色协作**（本体编号 400 → 申请 → 客服 403 越权 → 核购买 → 技师诊断 → 自助能力 400 → 模块预留 →
   模块出库 10g → 顾客安装检查记 4 小时工时 → 远程核验 REPAIRED 起算保障 → 第 30 日复核受理 →
   维修域/全局对账通过 → 模块履历可查）。
4. **前端类型与构建**：`cd frontend && ./node_modules/.bin/tsc --noEmit` → 退出码 0；
   `./node_modules/.bin/vite build` → 成功（`dist/index.html` + CSS 14.4KB + JS 278.7KB，**54 模块**）。
5. **手工/页面验证建议**：启动后按第 5 节路径点击；演练中心每个剧本可展开完整轨迹与断言；
   「保内维修」页含维修单/申请/保障再次报修/模块履历/模块清单兼容五个 tab；
   `/drill` 的「一键运行全部剧本」可重复执行（剧本按 tag 自清重跑）。

> 说明：本容器内没有 Docker 守护进程/`docker` CLI，因此未实际执行 `docker compose build`；
> Dockerfile/compose 按标准多阶段与 Compose 规范编写，应用已用等价的本机运行时（同一 Python/Node 版本体系）
> 完成上述全部验证。

---

## 7. 关键业务与合规规则（与题目逐条对应）

- **订单快照**：商品规格、整数分实付单价、已交付量、原付款人；无优惠券、无运费争议。
- **30 日售后期限**为虚构商家规则，按服务端/剧本时间与订单 `delivered_at` 计算；
  **交付日期未知时必须补证**（`proof_text`），申请与客服批准两处强制，绝不改用下单日。
- **交寄、包裹到场、逐件验收合格/不符分别记录**（`shipments` + `rma_events` + `rma_items`）；
  客服动作不产生实收效果。
- **退款**：仅对 `refund_eligible=1` 的合格件按 `unit_price_fen` 汇总，退到 `order.payer_user_id`；
  两件各 50 元、退 1 件合格只退 50 元；少件/错物/多塞件独立核查，不按整单退款、不给额外物退款。
- **支付未知**：退款置 `UNKNOWN`，禁止再次发起（`PAY_UNKNOWN_QUERY`），只能按原退款号查询
  本地网关交易；查询成功幂等补记唯一钱账（`money_ledger.idempotency_key` 唯一）。
- **仓检争议**：`review_cases` 记录原经办，复核人等于原经办时后端 403 `REVIEWER_CONFLICT`。
- **真实钱物只能经获准调整**：`adjustments` 有 PROPOSED→APPROVED→EXECUTED 流程；
  库存更正不得把隔离桶退件直接转入可售（执行层 422），再上架必须走 `RESHELF`；
  换货已发后的退款走 `MONEY_ADJUST` 独立退款单（`idempotency_key=ADJUST:{id}`），不双履约；
  所有历史通过事件/台账追加，不覆写。
- **对账** `GET /api/ops/reconcile`：库存桶与台账重算一致、ACTIVE 预留合计=reserved、
  具体件无跨单重复占用、退款金额=合格件原实付、成功退款钱账唯一、换货出库=CONSUMED 预留、
  等待队列与预留/订单状态一致等。
- 全部操作有角色令牌鉴权（`Authorization: Bearer <token>`），前端按角色显示操作，后端强制角色与职责规则。

## 8. API 速览（完整文档见 `/docs`）

- 认证：`POST /api/auth/login`、`GET /api/auth/me`、`GET /api/meta/demo-accounts`、`GET /api/meta/protocol`
- 商城/订单：`GET /api/catalog/skus`、`POST /api/shop/orders`、`GET /api/orders`
- 售后：`POST /api/rmas`、`GET /api/rmas`、`GET /api/rmas/{id}`、`POST /api/rmas/{id}/proof|cancel|decision|request-refund|return-handover|cs-decision|cs-proof-request|inspect|ship-replacement|money-adjustment`
- 复核/承运：`POST /api/reviews/{caseId}/decide`、`POST /api/sim/return-shipments/{id}/arrive`、`POST /api/sim/shipments/{id}/deliver`
- 财务/调整：`GET /api/finance/refunds`、`POST /api/finance/refunds/{id}/submit|query`、`GET/POST /api/adjustments`、`POST /api/adjustments/{id}/review|execute`
- 运营：`GET /api/ops/inventory|ledger|waitlist|reconcile`、`POST /api/ops/restock|inventory-adjustments`、`GET /api/workbench`、`POST /api/admin/reset`
- 演练：`GET /api/drill/scenarios|runs|whatif/protocol-b`、`POST /api/drill/run/{key}|run-all`
- 保内维修：`GET /api/repair/modules|compatibility|workbench|reconcile|module-history|guarantees`、`POST /api/repair/compatibility`、
  `POST /api/repair/repairs`、`GET /api/repair/repairs[/{id}]`、
  `POST /api/repair/repairs/{id}/cs-check|supplement|diagnose|protocol|shop-return|shop-repair|confirm|module-ship|self-install|remote-verify|disputes|takeover|approve-return|resolve-dispute`、
  `POST /api/repair/guarantees/{id}/claims`、`POST /api/repair/claims/{id}/decide`
