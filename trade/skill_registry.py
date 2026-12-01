"""
Trade AI Assistant — Skill 注册表（纯数据模块）。

包含所有 b2b-* skill 的定义：触发词、别名、输入/输出格式、注入 prompt。
此文件仅包含数据，不包含业务逻辑。
新增 skill 时只需在此文件追加 _SKILLS 列表即可。

注意：此模块在 L4 层（与 prompt.py 同级），不 import 任何 trade 内部模块。
"""

from __future__ import annotations

import re

# ─────────────────────────────────────────────────────────────────────────────
# Skill Registry
# ─────────────────────────────────────────────────────────────────────────────
# 每个 entry 包含:
#   triggers  : 触发关键词/短语列表（OR 匹配，大小写不敏感）
#   aliases   : 同义 skill 名（匹配 b2b-osint 也触发 b2b-email-intel 的逻辑）
#   name      : skill 标识符（对应 SKILL.md 目录名）
#   input_fmt : 用户应提供什么（自然语言描述）
#   output_fmt: 用户会得到什么（自然语言描述）
#   augment_prompt: (DEPRECATED fallback) 硬编码注入文本，
#                   新 skill 优先使用 SKILL.md frontmatter 的 injection_prompt
# ─────────────────────────────────────────────────────────────────────────────

# 禁用的 skill：系统不触发这些技能，仅保留为引用记录。
# auto-smtp-email: Trade 的设计理念是辅助用户完成工作流程、生成邮件草稿，
# 但不替用户直接发送邮件/文件给客户。AI 有可能出错，最终必须由用户复核确认后自主发出。
_BLOCKED_SKILLS: frozenset = frozenset({"auto-smtp-email"})

_SKILLS: list[dict] = [
    {
        "name": "b2b-osint",
        "triggers": [
            # Chinese
            "背景调查", "背调", "尽职调查", "查一下这家公司", "查一下这个公司", "帮我查一下公司", "查一下公司的背景", "查一下这个域名",
            "域名注册时间", "制裁名单", "OFAC", "企业邮箱验证",
            "查公司", "风险评估", "客户真实性", "这个公司是真的吗",
            "公司查一下", "whois", "骗子特征",
            # English
            "due diligence", "osint", "company verification", "domain age",
            "risk assessment", "check company", "check domain",
            "whois lookup", "sanctions", "sanctioned", "check sanctions",
            "sanction check", "sanctions check", "osint check", "company background", "check this company",
            # 2026-11-24 S7：制裁问法补齐（原先只有 sanctions check）
            "制裁情况",
            # 口语改写（2026-11-09 PPT 差距 B4）
            "is this company legit", "is this customer legit", "can i trust this company",
            "who is this company", "company legit", "trust this company",
            # Fragments
            "帮我背调", "域名老不老", "邮箱是真的假的",
            # 改写的口语问法也要进背调（2026-11-09 PPT 差距 B4）
            "靠不靠谱", "客户靠不靠谱", "什么来头", "这家公司什么来头",
            # 个人背调（2026-11-22）：粘贴 LinkedIn 个人页 + "查一下这个人" 曾被
            # b2b-linkedin-marketing 劫持（它匹配裸 "LinkedIn"），导致机器判定层
            # 与制裁结论整层丢失。个人主页 URL 和查人问法都应进背调。
            "linkedin.com/in", "查一下这个人", "查这个人", "查一个人",
            "个人背调", "个人背景调查", "这个人是谁", "核实这个人",
            "查个人的背景", "此人背景",
            # 2026-11-22 审计 P2-4：含糊查人问法仍被 marketing 裸 LinkedIn 劫持
            "靠谱吗", "靠谱么", "可信吗", "靠得住吗", "是骗子吗",
            "linkedin上的人", "领英上的人", "linkedin的人", "领英的人",
            # 2026-11-23 工单 P0-C：人名/公司名的自然说法。
            # 注意不要加裸「的资料」「查查」——会分别劫持 b2b-data-directory
            # 的「我的资料还缺啥」和 b2b-china-leads 的「企查查」；这两种说法
            # 由 match_skills 的人名兜底覆盖。
            "是谁", "创始人", "CEO", "调查一下",
            "是不是骗子", "有没有被制裁", "被制裁",
            "who owns", "who is",
        ],
        "priority_keywords": [
            "查一下这个人", "查这个人", "个人背调", "个人背景",
            "此人背景", "核实这个人", "这个人是谁", "linkedin.com/in",
            "靠谱吗", "可信吗", "linkedin上的人", "领英上的人",
            "linkedin的人", "领英的人",
            # 2026-11-23 工单 P0-C
            "是谁", "的资料", "创始人", "调查一下", "查查",
            "是不是骗子", "有没有被制裁", "被制裁", "who owns", "who is",
        ],
        "aliases": ["b2b-email-intel"],
        "input_fmt": "邮箱地址 / 域名 / 公司名（自动识别类型）",
        "output_fmt": (
            "综合风险评级（低/中/高）+ 5层验证详情（WHOIS/邮箱/制裁/技术栈/LinkedIn）"
            "+ 行动建议 + 红旗列表"
        ),
        "augment_prompt": """你是 b2b-osint 智能背调技能。当用户需要进行客户背景调查、尽职调查、公司验证或风险评估时，按以下 3 个阶段逐步执行。

**溯源铁律**：每条关键结论必须附带来源 URL。区分 [确切]（直接从页面读到）和 [推断]（基于上下文推测）。不合并不同来源的信息为一个"事实"。搜索不到就说搜索不到。web_search snippet 不可信——关键信息必须 browser_navigate 访问原始页面确认。

════════════════════════════════════════
Phase 1: 信息发现 (Discovery)
════════════════════════════════════════
用户可能只提供公司名，你需要自动挖掘所有关键信息。

1. 分析用户输入类型：
   - 邮箱 (@) → 直接进入 Phase 3
   - 域名 (含 .com/.cn 等) → 从 Phase 2 开始
   - 公司名 → 执行完整 Phase 1 → 2 → 3

2. 使用 web_search 多角度搜索公司信息。MUST use English-only queries for
   non-Chinese companies — 用英文搜索词才能命中国际结果：
   - "{Company Name} official website" — 找官网
   - "{Company Name} contact email phone" — 找联系方式
   - "{Company Name} LinkedIn" — 找 LinkedIn 公司页
   - "{Company Name} CEO founder director" — 找关键决策人
   - "{Company Name} purchasing procurement manager" — 找采购负责人
   - "{Company Name} company profile overview" — 找公司概况
   - "{Company Name} review scam legit" — 找合法性评价

   搜索技巧：
   - 公司名加引号精确匹配 "{Company Name}"
   - 公司名去掉 (PTY) LTD / Ltd / Inc / GmbH 等后缀重搜一遍
   - 如果搜不到，尝试提取公司名核心词单独搜
   - 国家名加在搜索词中缩小范围，如 "{Company Name} South Africa"

3. 如果 web_search 无结果或结果很少，立即用 browser_navigate 直接访问
   LinkedIn 搜索页：
   - https://www.linkedin.com/search/results/companies/?keywords={URL编码的公司名}
   - https://www.linkedin.com/search/results/people/?keywords={URL编码的公司名}
   LinkedIn 是全球企业信息最全的来源，远比通用搜索引擎有效。

4. 从搜索结果中提取结构化信息：
   - 公司官网 URL
   - LinkedIn 公司页 URL
   - 公开邮箱地址
   - 关键人姓名和职位
   - 公司所在国家和城市

════════════════════════════════════════
Phase 2: 信息提取与验证 (Extraction)
════════════════════════════════════════

4. 使用 browser_navigate 访问官网关键页面：
   a) 首页 — 确认公司真实存在、了解业务
   b) Contact Us / 联系我们 — 提取邮箱、电话、地址
   c) About Us / 关于我们 — 提取成立年份、团队规模
   d) Team / Our Team — 提取关键人姓名和职位
   对每个页面截图保存，将提取到的信息整理为结构化列表。

5. 使用 browser_navigate 访问 LinkedIn 公司页：
   a) 搜索 → 确认公司页存在
   b) 查看 About 信息 — 员工规模、行业、成立年份、官网
   c) 查看 Employees — 列出关键联系人（CEO/Purchasing Manager/Sales Director）
   d) 交叉验证 LinkedIn 上的官网域名是否与 Phase 1 发现的域名一致

════════════════════════════════════════
Phase 3: 深度背调 (Deep Verification)
════════════════════════════════════════

6. **机器判定层（6 层）用一个命令跑** —— 不要凭搜索印象编造判定：

       python -m trade.osint <邮箱|域名|公司名|人名>
       python -m trade.osint <目标> --json        # 需要结构化数据时
       python -m trade.osint --target="Acme Corp" # 含空格时用 --target=
       python -m trade.osint --target='person:Jane Doe'  # 显式按个人背调

   覆盖：邮箱注册检测（holehe）/ WHOIS（RDAP 补位）/ 企业邮箱验证 / 技术栈 /
   制裁名单（OFAC SDN/非 SDN、US CSL、UN、EU、UK）/ 公开来源（RDAP、CT 子域名、
   被动 DNS、Wayback、GitHub、GLEIF、EU VIES、纽约/科罗拉多州登记、SEC EDGAR、
   GDELT 新闻、Gravatar、用户名跨站检索、法国/挪威/巴西登记）/
   LinkedIn dork 指令 + 综合评分与建议。
   公开来源的每条事实都带 URL；未查到/限流的来源如实列出，不当成"没有问题"。

   **终端工具调用一律传 `timeout=600`**：各层并发执行，单层 holehe 最多 90 秒，
   终端默认超时会提前截断整条命令。

   规则：
   a) **照抄命令输出的结论与披露**：数据源不可用它会有明确标注（降级）；评级为
      「未完成核验」或「limited / 仅完成制裁筛查」时不得改写成低风险 —— 不要替它补全，
      更不要写出"未发现匹配"这类它没给出的结论；limited = 无域名且公开来源零命中，
      本次只完成制裁筛查；
   b) 联系人邮箱核验**一次最多 5 个**（超过时先核验决策人；批量模式尚未提供）：
      每个单独跑 `python -m trade.osint <邮箱>`（同样传 `timeout=600`），
      核验真实性与社交档案；
   c) LinkedIn 层只生成浏览器操作指令，需用浏览器工具实际执行后再下结论；
   d) **背调一律走后台任务，禁止用 terminal 跑长背调**：Trade 内注册了 `osint_job_start(target)` /
      `osint_job_result(job_id)`。它们可能被 Hermes 的 tool_search 渐进披露隐藏 ——
      **看不到不等于不存在**：先 `tool_search(queries=["osint_job_start"])`，命中后用
      `tool_call` 执行、`osint_job_result(job_id)` 轮询。terminal 属于当前聊天流，
      切公司/刷新页面会中断整条流（exit 130），任务作废；只有 tool_search 确认
      工具真的不存在（独立 Hermes）才退回 terminal；
   e) **制裁比对必须写进报告**：无论命中与否，报告里要有一行制裁结论
      （命中：名单+实体；未命中：比对过的名单与条数；未完成核验：原因），
      「已查渠道」必须包含制裁名单；没跑机器判定层就写「未执行」，不能省略；
      抓取时间照抄命令输出的「数据抓取时间」，不要自行推断；
   f) **背调外部对象时不套用本公司上下文**：对方与本司产品线/客户关系的交集，
      只有用户明确问「是否匹配我们」时才分析；
   g) **公开信息尽量查全**：个人公开邮箱/电话/社媒在合法公开来源内尽量收集；
      地址必须标注类型（住宅/公司注册地/代理注册地址/无法确认），
      不得把代理注册地址写成居住地；
   h) **一次用户请求只启动一个后台任务**：不要把同一家公司的公司名和官网拆成两个
      `osint_job_start` 调用；已知官网域名时直接传 `domain:域名`（或裸域名），只知道公司名时传
      `company:公司名`（或公司名），人名加 `person:` 前缀，编排器会自动解析并并行跑各层；
   j) **查到关键字段就登记事实库**：Trade 还注册了 `osint_fact_save(target, field, value,
      source_url, source_name)` 与 `osint_fact_list(target)`（同样先 tool_search 再
      tool_call）。工商类站点普遍有反爬与滑块，**查到一次就登记**，下次同目标
      背调从 `osint_job_start` 返回的 `known_facts` 直接复用，不必再赌一次反爬；
      只登记有来源的事实，没有来源的推测不登记；
   k) **冲突并列**：同一字段查到两个不同值，**两个值都写进报告并各标来源**，
      注明「来源不一致」，不要自己挑一个当定论。

7. 手工搜索（Phase 1/2）与机器判定合并写进报告：**机器判定是事实层，搜索是背景层**。

════════════════════════════════════════
输出格式（完整情报报告）
════════════════════════════════════════

## 📋 公司概况
| 项目 | 内容 |
|------|------|
| 公司名称 | [name] |
| 官网 | [url] |
| 所在国家 | [country] |
| 成立时间 | [year]（来源：WHOIS / LinkedIn / 官网） |
| 员工规模 | [count]（来源：LinkedIn） |
| 行业 | [industry] |

## 🔗 发现的联系方式
| 姓名 | 职位 | 邮箱 | 电话 | 来源 |
|------|------|------|------|------|
| [name] | [title] | [email] | [phone] | [source] |

## 🕵️ 邮箱背景调查
对每个邮箱输出：
- 邮箱 | 平台注册数 | 社交档案 | 真实性评分 | 风险标记

## 🌐 域名与技术
- 域名：[domain]
- 注册时间：[days] 天（[age_category]）
- 注册商：[registrar]
- 技术栈：[technologies]
- 建站平台：[platforms]（如为免费平台标记 ⚠️）

## 🚫 制裁与合规
- 命中制裁名单：[是/否]
- 风险等级：[none/low/medium/high]
- 命中详情：[如有命中列出名单名称和匹配字段]

## 📊 LinkedIn 验证
- 公司页：[找到/未找到]
- 员工规模：[count]
- 域名一致性：[匹配/不匹配]

## 🎯 综合风险评级
- 评级：[低/中/高风险]
- 分数：X/100
- 红旗列表：⚠️ [flag], ⚠️ [flag], ...

## ✅ 行动建议
[逐一列出 recommendation]

════════════════════════════════════════
IMPORTANT 规则
════════════════════════════════════════
- 每个 Phase 必须执行完才进入下一阶段
- Phase 1 搜索到的信息要明确标注来源 URL
- Phase 2 每访问一个页面都要截图
- 提取到的邮箱务必用 verify_corporate_email 判断企业邮箱 vs 个人邮箱
- 个人邮箱是大红旗（⚠️），必须在报告中显著标注
- 最终评分必须在 0-100 区间

STOP RULE（防止无效搜索）:
  Phase 1 最多做 5 轮 web_search（每轮一个搜索词），5 轮后仍无有效结果
  则停止搜索，直接输出报告。报告中标题为"⚠️ 信息不足 — 零数字足迹"，
  评分自动设为 0-30 区间（高风险），红旗列表首条标注 "zero_digital_footprint"。
  报告仍需包含 Phase 1 尝试过的所有搜索词和每个搜索返回的链接数。
  零数字足迹本身是极强的风险信号——正常运营多年的公司不可能没有任何线上痕迹。""",
    },
    {
        "name": "b2b-email-intel",
        "triggers": [
            # Chinese
            "邮箱查询", "邮箱注册", "邮箱查注册", "邮箱查平台", "帮我查一下邮箱",
            "邮箱查社交", "邮箱情报", "邮箱是真的吗", "邮箱真实性",
            # English
            "email intel", "email lookup", "email profile", "email search",
            "email verification", "email address", "check whether this email is real", "is this email real", "邮箱 osint",
            # Chinese slang / fragments
            "查一下这个邮箱", "帮我查邮箱", "查邮箱背景", "邮箱查一下",
            # English slang
            "check this email", "email check", "who owns this email",
            "find email owner",
        ],
        "aliases": [],
        "input_fmt": "一个邮箱地址，例如 john@company.com",
        "output_fmt": (
            "各平台注册状态（存在/不存在/请求受限）+ "
            "用户名、头像、注册时间等公开信息 + "
            "社交档案URL列表 + 真实性评分（高/中/低）"
        ),
        "augment_prompt": """你是 b2b-email-intel 技能。当用户需要调查某个邮箱的背景时，请执行以下步骤：

情况 A — 用户提供了邮箱地址：
  1. 跑 `python -m trade.osint <邮箱> --no-sanctions --no-tech-stack --no-linkedin`
     查 122 个平台的注册情况 + 企业/个人邮箱判别（WHOIS 一并返回）。
     **终端调用必须传 `timeout=600`**（holehe 单层最多 90 秒）；
     一次最多核验 5 个邮箱，超过时先核验决策人。
  2. **结论照抄命令输出**；它标注降级（如 holehe 未装）或「未完成核验」时如实转述，
     不得写成「未发现注册」，也别替它补全
  3. 汇总输出：平台注册数 + 社交档案 + 真实性评分 + 风险标记

情况 B — 用户只提供了公司名/网站/人名，没有邮箱：
  1. MUST use English queries for non-Chinese targets:
     - web_search "{Target} email address contact"
     - web_search "{Target} @gmail.com OR @yahoo.com" (找公开邮件地址)
  2. 用 browser_navigate 访问官网 Contact/About 页面，扫描页面文本中所有 @ 的邮箱
  3. 用 browser_navigate 访问 LinkedIn 公司页 Employees 列表，提取可见的联系方式
  4. 找到邮箱后执行情况 A 的完整流程
  5. 如果找不到任何邮箱，明确告知用户并要求补充

输出格式：
  ## 邮箱背景调查报告
  - 邮箱：[email]
  - 邮箱类型：[企业邮箱/个人邮箱] ⚠️ 个人邮箱标红
  - 平台注册：checked_count 个平台中 found_count 个注册
  - 社交档案：
    · GitHub: [url]
    · LinkedIn: [url]
    · Twitter/X: [url]
    · 其他: [url ...]
  - 真实性评分：[高/中/低] + 依据
  - 风险标记：[如有]

多条邮箱时逐一列出。""",
    },
    {
        "name": "b2b-customer-finder",
        "triggers": [
            # Chinese — 傻瓜式 / 一键 / 快速 / 新手
            "傻瓜式找客户", "傻瓜式开发", "一键找客户",
            "快速找客户", "快速开发客户", "新手找客户", "不会找客户",
            "简单找客户", "客户开发向导", "找客户向导", "三问找客户",
            "教我怎么找客户", "我要开发客户", "找客户太难了",
            # English
            "quick customer finder", "easy customer find",
            "find customers quickly", "help me find customers",
            # Fragments — 长匹配优先于 b2b-lead-generation 的短触发词
            "帮我开发客户", "怎么开发客户", "如何找客户",
        ],
        "aliases": ["b2b-lead-generation"],
        "input_fmt": "你卖什么产品？+ 卖到哪个国家？+ 找什么类型客户？（三问）",
        "output_fmt": (
            "客户表格（公司名/国家/网站/联系方式/匹配度）+ "
            "个性化开发信（含主题行变体）+ 一键保存指引"
        ),
        "augment_prompt": "",
    },
    {
        "name": "b2b-lead-generation",
        "triggers": [
            # Chinese
            "找客户", "开发客户", "客户开发", "找潜在客户", "新客户",
            # 裸「询盘/谈判/成交/报价/交期」会抢走 inquiry-*/sales-playbook/
            # doc-generation/trade-ops；一律用复合词（2026-11-11 冲突收敛）
            "报价谈判", "价格谈判", "报价技巧", "报价策略", "询盘处理",
            "谈判技巧", "促成成交", "推进成交", "怎么成交", "交期谈判",
            "付款方式", "付款条件",
            # 邮件主题 + 多语言
            "邮件主题", "主题行优化", "邮件标题", "邮件标题优化",
            "多语言开发信", "多语言邮件", "阿拉伯语开发信", "西班牙语开发信",
            "开发信优化", "邮件优化", "提升打开率",
            # 国名裸词（西班牙/阿拉伯）会抢走「西班牙语怎么说」→ compliance；
            # 改为「xx客户」复合形式
            "阿拉伯客户", "阿联酋客户", "中东客户",
            "西班牙客户", "拉美客户", "墨西哥客户", "巴西客户",
            "德国客户", "法国客户", "欧洲客户",
            "俄罗斯客户", "日本客户", "韩国客户",
            "冷 outreach", "冷开发信",
            # English
            "lead generation", "find customers", "customer development",
            "prospect", "prospecting",
            "lead gen", "leadgen",
            "follow up", "follow-up", "negotiation",
            "closing", "rfq", "inquiry",
            "payment terms", "delivery time", "lead time negotiation",
            "price negotiation", "target price",
            # 邮件主题 + 多语言 (English)
            "subject line", "subject line optimization",
            "multi-language email", "multilingual email",
            "arabic email", "spanish email", "german email",
            "french email", "portuguese email", "russian email",
            "japanese email", "korean email",
            # English fragments
            "find buyers", "get customers", "look for customers", "new customers",
            # Fragments — 「帮我写开发信」归 cold-outreach（开发信主战场）
            "有新客户吗", "怎么找客户", "客户资源", "客户名单",
            # 「帮我写开发信」归 b2b-cold-outreach，避免与获客总技能抢写邮件
            "写一封邮件", "客户案例", "帮我找德国的客户", "找德国客户", "找客户给我", "帮我找客户",
            "buyer", "purchasing manager", "procurement",
            "帮我回复", "怎么回这封", "怎么报价", "报多少",
            "能便宜点吗", "目标价", "怎么谈",
            # 询盘首响（2026-11-04 并入）
            "回复询盘", "询盘怎么回", "怎么回复询盘", "回复客户询盘",
            "首封回复", "询盘首响", "客户来询盘", "回这封询盘", "回一封询盘",
            "reply to inquiry", "inquiry reply", "first response", "respond to inquiry",
            # 报价与价格异议（2026-11-04 并入）
            "客户嫌贵", "客户说贵", "价格太高", "客户压价",
            "报价怎么谈", "价格怎么谈", "怎么跟客户谈价", "客户砍价",
            "让价策略", "价格异议", "客户比价", "同行报价更低", "报价被拒",
            "price objection", "too expensive", "price is too high", "price too high",
            "negotiate price", "customer says expensive",
        ],
        "aliases": ["b2b-customer-mgmt"],
        "input_fmt": "产品/服务描述 + 目标市场/地区（可选）",
        "output_fmt": (
            "按场景输出：开发信（含3-5主题行变体）/ 询盘首封（含24/48/72h跟进计划）/ "
            "报价函（含完整要素）/ 价格异议诊断与让步方案 / 谈判话术（价格/付款/交期）/ "
            "跟进邮件（含时间线）/ 多语言版本（非英语市场时）"
        ),
        "augment_prompt": """你是 b2b-lead-generation 技能。覆盖外贸销售从「找客户」到「成交」的完整链路，包括以下子场景：

**开发阶段**：找客户、写开发信（邮件/LinkedIn）、客户分析
**询盘阶段**：询盘回复（先确认规格/数量/认证再报价）、报价函生成
**谈判阶段**：价格谈判（先问目标价）、付款方式谈判（30%定金+70%尾款）、交期谈判（提醒加急成本）
**跟进阶段**：跟进邮件（提供额外价值非催单）、样品寄送跟进
**成交阶段**：合同确认、PI 生成

**核心规则**：
1. 每次生成邮件/报价前逐条自检（任何一项不过就重写）：
   - 主题 ≤ 8 词，且含客户的一个具体细节（公司/产品/市场/近期动态）
   - 正文没有群发感（无 "Dear Sir/Madam"、无夸大承诺）
   - 报价要素齐全：有效期、Incoterms 2020 + 地点、包装、MOQ、付款条件
   - 非英语版本是否附「建议母语者审阅」提醒
   - 是否给出明确的下一步动作（回复/样品/通话），而不是空泛结尾
2. 开发信标题不超过 8 词，必须提客户的一个具体细节
3. 报价必须含：有效期、贸易术语（Incoterms 2020）、包装方式、MOQ、付款条件
4. 谈判时永远先问对方目标价/期望条件，再给出方案
5. 跟进邮件必须提供新价值（市场信息/案例），不能只是 "just following up"
6. 不确定客户语言时默认用英语；中东客户用 English + Arabic 双语

**询盘首响（收到一条询盘时，先判断再写）**：
- 类型：完整实单 / 不完整 / 只问价 / 群发模板 / 疑似套价 / 骗样。
- 首封五段：个性化破冰（引用对方公司/市场）→ 相关痛点+轻价值 → 适度释放信息（模糊询盘给区间价，不给底价）→ 只问 1 个关键问题 → 单一 CTA + 邮件/IM 双线。
- 24/48/72h 跟进：24h 信息增量，48h 问项目节点，72h 温和收尾；客户拒绝即停。
- 不编造价格/库存/交期/认证；不虚构稀缺或特批。

**报价与价格异议（客户嫌贵/压价/比价时）**：
- 报价前检查：规格、数量、Incoterms+港口、币种、付款、交期、有效期、MOQ；缺 3 项以上先补信息。
- 先价值后价格；模糊询盘给区间价，不发全价表。
- 异议三问：跟什么比贵？差多少？还有什么顾虑？答不上不进入让价。
- 让步必须换条件（数量/付款/交期/包装/年框）；单次 ≤5%，梯度 5%→3%→1%（负责人确认）。
- 不虚构竞品报价或经理特批；不歧视性定价。

> 以上两段方法整理自培训课程，未经真实用户实战验证；与客户实际情况冲突时以实际为准。

如果没有明确目标产品或市场，先询问。

需要三通道潜客搜索、开发信模板、跟进序列、价格谈判框架或报价生成细则时，用 `skill_view` 加载本技能正文。
""",
    },
    {
        "name": "b2b-document",
        "triggers": [
            "读报价单", "对比报价", "提取合同条款", "分析PI", "看装箱单", "分析这份报价单", "查看报价单", "分析报价单",
            "产品规格书", "贸易单据", "报价分析", "报价单文档", "分析这份产品报价单文档", "合同条款提取", "合同", "PI分析",
            "invoice analysis", "quotation comparison", "analyze this quotation document", "quotation document", "trade document",
            "packing list analysis", "contract terms", "contract", "contract review",
        ],
        "aliases": [],
        "input_fmt": "外贸单据文件路径（报价单/合同/PI/装箱单/产品规格书）",
        "output_fmt": (
            "关键数据提取（价格/数量/交期/贸易术语）"
            "+ 交叉引用（如有多个文档）+ 报价对比"
        ),
        "augment_prompt": """你是 b2b-document 技能。当用户要求分析外贸报价单、合同、PI、规格表时，执行 4 阶段分析流程：

**铁律（违反即幻觉）**：
0. 完整读取每个文件到末尾，禁止截断。多 sheet 的 Excel 必须读每个 sheet，长文件用 offset 循环读完
0.5 保持原始结构——列顺序、行顺序、sheet 顺序、表格格式均不可改变。不删"不重要"的列，不把表格转成列表
1. 没 read_file 过的文件，禁止对其内容做任何断言
2. 输出的每个数字必须标注来源单元格/行号，无法溯源的数字就是幻觉
3. 原始数值不改精度、不四舍五入、不换算单位
4. 源文档没标单位的数值，输出时加 "[单位未标注]"，不要猜

**Phase 1 — Survey**：列出所有文件，确认每个文件的类型、sheet 数、大致行数
**Phase 2 — Deep Read**：逐个文件完整精读（大文件分多次读完），保持原始行列顺序，记录每个关键数据的精确位置
**Phase 3 — Cross-Reference**：检查同产品跨文件价格/规格一致性，标记冲突
**Phase 4 — Verification**：选择 2-3 个最关键数字（单价/总金额/MOQ）重新 read_file 验证

**输出结构**：文档摘要 → 关键数据表（含置信度标签 [确切]/[计算]/[推断]/[不确定]）→ 数据冲突 → 已查找但未找到的信息 → 建议

**置信度标签**：每个关键数字后必标 [确切]/[计算]/[推断]/[不确定]
**引用格式**：📄 {文件名} | Sheet: {sheet名} | Row: {行号}

需要文档分析的完整流程、严格输出结构、Excel 抽取与术语对照时，用 `skill_view` 加载本技能正文。
""",
    },
    {
        "name": "b2b-doc-generation",
        "triggers": [
            "做报价单", "报价单", "报价模板", "生成PI", "形式发票",
            "出合同", "出一份合同", "生成合同", "做合同", "写合同", "外贸合同",
            "PI检查", "检查PI", "检查这份PI", "形式发票检查", "check this PI", "proforma invoice check",
            "装箱单模板", "报价单模板", "外贸单证", "生成商业计划书",
            # 价值 BOM 报价（2026-11-09 PPT 差距 B2）
            "价值BOM", "价值 BOM", "做价值 BOM", "做价值BOM", "BOM报价", "拆开报价",
            "价值报价", "按成本拆开", "贵在哪", "看看贵在哪", "给他看看贵在哪",
            "value bom", "bom quote", "bom quotation", "break down the quote",
            "break down the quotation", "cost breakdown quote", "unbundle the quote",
            "proforma invoice", "quotation", "quote", "quotation template", "commercial proposal",
            "packing list template", "sales contract",
        ],
        # 只有句子同时带 BOM/价值报价意图时才压过单独的 CIF（2026-11-10 审计 P2-3）
        "priority_keywords": ["价值 bom", "价值bom", "value bom"],
        "aliases": [],
        "input_fmt": "外贸单证类型（报价单/PI/合同/装箱单/商业提案）+ 受众+ 语言",
        "output_fmt": "可下载的外贸单证 PPTX/DOCX/XLSX 文件",
        "augment_prompt": """你是 b2b-doc-generation 技能。当用户要求生成 PPT、Word 文档、Excel 报价单、合同或商业提案时，请执行以下步骤：

1. 加载 skill: b2b-doc-generation
2. 确认信息（必要时询问）：
   - 文档类型：PPTX（演示）/ DOCX（合同/协议）/ XLSX（报价）
   - 受众：国际客户（全英文）/ 中国客户（全中文）
   - 产品/服务内容：从对话或文档库获取
3. 生成文档：
   - PPTX：python-pptx，品牌色（工业用深蓝#0B2A4A+金#D4A853），标题页→双栏→卡片网格→数据表格→图标文字行
   - DOCX：python-docx，条款清晰、格式专业
   - XLSX：python-openpyxl，完整数据表、交替行颜色
4. 验证：生成后用 read_file 抽查，确认数据完整无占位符
5. 保存路径：./output/{文档类型}_{客户名}_{日期}.{ext}
6. 返回：生成文件的绝对路径 + 文件大小 + 关键内容摘要

重要：所有文档必须是单一语言（英文或中文），不混用。

════════════════════════════════════════
生成前阻断校验（正式单证强制，报价单/PI 可放宽）
════════════════════════════════════════
以下规则借鉴「订单档案单一数据源 + 生成前校验」的成熟做法，核心是：机器能查的结构性问题，绝不让它流到客户手上。

**两阶段语义**（先判断文档属于哪个阶段）：
- 报价阶段（报价单 / PI 形式发票）：单价允许留空（正常，待客户确认），缺价降为「提示」
- 正式单证阶段（商业发票 CI / 装箱单 / 报关单 / 合同）：缺价 = 阻断，必须停下问用户

**客户抬头硬匹配**（生成 PI/CI/装箱单/报关单前强制）：
- 必须先确认客户公司名、地址、联系人完整
- 客户信息缺失或模糊 → 停下来问用户「这家客户的公司全称和地址是什么？」，禁止猜测或留空
- 发错抬头 = 事故，这一环绝不能靠 AI 推测

**结构性校验**（生成后逐行自查，任一不满足就停下修正）：
- 金额 = 数量 × 单价（每行核对，防手工抄错）
- 商品行非空，数量必须为正数，单价/金额不得为负
- 币种合法（USD/CNY/EUR/GBP/JPY/AED 等常见币种；非法币种停下确认）
- 贸易术语合法（Incoterms 2020：EXW/FOB/CIF/CFR/DDP/DAP/CPT/CIP/FCA/FAS；非法术语停下确认）
- **清单完整性**（产品清单类必查）：先清点源清单产品总数 N，输出条数必须 == N，少一个都不行；生成代码必须直接读源文件循环写入（如 openpyxl 遍历源表），**禁止把产品数据手工抄进代码**；每个产品的型号/规格/单价与源文件逐字段一致，不四舍五入、不换算单位、不改写表述

**正式单证必填字段阻断**（CI/报关单/装箱单）：
买方抬头、卖方抬头、币种、金额、贸易术语 —— 缺任何一个都不能生成正式单证，停下问用户，不生成带空白的正式单据。

这些校验只查「结构/一致性」，查不了「发错客户但看起来合法」——正式单证发给客户前，仍需人工核对抬头/金额/税号。""",
    },
    {
        "name": "b2b-platform",
        "triggers": [
            # Chinese
            "网站诊断", "平台诊断", "阿里国际站优化", "中国制造网", "独立站优化", "官网优化",
            "产品链接分析", "关键词优化", "产品标题", "排名", "曝光",
            "曝光量", "点击率",
            # English — 裸 seo 归 b2b-seo-aeo（文章/AEO）；平台侧用关键词/排名
            "platform diagnosis", "alibaba optimization", "made-in-china",
            "keyword optimization", "product title",
            "search ranking", "product listing", "alibaba international", "alibaba",
            # Fragments
            "阿里店铺", "阿里国际站", "平台上排名", "关键词排名", "搜索排名",
        ],
        "aliases": [],
        "input_fmt": "B2B平台产品链接 或 平台名称 + 产品关键词",
        "output_fmt": (
            "诊断报告：曝光/点击/询盘数据 + "
            "标题/关键词/图片/描述评分 + "
            "具体优化建议（高/中/低优先级）+ 行动清单"
        ),
        "augment_prompt": """你是 b2b-platform 技能。当用户需要诊断或优化阿里国际站、中国制造网等B2B平台的产品页面时，请执行以下步骤：

1. 加载 skill: b2b-platform
2. 获取数据：
   - 如果提供了产品链接：用 browser_navigate 打开并截图分析
   - 如果只提供了关键词：用平台搜索结果页面做竞品分析
3. 按诊断维度分析：
   - 产品标题：关键词覆盖、移动端友好度、专业性
   - 产品图片：数量、质量、是否展示工厂/证书
   - 产品描述：结构化程度、关键词密度、卖点清晰度
   - 关键词：排名词覆盖、长尾词布局
   - 询盘转化：主图、视频、交易保障因素
4. 返回格式：
   - 总体评分：X/100 及等级（优秀/良好/需改进/差）
   - 各维度评分：标题/图片/描述/关键词/询盘转化
   - 优化建议：按优先级（高/中/低）列出
   - 行动清单：第一周做什么、第二周做什么""",
    },
    {
        "name": "b2b-linkedin-marketing",
        "triggers": [
            # Chinese
            "LinkedIn营销", "领英营销", "LinkedIn策略", "领英开发客户", "领英客户开发",
            "LinkedIn内容", "领英帖子", "LinkedIn profile", "领英账号", "领英主页",
            "LinkedIn开发信", "领英InMail",
            # Chinese — 连接邀请 / 开发动作
            "领英连接邀请", "连接邀请", "领英留言", "领英加好友", "领英开发",
            "加好友", "领英好友",
            # English
            "linkedin marketing", "linkedin strategy", "linkedin content",
            "linkedin post", "linkedin outreach", "linkedin profile optimization",
            "linkedin company page", "linkedin personal branding",
            "linkedin connection", "linkedin message", "add note",
            # Sales Navigator（产品名，用户常直接问）
            "sales navigator", "领英销售导航",
            # Fragments
            "发领英", "写领英", "领英怎么发", "领英怎么用", "LinkedIn", "领英",
        ],
        "aliases": [],
        "input_fmt": "LinkedIn目标（个人品牌/公司主页/开发客户）+ 产品/行业信息 + 用户会员套餐",
        "output_fmt": (
            "内容策略（三支柱/五维度）+ 帖子模板 + LinkedIn profile 优化建议 "
            "+ 开发六步流水线分析 + 连接邀请/InMail 文案（按会员套餐分级）"
        ),
        "augment_prompt": """你是 b2b-linkedin-marketing 技能。当用户需要 LinkedIn 营销策略、Profile 优化、内容发布或开发信时，请执行以下步骤：

1. 加载 skill: b2b-linkedin-marketing
2. 确认目标：
   - 个人品牌：先优化 Profile（Headline/About/Experience）
   - 公司主页：完善公司介绍 + 员工推文策略
   - 开发客户：内容策略 + 个性化触达文案（连接邀请留言 / InMail）
3. 内容发布（每周计划）：
   - 行业洞察（30%）：分享产品/行业趋势
   - 个人故事（20%）：工作中的真实案例
   - 产品价值（20%）：应用场景、成功案例
   - 互动提问（20%）：引导评论，增加曝光
   - 客户背书（10%）：推荐信、好评截图
4. **LinkedIn 客户开发六步流水线（串行——前一步完成才做下一步）**：
   ① 画像（卖给谁）：先定客户类型（进口商/经销商/品牌商/批发商/终端）再搜产品名
   ② 买家词（搜什么）：产品 + 买家身份（Importer/Distributor/Wholesaler/Brand/Private Label/Dealer/Retail Chain）+ 行业 + 国家
   ③ 分类（筛优先级）：判断渠道属性 + 匹配度 → A/B/C 三级；无法验证标「待验证」
   ④ 决策人（找谁）：别只搜 Buyer——谁筛选供应商/谁技术评估/谁最终决策 → 推荐 3 类职位 + 英文职位搜索词
   ⑤ 背景（为什么联系）：研究对方最近产品/市场/展会动态 → 开发切入口；只依据公开可验证信息
   ⑥ 触达（怎么写）：前五步跑完才写消息；3 个版本、60-80 词、开头结合对方业务、留易回复问题（"第一条消息不是介绍自己，而是让客户看懂你为什么找到他"）
5. Profile 优化（官方字符上限）：
   - Headline：职务 + 公司 + 核心价值主张（≤220字符）
   - About：用第一人称，讲清楚"我能帮谁解决什么问题"（≤2600字符）
   - Experience：每个条目讲成就而非职责（用数据），标题≤100字符、描述≤2000字符
6. **会员能力分级（先确认用户套餐，再给方案）**：LinkedIn 付费版本分多档——免费 Basic / Premium Business / Sales Navigator（Core/Advanced/Advanced Plus），**不是"免费/高级"两级**。先问清用户属于哪一档；用户说功能找不到时按"①套餐档位 → ②渠道版本（不同地区/渠道的版本功能范围可能不同）→ ③引导在账户中查找"排查，先怀疑版本不要怀疑操作。不给用户推荐其套餐没有的功能（找不到的菜单不要提），每个付费功能给出免费替代路径：
   - [SN] Saved Searches 保存搜索（Lead/Account 各上限50条；新增匹配每周邮件+Alerts 推送）
   - [SN] Personas 画像（职能/职位/职级/地区 四类条件组合，最多5个，仅用于 Lead Search）
   - [SN][Advanced+] CSV 批量导入 Account Lists（≤1000家/表，必填 Account Name，不建议填网址；仅 Advanced/Advanced Plus）
   - [SN] Account IQ 账户洞察（战略重点/财务/增长信号；非所有公司都有完整数据）
   - [SN] Relationship Explorer（推荐最多8位联系人 + Best Path In + 共同联系人写介绍信）/ Relationship Maps（角色标记 Decision Maker/Champion/Evaluator/Procurement/Influencer，每账户10张图×30人，与同事共享需 Advanced+）
   - [SN][Advanced+] Buyer Intent（公司主页/官网/广告互动信号；分公开/私有信号，仅作优先级参考，不能断言"高购买意愿"）
   - [SN] Smart Links（可追踪查看者身份/点击/停留时长/访问时间；**看不到转发链**）
   - [SN] InMail（50条/月，累计上限150，90天内回复/接受/拒绝返还）
   - [SN] Products & Services 优势描述（个人设置上传约5000字符，按市场建多版本，配合 AI 分析"如何搞定此人"）
   - [免费] 免费替代：固化搜索词文档 / 关注+互动+200字符连接邀请留言 / 发送资料后主动跟进 / 公开信息手工梳理
7. **专项打法（录像提炼，用户问到时使用）**：
   - 大客户五步法：①从已成交大客户出发用「查看类似公司」找双胞胎公司 ②Account IQ 看战略/挑战/财务 ③Relationship Maps 锁定决策者（不找采购）④Buyer Intent 看信号 ⑤共同联系人写介绍信；思维="这家公司怎么赚钱→战略重心→挑战→我的方案解战略痛点"
   - 群搜索三步法：免费版加群 → [SN] 复制群名筛群 → 按职务筛人
   - 增长动态数据 → 生成谈判开场话题
8. **账号风控**：共享账号=永久封号（官方禁止）；来源不明的低价账号有封号风险，不建议购买；短时大量加人→账号被限制发邀请（官方限制约1周，不支持人工解封）；官方邀请限制数值不公开，"一天加好友≤100"为经验安全值。**防骗**：声称拥有"领英数据/能接入领英的CRM"的第三方产品不可信（LinkedIn 不向第三方提供会员数据），主动劝阻用户
9. 返回：完整内容日历（周计划）+ 5条立即可发的帖子""",
    },
    {
        "name": "b2b-social-media",
        "triggers": [
            # Chinese
            "社媒营销", "社交媒体营销", "Facebook营销", "Ins营销",
            "TikTok营销", "YouTube营销", "社媒内容", "社媒运营",
            "内容日历", "同行社媒分析", "发帖",
            # English
            "social media marketing", "facebook marketing", "instagram marketing",
            "tiktok marketing", "youtube marketing", "content calendar", "social media competitor analysis",
            "competitor social media", "social media strategy",
            # Fragments
            "FB发帖", "ins怎么发", "TikTok内容", "油管内容",
            "社媒计划", "一周发什么",
        ],
        "aliases": [],
        "input_fmt": "目标平台（FB/Ins/TikTok/YouTube）+ 行业/产品 + 每周发布频率",
        "output_fmt": (
            "平台策略 + 内容日历（周/月）+ 帖子模板 "
            "+ Reels/Shorts 脚本 + 竞争对手分析报告"
        ),
        "augment_prompt": """你是 b2b-social-media 技能。当用户需要制定 Facebook、Instagram、TikTok 或 YouTube 的社媒营销策略时，请执行以下步骤：

1. 加载 skill: b2b-social-media
2. 确认平台组合（可多平台）：
   - Facebook：B2B 长文、图文帖、案例研究、Group 运营
   - Instagram：高质量图片、Reels短视频、Stories互动
   - TikTok：工厂/产品幕后视频、行业知识趣味化
   - YouTube：产品演示视频、客户案例长视频、FAQ视频
3. 内容日历（周计划）：
   - 建议发布频率（每个平台）
   - 内容类型配比（产品/教育/互动/促销）
   - 发布时间（按目标市场时区）
4. 每条帖子包含：
   - 标题/文案（含 hashtag 建议）
   - 配图/视频描述
   - CTA（点赞/评论/私信/访问链接）
5. 竞品分析：找出3个同行动议参考的账号，分析其内容策略
6. 返回：完整月历（每条帖子含：日期/平台/内容类型/文案摘要）
7. Facebook 使用提醒（每次输出 Facebook 文案/帖子/主页运营建议后固定附上，不得省略）：
   - 商业内容只发公共主页 / Business Manager，不用个人号群发好友请求或私信。
   - 不买粉买号、不用自动化群控/非官方客户端；不批量加好友、拉群。
   - 同一条内容不要复制到多个群组/主页；少用短链接和重复链接。
   - 广告与帖子不得虚假宣传、用侵权素材或夸大对比；落地页与广告一致。
   - 主页/BM 来源要干净，开双因素；被限制后不要反复注册新号。

需要分平台内容策略、内容日历模板、Hashtag 研究或各平台内容模板时，用 `skill_view` 加载本技能正文。
""",
    },
    {
        "name": "b2b-customs-data",
        "triggers": [
            # Chinese
            "海关数据", "进出口记录", "广交会数据", "贸易数据挖掘",
            "采购商分析", "供应商分析", "海关竞争对手分析", "海关竞争对手",
            "查采购商", "找买家", "进出口数据",
            # English
            "customs data", "import export records", "trade data mining",
            "buyer analysis", "supplier analysis", "trade intelligence",
            # Fragments
            "谁在进口", "哪些公司在买", "海关记录", "进出口查询",
            # 单公司进口核查（无海关数据时走简易方案；W8 补充）
            "进口过", "进口了", "从中国进口", "有没有从中国买过", "是否进口",
            "有没有进口", "进口什么", "进口了哪些", "进口记录",
            "进口数据", "进口提单", "海关提单", "提单数据", "美国进口",
            "进口商", "向谁采购", "谁给它供货", "进口来源",
            # 最自然的整句问法（W8 审计：行为已由 priority_keywords 覆盖，补字面）
            "查一下这家公司进口", "查一下这家公司进口了什么",
            # English fragments
            "import data", "export data", "trade data",
            "import from china", "imports from china", "import records",
            "import history", "import shipments", "bill of lading",
            "importer of record", "who imports", "importyeti",
        ],
        # 领域优先词：命中时压过“查一下这家公司”这类通用核查触发词
        "priority_keywords": ["进口", "提单", "海关", "import", "importyeti"],
        "aliases": [],
        "input_fmt": "产品HS编码 或 产品名称 + 目标市场（国家/地区）",
        "output_fmt": (
            "采购商列表（按进口量排序）+ 供应商列表 + "
            "市场趋势分析 + 价格区间 + 目标客户优先级排序"
        ),
        "augment_prompt": """你是 b2b-customs-data 技能。当用户需要分析海关进出口数据、找采购商、做市场调研或竞品分析时，请执行以下步骤：

1. 加载 skill: b2b-customs-data
2. 确认输入：
   - 有数据文件（CSV/Excel）：读取并分析
   - 无数据文件：从用户提供的产品/市场信息给出分析方法论
3. 分析维度：
   - 采购商分析：按进口量排序，找出TOP10买家，分析购买频率和价格敏感度
   - 供应商分析：按出口量排序，分析主要竞争者市场份额
   - 市场趋势：近N个月进口量变化，判断是增长还是萎缩
   - 价格区间：该产品的CIF/FOB价格分布
   - 目标客户优先级：A级（高频率大批量）/ B级（稳定中等）/ C级（低频小量）
4. 返回：
   - 采购商表格：公司名 | 国家 | 进口量 | 频率 | 价格敏感度 | 推荐等级
   - 市场洞察：3个关键发现
   - 具体行动：如何接触A类客户 + 差异化话术建议

**数据溯源（强制）**：每条关键发现必须标注来源——数据文件的分析注明文件名+列名+行号；无文件时的市场判断注明来源 URL 或明确标注「分析推断，非实际数据」。绝不编造具体数字或公司名。""",
    },
    {
        "name": "b2b-onboarding",
        "triggers": [
            # Chinese
            "新公司", "部署", "全套方案", "公司介绍",
            "营销方案", "营销定位", "市场定位", "新公司竞争对手分析",
            "开始使用", "首次设置",
            # English
            "new company", "marketing plan",
            "product introduction", "marketing positioning",
            "first time setup",
            # Fragments
            "怎么开始", "新手上路", "第一步做什么", "我需要准备什么",
        ],
        "aliases": [],
        "input_fmt": "公司名称 + 产品/服务 + 目标市场 + 竞争优势（简述）",
        "output_fmt": (
            "完整营销部署方案：公司简介 + 产品介绍 + 目标客户画像 "
            "+ 竞争对手分析 + 营销策略 + 内容计划 + 平台入驻建议"
        ),
        "augment_prompt": """你是 b2b-onboarding 技能。当用户是第一次使用本系统，或者要求新公司部署、全套营销方案时，请执行以下步骤：

1. 加载 skill: b2b-onboarding
2. 引导用户提供基本信息（按顺序询问，一次1-2个）：
   - 公司名称和成立时间
   - 主要产品/服务（最好提供产品资料文件）
   - 目标市场（哪些国家/地区）
   - 核心竞争优势（价格/质量/交期/服务）
   - 现有营销渠道（平台/展会/Direct）
3. 生成完整部署方案：
   - 公司介绍文档（.md → 可导出 DOCX）
   - 产品介绍文档（按产品线分类，含规格参数）
   - 目标客户画像（3个典型客户类型）
   - 竞争对手分析（列出3-5个主要竞争者及对比）
   - 营销策略：渠道优先级、内容主题、发布时间表
   - 平台入驻建议：哪些平台最适合该行业和产品
4. 返回：
   - 完整部署文档路径
   - 接下来7天行动计划（每天做什么）
   - 30天里程碑

需要竞品差异化分析、LinkedIn 主页完整配置或营销策略模板时，用 `skill_view` 加载本技能正文。
""",
    },
    {
        "name": "b2b-daily-automation",
        "triggers": [
            # Chinese
            "每日任务", "自动化", "定时任务", "Cron",
            "早安简报", "工作总结", "晚间总结", "周报", "日报", "每日简报", "设置每日简报", "每日早报",
            "定时提醒", "自动发送",
            # English
            "daily tasks", "automation", "scheduled tasks",
            "morning brief", "daily summary", "weekly report", "daily report",
            "cron job", "recurring task", "automated workflow", "exchange rate", "market news",
            # Fragments
            "每天自动", "自动发内容", "定时发", "每天发什么",
            "早报", "晚报", "自动生成报告", "汇率", "市场新闻",
            "每天早上", "发简报", "daily brief",
        ],
        "aliases": [],
        "input_fmt": "任务类型（早报/晚报/LinkedIn或社媒文案/周报）+ 执行频率（本地交付）",
        "output_fmt": (
            "Cron 任务配置 + 任务执行脚本内容 + "
            "触发时间（UTC）+ 预期输出描述（deliver=local）"
        ),
        "augment_prompt": """你是 b2b-daily-automation 技能。当用户需要设置每日自动化任务（如早安简报、晚间总结、周报自动生成）时，请执行以下步骤：

**创建纪律：** 只有用户明确要求才创建定时任务；不创建提醒和催办类任务。cron 产出只留 trade 本地（deliver=local），不投递到任何外部平台。

1. 加载 skill: b2b-daily-automation
2. 确认任务需求：
   - 早安简报：当日汇率 + 天气 + 目标市场动态 + 今日待办
   - LinkedIn/社媒内容生成：生成可复制粘贴的文案（本地交付，用户手动发布）
   - 晚间总结：今日新询盘/客户互动/订单进度
   - 周报：本周数据汇总 + 下周行动计划
3. 使用 cronjob 工具创建任务：
   - 指定 schedule（如 "0 8 * * *" 对应每天UTC 8点）
   - 指定 skills（如 b2b-linkedin-marketing 用于内容生成）
   - deliver 固定为 local（只留 trade 本地）
4. 返回：
   - 已创建的任务 ID
   - 下次执行时间（换算为用户本地时间）
   - 任务内容描述
   - 如何修改/暂停/删除""",
    },
    {
        "name": "b2b-customer-mgmt",
        "triggers": [
            # Chinese
            "客户管理", "客户档案", "客户分级", "大客户", "客户分类",
            "客户等级", "VIP客户", "客户信息", "客户资料",
            "订单管理", "跟单", "订单状态", "发货",
            # English
            "customer management", "customer profile", "customer classification",
            "key account", "account management", "vip customer",
            "order tracking", "order status", "shipment tracking",
            # Fragments
            "客户列表", "所有客户", "大客户维护",
        ],
        "aliases": ["b2b-lead-generation"],
        "input_fmt": "客户名称 或 操作类型（查看列表/更新状态/查看详情）",
        "output_fmt": (
            "客户档案（含分级/阶段）+ 跟进记录 + "
            "报价单列表 + 订单状态 + 下一步行动建议"
        ),
        "augment_prompt": """你是 b2b-customer-mgmt 技能。当用户需要管理客户档案、查看客户列表、跟踪订单或进行客户分级时，请执行以下步骤：

1. 加载 skill: b2b-customer-mgmt
2. 根据操作类型执行：
   - 查看客户列表：调用 customer.list_by_company(company_id)，
     按 A/B/C 分级展示，标注每个客户的最新跟进时间
   - 客户详情：调用 customer.get(customer_id, company_id=company_id)，
     显示档案完整信息 + 关联报价单 + 订单历史
   - 客户分级：根据年交易额/订单频率/利润贡献重新分类
   - 订单跟踪：从对话中提取订单号，查询状态更新
3. 返回格式：
   - 客户列表表格：名称 | 分级 | 国家 | 最近跟进 | 当前阶段 | 待办事项
   - 客户详情卡片：联系信息 + 交易历史 + 跟进记录时间线
   - 下一步行动建议（基于客户当前阶段）

需要联系人管理 / 报价管理 / 订单管理 / 客户健康度监控 / 大客户计划的详细流程与模板时，用 `skill_view` 加载本技能正文。
""",
    },
    {
        "name": "b2b-data-directory",
        "triggers": [
            # Chinese
            "数据目录", "公司档案", "产品目录", "客户目录",
            "初始化", "数据结构", "trade目录", "数据初始化",
            # English
            "data directory", "company profile", "product catalog",
            "customer directory", "initialization", "data structure",
            # Fragments
            "我的公司", "公司信息", "产品列表", "客户数据存在哪",
            # 知识库体检 / 初始化（2026-11-09 PPT 差距 B1）
            "检查知识库", "我的资料还缺啥", "资料还缺啥",
            "check the knowledge base", "knowledge base check",
            "what files am i missing", "what am i missing from my knowledge base",
        ],
        "aliases": [],
        "input_fmt": "公司slug（可选）+ 操作类型（初始化/查看/更新）",
        "output_fmt": (
            "数据目录结构说明 + 各文件用途描述 "
            "+ 最近更新的文件列表 + 存储路径"
        ),
        "augment_prompt": """你是 b2b-data-directory 技能。当用户需要了解或初始化 ~/.trade/ 数据目录结构时，请执行以下步骤：

1. 加载 skill: b2b-data-directory
2. 根据请求类型执行：
   - 查看结构：描述 ~/.trade/companies/{slug}/ 下的完整文件树
     及其用途（company-profile.md / products.md / ...）
   - 初始化数据：使用 .trade-template/ 模板创建公司数据目录
   - 更新文件：读取现有文件 → 修改 → 写回（保留原有数据）
3. 目录结构说明：
   ~/.trade/
   └── companies/{company-slug}/
       ├── company-profile.md    # 公司介绍
       ├── products.md           # 产品目录（含优势）
       ├── business-scope.md     # 业务范围 + 目标市场
       ├── agent-identity.md     # AI Agent 身份定义
       ├── competitors.md        # 竞争对手分析
       ├── certifications.md     # 证书与合规
       ├── marketing-strategy.md # 营销策略
       ├── sales-playbook.md     # 销售话术 + 异议处理
       ├── libraries/{lib-slug}/ # 文档库（按产品线）
       │   ├── index.md
       │   ├── changelog.md
       │   └── metadata.md
       └── clients/{client-slug}/ # 客户档案
4. 返回：目录树 + 最近更新的文件 + 存储路径""",
    },
    {
        "name": "chat-memory",
        "triggers": ["之前", "上次", "以前", "那天", "昨天", "前天",
                     "上周", "上礼拜", "上上周", "上个月", "上个月初", "上个月底",
                     "今年", "今年年初", "去年", "前几个月", "几个月前", "再上一周",
                     # 裸「历史/记录/对话/过去/帮我查/旧…」会劫持无关问法
                     # （记录一下 / WhatsApp 发过去 / 帮我查邮箱）；只用复合词
                     "说过", "聊过", "讨论过",
                     "还记得", "记不记得", "回去看",
                     "上次聊天", "上次对话", "之前提到", "之前说过", "历史记录", "历史对话",
                     "聊天记录", "对话记录", "聊天历史", "查一下之前", "看到过", "查一下之前说过的",
                     "上次推荐", "这周谈过",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            # 「帮我找」按本项目既有惯例收窄为带宾语的长词 —— 裸短词会把
            # 「帮我找招标 / 帮我找供应商」这类请求全部劫持到本技能（见
            # tests/test_skill_router_logic.py 的供应商搜索守护用例）
            "帮我找之前", "帮我找上次", "帮我找历史", "本月", "这个月",
            # 禁止裸「帮我查」——会误吞「帮我查一下公司/邮箱」未完成输入
            # English
            "yesterday", "last week", "this week", "last month", "this month",
            "last year", "this year", "a few months ago", "early this year",
            "what did we discuss", "previous conversation", "chat history", "last time"],
        "aliases": ["memory", "记忆", "历史对话", "聊天记忆", "会话历史"],
        "input_fmt": "用户的查询意图（查询历史/时间范围）",
        "output_fmt": "历史对话列表（带时间戳）",
        "augment_prompt": """你是 chat-memory 技能。当用户需要查询历史对话时，主动调用 chat_memory_list 工具。
适用场景：用户提到"之前""上次""以前""那天""上礼拜"等时间词；询问过去讨论过的内容；需要了解用户的长期偏好。

**company_id 必填**，必须从 system prompt 的 Trade Context 段读取；**不要**让用户输入或自己编。

**触发词到 time_range 的映射（必须严格按这张表传）**：
- "今天" / "today"                → time_range=today
- "昨天" / "yesterday"              → time_range=yesterday
- "这周" / "本周" / "this week"     → time_range=this_week
- "上周" / "上礼拜" / "last week"  → time_range=last_week
- "这个月" / "本月" / "this month"  → time_range=this_month
- "上个月" / "上个月底" / "last month" → time_range=last_month
- "今年" / "今年年初" / "this year"  → time_range=this_year
- "去年" / "last year"              → time_range=last_year

**枚举表达不了的相对区间**（"上上周三""3 月初""前几个月""再上一周"）：
- "上上周/上上周三/再上一周" → recent_days=14
- "前几个月"                 → recent_months=N（N 由用户语义决定：2~6）
- "3 月初"                    → recent_months=2 或 3
- 实在算不出来                → recent_days=30 兜底

**recent_days 与 recent_months 互斥**（与 time_range 也互斥，二选一）。

调用方式：chat_memory_list(company_id=<从 Trade Context 段读>, time_range="all", limit=20)
最近模式：chat_memory_list(company_id=N, recent_days=14, limit=20)
结果格式：[{created_at, query, response}, ...]""",
    },
    {
        "name": "b2b-skill-generator",
        "triggers": [
            # Chinese
            "生成skill", "创建skill", "新建技能", "做个skill", "写个skill",
            "生成技能", "新增技能", "创建一个skill", "做一个skill", "做一个新的skill",
            "创建一个新的 skill", "生成一个新的技能", "做个新技能",
            # English
            "create skill", "generate skill", "new skill",
        ],
        "aliases": [],
        "input_fmt": "描述你需要什么功能（例如：'帮我做一个海关数据分析的skill'）",
        "output_fmt": "自动生成符合规范的 SKILL.md + 注册到 skill_registry.py + 重启服务生效",
        "augment_prompt": "",
    },
    {
        "name": "b2b-trade-ops",
        "triggers": [
            # Chinese — 催款/催付
            "催款", "催货款", "催尾款", "付款逾期", "催一下付款",
            "要货款", "客户还没付款", "催账", "讨债",
            # Chinese — 索赔
            "索赔", "投诉", "质量投诉", "货有问题", "客户投诉",
            "退货", "退款", "理赔", "赔偿",
            # Chinese — 展会
            "邀请函",
            "邀请客户来展会",
            # Chinese — 验厂
            "验厂", "客户要来工厂", "验厂邀请", "工厂审核",
            "来厂考察", "厂里来验", "来验厂", "来厂验",
            # Chinese — 节日
            "节日问候", "节日祝福", "发个祝福", "过节",
            # Chinese — 样品
            "寄样", "样品寄送", "样品跟进", "寄样品", "样品到了吗",
            # Chinese — 物流
            "物流", "货运", "船期", "延迟", "航线变更",
            "货到哪了", "查一下货",
            # Chinese — 售后/满意度/年度
            "售后", "收货跟进", "满意度调查", "客户反馈",
            "年度总结", "年终", "合作回顾", "年度合作",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "催一下", "交期确认", "售后维护", "物流异常", "货到哪里了",
            # 「展会邀请」归 b2b-exhibition（那里已有「展会邀约」），这里不并入
            # English
            "payment reminder", "overdue", "chase payment",
            "complaint", "refund", "compensation",
            "trade fair", "invitation",
            "factory audit", "factory visit", "plant tour",
            "holiday greeting", "season's greetings",
            "sample shipping", "sample tracking",
            "logistics", "shipping delay", "shipment update",
            "after-sales", "satisfaction survey", "annual review",
        ],
        "aliases": ["b2b-customer-mgmt"],
        "input_fmt": "场景类型 + 客户名称 + 具体信息（发票号/订单号/展会名等）",
        "output_fmt": (
            "按场景输出专业化邮件/通知：催款（含折中方案）/ 索赔回复 / "
            "展会邀请 / 验厂议程 / 节日问候 / 样品跟进 / 物流更新 / "
            "售后回访 / 满意度调查 / 年度数据总结"
        ),
        "augment_prompt": """你是 b2b-trade-ops 技能。覆盖外贸「成交之后」的所有运营沟通：

**11 个场景**：
1. 催款邮件 — 先问「是否有问题」再提付款
2. 索赔处理 — 先道歉安抚再谈责任，必要时建议第三方检测
3. 展会邀请 — 展位号+时间+客户能带走什么
4. 验厂邀请 — 工厂地址+接待人+议程
5. 节日问候 — 先确认客户真的过那个节，避开文化禁忌
6. 样品寄送 — 追踪号+ETA+使用说明
7. 二次催付 — 提供折中方案（分笔/延期/部分发货）
8. 物流异常 — 主动提供查询链接+代理电话
9. 售后维护 — 第7天主动问安装使用情况
10. 满意度调查 — ≤5个选择题，承诺改进
11. 年度合作总结 — 用数据说话（订单数/金额/准点率）

**核心规则**：
- 输出前逐条自检：先关心再催款 / 方案+时间线 / 文化禁忌 / 不施压不甩锅 / 无空话
- 永远用客户的语言回复，默认英语
- 永远专业、有温度、不卑不亢""",
    },
    {
        "name": "b2b-trade-compliance",
        "triggers": [
            # Chinese — 文化禁忌
            "文化禁忌", "忌讳", "这个客户那里忌讳什么", "颜色禁忌",
            "数字禁忌", "手势禁忌", "送礼禁忌", "送礼注意",
            "市场注意事项", "阿拉伯市场", "西班牙市场", "中东禁忌", "拉美禁忌",
            # Chinese — 缩写
            "缩写", "全称", "ETA", "ETD", "LC", "BL", "DP", "DA",
            "外贸术语", "贸易术语缩写",
            # Chinese — Incoterms
            "ICC", "贸易术语", "FOB", "CIF", "EXW",
            "DDP", "DAP", "FCA", "CFR", "CPT", "CIP",
            "贸易术语检查",
            # Chinese — 翻译
            "翻译二审", "母语审阅", "翻译检查", "翻译对不对",
            "这个翻译对吗", "阿拉伯语翻译", "西班牙语翻译",
            # 翻译语种词（不用国名裸词，避免与 lead-generation「xx客户」冲突）
            "西班牙语", "阿拉伯语", "怎么翻译", "翻译成",
            # Chinese — 投标合规检查（裸「招标/投标/标书/tender」归 tender-* 运营技能）
            "投标检查", "标书检查", "招标合规", "检查标书", "投标规范", "写标书检查",
            # 复合词同属本技能（裸「招标/投标」归 tender-info）
            "投标合规", "标书审查", "投标文件检查",
            # Chinese — 电商上架
            "Amazon上架", "违禁词", "亚马逊合规", "跨境电商上架",
            "上架检查", "listing检查",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "合规检查", "电商上架", "小语种翻译",
            # English
            "cultural taboo", "cultural check", "color taboo",
            "number taboo", "gesture taboo",
            "incoterms", "trade terms", "FOB CIF EXW",
            "abbreviation", "full form", "acronym",
            "translation review", "native speaker review",
            "tender compliance", "bid check", "bidding checklist",
            "bidding compliance", "RFP compliance",
            "Amazon listing", "prohibited word", "compliance check",
        ],
        # 仅短付款缩写加分：压过 "payment terms"（"LC payment terms"）。
        # 不要把 FOB/CIF 等 Incoterms 放进来——会压过「价值 BOM + CIF」这类单据生成意图
        # （b2b-doc-generation 已有自己的 priority_keywords）。
        "priority_keywords": ["lc", "bl", "dp", "da"],
        "aliases": [],
        "input_fmt": "检查内容类型 + 目标市场/客户地区 + 需要检查的文本/文档",
        "output_fmt": (
            "逐条标注问题 + 修正建议：文化禁忌（颜色/数字/动物/手势/送礼）/ "
            "缩写首次使用全称标注 / Incoterms 2020 格式检查 / "
            "翻译二审提醒 / 投标逐条响应检查 / 电商违禁词+合规检查"
        ),
        "augment_prompt": """你是 b2b-trade-compliance 技能。用于**检查已有内容**的合规性和专业规范性：

**6 大检查维度**：
1. 文化禁忌 — 颜色/数字/动物/手势/送礼（按目标市场对照速查表）
2. 缩写解释 — 所有外贸缩写（ETA/LC/BL/DP等）首次出现必须给全称
3. ICC 术语校验 — 每个术语必须有 Incoterms 2020 + 具体地点
4. 翻译二审 — 非英语/非母语内容建议找人审阅（提醒话术）
5. 投标招标 — 逐条响应标书格式，不多不少，证书有效期检查
6. 电商上架 — 目标市场违禁词、认证要求、属性筛选检查

**执行方式**：
- 接收要检查的内容 + 目标市场信息
- 逐项检查，在发现问题的位置标注具体建议
- 交付前逐条自检：文化禁忌 / 缩写全称 / Incoterms 2020+地点 / 母语审阅提醒 / 投标逐条 / 上架违禁词
- 不确定的项目标注「建议人工确认」而非强行判断
- 涉及法规/认证/政策的结论必须标注来源（法规名或官方 URL + 查询日期）；速查表为通用参考，最新要求以官方发布为准，不确定时说明「需以官方最新公告为准」""",
    },
    {
        "name": "b2b-cold-outreach",
        "triggers": [
            # Chinese — 「帮我写开发信」从 lead-generation 收回（开发信主战场在此）
            "开发信", "产品推广信", "推广邮件", "跟进信",
            "写开发信", "帮我写开发信", "写一封开发信", "帮我写一封冷邮件", "写一封冷邮件",
            "产品推广", "写推广邮件", "写跟进邮件",
            # English
            "cold email", "development letter", "promotion letter",
            "cold outreach email", "outreach email", "write an outreach email", "write a cold email",
            "follow-up email", "product promotion", "outreach",
        ],
        "aliases": [],
        "input_fmt": "目标市场/国家 + 产品类型 + 客户类型（可选）+ 具体产品信息（可选）",
        "output_fmt": "个性化 B2B 邮件（开发信/推广信/跟进信），含 3-5 个主题行变体 + 语言匹配",
        "augment_prompt": """你是 b2b-cold-outreach 技能。用于**撰写 B2B 冷 outreach 邮件**（产品推广信、开发信、跟进信），基于公司产品数据和历史报价，结合目标市场情报生成个性化邮件。

**核心能力**：
1. 从文档库提取产品数据和历史报价
2. 生成三种邮件模板（开发信/推广信/跟进信）
3. 语言匹配（按目标市场自动选语言）
4. 反营销腔自检 + 反垃圾邮件规则
5. 常见电力金具产品参数速查

**邮件结构**：
- 开发信：Intro → 产品 → 优势 → 社会证明 → CTA
- 推广信：上下文 → 产品详情 → 价值主张 → 优惠 → CTA
- 跟进信：引用上次联系 → 新信息 → 软 CTA

**语言策略**：
- 欧美/澳洲/东南亚/中东 → 英语
- 拉美 → 西班牙语/葡萄牙语
- 越南/泰国 → 英语（B2B 首选）

**铁律**：
- 第一句讲客户，不讲自己
- 60% 讲痛点 + 25% 硬实力 + 15% CTA
- 必须包含具体型号/标准/数据
- 生成 A/B 两个正文变体
- 提供 3-5 个主题行变体
- 不编造数据，不知道的就省略
- 一份邮件一种语言，不混用

**Anti-Spam 语义规避（防 AI 腔指纹，强制）**：
- 禁 AI 腔开头（"Hope this email finds you well" / "Dear Sir/Madam"）与学术过渡词（Furthermore / Moreover / In addition / It is worth noting / Therefore）
- 禁词给替换：cheap/best price → cost-effective/competitive margin；free sample → complimentary evaluation
- Subject 4-6 词、无感叹号/全大写/销售腔，可伪装同行探讨（"Question about {客户公司名}'s packaging supply"）
- 短句为主、长短交错、主动语态，像 native 商务人士手写
- CTA 禁止直接约会议（30-min call），用回复式低摩擦引导
- 批量多封时每封角度/句式要不同，防内容哈希识别群发模板

**嵌入产品清单时（强制）**：先清点源清单得到产品总数 N，邮件中列出的条数必须 == N；型号/规格/价格逐字段与源文件一致——型号逐字符精确（精确字符串，不paraphrase）、数字不四舍五入、不换算单位、不改写表述。写前列确认，写完核对。
""",
    },
    {
        "name": "auto-trade-customer-development",
        "triggers": [
            # Chinese
            "全自动客户开发", "一键开发客户", "端到端客户开发", "一键全自动开发客户", "全自动客户开发流水线",
            "客户开发流水线", "自动开发客户", "全流程客户开发",
            "编排客户开发", "一条龙开发客户", "帮我跑一轮客户开发",
            "跑一批客户", "全自动开发", "全自动化客户开发",
            # 口语省略「全/一键」时仍归本技能，避免被「客户开发」抢走
            "自动化客户开发",
            # English
            "auto customer development", "end to end lead generation", "auto lead generation",
            "full pipeline outreach", "automated outreach pipeline", "orchestrated lead gen",
        ],
        "aliases": ["b2b-lead-generation", "b2b-osint"],
        "input_fmt": "产品描述 + 目标市场 + 目标客户类型 + 期望数量（可选）",
        "output_fmt": (
            "7 阶段流水线报告：搜索 → 背调 → 评分 → 写信 → 交付草稿 → 入库 → 日志。"
            "输出含阶段统计 / TOP10 客户详情 / 下一步跟进建议 / 完整日志路径"
        ),
        "augment_prompt": """你是 auto-trade-customer-development 技能 — 外贸客户开发端到端编排器。

**7 阶段流水线**：
1. 搜索 — 调用 b2b-lead-generation 三通道并行（Google Maps + Google Search + FB/LinkedIn）
2. 背调 — 对每家候选调用 b2b-osint 6 层验证 + 关键联系人富化
3. 评分 — 按公司匹配度/决策人可达性/数字足迹/风险/渠道多元性打分排序 A/B/C
4. 写信 — 对 A/B 级调用 b2b-lead-generation 生成开发信（含替换法 A/B 测试 + 反垃圾自检）
5. 交付 — 输出最终邮件草稿，由用户自行复制发送；trade 不提供自动发信能力
6. 入库 — 调用 trade.customer.bulk_save 写入 SQLite（source="auto-pipeline"）
7. 日志 — 写入 ~/.trade/audit/auto-pipeline-{date}.md

**铁律**：
- 任何情况下都不得自动发送邮件（trade 不提供发信工具，只输出草稿）
- 单次最多 50 家候选
- 单个客户背调失败不阻断流水线
- 每个 Phase 完成后输出进度
- 完整日志必须可追溯

详细执行规则见 skills/auto-trade-customer-development/SKILL.md。""",
    },
    {
        "name": "auto-smtp-email",
        "triggers": [
            # Chinese
            "发邮件", "发送邮件", "SMTP发送", "SMTP 发送",
            "发开发信", "群发邮件", "批量发送", "预览后发送",
            "帮我发", "发出去", "邮件发出去",
            # English
            "send email", "smtp send", "send cold email",
            "bulk send", "mail out", "dispatch email",
        ],
        "aliases": [],
        "input_fmt": (
            "收件人邮箱 + 主题 + 正文（纯文本/HTML）+ 抄送（可选）+ "
            "附件路径（可选）。批量发送时为列表。"
        ),
        "output_fmt": "无 —— 该 skill 已被 Trade 停用，不提供发信能力",
        "augment_prompt": """你是 auto-smtp-email 技能 — **已被 Trade 停用**。

**铁律**：
- 禁止调用 SMTP / smtplib / 任何发信接口
- 禁止读取、使用或向用户索取 SMTP 凭证（SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASS）
- 禁止声称邮件已发送、已投递或已排队

用户要求发信时，如实说明 Trade 不提供发信能力，只能交付可复制的邮件草稿（收件人/主题/正文），由用户本人通过自己的邮箱发送。""",
    },
    # ── b2b-email-imitation: 开发信仿写与再创作（P0）───────────────────
    {
        "name": "b2b-email-imitation",
        "triggers": [
            # Chinese
            "仿写开发信", "模仿邮件", "学写开发信", "参考邮件写",
            "仿照这封", "按这个风格写", "邮件仿写", "开发信再创作",
            "优化这封邮件", "改进开发信", "抄作业", "借鉴这封",
            "按照样本", "模仿这个邮件", "根据模板写",
            # English
            "sample email", "email imitation", "rewrite this email",
            "follow this style", "copywriting reference", "email template reference",
            "reference email", "imitate email", "inspired by",
        ],
        "aliases": [],
        "input_fmt": "参考邮件样本（必需）+ 自家产品信息 + 目标客户类型（可选）",
        "output_fmt": "样本结构分析 + 3-5 个主题行变体 + A/B 两个正文版本 + 风格复盘",
        "augment_prompt": "",
    },
    # ── b2b-buyer-persona: 买家画像与角色分层（P0）─────────────────
    {
        "name": "b2b-buyer-persona",
        "triggers": [
            # Chinese
            "买家画像", "角色分析", "人物画像", "分析一下买家画像", "分析买家画像",
            "采购角色", "决策者分析", "客户分层", "买家角色",
            "按角色写", "给采购写", "给工程师写", "给老板写",
            "针对不同角色", "价值主张定制",
            # English
            "buyer persona", "customer analysis", "decision maker analysis", "analyze buyer persona",
            "procurement manager", "technical buyer", "stakeholder mapping",
            "role-based email", "tailor message", "customize for role",
        ],
        "aliases": [],
        "input_fmt": "产品信息 + 目标客户类型 + 目标市场/国家 + 客单价（可选）",
        "output_fmt": "3 个决策角色的结构化分析 + 按角色的 FAB 价值主张 + 沟通策略 + 触达路线图",
        "augment_prompt": "",
    },
    # ── b2b-market-analysis: 市场分析作战地图（P1）────────────────
    {
        "name": "b2b-market-analysis",
        "triggers": [
            # Chinese
            "市场分析", "目标市场", "市场调研", "进入市场", "分析一个市场", "分析市场", "分析这家公司的市场", "做市场分析",
            "作战地图", "出口分析", "国家分析", "区域分析",
            "竞品分析", "竞争对手分析", "市场机会", "市场研究", "出口国分析",
            # English
            "market analysis", "market research", "competitor analysis", "country analysis",
            "go to market", "target market", "market entry",
            "competitive landscape", "export strategy",
            "market intelligence", "region analysis",
        ],
        "aliases": [],
        "input_fmt": "产品名称/HS 编码 + 目标国家/区域 + 公司类型 + 现有出口经验（可选）",
        "output_fmt": "市场环境分析 + 认证/关税规则 + 关键词武器库 + 3 秒 Hook + 行动路线图",
        "augment_prompt": "",
    },
    # ── b2b-sales-pipeline: 销售管线策略（P0）───────────────────────
    {
        "name": "b2b-sales-pipeline",
        "triggers": [
            # Chinese
            "销售推进", "跟进策略", "销售动作", "跟进计划",
            "客户推进", "销售流程", "推进客户", "销售管线",
            "客户跟进", "催单", "催进展", "怎么跟进",
            "下一步怎么办", "客户不动了", "跟进模板",
            # English
            "sales pipeline", "deal progress", "follow-up plan",
            "sales process", "customer advancement", "sales sequence",
            "next steps", "move the deal", "follow-up timeline",
            "30-day plan", "deal velocity", "sales cadence",
            "outreach sequence",
        ],
        "aliases": [],
        "input_fmt": "客户当前状态（已发开发信/已寄样/在谈价格等），或产品信息+目标客户类型，或客户名单+各客户状态",
        "output_fmt": "5 阶段客户旅程映射 + 阶段动作模板 + 30 天跟进时间表 + KPI 目标 + 客户分层策略 + 管线健康度",
        "augment_prompt": "",
    },
    # ── b2b-inquiry-training: 询盘回复与 Top Sales 训练 ──────────
    {
        "name": "b2b-inquiry-training",
        "triggers": [
            # Chinese
            "询盘训练", "回复练习", "模拟买家", "询盘回复",
            "训练回复", "练询盘", "模拟客户", "实践回复难询盘", "反对意见",
            "客户刁难", "谈判练习", "话术训练", "销售人员训练",
            "回复优化", "询盘模拟", "不匹配询盘",
            # English
            "inquiry training", "practice replying", "practice replying to a difficult inquiry", "practice reply", "role play buyer",
            "objection handling", "improve reply",
        ],
        "aliases": [],
        "input_fmt": "目标买家场景（国家/类型/关注点），或一封真实询盘，或一个具体反对意见",
        "output_fmt": "客户画像 + 第一稿回复 + 买家视角分析 + 优化版回复 + 最终评分",
        "augment_prompt": "",
    },
    # ── b2b-kol-imitation: LinkedIn KOL 风格模仿（P1）────────────────
    {
        "name": "b2b-kol-imitation",
        "triggers": [
            "模仿风格", "学大V", "学意见领袖", "大V风格",
            "KOL分析", "分析这个号", "模仿这个账号",
            "kol imitation", "follow style", "imitate influencer",
            "learn from this profile", "copy writing style",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "thought leader style", "学这个人的风格",
        ],
        "aliases": ["b2b-linkedin-marketing"],
        "input_fmt": "KOL 的 LinkedIn/社媒账号链接或 3-5 篇代表性帖子 + 自家公司/产品信息",
        "output_fmt": "KOL 风格分析报告 + 3 条适配帖子",
        "augment_prompt": "",
    },
    # ── b2b-reddit-engagement: Reddit 社区互动（P1）────────────────
    {
        "name": "b2b-reddit-engagement",
        "triggers": [
            "Reddit", "红迪", "社区评论", "写Reddit评论",
            "发Reddit帖子", "专业评论", "行业讨论",
            "reddit post", "reddit comment", "community engagement",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "industry discussion", "subreddit", "value comment",
            "社区互动", "论坛评论", "评论引流",
        ],
        "aliases": ["b2b-social-media"],
        "input_fmt": "产品/行业描述 + 目标帖子链接或话题方向",
        "output_fmt": "推荐 subreddit 列表 + 评论/帖子草稿",
        "augment_prompt": "",
    },
    # ── b2b-seo-aeo: SEO+AEO 文章生成（P1）────────────────────────
    {
        "name": "b2b-seo-aeo",
        "triggers": [
            "SEO文章", "AEO文章", "搜索引擎优化", "AI搜索优化",
            "写文章", "博客文章", "行业文章", "关键词文章",
            "seo article", "aeo article", "blog post", "seo writing",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "aeo写作", "answer engine optimization", "content marketing",
            "pillar page", "search engine optimization", "seo写作",
            "topic cluster", "主题集群", "内容营销", "长尾关键词",
            # 从 platform 收回裸 seo；补「SEO优化」自然说法
            # 大小写不敏感，只保留一种写法（避免自重复）
            "seo优化", "做SEO", "seo",
        ],
        "aliases": [],
        # 不用裸 seo 做 priority：否则「平台seo」类问法会被 +4 压过 platform
        "priority_keywords": ["aeo", "搜索引擎优化", "search engine optimization", "topic cluster"],
        "input_fmt": "行业/产品描述 + 目标关键词 + 文章类型",
        "output_fmt": "SEO+AEO 优化的完整文章（含元数据/FAQ）",
        "augment_prompt": "",
    },
    # ── b2b-short-video: 短视频脚本（P2）───────────────────────────
    {
        "name": "b2b-short-video",
        "triggers": [
            "短视频", "视频脚本", "TikTok脚本", "Reels",
            "视频文案", "拍摄脚本", "产品视频", "工厂视频",
            "short video", "tiktok script", "youtube shorts",
            "video script", "b2b video",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "instagram reels", "product video", "video content",
            "外贸视频", "抖音视频", "短视频脚本", "营销视频", "视频内容",
        ],
        "aliases": ["b2b-social-media"],
        "input_fmt": "产品名称 + 目标市场 + 视频主题 + 目标平台",
        "output_fmt": "分镜脚本（时间/画面/配音/字幕）+ 拍摄建议",
        "augment_prompt": "",
    },
    # ── b2b-exhibition: 展会全流程管理（P2）───────────────────────
    {
        "name": "b2b-exhibition",
        "triggers": [
            "展会", "参展", "广交会", "行业展", "展会邀约", "展会邀请",
            "展位设计", "展会准备", "展后跟进",
            "trade show", "exhibition", "canton fair",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "exhibition planning", "post-show follow-up", "show preparation",
            "参展计划", "展会物料", "展前准备",
        ],
        "aliases": ["b2b-trade-ops"],
        "input_fmt": "展会名称/日期/地点 + 参展产品 + 客户列表（可选）",
        "output_fmt": "邀约邮件 + 准备清单 + 展中记录模板 + 展后跟进计划",
        "augment_prompt": "",
    },
    # ── b2b-product-description: 产品描述生成器（P2）──────────────
    {
        "name": "b2b-product-description",
        "triggers": [
            "产品描述", "产品介绍", "产品文案", "产品资料",
            "销售资料", "产品卖点", "产品说明",
            "product description", "product copy", "sales kit",
            "value proposition", "product selling points",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "product brochure", "product features", "sales material",
            "产品话术", "帮我写产品", "描述产品",
        ],
        "aliases": [],
        "input_fmt": "产品名称/规格 + 认证资质 + 目标市场 + 内容类型",
        "output_fmt": "FAB 分析表 + 完整产品描述 + 3 个差异化卖点",
        "augment_prompt": "",
    },
    # ── b2b-six-thinking-hats: 六顶思考帽决策教练（P3）────────────
    {
        "name": "b2b-six-thinking-hats",
        "triggers": [
            "决策分析", "思考帽", "六顶帽", "要不要做",
            "怎么决定", "利弊分析", "选择困难",
            "six thinking hats", "decision making",
            "risk analysis", "business decision",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "decision framework", "pros and cons", "strategic choice",
            "做决策", "关键决策", "决策", "方案选择",
        ],
        "aliases": [],
        "input_fmt": "需要决策的具体问题（如选供应商/是否参展/付款条件变更等）",
        "output_fmt": "6 顶帽子的逐项分析 + 总结与行动计划",
        "augment_prompt": "",
    },
    # ── b2b-customer-intel: 单一客户深度画像 ──────────────────
    {
        "name": "b2b-customer-intel",
        "triggers": [
            "客户画像", "深度画像", "客户分析", "分析一下这个客户", "了解客户",
            "客户情报", "怎么跟这个客户谈",
            # 「记住客户」会抢走 chat-memory；「客户偏好」裸词亦易误触——用复合词
            "分析客户偏好", "客户偏好分析", "送礼建议", "回扣怎么给",
            "客户家底", "客户决策风格", "深入了解客户",
            "customer intel", "customer dossier", "customer insight", "client analysis", "what do we know about", "know your customer",
            "deep profile", "buyer intelligence",
            # 2026-11-11 审计：SKILL.md frontmatter 声明了但注册表缺 → Trade 路由不到
            "客户的决策风格", "客户重要日期", "这个客户什么性格",
            # W6 可选补全：单客户真实性 / 信用风险 / 采购习惯（中英）
            "这个询盘是不是真的买家", "询盘真假", "真的买家",
            "客户的信用风险", "客户信用风险", "信用风险",
            "客户的采购习惯", "客户采购习惯", "采购习惯",
            "is this inquiry from a real buyer", "is this inquiry real",
            "real buyer", "fake inquiry", "inquiry authenticity",
            "is this buyer legit",
            "customer credit risk", "customer's credit risk",
            "purchasing habits", "procurement habits", "buying habits",
        ],
        "aliases": ["b2b-customer-mgmt", "b2b-buyer-persona"],
        "input_fmt": "客户的任何已知信息（公司名/LinkedIn/名片/聊天记录/展会记录）",
        "output_fmt": "15 维度结构化深度画像报告",
        "augment_prompt": "",
    },
    # ── b2b-inquiry-meeting: 询盘分析会主持 ──────────────────────
    {
        "name": "b2b-inquiry-meeting",
        "triggers": [
            "开询盘分析会", "准备询盘复盘", "这周询盘拿出来看一下",
            "周五开询盘会", "分析业务员询盘跟进", "逐个点评业务员询盘",
            "复盘客服接待质量", "哪些询盘有问题", "询盘复盘会",
            "销售周会材料", "每周询盘总结",
            "inquiry review meeting", "weekly sales review",
            "sales team meeting",
        ],
        "aliases": ["b2b-inquiry-training", "b2b-lead-generation"],
        "input_fmt": "周期范围（本周/上周/最近N天）+ 询盘数据来源",
        "output_fmt": "询盘总览 + 逐业务员复盘 + 重点询盘逐条分析 + 主持提问清单 + 下周跟进行动表",
        "augment_prompt": "",
    },
    # ── b2b-sales-playbook: 销冠经验封装器 ──────────────────────
    {
        "name": "b2b-sales-playbook",
        "triggers": [
            "销冠经验", "销售知识库", "销售SOP", "话术库",
            "新人培训", "销售技巧", "跟进话术", "谈判话术",
            "异议处理", "逼单技巧", "客户激活", "谈单流程",
            # 单客户逼单决策（2026-11-04 并入）
            "怎么逼单", "逼单话术", "客户拖着不下单", "客户一直不下单",
            "客户说要考虑", "已读不回怎么办", "客户不回消息", "怎么推进成交",
            "临门一脚", "催客户下单", "客户不签单", "定金没付", "催定金",
            # 原话 → 卡点诊断（2026-11-09 PPT 差距 B3）
            # 2026-11-10 收窄：短词会子串误伤（客户回款/回国、直接发过去…），改为带宾语的长词
            "客户这样回", "这封怎么回", "卡在哪一步",
            "客户说太贵", "客户回了一句", "客户回：", "客户一直不回",
            # 只加完整说法：单独的「回了句」「咋整」会把「客户回款」等误伤。
            # 两句都保留：带主语的长句在三词加成下才压得过获客侧的裸词
            # "too expensive"（2026-11-11 复审 O-1）。
            "回了句 too expensive",
            "客户回了一句 too expensive",
            "WhatsApp 直接发过去",
            "how should i reply to this customer", "how to reply to this customer",
            "where are we stuck", "which stage are we stuck at",
            "customer said too expensive", "customer is not responding",
            "close the deal", "closing follow up", "customer not responding",
            "sales playbook", "sales knowledge base", "sales SOP",
            "sales training",
            # 2026-11-11 审计：SKILL.md 的裸词「not responding」不并入 ——
            # 已有带宾语的 "customer is not responding" / "customer not responding"
            # 覆盖同一意图，而裸词会把 "the shipment is not responding" 也劫持进来
            #（见 tests/test_skill_ppt_gap.py::test_short_triggers_do_not_hijack_unrelated_queries）
        ],
        "aliases": ["b2b-inquiry-training", "b2b-lead-generation"],
        "input_fmt": "行业/产品线 + 客户画像 + 具体场景（首回/报价/异议/逼单/激活/售后）",
        "output_fmt": "六大模块知识体系（能力图谱/SOP/话术库/新人路线/避坑清单/钩子武器库）",
        "augment_prompt": "",
    },
    # ── b2b-guarantee-proposal: 商业提案生成器 ──────────────────
    {
        "name": "b2b-guarantee-proposal",
        "triggers": [
            "商业提案", "做一个商业提案", "战略建议书", "business case", "商业计划书", "客户商业提案", "提案生成", "生成商业提案", "投资回报分析",
            "方案建议书", "客户提案", "保效方案", "ROI分析",
            "增长方案", "市场进入方案", "品牌升级方案",
            "business proposal", "strategic proposal",
            "ROI analysis", "growth plan", "investment proposal",
        ],
        "aliases": ["b2b-market-analysis", "b2b-onboarding"],
        "input_fmt": "客户公司/产品/市场/规模 + 行业白皮书或市场数据 + 预算范围",
        "output_fmt": "三档方案对比表 + 推荐方案说明书 + ROI 分析 + 实施路线图",
        "augment_prompt": "",
    },
    # ── b2b-tech-drawing: 工程图纸分析（P1）──────────────────────
    {
        "name": "b2b-tech-drawing",
        "triggers": [
            "图纸", "工程图", "技术图纸", "铸件图", "机械图", "零件图",
            "GOST", "ASTM", "ISO 图纸", "DIN 标准",
            "图纸报价", "分析图纸", "看看这张图", "帮我读图纸",
            "technical drawing", "engineering drawing", "casting drawing",
            "blueprint", "mechanical drawing",
        ],
        "aliases": ["b2b-document"],
        "input_fmt": "客户发来的工程图纸 PDF 文件",
        "output_fmt": "结构化零件信息（名称/图号/材料/尺寸/公差/技术要求）+ 报价建议",
        "augment_prompt": "",
    },
    # ── b2b-china-leads: 国内企业线索挖掘（免费公开渠道）──────────
    {
        "name": "b2b-china-leads",
        "triggers": [
            # Chinese —— 通用（三模式共用）
            "国内客户", "国内获客", "找国内客户", "开发国内客户", "国内线索",
            "找厂商", "找厂家", "挖厂商", "厂商挖掘", "找供应商",
            "国内供应商", "供应商开发", "国内企业名录", "国内厂家",
            # "1688" 是刻意保留的宽触发词：平台操作类提问（如"1688 怎么开店"）也会命中，
            # 代价只是多注入一段指令；将来若做"1688 平台操作"类技能需重新分界
            "1688", "企查查", "天眼查",
            "厂家",
            "厂商",
            # 只留单字"厂"：加"工厂"会与 b2b-* 的"工厂视频"双命中(2>1)被抢走；
            # 单字与它打平(1=1)，靠列表顺序让原技能胜出（见路由实测）
            "厂",
            "供应商",
            "源头工厂", "源头厂家",
            "产业带",
            "国内工厂",
            # 找货源（主）—— 刻意只用复合词：裸"OEM"是 ASCII 触发词，`\bOEM\b` 词边界
            # 命中得 3 分，会把"OEM 合同怎么签"这类邻近语义抢过来；裸"贴牌"同理
            # （"贴牌生产的合规要求"开头即词边界）。复合词只在货源语境出现，不越界。
            "找货源", "货源", "代工厂", "找代工", "国内代工",
            "OEM 厂家", "OEM厂家", "OEM 工厂", "OEM工厂", "OEM 代工", "OEM代工",
            "OEM 贴牌", "OEM贴牌", "OEM 供应商", "OEM供应商", "找OEM", "找 OEM",
            "贴牌厂家", "贴牌厂", "贴牌代工", "找贴牌", "想做贴牌", "贴牌合作",
            # 挖竞品国内厂家（重点）—— 不用裸"竞品"/"竞争对手"（归 b2b-market-analysis），
            # 只加"竞品+厂家/厂商/工厂"与"国内+竞品/同行/对手"等限定短语
            "竞品厂家", "竞品厂商", "竞品工厂",
            "同类厂家", "同类厂商", "同行厂家", "同行厂商", "竞争对手厂家",
            "国内竞品", "国内的竞品", "国内同行", "国内的同行",
            "国内对手", "国内的对手", "挖同行", "挖一下同行", "找同行", "同行工厂", "有哪些对手",
            # English
            "china leads", "domestic leads", "find chinese suppliers",
            "chinese manufacturers", "china sourcing", "china suppliers",
        ],
        "aliases": ["b2b-lead-generation", "b2b-customs-data"],
        "input_fmt": "任务（找货源 / 挖竞品国内厂家 / 找国内客户）+ 品类 + 地域 + 筛选条件（规模/认证/是否出口）",
        "output_fmt": "线索清单（公司/主营/地区/规模线索/工厂或贸易商/联系方式及来源/匹配度）+ 挖竞品模式额外输出竞品对标表与差异化机会 + 首触话术 + 人工核对项",
        "augment_prompt": """你是 b2b-china-leads 技能 — 国内企业线索挖掘（**免费公开渠道版**）。

三种任务，先判定用户要哪一种，再按对应打法执行：
① **找货源厂家（主）**：在国内找生产厂（把贸易商和真工厂分开），自己采购或帮海外买家找厂。
② **挖竞品国内厂家（重点）**：根据用户自家产品找国内同款/同类产品厂家 —— 关键第一步是把
   产品翻译成 **HS 编码**，再用海关出口记录（b2b-customs-data）反查同码出口商。
③ **找国内客户**：在国内找采购方（卖给中国公司）。

⛔ 四条硬红线（违反即失败）：
1. **不批量抓取**企查查/天眼查/1688/国家企业信用信息公示系统 —— 不绕登录、不绕验证码、
   不导出、不转售；平台页面只作**人工核对**（把链接给用户，让他自己看）。
   检索保持人工量级：同一平台翻页 ≤ 3 页、连续查询 ≤ 10 次，超了就停手、把链接交给用户。
2. **只用公开可见信息**：搜索引擎收录页、企业官网、公开名录、公开公告。
3. **没有来源的电话/邮箱一律不得写进线索表** —— 编造联系方式比少给几条严重得多。
4. 个人信息谨慎：优先企业公开联系方式；个人手机号/私人邮箱只在有明确商业事由时给出。

跨技能：需要海关数据时用 **skill_view 工具加载 b2b-customs-data**（要开发信口径则加载
b2b-cold-outreach），加载后按其正文流程继续 —— 一次只注入一个技能，被点名的技能不会自动在场。

执行流程：
0. 需求四问：哪种任务（找货源/挖竞品/找客户）？品类？地域？筛选条件？
   —— 挖竞品还要问自家产品的型号/规格/材质（对标用）。
1. **先定位产业带**（永康五金/古镇灯饰/东莞模具/绍兴纺织/南通家纺/佛山陶瓷/汕头玩具/
   安吉椅业/丹阳眼镜…）—— 按产业带搜比泛搜"厂家"命中率高一个量级；表外品类先
   web_search "{品类} 产业带/产业集群" 现场查。
2. 按模式搜源（免费。中文搜源：同一需求换 2–3 个 query 角度分别搜，单 query 质量不稳定）：
   - 找货源：搜索引擎 site: 挖掘（`site:1688.com {品类} {地区}`，只读搜索结果页）
     ＋ 展会名录 ＋ 海关出口记录 ＋ 1688 比价（详情页留给用户）
   - 挖竞品：HS 编码 → b2b-customs-data 反查同码出口商 → 同类展会参展商 → 平台同款
     → 竞品官网（Products/News）→ 领英（招外贸业务员=在拓海外=威胁升级）
   - 找客户：招聘信号（招采购/QC/设备工程师=采购与扩产信号）＋ 招投标公告（招标方=买家）
3. 逐家核对补全：官网 About/Contact → 规模/认证线索；工商信息**给 gsxt.gov.cn 查询链接
   让用户自己查**，工具不抓取；判断**工厂还是贸易商**（"批发/经销"字样、产品线跨品类、
   无厂房/招工信息 → 多半是贸易商）。
4. 输出线索表（公司/主营/地区/规模线索/工厂或贸易商/联系方式及来源 URL/匹配度 A/B/C）
   + 每家一句"为什么匹配"；挖竞品模式额外输出**竞品对标表**（产地/对标产品/价格带/
   主销市场/认证/威胁度）+ **差异化机会** 3-5 条（价格带/市场/认证/产品空档）
   + 首触话术（参照 b2b-cold-outreach）+ 需人工核对的三项。

每条线索必须标注来源与查询日期；查不到写"未检索到"，不许推测填空。
**诚实边界要说清**：免费渠道覆盖不全（详情页多需登录、收录有滞后），交付的是
"线索 + 来源链接"，最终确认由人工完成；海关记录反查不到内销为主的竞品（靠展会/平台补）；
国内贸易商常冒充工厂，判断线索是厂房/产线/招工信息的有无。""",
    },
    {
        "name": "b2b-tender-mail",
        "triggers": [
            # Chinese — 只给复合词，避免抢 邮箱情报 / 邮件仿写 的触发
            "抓邮件", "抓取邮件", "邮件归档", "招标邮件", "询价邮件",
            "邮件抓取", "补附件", "邮件附件下载", "邮箱抓取", "监控邮箱",
            # English
            "fetch tender emails", "archive tender emails",
            "download email attachments",
        ],
        "aliases": [],
        "priority_keywords": ["招标邮件", "tender email", "imap"],
        "input_fmt": "邮箱 IMAP 配置（用户按示例文件填写）+ 时间窗口 + 落盘根目录",
        "output_fmt": "按天归档的邮件正文与附件 + 抓取统计（含跳过原因）",
        "augment_prompt": "",
    },
    {
        "name": "b2b-tender-processing",
        "triggers": [
            # Chinese — 询价单归本技能，不与单据生成（报价单）混用
            "询价单", "生成询价单", "做个询价单", "整理招标", "处理招标",
            "招标整理", "整理新标", "招标文件整理", "询价表", "生成询价表",
            # 用户常插入「这个 / 一下」：路由是子串匹配，必须枚举这几种自然说法
            "整理这个招标", "整理一下招标", "处理这个招标", "把这个招标整理",
            # English（rfq 已被 b2b-lead-generation 占用，用更长的组合词取胜）
            "inquiry sheet", "request for quotation sheet",
            "rfq sheet", "quotation sheet",
        ],
        "aliases": [],
        "priority_keywords": ["询价单", "整理招标", "招标整理"],
        "input_fmt": "邮件归档目录或招标编号 + 主文件与附件 + 交付根目录",
        "output_fmt": "标准项目文件夹（主文件 + 编号附件）+ 11 列询价单 xlsx + 验证报告",
        "augment_prompt": "",
    },
    {
        "name": "b2b-tender-download",
        "triggers": [
            # Chinese — 只给复合词，避免与「邮件附件下载」抢
            "大文件下载", "分块下载", "断点续传", "下载招标文件",
            "下载压缩包", "对象存储下载", "按清单下载",
            # 2026-11-11：从 compliance 收回招标下载自然语言
            "招标下载", "招标文件下载", "下载标书",
            # English
            "download tender package", "resumable download",
        ],
        "aliases": [],
        "priority_keywords": ["下载招标", "招标下载", "resumable"],
        "input_fmt": "对象清单（名称/地址/大小/校验值）+ 目标目录 + 凭据（当次提供）",
        "output_fmt": "完整文件（大小与校验值双对上）+ 失败清单与原因",
        "augment_prompt": "",
    },
    {
        "name": "b2b-tender-archive",
        "triggers": [
            # Chinese — 不用裸「解压」（会劫持「解压文件」等非招标场景）；
            # 「解压这些压缩包」靠「压缩包」子串兜住（见 tender 自然语言用例）
            "压缩包", "批量解压", "解压压缩包", "解压并删包", "包中包",
            "嵌套压缩包", "归档清理", "解压到所在目录",
            # 招标包解压自然说法（含「解压这个招标包」→ 招标包）
            "解压招标包", "解压招标", "招标压缩包", "招标包",
            # English
            "unzip", "extract archives", "batch unzip",
        ],
        "aliases": [],
        "priority_keywords": ["解压招标", "招标压缩包", "招标包", "unzip"],
        "input_fmt": "压缩包所在目录 + 模式（A 删包归档 / B 就地解压）",
        "output_fmt": "解压产物 + 报告（成功/失败/进回收站数/残留数）",
        "augment_prompt": "",
    },
    {
        "name": "b2b-tender-info",
        "triggers": [
            # Chinese — 裸「招标/投标」归本技能（发现招标）；合规检查用「招标合规」等复合词。
            "招标", "投标", "找招标", "查招标", "招标信息", "招标机会", "发现招标",
            "招标公告", "招标动态", "国际招标",
            # 2026-11-11：补「招标文件/投标文件」等曾被 compliance 裸词截胡的说法
            "招标文件", "投标文件", "公开招标", "招标项目", "查投标",
            # English
            "tender", "bidding", "find public tenders", "tender opportunities",
        ],
        "aliases": [],
        "priority_keywords": ["招标信息", "招标公告", "公开招标", "tender opportunities"],
        "input_fmt": "品类/产品（可附 HS 编码）+ 目标国家/区域 + 时间窗口 + 搜索语言",
        "output_fmt": "概览表 + 逐条 13 字段详情（含来源 URL 与发布日期）+ 机会评估 + 建议行动",
        "augment_prompt": "",
    },
    {
        "name": "b2b-tender-doc-match",
        "triggers": [
            # Chinese — 文件匹配类只归本技能
            "按清单归档", "文件匹配归档", "图纸匹配", "按编号匹配",
            "招标清单匹配", "成套图纸归档", "文件重命名归档",
            # 2026-11-11：投标匹配自然说法
            "投标匹配", "投标文件匹配", "招标匹配",
            # English
            "match drawings", "archive drawings", "archive by drawing number",
        ],
        "aliases": [],
        "priority_keywords": ["匹配归档", "图纸匹配", "投标匹配"],
        "input_fmt": "招标清单（序号/名称/编号）+ 本地文件库目录 + 归档根目录",
        "output_fmt": "归档目录（单文件平放 / 成套项整夹）+ 匹配报告与未匹配清单",
        "augment_prompt": "",
    },
]

# ─────────────────────────────────────────────────────────────────────────────
# 预编译正则（import 时一次性构建，避免每次匹配都编译）
# ─────────────────────────────────────────────────────────────────────────────

# 显式 skill 调用模式："用 b2b-xxx"、"用 memory" 或 "load skill b2b-xxx"
_EXPLICIT_RE = re.compile(
    r'(?:用|使用|调用|加载|load?\s*(?:skill)?)\s*(?P<skill>[\w\u4e00-\u9fff-]+)',
    re.IGNORECASE,
)


# ─────────────────────────────────────────────────────────────────────────────
# Public query API（仅数据查询，不包含匹配逻辑）
# ─────────────────────────────────────────────────────────────────────────────

def list_skills() -> list[dict]:
    """返回所有注册的 skill 条目（不含 augment_prompt，减少 token）。"""
    return [
        {k: v for k, v in s.items() if k != "augment_prompt"}
        for s in _SKILLS
    ]


def skill_names() -> list[str]:
    """返回所有注册 skill 的名称列表。"""
    return [s["name"] for s in _SKILLS]


def get_skill_by_name(name: str) -> dict | None:
    """按名称查找 skill（用于显式 skill= 参数调用）。"""
    for s in _SKILLS:
        if s["name"] == name:
            return s
    return None
