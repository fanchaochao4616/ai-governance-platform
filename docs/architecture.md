# 架构说明

> 主入口：[plan.md](./plan.md) · 决策：[decisions.md](./decisions.md) · PRD：[PRD_v0.5.md](./PRD_v0.5.md)

---

## 1. 系统上下文

```
用户(浏览器) → Web UI (static) → FastAPI (/api/v1/*)
                                      │
                    ┌─────────────────┼─────────────────┐
                    ▼                 ▼                 ▼
              Domain Services    Agents (xAI)     SQLite + files
              (job/round/qc/     QCAgent          data/app.db
               prompt/export)    AnnotatorAgent   data/uploads
                                                  data/exports
```

---

## 2. 逻辑分层

| 层 | 路径 | 职责 |
|----|------|------|
| UI | `app/web/` | 登录壳、Job 配置、详情三栏、模板库 |
| API | `app/api/routes_*.py` | REST、上传、后台任务入队、鉴权依赖 |
| Domain | `app/services/` | 业务规则、状态迁移、指标、IO、鉴权 |
| Agents | `app/agents/` | Prompt 组装、结构化输出、模型角色 |
| Infra | `app/db.py`, `llm_client.py`, `config.py` | DB、LLM、环境配置 |
| Models | `app/models.py`, `app/schemas.py` | 持久化实体 + API 契约 |
| FSM | `app/state_machine.py` | Job/Round 状态枚举与转移约束 |

---

## 3. 核心实体关系

```
Job 1──* AnnotationRecord   (seq 永久主键，job 内唯一)
Job 1──* GoldTestItem       (initial | qc_correction)
Job 1──* Round
Job 1──* PromptVersion
Round 1──* QCSample
Round 1──* QCFeedback       (按 round 关联)
PromptTemplate 1──* PromptTemplateVersion
User 1──* Session           (SQLite 鉴权)
EventLog                    (埋点/审计)
```

### 3.1 AnnotationRecord.rounds（JSON）

每轮一条：

```json
{
  "round": 1,
  "label": "1",
  "confidence": 0.91,
  "reasoning": "...",
  "prompt_version_id": 3,
  "model": "grok-4-1-fast",
  "created_at": "ISO-8601"
}
```

`final_label` / `conflict` 在多轮平均（`POST .../finalize`）时写入。

---

## 4. Job 状态机

```
CREATED
  → GOLD_OPTIMIZING
  → GOLD_READY | GOLD_FAILED | BUDGET_EXCEEDED | FAILED
  → ROUND_LABELING
  → AWAIT_DECISION_THRESHOLD   # 看置信度分布后设阈值，批量得 满足/不满足
  → AWAIT_CONFIDENCE_BINS
  → AWAIT_QC
  → AWAIT_DECISION
  → PROMPT_IMPROVING → ROUND_LABELING   (continue)
  → COMPLETED                           (stop + finalize)
  → CANCELLED | FAILED | BUDGET_EXCEEDED
```

**原则**：`AWAIT_*` 必须人工推进；系统不自动 skip 轮次。

Round 状态：`LABELING` → `AWAIT_THRESHOLD` → `AWAIT_BINS` → `AWAIT_QC` → `AWAIT_DECISION` → `COMPLETED` | `FAILED`

---

## 5. 主业务流程（UI 当前）

```
登录 → 新建 Job（细则 + 可选模板）
        ↓
上传 Dataset + Gold → 确认开始数据标注
        ↓
Gold 优化 → 全量标注（live-progress KPI）
        ↓
应用判定阈值（0/1）→ 分层切点 + 应用分层并抽 QC
        ├─ 同时按 from_round–to_round 多轮平均（finalize）
        └─ 右侧展示 QC 样本（0/1）
        ↓
主栏编辑 Prompt / 修改说明 → 重新标注（置信度层 from–to）
        ├─ 若 Prompt 有改动：落新版本，跳过 LLM 自动改写
        └─ 仅指定层子集进入新 Round
        ↓
导出 Excel / CSV（zip）
```

可选：右侧 **历史版本** → Diff / 回滚。

---

## 6. Job 详情 UI 布局

```
┌─────────┬──────────────────────────────┬─────────────────┐
│ 侧导航  │ 主栏：阈值/分层 + QC 操作     │ 右侧设置栏：     │
│ Jobs    │      + 底部「提示词修改」     │  KPI / 上传     │
│ 新建    │                             │  下载导出       │
│ 模板库  │                             │  或 QC / 历史   │
└─────────┴──────────────────────────────┴─────────────────┘
顶栏：← 返回列表 | 标题 | 系统设置 | 用户
```

---

## 7. AI 调用设计

| Agent | 模型配置 | 输入 | 输出 |
|-------|----------|------|------|
| QCAgent | `XAI_QC_MODEL` | schema、细则、badcase、feedback | prompt_text + improvement_suggestion |
| AnnotatorAgent | `XAI_ANNOTATOR_MODEL` | **仅 text** + 细则 + prompt（**无 taxonomy**） | `{confidence, reasoning}` → 阈值映射 `1`/`0` |

- `llm_client`：JSON 解析失败可重试  
- Token 经 `on_usage` 回写；预算>0 时超限 `BUDGET_EXCEEDED`  
- Guardrail：confidence clamp [0,1]；**禁止 seq 进入模型消息**  

---

## 8. 关键 API 一览

| 方法 | 路径 | 说明 |
|------|------|------|
| POST/GET | `/api/v1/auth/*` | 登录、登出、me、改密 |
| POST | `/api/v1/jobs` | 创建 Job |
| POST | `/api/v1/jobs/{id}/dataset` | 上传 CSV/XLSX |
| POST | `/api/v1/jobs/{id}/gold` | 上传 Gold |
| POST | `/api/v1/jobs/{id}/start-annotation` | **一键** Gold→全量（后台） |
| POST | `/api/v1/jobs/{id}/start` | 兼容：仅 Gold |
| POST | `/api/v1/jobs/{id}/start-full-label` | 兼容：仅全量 |
| GET | `/api/v1/jobs/{id}/live-progress` | 过程 KPI |
| POST | `/api/v1/jobs/{id}/decision-threshold` | 设判定阈值 → 0/1 |
| GET | `/api/v1/jobs/{id}/confidence-distribution` | 置信度分布 |
| POST | `/api/v1/jobs/{id}/rounds/{r}/confidence-bins` | 分层 + 抽 QC |
| GET/POST | `.../qc-samples` / `.../qc` | QC 列表 / 提交 |
| POST | `.../decision` | 继续重标（可带 `prompt_text`） |
| POST | `/api/v1/jobs/{id}/finalize` | 多轮平均（UI 在抽 QC 时调用） |
| GET | `/api/v1/jobs/{id}/export?format=csv\|xlsx` | 导出 |
| * | `/api/v1/templates*` | 模板库 CRUD/版本/diff/激活 |
| * | `/api/v1/jobs/{id}/prompt-versions*` | 版本列表/diff/回滚/新建 |

完整 OpenAPI：启动后访问 `/docs`。

---

## 8.1 数据区（训练集 / 测试集 / 临时区）

数据集仍是「SQL 元数据 + 文件包」：`managed_datasets` 只存目录信息，样本在 `data/datasets/{id}/`。新增 `zone` 字段区分三个数据区：

| zone | 含义 | 持久化 | 向量索引 | 过期 |
|------|------|--------|----------|------|
| `train` | 训练集 | 是 | 上传时建 | 无 |
| `test` | 测试集 | 是 | 上传时建 | 无 |
| `temp` | 临时区（标注结果等一次性文件） | 否 | 不建 | `TEMP_TTL_HOURS`（默认 24h） |

`managed_datasets` 新增列：

- `zone`：数据区，默认 `train`
- `purpose`：`bert_cls` / `llm_sft` / `eval` / `scratch`
- `source`：`upload` / `clean_export` / `annotation_export` / `generate`
- `parent_dataset_id`：血缘（由哪个数据集派生）
- `label_column`：监督标签列（如 0/1 风控标签）
- `content_hash`：按 (id, text) 序列计算的整体哈希，**同一数据区内**上传去重；可用 `allow_duplicate` 绕过
- `expires_at`：仅 temp 区有值

接口：

- `POST /api/v1/datasets`：新增表单字段 `zone` / `purpose` / `label_column` / `allow_duplicate`
- `GET /api/v1/datasets?zone=`：按数据区过滤；列表时顺带清理已过期临时数据
- `GET /api/v1/datasets/zones`：各区数据集数与样本数
- `POST /api/v1/datasets/{id}/promote`：临时区转入 train / test
- `POST /api/v1/datasets/cleanup-temp`：手动清理过期临时数据

服务启动时也会清理一次过期临时数据。

## 8.2 两层固定列数据表（train / test × recent / stable）

与 `managed_datasets` 并行的一套表，面向 BERT / 大模型训练，由 `app/services/tier_store.py` 和 `app/api/routes_tables.py` 实现。

| 表 | 含义 |
|----|------|
| `train_recent` / `test_recent` | 近期层：用户近期上传，可频繁修改替换 |
| `train_stable` / `test_stable` | 稳定层：效果稳定后的数据 |
| `train_all` / `test_all` | 合并视图（recent UNION ALL stable，多一列 `tier`），训练时读取 |

固定列（四张表结构一致）：`index`（INTEGER 主键自增，上传时忽略输入值）、`requestid`（缺省 `default`）、`text`*、`label`*、`cn_label`（缺省 `default`）、`tag`*；带 * 为必填，缺失的行被拒绝并返回行号与原因。

向量与检索：

- 上传后向量化在后台执行（TF-IDF 与 BGE 各自独立），请求立即返回；向量按表存放于 `data/vectors/{表名}/{tfidf|model}/`，状态记在 `status.json`
- 向量检索对两层分别加载索引后合并排序；空表或索引未建的层会被跳过并在返回里带 `skipped_tiers` / `pending_tiers`
- TF-IDF 词表每层独立，两层分数不完全可比（固有限制）
- 关键词检索：关键词经 `data/synonyms.json`（可编辑）展开同义词后，用 `REGEXP` 命中任一词
- SQL 检索：先选表并调用 `/tables/sql/connect`，再调用 `/tables/sql/query`；只允许单条 SELECT，只读连接 + authorizer，注册 Python `REGEXP` 函数，最多 2000 行、10 秒超时；SQL 只能引用已连接的表
- 检索方式由库自动判断模态（`/tables/{split}/modality`），目前均为文本；BERT 筛选、本地大模型筛选暂未实现

数据上传暂存区与入库：

- 独立的「数据上传」页（`/api/v1/uploads`）只把文件放进磁盘暂存区 `data/uploads/staging/`，不写数据库，24 小时后自动清理（启动时与列表时都会清理）；上传时只解析一次，返回列、行数、预览和缺失的必填列。
- 数据表库不再直接上传文件，而是选择暂存文件入库：`POST /tables/{split}/{tier}/import-staged`。入库后暂存文件保留，由用户手动删除或等待过期，便于重试。
- 切分比例：入训练集时可设 `test_ratio`（0 到 0.9，带 `seed` 可复现），随机抽出的部分只写入**同层**测试表（近期层只进 `test_recent`，稳定层只进 `test_stable`）；入测试集时不允许再切分。
- 向量索引行数上限：单表超过 `TIER_INDEX_MAX_ROWS`（默认 200000）时，不再构建 TF-IDF 与 BGE，状态记为 `skipped`，向量检索会返回明确原因，SQL 检索不受影响。原因：TF-IDF 稠密矩阵为「行数 × 词表维度」，百万级行数会占用数十 GB 内存。

接口：`GET /tables`、`POST /tables/{split}/{tier}/import-staged`、`GET /tables/{split}/{tier}/rows`、`POST /tables/{split}/recent/promote`、`POST /tables/{split}/search`、`GET /tables/{split}/modality`、`POST /tables/sql/connect`、`POST /tables/sql/query`。

## 9. 目录地图

```text
E:\vibecoding\
  docs/                 # PRD、plan、架构、决策、TODO、状态
  app/
    main.py
    models.py / schemas.py / state_machine.py / db.py
    agents/             # qc_agent, annotator
    services/           # 业务 + auth + pipeline
    api/                # 路由（含 routes_auth）
    web/                # index.html + static/
  config.py
  llm_client.py
  tests/
  data/                 # gitignored：db / uploads / exports
```

---

## 10. 运行时与配置

| 变量 | 含义 |
|------|------|
| `XAI_API_KEY` | 调用 LLM 必需 |
| `XAI_QC_MODEL` / `XAI_ANNOTATOR_MODEL` | 双模型 |
| `DATA_DIR` / `DB_PATH` | 数据与库路径 |
| `DEFAULT_QC_PER_BIN` | 每层默认 QC 配额 |
| `ANNOTATOR_CONCURRENCY` | 标注并发 |
| `DEFAULT_ADMIN_USERNAME` / `PASSWORD` | 首启管理员 |

启动：`python -m uvicorn app.main:app --reload --port 8000`
