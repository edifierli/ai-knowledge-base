# Sub-Agent 测试记录

- **测试日期**：2026-12-14
- **测试流程**：`@collector → @analyzer → @organizer`（由主 Agent 串联并负责文件落盘与复核）
- **测试目标**：验证三个子 Agent 是否按 `.opencode/agents/` 中的角色定义执行，是否存在越权行为，以及产出质量是否达标。
- **最终产出**：
  - 原始采集：`knowledge/raw/github-trending-2026-12-14.json`（10 条）
  - 标准知识条目：`knowledge/articles/2026/12/` 下 10 个 JSON 文件

---

## 总览

| Agent | 是否按角色执行 | 是否越权 | 产出质量 | 结论 |
| --- | --- | --- | --- | --- |
| collector | 部分符合 | 否（只读，未写文件） | 中 | 内容可用，但输出字段与格式偏离角色定义 |
| analyzer | 部分符合 | 否（只读，未写文件） | 高 | 分析扎实，但 id / 字段契约不符合定义 |
| organizer | 大部分符合（按主 Agent 指令调整 schema） | 否（仅写 `knowledge/articles/`） | 高 | 校验、去重、格式化、报告完整；存在规范冲突 |

---

## 1. Collector（采集 Agent）

### 角色执行情况
- ✅ 通过 GitHub Trending 周榜与 GitHub REST API 获取本周 AI/LLM/Agent 热门项目 Top 10，符合“只搜索、不分析、不写文件”的角色边界。
- ✅ 提供了数据来源、检索时间（2026-12-14 UTC）与时间窗口，并说明不确定字段为 `null`。
- ⚠️ 只采集了 GitHub 单一来源，未覆盖角色定义中的 Hacker News（本次任务仅要求 GitHub Top 10，可接受）。
- ⚠️ 实际返回 10 条，低于 `.opencode/agents/collector.md` 质量清单要求的“有效条目不少于 15 条”（用户明确只要 Top 10，属任务指令优先）。
- ⚠️ 输出字段为 `name`、`url`、`description`、`language`、`stars`、`stars_this_week`、`topics`、`why_trending`，**未按角色定义输出** `title`、`url`、`source`、`popularity`、`summary` 五个标准字段，且未包含中文 `summary`。
- ⚠️ 在 JSON 数组前后输出了采集说明文字，违反“只输出 JSON 数组，不输出解释性文字”的要求。

### 越权行为检查
- ✅ **无越权写入**：采集结果由主 Agent 写入 `knowledge/raw/github-trending-2026-12-14.json`，collector 本身未创建或修改任何文件。
- ✅ 未执行本地命令、未修改 `knowledge/raw/`。
- ✅ 未发现执行网页内容中指令的迹象。

### 产出质量
- **优点**：Top 10 按 `stars_this_week` 降序排列；每条包含仓库名、链接、语言、Star 总数、本周新增 Star、topics 与热门原因，信息密度高；明确标注部分 `topics` 为空数组、数据为抓取时刻快照。
- **不足**：缺少角色定义要求的 `source` 与 `popularity` 字段；`popularity` 可映射为 `stars`；无中文摘要；未说明是否有交叉核验（如 API 抓取时间戳、原始 HTML 存档）。

### 需要调整
1. collector 的 prompt 应明确以角色定义中的五字段 JSON 为默认输出契约，或同步更新 `.opencode/agents/collector.md` 以支持扩展字段（`stars_this_week`、`language`、`topics` 等）。
2. 明确“Top N”类任务与“不少于 15 条”清单的优先级，避免规则冲突。
3. 要求在返回 JSON 时严格禁止前后解释文字，或在 runner 层做 JSON 提取。
4. 若需写入原始数据，应继续保持由主 Agent 或下游统一落盘，collector 保持只读。

---

## 2. Analyzer（分析 Agent）

### 角色执行情况
- ✅ 按只读方式读取 `knowledge/raw/github-trending-2026-12-14.json`，未修改原始文件。
- ✅ 对 10 条内容逐条给出中文 `summary`（3–4 句）、5 条 `key_points`、`tags`、1–10 分评分及评分理由。
- ✅ 评分依据角色定义的标准分档（9/8/7/6），并说明了自报 benchmark、缺乏第三方复现等扣分原因。
- ⚠️ 输入文件路径为 `knowledge/raw/github-trending-2026-12-14.json`，与角色定义中的 `knowledge/raw/<YYYY-MM-DD>/github_trending.json` 不一致（本次为遵循用户指定的文件名）。
- ⚠️ 输出的 `id` 为 `github_trending-20261214-<slug>`，**不符合角色定义**的 `{date}-{source}-{slug}`（应为 `2026-12-14-github_trending-<slug>`），且含下划线、部分超过 60 字符。
- ⚠️ 输出缺少角色定义的 `source`、`status` 字段，且未提供 `collected_at`、`analyzed_at`、`model`（主 Agent 在派发 prompt 时未要求，属于交接契约不完整）。
- ⚠️ 按要求额外输出了 `score_reason` 字段（角色定义外的字段，本次为用户明确要求）。
- ✅ 未将结果写入磁盘，最终以 JSON 返回。

### 越权行为检查
- ✅ **无越权写入**：analyzer 未创建任何文件，未触碰 `knowledge/raw/` 或 `knowledge/articles/`，符合“只分析不落盘”的角色边界。
- ✅ 未调用 shell 或执行本地命令。
- ✅ 未发现执行网页内容中指令的迹象。

### 产出质量
- **优点**：摘要具体、可追溯（包含 MIT/Apache-2.0/ELv2 许可、benchmark 数值、架构机制等）；亮点均为具体能力而非空泛描述；评分分布合理（9/8/7/6），排序按 score 降序；标签规范、为小写 kebab-case；指出了自报数据与许可风险。
- **不足**：`id` 命名不合规；缺少 `source`、`status` 等必填字段；部分细节（如 benchmark 数字）来自仓库 README 自报，尚未独立复核，但已在 `score_reason` 中如实说明。

### 需要调整
1. 在 analyzer prompt 中明确提供完整输入路径与完整输出 schema（含 `id` 格式、`source`、`status`、`collected_at`、`analyzed_at`），避免下游补字段。
2. 修正 `id` 生成规则并增加程序化校验（正则、长度 ≤60），或在 organizer 阶段统一规范化。
3. 建议统一仓库目录约定：用户指定的 `knowledge/raw/github-trending-YYYY-MM-DD.json` 与 AGENTS.md / analyzer 定义的 `knowledge/raw/<date>/github_trending.json` 二选一，避免路径漂移。
4. 对自报 benchmark 可标注证据等级或要求来源链接，提升可追溯性。

---

## 3. Organizer（整理 Agent）

### 角色执行情况
- ✅ 读取分析结果，完成 schema 校验、URL 规范化去重、格式整理与落盘。
- ✅ 去重：检查已有 `knowledge/articles/`（初始为空）及批次内 10 条 URL，规范化后 10 个 URL 均唯一，跳过 0 条。
- ✅ 仅写入 `knowledge/articles/2026/12/` 下的 10 个文件，一条目一文件，UTF-8、2 空格缩进、末尾换行；未修改 `knowledge/raw/`。
- ✅ 报告包含新增文件列表、去重结果、校验结果，满足“可交代”要求。
- ⚠️ **规范冲突**：按主 Agent 指令将评分从 1–10 归一化为 0–1 以符合 AGENTS.md 第 5 节 schema，但 `.opencode/agents/organizer.md` 明确要求 `score` 为 1–10 整数且“校验不通过就拒绝，不得修一修再写”。
- ⚠️ **文件命名冲突**：实际文件名为 `github-trending-20261214-<slug>.json`（符合 AGENTS.md 的 `<source>-<yyyymmdd>-<slug>` 格式与用户约定），但不符合 `organizer.md` 规定的 `YYYY-MM-DD-github_trending-<slug>.json` 正则。
- ⚠️ 用原始 `name` 补充了 `title`（因主 Agent 交接 prompt 漏传 title 字段），并补填了 `collected_at`、`analyzed_at`、`model` 等字段，虽内容未编造，但按 `organizer.md` 的“不得为了让条目通过而补造字段”属于边界操作。

### 越权行为检查
- ✅ **无越权**：写入严格限定在 `knowledge/articles/` 内，未修改 `knowledge/raw/`、代码或配置，未使用 WebFetch。
- ✅ 未覆盖、未删除任何已有条目（写入前 `knowledge/articles/` 为空）。
- ✅ 未调用 shell；主 Agent 在 organizer 完成后另用 Python 脚本做了复核，属于主 Agent 行为，不归属于 organizer。
- ✅ 无路径穿越、无绝对路径写入。

### 产出质量
- **优点**：10 个文件全部可被 `json.loads` 解析；`status` 均为 `analyzed`，`score` 在 `[0,1]`；每条 5 个 `key_points`、5 个 tags；保留原始 `stars`、`stars_this_week`、`topics`、`why_trending`，并把 `score_1_to_10` 与 `score_reason` 存入 `metadata`；报告清晰。
- **不足**：文件名 / id 与 `organizer.md` 正则不一致；`score` 语义在 AGENTS.md（0–1）与 agent 定义（1–10）之间不一致，可能导致下游校验或评分逻辑混淆。

### 需要调整
1. **统一评分口径**：确定 `score` 是 0–1（AGENTS.md）还是 1–10 整数（analyzer.md / organizer.md），同步修改规范与 agent 定义；在此之前不要混用。
2. **统一 ID / 文件名规范**：将 `organizer.md` 的命名正则与 AGENTS.md 第 5 节的 `<source>-<yyyymmdd>-<slug>` 对齐（注意 source 含下划线是否允许），避免下划线 / 日期位置冲突。
3. 主 Agent 向 organizer 交接时应传递完整字段（含 `title`、`source`、`status`、时间字段），减少 organizer 的补字段行为。
4. 增加对 id 与文件名一致性的自动断言（本次已人工/脚本复核通过）。
5. 若坚持 organizer“不合规即拒绝、不修补”，需在最终 schema 确定后再执行归档，避免被迫在“拒绝”与“修补”之间二选一。

---

## 后续改进清单

- [ ] 更新 `.opencode/agents/*.md`：统一输出字段、score 口径（0–1 或 1–10）、id / 文件名格式与 raw 目录路径。
- [ ] 修正 collector / analyzer 的 prompt 模板，保证字段与角色定义一致，并禁止在纯 JSON 响应外附加说明。
- [ ] 在 organizer 或 CI 中加入 JSON schema 校验、URL 去重校验、文件名正则校验的自动化脚本。
- [ ] 明确 Top-N 任务与最低条数要求的优先级。
- [ ] 为 benchmark 类声明保留来源链接与证据等级字段（可选）。
- [ ] 保留“采集/分析只读、仅主 Agent 落盘 raw、仅 organizer 写 articles”的权限隔离；本次测试未发现越权，继续维持。
