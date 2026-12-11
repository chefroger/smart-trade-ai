# 记忆进化第一轮 — 实施计划（2026-12-11）

> 依据：[memory-evolution-decisions-2026-12-11.md](memory-evolution-decisions-2026-12-11.md)（下称"决策 #N"）。
> 范围：只做「承诺 → 待办」与「事实版本链」。历史结论摘要等见决策文档"明确推迟"。

## 〇、老用户升级安全约束（最高优先级，贯穿所有步骤）

用户要求：**老用户升级时旧数据不丢失、不受影响。** 具体落为以下硬约束，任何一步违反即不合入：

1. **只做加法的 schema 变更**：只允许 `ALTER TABLE … ADD COLUMN`（带默认值）和 `CREATE TABLE IF NOT EXISTS`。
   禁止 DROP / RENAME / 重建表 / 修改已有列类型或约束。
2. **不改写旧数据**：迁移不回填、不重分类、不改状态。旧事实 `slot=''` 视为"旧式分类事实"，行为与升级前完全一致；
   旧待办 `source='manual'` 不受任何 AI 逻辑影响（决策 #6）。
3. **迁移前自动快照**：新迁移登记为 `schema_migrations` v11，并加入 `_KNOWN_MIGRATION_VERSIONS`，
   使 `_needs_schema_work()` 判定需要备份 → 走现有 `snapshot_db` 在线备份（保留最近 5 份）。
   - ⚠️ **既有问题，顺手修**：当前 `_KNOWN_MIGRATION_VERSIONS = {1..9}` 漏了 **v10**（`usage_ledger_call_type`），
     导致 v10 升级前不会触发备份。本次一并补上 10 和 11（只改集合，不改迁移逻辑）。
4. **迁移幂等**：逐列 `PRAGMA table_info` 检查后再 ADD，重复执行、新库已含列、半途中断后重启都安全（沿用 v5/v7 写法）。
5. **读路径容忍缺列**：所有读新列的代码先探测列是否存在；缺列（迁移失败/降级）时新功能静默关闭，旧功能照常（可用性优先）。
6. **输出不回归**：对只有旧数据的客户，`briefing_profile_section()` 与注入到 AI 的文本**逐字不变**（快照测试锁定）。
7. **迁移包兼容**：
   - 旧版导出包 → 新版导入：`_insert` 按目标列过滤，新列取默认值，旧事实照常导入。
   - 新版导出包 → 旧版导入：旧版 `_insert` 丢弃未知列，事实本身保留（仅丢槽位信息），可接受。
   - 待办现状即"不迁移"（exporter 已排除 `todos`），AI 待办沿用此行为，不新增迁移面。
8. **降级可用**：用户回退到旧版本时，旧代码忽略新增列，不报错。
9. **MEMORY.md、conversations、orders 不动。**

## 一、步骤拆分

每步独立提交（中文 conventional commit），每步都需 `ruff check .` + `python -m pytest tests/ -v` 全绿。
涉及 Hermes 导入的改动额外跑 `./scripts/ci_sim.sh`。

### 步骤 1：数据库迁移 + 迁移包重映射（风险最高，单独先做）

**改动**
- `trade/database.py`
  - `customer_facts` 新增列（SCHEMA_SQL 与迁移 v11 两处同步）：
    - `slot TEXT NOT NULL DEFAULT ''` — 交易条款槽位键（决策 #9），旧行为空
    - `expires_at TEXT` — 临时约束到期日（决策 #12），NULL=长期
    - `supersedes INTEGER` — 本条待确认新值要替换的旧事实 id
    - `superseded_by INTEGER` — 旧事实被确认替换后指向新值 id（历史链）
  - 新表 `memory_curation_state`（CREATE IF NOT EXISTS）：
    `company_id, last_conversation_id, updated_at` — 后台识别水位（决策 #14）。
  - 新表 `memory_ai_suppressions`（CREATE IF NOT EXISTS）：
    `company_id, kind('todo'|'fact'), fingerprint, created_at`，唯一索引 `(company_id, kind, fingerprint)` —
    记录用户删除过的 AI 待办/作废的 AI 事实，防止重复识别（决策 #3，指纹口径：`hash(company_id + conversation_id + 归一化原话)`）。
  - 新表 `memory_curation_metrics`（CREATE IF NOT EXISTS）：
    `day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0` —
    按天记录识别调用与失败次数，供 `trade doctor` 展示近 7 天统计及连续 3 天失败率 > 20% 标红（决策 #16b）。
  - 迁移 v11 `memory_evolution_round1` + `_migrate_memory_round1_v11()`；补 `_KNOWN_MIGRATION_VERSIONS` 的 10、11；
    `_EXPECTED_TABLES` 加三张新表。
  - `todos` **不改表**：AI 待办用 `source='ai'`，出处/原话/对话 id/指纹/"AI 标记完成"状态写 `extra1` JSON。
- `trade/company/transfer/importer.py`
  - 导入 `customer_facts` 时建立 `fact_id_map`，第二遍回填 `supersedes` / `superseded_by`；映射不到置 NULL。
  - 三张新表**不迁移**（水位、屏蔽指纹和运行指标属于本机状态），在 exporter `excluded` 中注明。

**测试（新增 `tests/test_memory_round1_migration.py`）**
- 用**升级前的 schema** 建库并写入代表性旧数据（事实各状态、手动待办、订单、对话）→ 跑 `init_db()` →
  断言：行数不变、所有旧列值逐字不变、新列为默认值、v10/v11 已登记、迁移前生成了备份文件。
- 重复 `init_db()` 幂等；新库直接建表与旧库迁移后列集合一致。
- 迁移中途抛错后重启可恢复。
- 旧导出包导入新版：事实全部导入；带新列的包导入时 `supersedes/superseded_by` 正确重映射。
- `briefing_profile_section()` 对仅含旧数据客户的输出快照不变。

### 步骤 2：承诺识别 → 待办（决策 #1–6、#13–16）

**改动**
- 新模块 `trade/memory_curation.py`
  - `prefilter(query) -> bool`：本地关键词粗筛；关键词表 `trade/memory_keywords.toml`（时间 / 完成 / 条款偏好三类），命中与跳过均记日志。
  - `curate_turn(company_id, conversation_id)`：只把**用户原话**作为抽取对象，AI 回复截断后仅作参考；把当天日期传给模型换算相对日期；
    输出严格 JSON（`commitments` / `completions` / `facts` 三段），解析失败即放弃。
  - 承诺 → `todos`（`source='ai'`，`due_date` 日粒度，`extra1` 存原话/对话 id/指纹）；命中 `memory_ai_suppressions` 的跳过。
  - 完成信号 → 只勾同客户、对得上的 AI 待办（`extra1.ai_done=1` + 原话，可撤销）；手动待办只写 `extra1.ai_done_hint` 供前端提示。
  - `catch_up(company_id)`：启动时按每公司对话 id 水位补跑；某轮抛错 / 超时 / 乱码时**跳过该轮、记日志、水位照常推进**，绝不堵塞后续轮次；每次调用/失败写入 `memory_curation_metrics`。
- `trade/doctor.py`：增加近 7 天识别调用次数与失败次数统计；连续 3 天失败率 > 20% 标红。
- `trade/api/chat.py`：在三处 `save_with_context` 成功之后调度后台任务（`asyncio.create_task`，异常全吞只记日志），不改任何现有返回。
- `trade/app.py`：启动后延迟触发各公司 `catch_up`（后台、限速）。
- 早安简报 / 右侧面板：复用现有待办读取，按 `due_date` 标"明天到期 / 今天到期 / 逾期"。

> 说明：决策 #14 写的是"每个客户记水位"；实现上用**每公司一个对话 id 水位**（对话 id 全局递增、按序处理），
> 效果等价且更简单。如需严格按客户，改为 `(company_id, customer_id)` 主键即可。

**测试**：粗筛命中/跳过；相对日期换算；同对话重复识别去重；删除后同对话不再生成、**换新对话同原话能再次生成**；完成信号只动 AI 待办；手动待办只提示；
大模型超时/返回乱码/抛异常时聊天接口返回不变且水位照常推进；补跑不重复处理；doctor 统计与连续 3 天 > 20% 标红。

### 步骤 3：事实槽位与覆盖规则（决策 #7–12、#19）

**改动**
- `trade/profile.py`
  - 新增分类"交易条款"与槽位白名单（`payment_terms / incoterm / lead_time / port_of_loading / destination_port / target_price / moq / packaging / certification`）。
  - 写入规则：禁忌/喜好可直接生效（`已确认` + `ai_visible=1`）；交易条款一律 `待确认`；家庭/礼物维持现有红线。
  - 同槽已有有效值 → 新值 `待确认` 且 `supersedes=旧id`，旧值保持有效；若同槽已有另一条未处理的 `待确认` 项，旧待确认项自动作废（同槽只留最新一条待确认）；`confirm_fact` 时旧值 → `已作废` 并写 `superseded_by`（同一事务）。
  - 待确认过期清理：超过 30 天未处理的待确认项自动标为 `已作废·过期`（`superseded_by` 为空，不删记录，不再计入“待确认 N 条”）。
  - 作废 AI 事实时写 `memory_ai_suppressions`。
  - `_EXTRACT_PROMPT` 扩充槽位规则，手动"提取事实"与自动识别共用同一提示词片段与指纹去重。
- 过期判断：读取时过滤 `expires_at < 今天` 的事实，不改状态。

**测试**：槽位白名单外内容被丢弃；覆盖链确认/作废两条路径；确认事务原子性；手动+自动对同一事实只产生一条；
旧式分类事实（`slot=''`）行为不变；过期事实不注入但仍可在详情页看到。

### 步骤 4：前端（决策 #3、#6、#17、#18）

**改动**（`static/trade_chat.html/css` + `static/js/` 对应模块，沿用现有 `api()` 与视图模式）
- 右侧面板"待确认条款 N 条" → 居中卡片：按客户分组、旧值→新值、原话+日期（可跳原对话）、确认/作废/改一下再确认、"确认该客户全部"、"还剩 N 条"、处理完自动关闭。
- 客户详情事实区：待确认置顶高亮；交易条款显示历史链。
- 待办：AI 识别标签 + 原话出处、一键删除；"AI 标记完成"可撤销；手动待办显示"聊天里似乎已完成"提示。
- 中英双语文案。
- 新增后端接口：待确认条款跨客户列表（只读）、按客户批量确认、AI 待办撤销完成。

**测试**：接口层测试 + 手动走查截图（PR 附图）。

### 步骤 5：读时注入（决策 #20）

**改动**
- 扩展 `briefing_profile_section()`（已有 800 字上限）：顺序 交易条款（成交条款取最近订单 / 客户要求取已确认事实，各标日期）→ 禁忌 → 喜好与重要日期 → 该客户今天/明天到期与逾期待办 → 待确认条数。超限先砍喜好与重要日期。
- 存在待确认变更时，在注入块中加一句指示，让 AI 在回复末尾提醒"有 N 条条款变更待你确认"；超过 14 天未处理的不再计入提醒。
- 未绑定客户的对话不注入（现状）。

**测试**：顺序与截断；成交/谈判分栏；仅旧数据客户输出快照不变（与步骤 1 同一快照）；家庭红线仍有效。

## 二、上线与回退

- 每步合入后在本机用**真实老数据库副本**跑一次升级冒烟（复制 `~/.trade/` 到临时 `TRADE_HOME` 启动）。
- 回退：新功能全部可由数据缺失自动降级；必要时可从迁移前自动备份恢复。
- 上线一两周后回看：识别命中率、误识别删除率、待确认积压量 → 决定关键词表调整与"历史结论摘要"是否启动。

## 三、工期估计

步骤 1：2–3 天；步骤 2：3–4 天；步骤 3：2–3 天；步骤 4：3–4 天；步骤 5：1–2 天。合计约 **2–3 周**。
