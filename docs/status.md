# 项目状态

> 主入口：[plan.md](./plan.md) · 待办：[TODO.md](./TODO.md)  
> **最后更新**：2026-07-27

---

## 总览

| 项 | 值 |
|----|-----|
| 产品 | 内容风控文本分类标注平台 |
| PRD | [PRD_v0.5.md](./PRD_v0.5.md) |
| 阶段 | **初版可交付（内部 pilot）** — 标注闭环 + 数据集库 + 多模式清洗 |
| 测试 | `pytest`（不依赖真实 LLM） |
| 交付形态 | FastAPI + 原生 Web UI + SQLite 鉴权 + xAI / 本地 Ollama |

---

## 里程碑完成情况

| ID | 里程碑 | 状态 | 说明 |
|----|--------|------|------|
| M1 | 骨架与数据层 | ✅ | models、Job CRUD、CSV/Excel 导入、seq |
| M2 | 双 Agent + Gold 闭环 | ✅ | QC/Annotator、`gold_optimize`、PromptVersion |
| M3 | 全量标注 + 置信度 + QC | ✅ | 批标注、bins、分层抽样、QC 提交与 gold 增长 |
| M4 | 决策 + 多轮 + 导出 | ✅ | decision、子集重标、多轮平均、CSV/XLSX |
| M5 | Prompt 知识库 + UI | ✅ | 模板版本/diff/激活 + Job 内 Prompt 历史 |
| M6 | 监控/测试/README | ✅ | events、metrics、tests、README |
| M7 | 鉴权 + 详情页密集 UX | ✅ | SQLite 登录；Job 三栏布局；QC/历史占用右侧栏 |
| M8 | 初版收尾与代码清理 | ✅ | 去掉死代码/脚手架；文档同步至当前行为 |
| M9 | 数据集库 + 多模式清洗 | ✅ | 训练包存储、TF-IDF/BGE/LLM 清洗、diff 回退、id_ref 导出 |

---

## 数据集与清洗（2026-07 增量）

| 能力 | 状态 | 代码入口 |
|------|------|----------|
| 数据集库上传/列表/下载 | ✅ | `dataset_manage_service`, `routes_datasets` |
| 文件包 data.jsonl + manifest | ✅ | `dataset_store` |
| TF-IDF / BGE 索引与检索 | ✅ | `dataset_vector` |
| 清洗 match（kw/regex/vector/llm） | ✅ | `dataset_clean_ops.match_records` |
| 删除 id + diff 历史 / 回退 | ✅ | `apply_delete`, `restore_op`, `get_op_diff` |
| 结果阈值 + 反选（前端本地） | ✅ | `app/web/static/app.js` |
| 无条件列表勾选删除 | ✅ | browse selectable + `manual` apply |
| 导出到库仅 id 引用 | ✅ | `save_effective_as_dataset` → `kind=id_ref` |

清洗约定：

- **不改写** 原始 `data.jsonl`；`clean/ops/*.json` 记删除/回退
- **删除选中** = 改 deleted 集合 + 写 diff（进度），无单独「保存进度」按钮
- **导出到数据集库** = `include_ids.json` + manifest，不复制全文

---

## 数据区与登录（2026-11 增量）

- 数据集按 `zone` 分为训练集 / 测试集 / 临时区，详见 [architecture.md](./architecture.md) §8.1
- 上传表单可选数据区、用途、标签列、是否允许重复；同一数据区内容相同会被拒绝
- 临时区不建向量索引，带 24 小时过期时间，可「转入训练集/测试集」
- 数据集列表支持按数据区筛选，并显示数据区徽标
- 登录页重做为左右分栏（品牌区 + 登录表单，可显示/隐藏密码）
- 默认管理员密码改为 `admin`；注意 `ensure_default_admin` 只在 users 表为空时生效，已有库需手动重置
- `change-password` 接口仍要求新密码至少 6 位，因此 5 位的默认密码无法通过该接口改回
- `tests/test_auth.py` 改为直接写库恢复默认密码

### 两层数据表与上传提速（2026-11-29 增量）

- 新增 train/test 两层固定列数据表、合并视图、SQL 检索、多方式检索，详见 [architecture.md](./architecture.md) §8.2；前端入口为侧栏「数据管理 → 数据表库」
- 旧数据集上传（`POST /datasets`）改为后台建向量索引，响应不再等待 BGE；已实测上传约 0.04 秒返回
- 已在 `.venv` 安装 `sentence-transformers`（含 torch CPU 版）
- 登录页重做为品牌区 + 表单卡片
- 未实现：BERT 筛选、本地大模型筛选；稳定层/近期层的单行编辑界面
- 未在浏览器里目视验证新登录页和数据表库页的样式，仅验证了接口与资源可访问

### 数据上传页与按比例切分（2026-11-29 增量）

- 新增侧栏「数据上传」页：文件只进暂存区，不入库，24 小时后清理；数据表库改为选择暂存文件入库，并支持按比例把一部分切分到同层测试表
- 新增向量索引行数上限（默认 20 万行，环境变量 `TIER_INDEX_MAX_ROWS`），超限的表标记为 `skipped`
- `train_recent` 现有约 123 万行真实数据（index 1 到 1239970，由用户导入）。这批数据没有向量索引，只能用 SQL 检索；如需向量检索，需要先分批或抽样，或调大上限并确认内存足够
- 联调中发现：入库后对整表重建索引会把后台进程内存推到约 17.8 GB，已通过行数上限修复并重启服务
- 尚未处理：入库后每次都对整表重建索引，增量入库应只处理新增行；暂存区文件过大时的内存占用
- 未在浏览器里目视验证「数据上传」页与新的入库区的样式，仅验证了接口

### 上传页：预览、质检、保存流程（2026-11-29 增量）

- 「数据上传」页流程改为：上传后下方出现预览，预览无误后点「分析质检」，列出质检项（必填列、text/label/tag 空值、文本重复、文本长度、疑似乱码、标签冲突、标签分布、额外列、数据规模），风险项标红，提示项标黄，通过项标绿
- 存在风险项时必须勾选「已知晓风险，忽略并保存」才能保存；保存后文件写入磁盘（数据集库，按所选训练集或测试集），暂存文件随即删除，页面自动跳转到数据集库并选中新数据集
- 相关代码：`app/services/tier_qc.py`、`app/api/routes_uploads.py`（`POST /uploads/{id}/analyze`、`POST /uploads/{id}/save`）
- 保存超过 `TIER_INDEX_MAX_ROWS` 行的数据集时不会自动建向量索引
- 这条保存路径写入的是数据集库（`managed_datasets`），不是 `train_recent` 等固定列两层表；两套体系仍然并行，尚未打通
- 已用带问题的小 CSV 实测：质检识别出 tag 为空和标签冲突两项风险，未勾选忽略时保存返回 400，勾选后保存成功；测试数据集已删除
- 未在浏览器里目视验证预览区、质检面板的样式

### 上传页与数据集管理页重排（2026-11-29 增量）

- 「数据上传」页去掉了「暂存文件」列表，只保留上传、预览、分析质检、保存四步；顶部改为突出的上传区。暂存文件仍在服务端保留 24 小时后自动清理，但页面不再列出
- 侧栏与页面标题「数据集库」改名为「数据集管理」；其他页面里提到「数据集库」的说明文案暂未统一
- 数据集管理页：左栏去掉了模态筛选（目前只有文本模态可用），只保留数据区筛选；右栏顶部新增统计卡片（样本数、数据区、向量索引、状态），文件包路径文案已精简
- 点击数据集不再自动加载预览，详情接口以 `preview=false` 请求；点「加载预览」按钮才请求 `preview=true`（20 行）。已用接口验证两种参数的返回差异
- 清理了 `loadUploadsPage`、`dsModalityFilter` 等随之失效的前端代码
- 未在浏览器里目视验证这两个页面的排版，只验证了接口、资源和 JS 语法

### 上传页：质检独立页与警告项修复（2026-11-29 增量）

- 上传预览默认单行不换行（横向滚动，单元格超长以省略号截断）；点「解析」后切到独立的质检页，可「返回预览」
- 质检页每个非通过项右侧有「修复」按钮，调用 `POST /uploads/{id}/fix`，修复后自动重新质检并刷新预览：空 text/label/tag 与重复、过短过长、乱码、标签冲突项会删除问题行（冲突项保留首条），额外列项去掉额外列，缺失必填列项按填入的默认值补列
- 删行类修复会直接改写暂存文件，修复前有确认框；修复后若无剩余数据则拒绝
- 已用 5 行问题 CSV 实测：逐项修复后风险 2 降到 0；缺填充值和未知项都返回 400
- 注意：先修复「文本重复」会把同文本的冲突行一并去掉，之后「标签冲突」修复显示移除 0 行，属预期
- 未在浏览器里目视验证单行预览、质检页与修复按钮的样式，只验证了接口和 JS 语法

### 引导式修复与入库（2026-11-29 增量）

- 数据集管理页删除了「保存」按钮（它只是把名称和说明写回，不改数据）；名称、说明改为只读展示
- 数据表库的「从数据集入库」下拉框不再因缺列置灰；点「入库」时先调用 `GET /tables/inspect-dataset/{id}`，缺必填列或有可映射的额外列时在下方展开引导区：缺失列可映射一个源列或填默认值（默认 `default`），text 只能映射不能填默认值；确认后带 `mapping` / `defaults` 调用 `POST /tables/{split}/{tier}/import-dataset`
- 上传质检页点「修复」不再弹窗，而是在该警告项下方展开引导区：缺必填列为每个缺失列提供默认值输入框（预填 default），额外列为每列提供映射下拉（映射到缺失的固定列，或删除此列），删行类显示说明后确认；接口 `POST /uploads/{id}/fix` 新增 `options.defaults` / `options.mapping`
- 已实测：inspect 返回缺失列与额外列；缺列且无默认值的入库返回 400 且未写库；修复的空默认值返回 400，默认值填充与 channel 映射为 requestid、丢弃 note 后质检变为 0 风险 0 提示
- 未在浏览器里目视验证引导区的样式与交互，只验证了接口和 JS 语法

### 上传页：先映射字段再质检（2026-11-29 增量）

- 上传后先出现「字段映射」面板：列名与固定列（requestid、text、label、cn_label、tag）同名（大小写不敏感，text 支持 content/文本/内容/正文 等别名）的自动匹配，其余手动选择源列；必填列未映射时不能确认。必填列都已自动匹配时自动完成映射
- 映射确认后才启用「质检」按钮（原「解析」已改名为「质检」）。映射会把源列重命名为固定列名并改写暂存文件，其他列保留，由质检的「额外列」项继续处理
- 接口：`GET /uploads/{id}/mapping`（返回列、自动匹配结果、未匹配目标）、`POST /uploads/{id}/map`（应用映射）
- 已实测：自动匹配 Text、RequestID；手动映射 标签 为 label、channel 为 tag 后质检 0 风险 0 提示；映射不存在的源列返回 400
- 未在浏览器里目视验证映射面板的样式与交互，只验证了接口和 JS 语法

### 标签提示词与多标签标注（2026-11-29 增量，部分完成）

已完成：
- 新增 `label_prompts` 表与 `label_prompt_service`、`/api/v1/label-prompts`：按「模态 + 标签」分组，版本只增不改，支持保存、激活、diff；无对应标签归入 `other`，标签无提示词时回退到 `other` 的激活版本；目前仅文本模态可用
- 提示词调试页新增「模态 → 标签 → 该标签全部版本」选择栏（`label_prompts.js`）
- Job 新增 `modality`、`labels` 字段；`PUT /jobs/{id}/labels` 保存；标注详情页右侧新增模态与标签多选（`job_labels.js`）
- `run_labeling_batch`：选了标签时每个标签用各自激活提示词独立打分，各标签置信度写入 rounds 的 `labels`，最高置信度作为 `current_confidence`
- `POST /jobs/{id}/label-thresholds`：默认阈值加个别标签覆盖，未覆盖的标签共用默认值

未完成（TODO）：
1. 每个标签独立分层与独立 QC：目前分层、抽 QC、多轮平均仍只按「最高置信度」那一个值
2. 批量设置阈值的页面控件：目前只有接口；「按使用习惯统计默认置信度」未实现
3. Gold 优化流程仍按 Job 级单一提示词，未接入标签提示词；提示词调试页原有的按 Job 版本逻辑与标签提示词并行，未打通
4. 导出未包含各标签的置信度与判定结果
5. 新增页面控件（标注详情的标签多选、提示词调试的选择栏、上传映射面板、质检引导区等）未在浏览器里目视验证，仅验证了接口、脚本语法与资源可访问
6. 数据表库的「从数据集入库」引导区尚未改成先映射字段的流程
7. 其他页面的按钮尚未统一为点击后变浅且不可再点
8. 数据上传页保存路径写入数据集管理，与固定列两层表（train_recent 等）仍是两套并行体系，未打通
9. 固定列表的 label、tag 为空时存空字符串而非 NULL
10. 增量入库仍会对整表重建向量索引

### 已知失败用例

`tests/test_job_api.py::test_create_job_upload_export` 在上一次提交（HEAD）上就已失败（导出返回 400「未进行全量标注」）：测试手动写入标注轮，但没有创建 `Round` 记录，`has_successful_full_label` 判为未完成。与本次改动无关，尚未修复。当前 pytest：17 passed、1 failed。

## 当前产品行为（以代码为准）

### 登录与壳

- SQLite 用户表 + 会话 token；首次空库自动建 `admin` / `admin`（可用 env 覆盖）
- 左侧可收起导航：Jobs / 新建 Job / Prompt 模板库
- 顶栏：详情页显示「← 返回列表」；右侧「系统设置」（占位）+ 用户芯片（改密/退出）

### 新建 Job

- 风控细则（= 初始 Prompt 种子）；可选模板名称搜索绑定
- Gold 优化参数（目标 Accuracy、max iter 等）在右侧栏
- **不**配置：多分类标签、Token 预算、创建时判定阈值

### 数据标注流水线

1. 右侧上传 Dataset + Gold  
2. **确认开始数据标注** → `start-annotation`：Gold 优化 → 全量标注（`live-progress` KPI）  
3. 全量后设 **判定阈值**（滑条）→ 应用阈值得 0/1  
4. **分层切点**（双滑条）+ QC 配额 → **应用分层并抽 QC**  
   - 同时读取 `from_round` / `to_round`（默认=当前轮次）并 **自动多轮平均**  
   - 右侧数据下载区仅保留导出 Excel/CSV（**无**独立「应用多轮平均」按钮）  
5. **显示 QC**：右侧临时样本列表，人工 0/1  
6. 主栏底部 **提示词修改**（当前激活 Prompt 全文可编辑）+ 小号 **修改说明**  
7. **重新标注**：from/to 置信度层（如 Low→Medium 展开为层列表）；可提交人工 Prompt（有改动则落新版本，**不**再自动 LLM 改写）  
8. **历史版本**：右侧列表；查看 Diff 时只保留当前版本卡片并挤压高度；可回滚  

### 标签约定

- 二元：`1` / `0`（Gold 与 QC 同）；阈值：`confidence ≥ threshold → 1`

---

## PRD P0 能力对照

| 能力 | 状态 | 代码入口 |
|------|------|----------|
| 数据集与任务配置 | ✅ | `job_service`, UI 新建 Job |
| 双 Agent Gold 优化 | ✅ | `gold_optimize.py`, `app/agents/*` |
| 永久序号 + 多轮记录 | ✅ | `AnnotationRecord.seq` / `.rounds` |
| 动态置信度分层抽样 | ✅ | `qc_service`, `confidence.py` |
| 人工每轮决策 | ✅ | `decision_service`；UI 重新标注 |
| 动态 Gold（QC 纠正） | ✅ | `gold_service.add_qc_correction` |
| Prompt 改进 / 人工编辑 | ✅ | QCAgent + 底部 Prompt 编辑器 → `prompt_text` |
| Prompt 版本 diff/回滚 | ✅ | `prompt_service`；详情右侧历史 |
| 模板知识库 | ✅ | `template_service`, 模板库页 |
| 监控与导出 | ✅ | `metrics_service`, `export_service` |
| Token 统计（可选硬预算） | ✅ | `budget.py`（UI 默认不限） |
| seq 对模型不可见 | ✅ | Annotator 只收 text |
| 登录鉴权 | ✅ | `auth_service`, `routes_auth` |

---

## 已知限制（当前版本）

1. **后台任务无持久队列**：进程重启可能中断 Gold/标注，需人工重试。  
2. **SQLite 写锁**：万级高并发未做独立 worker。  
3. **系统设置**仅为占位，无平台级配置项。  
4. **JSONL** 非主推格式。  
5. **Gold 未达阈值**：`GOLD_FAILED` 仍可进流水线全量标注。  
6. **真实大模型 E2E**：自动化测试不打 xAI；需手工联调。  
7. **应用分层并抽 QC 会同时 finalize**：Job 进入 `COMPLETED`；若仍需继续多轮 QC，需知悉状态机影响（后续可再拆「仅抽 QC」与「平均完成」）。  

---

## 最近验证

```text
pytest -q  →  18 passed
覆盖：鉴权、状态机、置信度分层、多轮平均、CSV/Excel、Job API、模板版本
```

---

## 如何启动（现状）

```powershell
cd E:\vibecoding
conda activate grok
# .env 中配置 XAI_API_KEY
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

- UI：http://localhost:8000  
- API：http://localhost:8000/docs  
- 默认账号：`admin` / `admin`  
