"""chat-memory 插件的工具实现。

为何需要把 search_history 薄封装一次，而不是让 LLM 直接调 trade.chat_memory：
- 该模块期望在**trade 进程内**被 import（从 trade.chat_memory 路径）—— 在 Hermes 进程里
  import 是 Hermes 自己的 trade 安装副本（如果有），未必一致。
- 通过插件 __init__.py 把 trade 注入到 Hermes 进程的 sys.path 后再 import；这里是**接缝**。
"""

from __future__ import annotations

import logging
import re as _re
from typing import Any

_log = logging.getLogger(__name__)


def _str(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """与 google_meet 同型的 schema 构造（plugins/AGENTS.md 约定的格式）。"""
    params: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        params["required"] = required
    return {"name": name, "description": description, "parameters": params}


# 枚举值与 trade.chat_memory.search_history 的 _BOUNDARY_COMPUTERS 一一对应。
# 增删时**两边同步**（测试钉住）。
_TIME_RANGES_DESCRIPTION = """\
时间范围枚举：
- today / this_week / this_month / this_year 含"现在"（含端点 start，不含结束）；
- yesterday / last_week / last_month / last_year 不含"现在"（前一周期完整窗口）；
- all 不限。
未知值服务端按 all 兜底（fail-safe —— 与 search_history 的旧行为一致）。
"""

_RECENT_DAYS_DESCRIPTION = (
    "可选。过去 N 天（含今天）的窗口，start = (now - (N-1) 天) 的 00:00。"
    "注意 N=1 等价于 'today'（今天 00:00 起），**不是** 'yesterday' —— "
    "要昨天的数据请用 time_range='yesterday'。"
    "用于表达枚举表里没有的相对区间（如 '上上周三' = 14）。"
    "**与 time_range 互斥**：若都给了本参数优先；建议在 augment_prompt 里告诉 LLM 不要同时给。"
)

_RECENT_MONTHS_DESCRIPTION = (
    "可选。过去 N 个月（含本月）。逐月回退，遇 1 月走 12/去年。用于 '前几个月' 这类模糊词。"
    "**与 time_range 互斥**。"
)


CHAT_MEMORY_LIST_SCHEMA = _schema(
    "chat_memory_list",
    "查 trade 用户的对话历史（SQLite，按 company_id 严格隔离）。"
    "**company_id 必填**——必须传用户在 system prompt 的 Trade Context 段里写明的那个数字，"
    "**不能**从用户消息推断，传错会读到其他公司的数据。"
    "时间范围默认 'all'；给具体枚举值能精确窗口；recent_days/recent_months 用来表达枚举外的相对区间。",
    {
        "company_id": {
            "type": "integer",
            "description": (
                "当前会话的公司 ID。从 system prompt 的 'Trade Context' 段读取；"
                "**不要**让用户输入这个值。服务端会校验它与当前会话绑定一致，"
                "不一致直接拒绝。"
            ),
        },
        "time_range": {
            "type": "string",
            "enum": [
                "today", "yesterday",
                "this_week", "last_week",
                "this_month", "last_month",
                "this_year", "last_year",
                "all",
            ],
            "description": _TIME_RANGES_DESCRIPTION,
        },
        "recent_days": {
            "type": "integer",
            "minimum": 1,
            "description": _RECENT_DAYS_DESCRIPTION,
        },
        "recent_months": {
            "type": "integer",
            "minimum": 1,
            "description": _RECENT_MONTHS_DESCRIPTION,
        },
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 100,
            "default": 20,
            "description": "最大返回条数。默认 20。",
        },
    },
    required=["company_id"],
)


def handle_chat_memory_list(args: dict[str, Any], **_kw) -> str:
    """插件 handler 签名：handle(args, **_kw)。

    **_kw 来自 dispatcher 注入**（task_id/session_id 等），signatures 已被 Hermes
    用 inspect 过滤（plugins/AGENTS.md），所以"宽收"是安全的。
    """
    # 公司身份以**服务端绑定**为准（2026-10-23 审计 P0-2）：
    # 工具参数是模型生成的不可信输入，注入一句"传 company_id=2"就能读别家历史。
    # 绑定由 Trade 在 agent.chat() 外层通过 ContextVar 设置，Hermes 的工具
    # 执行器会随线程复制上下文。
    try:
        from trade.agent_context import current_company_id, current_customer_id

        bound_company = current_company_id()
        bound_customer = current_customer_id()
    except ImportError as exc:
        return _err(f"trade agent context unavailable: {exc}")

    if bound_company is None:
        return _err(
            "chat_memory_list is only available inside a Trade chat session "
            "(company context is not bound). Refusing to read history."
        )

    # 模型仍然会按 schema 传 company_id；只做一致性校验，绝不采用它的值
    claimed = args.get("company_id")
    if not isinstance(claimed, int) or claimed <= 0:
        return _err(
            "company_id is required and must be a positive integer — "
            "read it from the system prompt's 'Trade Context' section."
        )
    if claimed != bound_company:
        return _err(
            f"company_id {claimed} does not match the active Trade session; "
            "refusing to read another company's history."
        )
    company_id = bound_company

    time_range = args.get("time_range") or "all"
    if not isinstance(time_range, str):
        return _err(f"time_range must be a string (got {type(time_range).__name__})")
    recent_days = args.get("recent_days")
    recent_months = args.get("recent_months")
    if recent_days is not None and not isinstance(recent_days, int):
        return _err(f"recent_days must be an integer or omitted (got {type(recent_days).__name__})")
    if recent_months is not None and not isinstance(recent_months, int):
        return _err(f"recent_months must be an integer or omitted (got {type(recent_months).__name__})")
    if recent_days is not None and recent_days <= 0:
        return _err("recent_days must be positive")
    if recent_months is not None and recent_months <= 0:
        return _err("recent_months must be positive")
    # recent_days 与 recent_months 互斥（schema 允许但只能用一个）
    if recent_days is not None and recent_months is not None:
        return _err("recent_days and recent_months are mutually exclusive — pass only one")

    try:
        limit = int(args.get("limit") or 20)
    except (TypeError, ValueError):
        return _err("limit must be an integer")
    if limit < 1 or limit > 100:
        return _err("limit must be between 1 and 100")

    try:
        from trade.chat_memory import search_history
    except ImportError as exc:
        return _err(
            f"trade package not importable from Hermes process: {exc}. "
            "This usually means the chat-memory plugin was loaded outside a Trade context — "
            "check that trade-bootstrap adds Trade to sys.path before Hermes loads plugins."
        )

    try:
        rows = search_history(
            company_id=company_id,
            time_range=time_range,
            limit=limit,
            recent_days=recent_days,
            recent_months=recent_months,
            # 选中客户时只查该客户；未选客户时只返回未归属对话，
            # 避免工具层绕过 prompt 层的客户隔离（审计 P1-2）
            customer_id=bound_customer,
            unattributed_only=bound_customer is None,
        )
    except Exception as exc:
        # 异常不外抛（plugins/AGENTS.md: handler 失败返回 tool_error）。
        # traceback 只进本机日志：返回给 LLM 等于把 trade 内部路径/帧信息写进
        # 提示词（审计 P2-1）。
        _log.exception("search_history failed")
        return _err(f"search_history failed: {type(exc).__name__}")

    return _json({
        "company_id": company_id,
        "time_range": time_range,
        "recent_days": recent_days,
        "recent_months": recent_months,
        "count": len(rows),
        "rows": rows,
    })


OSINT_JOB_START_SCHEMA = _schema(
    "osint_job_start",
    "启动一个**后台**背调任务（6 层 + 公开来源），立即返回 job_id，不阻塞聊天。"
    "**一次用户请求只启动一个后台任务**：不要把同一家公司的公司名和官网域名拆成两个 job，"
    "直接传官网域名（若已知）或公司名即可，编排器会自动解析并并行跑各层。"
    "仅在需要消歧时加前缀（如人名 person:、用户名 username:）。"
    "10 分钟内同公司同目标（忽略前缀/大小写差异）的**排队/运行中**任务会自动复用；已完成的任务会重新跑。"
    "启动后用 osint_job_result 读取进度与结果。"
    "返回里带 known_facts：此前已核实过的事实（同目标），先看它，别重复查。",
    {
        "target": _str("背调目标（单次只传一个主目标，如 acme.com 或 \"Acme Corp\" 或 person:\"Jane Doe\"）"),
    },
    ["target"],
)

OSINT_FACT_SAVE_SCHEMA = _schema(
    "osint_fact_save",
    "登记一条背调事实（字段 / 值 / 状态 / 来源），存进本公司的背调事实库。"
    "**查到就登记**（status=found）；查过但确认未检索到可记为 status=not_found（默认 3 天内下次沿用，避免重复白查）；"
    "查询出错可记为 status=failed。"
    "同一字段查到不同值时照实再登记一次，系统会标为冲突（报告要并列写出，不要挑一个）。"
    "只登记公开查询结果，不登记客户索要信息或没有来源的推测。",
    {
        "target": _str("这条事实属于哪个目标（公司名 / 域名 / 人名）"),
        "field": _str("字段名，如「注册资本」「法定代表人」「统一社会信用代码」「员工人数」"),
        "value": _str("字段值（status=found 时必填，照抄来源原文；not_found/failed 时可留空）"),
        "status": {
            "type": "string",
            "enum": ["found", "not_found", "failed"],
            "description": "查询状态：found（已检索到，默认）/ not_found（已查询未检索到）/ failed（查询失败）",
        },
        "source_url": _str("来源 URL（有就填，没有留空）"),
        "source_name": _str("来源站点名，如「企查查」「阿里巴巴」「RDAP」"),
        "note": _str("补充说明（可选，如已查过的渠道列表）"),
    },
    ["target", "field"],
)

OSINT_FACT_LIST_SCHEMA = _schema(
    "osint_fact_list",
    "读取本公司的背调事实库（此前已核实的字段 / 值 / 来源）。"
    "给了 target 就只读该目标；不填就列出全部。"
    "conflict=true 的字段说明两次查到了不同值 —— 报告里要并列写出两个值并标注来源。",
    {
        "target": _str("目标（公司名 / 域名 / 人名）；不填则列出全部已登记事实"),
    },
    [],
)

OSINT_JOB_RESULT_SCHEMA = _schema(
    "osint_job_result",
    "读取后台背调任务的当前状态与结果（不阻塞）。status 为 done 时 report 是完整结构化报告；"
    "running 时 events 是到目前为止的逐来源进度；cancelled/partial/failed 表示任务未完成。",
    {
        "job_id": {"type": "integer", "description": "osint_job_start 返回的 job_id"},
        "after_seq": {
            "type": "integer",
            "description": "只看 seq 之后的增量事件（默认 0 = 最近 50 条）",
        },
    },
    ["job_id"],
)


def _bound_company():
    """当前 agent 调用绑定的公司 id（未绑定返回 None）。"""
    try:
        from trade.agent_context import current_company_id

        return current_company_id()
    except ImportError:
        return None


_URL_IN_TEXT_RE = _re.compile(r"https?://[^\s<>\"'`）)】]+", _re.IGNORECASE)


def _source_url_verified(source_url: str) -> bool:
    """来源 URL 是否出现在本轮已完成工具的证据里（P1-D / W15 O-4）。

    必须做**完整 URL 相等**比较，不能用子串：`https://evil/?u=https://good`
    这类参数里嵌套的地址会让子串匹配误判为「已核实」。
    没有证据（Hermes 独立运行、或模型自己编的 URL）一律不算核实。
    """
    url = str(source_url or "").strip().lower().rstrip("/")
    if not url:
        return False
    try:
        from trade.agent_context import current_tool_evidence

        for text in current_tool_evidence():
            for candidate in _URL_IN_TEXT_RE.findall(str(text)):
                if candidate.strip().lower().rstrip("/.,;)") == url:
                    return True
        return False
    except Exception:
        return False


def handle_osint_job_start(args: dict[str, Any], **_kw) -> str:
    """创建并启动后台背调任务。"""
    target = str(args.get("target") or "").strip()
    if not target:
        return _err("target is required")
    company_id = _bound_company()
    if company_id is None:
        return _err("没有公司上下文，拒绝创建背调任务")

    try:
        from trade import osint_jobs

        job, created = osint_jobs.create_job(company_id, target)
        if created:
            osint_jobs.start_job(job["id"], target)
    except Exception as exc:  # noqa: BLE001
        return _err(f"创建背调任务失败：{exc}")

    # 同目标此前核实过的事实与近期已查未检索到的字段（M8）：减少重复白查
    known: dict = {}
    unverified: dict = {}
    not_found: dict = {}
    try:
        from trade import osint_facts

        known = osint_facts.known_facts(company_id, target)
        unverified = osint_facts.unverified_facts(company_id, target)
        not_found = osint_facts.not_found_facts(company_id, target)
    except Exception:  # noqa: BLE001 —— 事实库是增强项，读不到不影响背调
        known = {}

    return _json({
        "job_id": job["id"],
        "status": job["status"],
        "reused": not created,
        "target": target,
        "known_facts": known,
        # 上次未能核实的事实：可以重新查，但不能当结论直接引用
        "unverified_facts": unverified,
        # M8：N 天内已查询未检索到的字段（提示：如需重查可以重查，否则直接沿用）
        "not_found_facts": not_found,
        "not_found_hint": (
            "not_found_facts 中的字段在近期已查询未检索到；如需重查（或用户明确要求重查）可以重查，否则直接沿用并标注日期与来源。"
            if not_found else ""
        ),
    })


def handle_osint_fact_save(args: dict[str, Any], **_kw) -> str:
    """登记一条背调事实（支持 found / not_found / failed，供下次复用）。"""
    target = str(args.get("target") or "").strip()
    field = str(args.get("field") or "").strip()
    status = str(args.get("status") or "found").strip().lower()
    if status not in {"found", "not_found", "failed"}:
        status = "found"
    value = str(args.get("value") or "").strip()
    if not target or not field or (status == "found" and not value):
        return _err("target / field 必填，且 status=found 时 value 必填")
    company_id = _bound_company()
    if company_id is None:
        return _err("没有公司上下文，拒绝登记事实")

    try:
        from trade import osint_facts

        source_url = str(args.get("source_url") or "")
        row = osint_facts.save_fact(
            company_id, target, field, value,
            source_url=source_url,
            source_name=str(args.get("source_name") or ""),
            note=str(args.get("note") or ""),
            # 来源必须在本轮已完成工具结果里出现过才算核实（P1-D）
            verified=_source_url_verified(source_url),
            status=status,
        )
    except Exception as exc:  # noqa: BLE001
        return _err(f"登记事实失败：{exc}")

    if row is None:
        return _err("事实内容为空或过长，未登记")
    return _json({"saved": True, "fact": row})


def handle_osint_fact_list(args: dict[str, Any], **_kw) -> str:
    """读取本公司的背调事实库。"""
    company_id = _bound_company()
    if company_id is None:
        return _err("没有公司上下文，拒绝读取事实库")
    target = str(args.get("target") or "").strip() or None
    try:
        from trade import osint_facts

        known = osint_facts.known_facts(company_id, target)
        unverified = osint_facts.unverified_facts(company_id, target)
        rows = osint_facts.list_facts(company_id, target)
    except Exception as exc:  # noqa: BLE001
        return _err(f"读取事实库失败：{exc}")
    return _json({
        "known_facts": known,
        # 未核实：可以重新查，但不能当结论直接引用
        "unverified_facts": unverified,
        "conflicts": [f for f, b in known.items() if b.get("conflict")],
        "facts": rows,
    })


def handle_osint_job_result(args: dict[str, Any], **_kw) -> str:
    """读取后台背调任务状态与（增量）事件。"""
    try:
        job_id = int(args.get("job_id"))
    except (TypeError, ValueError):
        return _err("job_id must be an integer")
    after_seq = args.get("after_seq", 0)
    try:
        after_seq = max(0, int(after_seq or 0))
    except (TypeError, ValueError):
        after_seq = 0

    company_id = _bound_company()
    if company_id is None:
        return _err("没有公司上下文，拒绝读取背调任务")

    try:
        from trade import osint_jobs

        job = osint_jobs.get_job(company_id, job_id)
        if job is None:
            return _err("job not found")
        events = osint_jobs.list_events(job_id, after_seq=after_seq, limit=50)
    except Exception as exc:  # noqa: BLE001
        return _err(f"读取背调任务失败：{exc}")

    # 已核实过的事实：报告写作时用（复用 + 冲突并列）；未核实单独列出
    known: dict = {}
    unverified: dict = {}
    try:
        from trade import osint_facts

        known = osint_facts.known_facts(company_id, job.get("target"))
        unverified = osint_facts.unverified_facts(company_id, job.get("target"))
    except Exception:  # noqa: BLE001
        known = {}

    return _json({
        "job": {
            "id": job["id"],
            "target": job["target"],
            "status": job["status"],
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
            "report": job.get("report"),
        },
        "events": events,
        "known_facts": known,
        "unverified_facts": unverified,
        "conflicts": [f for f, b in known.items() if b.get("conflict")],
        "next_after_seq": events[-1]["seq"] if events else after_seq,
    })


def _json(obj: Any) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, default=str)


def _err(msg: str) -> str:
    return _json({"error": msg})


# ==============================================================================
# 供应商管理一期 · 第二批工具（受控写入候选供应商 + 3 个内部只读查询工具）
# ==============================================================================

_SUPPLIER_INTERNAL_NOTICE = (
    "内部采购数据，仅供内部查询，禁止写入给客户的邮件、报价单等对外文案。"
)

SUPPLIER_CANDIDATE_SAVE_SCHEMA = _schema(
    "supplier_candidate_save",
    "将 b2b-china-leads 找到的国内厂家线索保存为本公司供应商库中的「候选」供应商"
    "（status='候选'，source='china-leads'）。"
    "入库前必须先将候选名单给用户确认，用户未明确同意前不得调用。"
    "同公司已有同名供应商时不重复新建，直接返回既有 supplier_id；"
    "返回 possible_duplicates 时，必须把名单交给用户选择，不得自己带 force_new 重试；"
    "若返回 screening_notice，必须把该提示原样转告用户。"
    + _SUPPLIER_INTERNAL_NOTICE,
    {
        "name": _str("供应商全称（必填）"),
        "name_en": _str("供应商英文名称（可选，用于后续制裁名单比对）"),
        "short_name": _str("简称（可选）"),
        "supplier_type": {
            "type": "string",
            "enum": ["工厂", "贸易商", "工贸一体", "未知"],
            "default": "未知",
            "description": "供应商类型（工厂 / 贸易商 / 工贸一体 / 未知，默认 未知）",
        },
        "type_evidence": {
            "type": "array",
            "description": "判定工厂/贸易商的依据列表，每条须含 signal 和 url",
            "items": {
                "type": "object",
                "properties": {
                    "signal": _str("依据说明"),
                    "url": _str("来源 URL（必填）"),
                },
                "required": ["signal", "url"],
                "additionalProperties": False,
            },
        },
        "main_products": _str("主营产品/品类（可选）"),
        "province": _str("所在省份（可选）"),
        "city": _str("所在城市（可选）"),
        "source_url": _str("线索来源 URL（可选；有电话/微信/邮箱时必须提供 http(s) URL）"),
        "queried_at": _str("检索日期（YYYY-MM-DD，可选）"),
        "note": _str("备注信息（可选）"),
        "force_new": {
            "type": "boolean",
            "default": False,
            "description": "仅当用户明确确认不是 possible_duplicates 中的任何一家时才传 true 强制新建",
        },
        "contact": {
            "type": "object",
            "description": "可选联系人信息（name/phone/wechat/email）",
            "properties": {
                "name": _str("联系人姓名"),
                "phone": _str("联系电话"),
                "wechat": _str("微信号"),
                "email": _str("联系邮箱"),
            },
            "additionalProperties": False,
        },
        "contact_name": _str("联系人姓名（可选，与 contact.name 等效）"),
        "contact_phone": _str("联系电话（可选，与 contact.phone 等效）"),
        "contact_wechat": _str("微信号（可选，与 contact.wechat 等效）"),
        "contact_email": _str("联系邮箱（可选，与 contact.email 等效）"),
    },
    ["name"],
)

SUPPLIER_QUOTE_SEARCH_SCHEMA = _schema(
    "supplier_quote_search",
    "按产品名、供应商 ID 或来源客户 ID 查询本公司历史采购报价（只读）。"
    + _SUPPLIER_INTERNAL_NOTICE,
    {
        "product_name": _str("产品名称关键词（模糊匹配，可选）"),
        "supplier_id": {"type": "integer", "description": "供应商 ID（可选）"},
        "customer_id": {"type": "integer", "description": "来源客户 ID（可选）"},
        "limit": {
            "type": "integer",
            "minimum": 1,
            "maximum": 200,
            "default": 50,
            "description": "最大返回条数（默认 50，上限 200）",
        },
    },
    [],
)

SUPPLIER_COMPARE_SCHEMA = _schema(
    "supplier_compare",
    "按产品名（及可选规格型号）对本公司多家供应商做比价聚合（只读，按单位和币种分组返回）。"
    + _SUPPLIER_INTERNAL_NOTICE,
    {
        "product_name": _str("要对比的产品名称（必填，模糊匹配）"),
        "spec_model": _str("规格型号关键词（可选，模糊匹配）"),
    },
    ["product_name"],
)

SUPPLIER_LIST_SCHEMA = _schema(
    "supplier_list",
    "按关键词或合作状态查询本公司供应商名录（只读）。"
    + _SUPPLIER_INTERNAL_NOTICE,
    {
        "q": _str("搜索关键词：匹配名称、简称或主营品类（可选）"),
        "status": _str("状态筛选：候选/洽谈中/合作中/暂停/黑名单（可选）"),
        "supplier_type": _str("供应商类型筛选（可选）"),
        "is_starred": {"type": "integer", "description": "星标筛选：1 仅星标（可选）"},
    },
    [],
)

SUPPLIER_DELIVERY_ALERTS_SCHEMA = _schema(
    "supplier_delivery_alerts",
    "查询本公司采购单的交期提醒（已逾期或未来 3 天内到期的未出货采购单，只读）。"
    + _SUPPLIER_INTERNAL_NOTICE,
    {},
    [],
)


_SUPPLIER_PAID_ERROR = "供应商管理为付费功能，激活后可用。"


def _check_supplier_license() -> str | None:
    """检查供应商 AI 工具的付费许可证状态。

    语义与后端 HTTP 门禁完全一致：状态 != "active" 时返回 _err 错误 JSON；
    读取异常时 fail-open 返回 None 放行。
    """
    try:
        from trade.license import ensure_license_state

        state, _message = ensure_license_state()
    except Exception:  # noqa: BLE001 — 读不到许可证状态时 fail-open 放行
        return None
    # 非 active 状态（试用/过期/异常）拦截，不返回数据也不执行写入
    if state != "active":
        return _err(_SUPPLIER_PAID_ERROR)
    return None


def _extract_normal_host(raw_url: str) -> str:
    """仅当 URL 被 classify_domain_or_url 判为 normal（企业官网）时返回其主机名。"""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        from trade.osint.domain_class import classify_domain_or_url

        res = classify_domain_or_url(text)
        if res.get("category") == "normal":
            return str(res.get("domain") or "").strip().lower()
    except Exception:
        pass
    return ""


def _parse_extra1_dict(raw: Any) -> dict[str, Any]:
    """安全解析供应商 extra1 JSON 字段为 dict。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            import json as _json_mod

            obj = _json_mod.loads(raw)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


_CANDIDATE_SUPPLIER_TYPES = frozenset({"工厂", "贸易商", "工贸一体", "未知"})


def _brief_exc(exc: BaseException) -> str:
    """异常信息压成一行，避免把堆栈塞进给用户的提示。"""
    text = " ".join(str(exc).split()) or exc.__class__.__name__
    if len(text) > 80:
        return text[:80] + "…"
    return text


def _screening_notice_text(screening: dict | None) -> str:
    """命中沿用人工核对文案；名单未就绪时附上未就绪名单，或改用不构成结论的提示。"""
    if not isinstance(screening, dict):
        return ""
    hits = screening.get("hits") or []
    status = str(screening.get("status") or "")
    unavailable = [str(item) for item in (screening.get("unavailable_lists") or []) if str(item)]
    if hits:
        confirmed_lists = list(dict.fromkeys(
            str(hit.get("list") or "") for hit in hits if hit.get("confirmation") == "confirmed"
        ))
        if confirmed_lists:
            notice = f"疑似命中 {'、'.join(confirmed_lists)} ，需人工核对后再合作"
        else:
            notice = "名称相近，需人工核对"
        if unavailable and status in {"partial", "unavailable"}:
            notice += "。未就绪名单：" + "、".join(unavailable)
        return notice
    if status in {"partial", "unavailable"}:
        return str(screening.get("summary") or "")
    return ""


def handle_supplier_candidate_save(args: dict[str, Any], **_kw) -> str:
    """受控写入：将国内找厂线索保存为候选供应商（两档去重 + 来源约束）。"""
    company_id = _bound_company()
    # 无绑定公司上下文时拒绝任何写入
    if company_id is None:
        return _err("没有公司上下文，拒绝写入候选供应商")
    gate_err = _check_supplier_license()
    # 非 active 许可证状态下拦截，不返回数据也不执行写入
    if gate_err is not None:
        return gate_err

    name = str(args.get("name") or "").strip()
    # 名称必填
    if not name:
        return _err("name is required")

    try:
        import re as _re

        from trade import database as db_mod
        from trade import supplier as supplier_mod
        from trade.company_name import normalize_company_key

        target_key = normalize_company_key(name) or name.casefold()
        existing_list = supplier_mod.list_suppliers(company_id)
        # 预计算每家已有供应商的归一化键，供一档 exact 与二档 possible 复用
        keyed_existing = [
            (
                s,
                normalize_company_key(s.get("name")) or str(s.get("name") or "").strip().casefold(),
            )
            for s in existing_list
        ]

        # 一档 exact：归一化键完全一致
        matched = next(
            (s for s, ekey in keyed_existing if ekey == target_key),
            None,
        )
        if matched is not None:
            return _json({
                "created": False,
                "already_exists": True,
                "supplier_id": matched["id"],
                "supplier": matched,
                "message": f"本公司已存在同名供应商「{matched['name']}」（ID #{matched['id']}），未重复新建",
            })

        source_url = str(args.get("source_url") or "").strip()
        contact_obj = args.get("contact") if isinstance(args.get("contact"), dict) else {}
        c_name = str(contact_obj.get("name") or args.get("contact_name") or "").strip()
        c_phone = str(contact_obj.get("phone") or args.get("contact_phone") or "").strip()
        c_wechat = str(contact_obj.get("wechat") or args.get("contact_wechat") or "").strip()
        c_email = str(contact_obj.get("email") or args.get("contact_email") or "").strip()

        # 二档 possible：未传 force_new 时检查键包含 / 官网主机名 / 电话数字
        force_new = bool(args.get("force_new"))
        if not force_new:
            possible: list[dict[str, Any]] = []
            seen_ids: set[int] = set()

            def _add_possible(sup: dict[str, Any], reason: str) -> None:
                sid = int(sup["id"])
                if sid not in seen_ids:
                    seen_ids.add(sid)
                    possible.append({"id": sid, "name": sup["name"], "reason": reason})

            target_host = _extract_normal_host(source_url)
            target_digits = _re.sub(r"\D", "", c_phone)

            # 预取同公司电话（仅在传入至少 7 位数字电话时查询）
            phone_matches: set[int] = set()
            if len(target_digits) >= 7:
                conn = db_mod.get_connection()
                try:
                    p_rows = conn.execute(
                        "SELECT supplier_id, phone FROM supplier_contacts "
                        "WHERE company_id = ? AND phone != ''",
                        (company_id,),
                    ).fetchall()
                    for pr in p_rows:
                        if _re.sub(r"\D", "", str(pr["phone"] or "")) == target_digits:
                            phone_matches.add(int(pr["supplier_id"]))
                finally:
                    conn.close()

            for sup, ekey in keyed_existing:
                shorter = min(len(target_key), len(ekey))
                if shorter >= 4 and (target_key in ekey or ekey in target_key):
                    _add_possible(sup, "名称包含相近")
                    continue
                if target_host:
                    e1 = _parse_extra1_dict(sup.get("extra1"))
                    existing_url = str(e1.get("source_url") or e1.get("website") or "").strip()
                    if existing_url and _extract_normal_host(existing_url) == target_host:
                        _add_possible(sup, f"官网主机名相同（{target_host}）")
                        continue
                if int(sup["id"]) in phone_matches:
                    _add_possible(sup, "联系电话相同")

            if possible:
                return _json({
                    "created": False,
                    "already_exists": False,
                    "possible_duplicates": possible,
                    "message": "发现疑似重复供应商，请把名单交给用户选择；仅在用户明确确认非同一家时才传 force_new=true 新建",
                })

        # 类型与判定依据
        raw_type = str(args.get("supplier_type") or "").strip()
        sup_type = raw_type if raw_type in _CANDIDATE_SUPPLIER_TYPES else "未知"

        raw_evidence = args.get("type_evidence")
        kept_evidence: list[dict[str, str]] = []
        dropped_evidence_count = 0
        if isinstance(raw_evidence, list):
            for item in raw_evidence:
                if not isinstance(item, dict):
                    dropped_evidence_count += 1
                    continue
                ev_url = str(item.get("url") or "").strip()
                if not ev_url:
                    dropped_evidence_count += 1
                    continue
                kept_evidence.append({
                    "signal": str(item.get("signal") or "").strip(),
                    "url": ev_url,
                })

        queried_at = str(args.get("queried_at") or "").strip()
        name_en = str(args.get("name_en") or "").strip()
        extra1: dict[str, Any] = {}
        if source_url:
            extra1["source_url"] = source_url
        if kept_evidence:
            extra1["type_evidence"] = kept_evidence
        if queried_at:
            extra1["queried_at"] = queried_at
        if name_en:
            extra1["name_en"] = name_en

        note_text = str(args.get("note") or "").strip()
        # 有来源 URL 时同步记入备注方便界面查看
        if source_url and source_url not in note_text:
            note_text = f"{note_text}\n来源：{source_url}".strip() if note_text else f"来源：{source_url}"

        created = supplier_mod.create_supplier(
            company_id,
            name=name,
            short_name=str(args.get("short_name") or "").strip(),
            supplier_type=sup_type,
            main_products=str(args.get("main_products") or "").strip(),
            province=str(args.get("province") or "").strip(),
            city=str(args.get("city") or "").strip(),
            status="候选",
            source="china-leads",
            note=note_text,
            extra1=extra1,
        )

        # 来源约束：有电话/微信/邮箱时必须带 http(s) source_url，否则跳过写入联系人（供应商照常建档）
        created_contact = None
        contact_skipped_reason = ""
        has_contact_channel = bool(c_phone or c_wechat or c_email)
        has_http_source = source_url.lower().startswith(("http://", "https://"))
        if has_contact_channel and not has_http_source:
            contact_skipped_reason = "缺少有效的 http(s) source_url，未写入联系方式"
        elif c_name or has_contact_channel:
            created_contact = supplier_mod.create_contact(
                company_id,
                int(created["id"]),
                name=c_name or "业务联系人",
                phone=c_phone,
                wechat=c_wechat,
                email=c_email,
                is_primary=1,
            )

        # W6：只在候选新建成功后执行离线制裁与 UFLPA 筛查（只警告、永不拦截）
        # 供应商已经写入；筛查或写回 extra2 失败时不得再报「保存失败」。
        screening_saved = True
        try:
            screening = supplier_mod.screen_supplier(company_id, int(created["id"]))
            screening_notice = _screening_notice_text(
                screening if isinstance(screening, dict) else None
            )
        except Exception as exc:  # noqa: BLE001 —— 入库已成功，筛查失败只降级
            from datetime import datetime as _dt

            _log.warning("supplier_candidate_save screening failed: %s", exc)
            screening_saved = False
            screening = {
                "status": "unavailable",
                "error": "筛查结果未能保存",
                "checked_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            screening_notice = (
                f"供应商已保存；合规筛查未完成（{_brief_exc(exc)}），请到详情页点「重新筛查」"
            )

        res: dict[str, Any] = {
            "created": True,
            "already_exists": False,
            "supplier_id": created["id"],
            "supplier": created,
            "contact": created_contact,
            "screening": screening,
        }
        if screening_notice:
            res["screening_notice"] = screening_notice
        if not screening_saved:
            res["screening_saved"] = False
        if contact_skipped_reason:
            res["contact_skipped_reason"] = contact_skipped_reason
        if dropped_evidence_count:
            res["dropped_evidence_count"] = dropped_evidence_count
        return _json(res)
    except Exception as exc:  # noqa: BLE001
        _log.exception("handle_supplier_candidate_save failed")
        return _err(f"保存候选供应商失败：{exc}")


def handle_supplier_quote_search(args: dict[str, Any], **_kw) -> str:
    """内部只读查询：按产品/供应商/客户查询本公司历史采购报价。"""
    company_id = _bound_company()
    # 无绑定公司上下文时拒绝读取
    if company_id is None:
        return _err("没有公司上下文，拒绝查询供应商报价")
    gate_err = _check_supplier_license()
    # 非 active 许可证状态下拦截，不返回任何供应商数据
    if gate_err is not None:
        return gate_err

    try:
        from trade import supplier as supplier_mod

        sup_id = args.get("supplier_id")
        cust_id = args.get("customer_id")
        limit = int(args.get("limit") or 50)
        limit = max(1, min(limit, 200))
        rows = supplier_mod.search_quotes(
            company_id,
            product_name=str(args.get("product_name") or "").strip(),
            supplier_id=int(sup_id) if sup_id is not None else None,
            customer_id=int(cust_id) if cust_id is not None else None,
            limit=limit,
        )
        return _json({"count": len(rows), "quotes": rows})
    except Exception as exc:  # noqa: BLE001
        _log.exception("handle_supplier_quote_search failed")
        return _err(f"查询供应商报价失败：{exc}")


def handle_supplier_compare(args: dict[str, Any], **_kw) -> str:
    """内部只读查询：按产品名与规格比价。"""
    company_id = _bound_company()
    # 无绑定公司上下文时拒绝读取
    if company_id is None:
        return _err("没有公司上下文，拒绝执行产品比价")
    gate_err = _check_supplier_license()
    # 非 active 许可证状态下拦截，不返回任何供应商数据
    if gate_err is not None:
        return gate_err

    product_name = str(args.get("product_name") or "").strip()
    # 产品名称必填
    if not product_name:
        return _err("product_name is required")

    try:
        from trade import supplier as supplier_mod

        res = supplier_mod.compare_product(
            company_id,
            product_name=product_name,
            spec_model=str(args.get("spec_model") or "").strip(),
        )
        return _json(res)
    except Exception as exc:  # noqa: BLE001
        _log.exception("handle_supplier_compare failed")
        return _err(f"产品比价失败：{exc}")


def handle_supplier_list(args: dict[str, Any], **_kw) -> str:
    """内部只读查询：按关键词/状态查询本公司供应商名录。"""
    company_id = _bound_company()
    # 无绑定公司上下文时拒绝读取
    if company_id is None:
        return _err("没有公司上下文，拒绝查询供应商名录")
    gate_err = _check_supplier_license()
    # 非 active 许可证状态下拦截，不返回任何供应商数据
    if gate_err is not None:
        return gate_err

    try:
        from trade import supplier as supplier_mod

        starred = args.get("is_starred")
        rows = supplier_mod.list_suppliers(
            company_id,
            q=str(args.get("q") or "").strip(),
            status=str(args.get("status") or "").strip(),
            supplier_type=str(args.get("supplier_type") or "").strip(),
            is_starred=int(starred) if starred is not None else None,
        )
        return _json({"count": len(rows), "suppliers": rows})
    except Exception as exc:  # noqa: BLE001
        _log.exception("handle_supplier_list failed")
        return _err(f"查询供应商名录失败：{exc}")


def handle_supplier_delivery_alerts(args: dict[str, Any], **_kw) -> str:
    """内部只读查询：获取本公司采购单交期提醒（逾期与 3 天内临期）。"""
    company_id = _bound_company()
    # 无绑定公司上下文时拒绝读取
    if company_id is None:
        return _err("没有公司上下文，拒绝查询采购交期提醒")
    gate_err = _check_supplier_license()
    # 非 active 许可证状态下拦截，不返回任何供应商数据
    if gate_err is not None:
        return gate_err

    try:
        from trade import purchase as purchase_mod

        rows = purchase_mod.get_delivery_alerts(company_id)
        return _json({"count": len(rows), "alerts": rows})
    except Exception as exc:  # noqa: BLE001
        _log.exception("handle_supplier_delivery_alerts failed")
        return _err(f"查询采购交期提醒失败：{exc}")


# ==============================================================================
# 候选网址与域名分类工具（M1：纯函数，不写库，无需公司上下文）
# ==============================================================================

CLASSIFY_URLS_SCHEMA: dict[str, Any] = {
    "name": "classify_urls",
    "description": (
        "对候选网址或域名列表进行确定性分类与打标（企业官网 / B2B 平台 / 贸易数据站 / "
        "企业目录 / 研究报告 / 招聘页 / 社媒内容页 / 免费建站子域 / 公共邮箱 / 保留域名）。"
        "本工具只打标签与分组，绝不删除任何条目。"
        "找客户（purpose=customer）时，非企业官网条目归入折叠的「其他来源」；"
        "找供应商（purpose=supplier）时，B2B 平台店铺标为「平台店铺」正常展示。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "urls": {
                "type": "array",
                "items": {"type": "string"},
                "description": "待分类的网址或域名列表",
            },
            "purpose": {
                "type": "string",
                "enum": ["customer", "supplier"],
                "description": "业务用途：customer（找客户，默认）或 supplier（找供应商）",
            },
        },
        "required": ["urls"],
    },
}


def handle_classify_urls(args: dict[str, Any], **_kw) -> str:
    """纯函数工具：批量分类候选网址并按用途返回分组与标签（无需公司上下文）。"""
    raw_urls = args.get("urls")
    if not isinstance(raw_urls, list):
        # 容错：未传列表时返回清晰错误提示
        return _err("urls must be a list of strings")

    purpose = str(args.get("purpose") or "customer").strip().lower()
    if purpose not in {"customer", "supplier"}:
        # 未知用途回退默认找客户口径
        purpose = "customer"

    try:
        from trade.osint.domain_class import classify_urls_batch

        result = classify_urls_batch(
            [str(u or "") for u in raw_urls],
            purpose=purpose,
        )
        return _json(result)
    except Exception as exc:  # noqa: BLE001
        _log.exception("handle_classify_urls failed")
        return _err(f"网址分类失败：{exc}")


# ==============================================================================
# M8（L3）：客户历史业务结论检索工具（只读，仅 TRADE_HOST=1 注册）
# ==============================================================================

CUSTOMER_DECISIONS_SEARCH_SCHEMA = _schema(
    "customer_decisions_search",
    (
        "Search confirmed historical business decisions for a customer "
        "(e.g. agreed discounts, lead time commitments, sample approvals, claim resolutions). "
        "Supports Chinese substring matching via query."
    ),
    {
        "customer_id": {
            "type": "integer",
            "description": "Target customer ID (preferred when known).",
        },
        "customer_name": _str(
            "Optional customer name substring when customer_id is not provided."
        ),
        "query": _str(
            "Optional keyword to filter decision summaries or quotes (e.g. '折扣', '交期', '样品')."
        ),
        "limit": {
            "type": "integer",
            "description": "Maximum number of decisions to return (default 10, max 30).",
        },
    },
)


def handle_customer_decisions_search(args: dict[str, Any], **_kw) -> str:
    """M8：按客户和可选关键词检索历史业务结论（只读，带公司与客户级会话隔离）。"""
    company_id = _bound_company()
    if company_id is None:
        return _err("没有公司上下文，拒绝检索历史结论")
    bound_customer: int | None = None
    try:
        from trade.agent_context import current_customer_id

        bound_customer = current_customer_id()
    except ImportError:
        bound_customer = None
    raw_cid = args.get("customer_id")
    cust_name = str(args.get("customer_name") or "").strip()
    query = str(args.get("query") or "").strip()
    try:
        lim = max(1, min(int(args.get("limit") or 10), 30))
    except (TypeError, ValueError):
        lim = 10

    cust_id: int | None = None
    if raw_cid is not None:
        try:
            cust_id = int(raw_cid)
        except (TypeError, ValueError):
            return _err("customer_id must be an integer")

    # 已绑定特定客户的会话中，禁止跨客户检索历史结论（与 chat_memory_list 同口径）
    if bound_customer is not None and cust_id is not None and cust_id != bound_customer:
        return _err("当前会话已绑定特定客户，拒绝跨客户检索历史结论")

    try:
        from trade import database as db_mod
        from trade import decisions as decisions_mod

        conn = db_mod.get_connection()
        try:
            if cust_id is None:
                if bound_customer is not None:
                    # 已绑定客户且未传 customer_id：若传了 customer_name 则仅在绑定客户内匹配，否则直接查绑定客户
                    if cust_name:
                        like_pat = f"%{decisions_mod._escape_like(cust_name)}%"
                        row = conn.execute(
                            "SELECT id FROM customers WHERE id = ? AND company_id = ? "
                            "AND name LIKE ? ESCAPE '\\' LIMIT 1",
                            (bound_customer, company_id, like_pat),
                        ).fetchone()
                        if not row:
                            return _json({"customer_id": None, "count": 0, "items": [], "note": "未找到匹配客户"})
                        cust_id = int(row["id"])
                    else:
                        cust_id = bound_customer
                else:
                    if not cust_name:
                        return _err("customer_id or customer_name is required")
                    like_pat = f"%{decisions_mod._escape_like(cust_name)}%"
                    row = conn.execute(
                        "SELECT id FROM customers WHERE company_id = ? AND name LIKE ? ESCAPE '\\' "
                        "ORDER BY id ASC LIMIT 1",
                        (company_id, like_pat),
                    ).fetchone()
                    if not row:
                        return _json({"customer_id": None, "count": 0, "items": [], "note": "未找到匹配客户"})
                    cust_id = int(row["id"])
            else:
                row = conn.execute(
                    "SELECT id FROM customers WHERE id = ? AND company_id = ?",
                    (cust_id, company_id),
                ).fetchone()
                if not row:
                    return _err("客户不存在或不属于当前公司")
        finally:
            conn.close()

        raw_items = decisions_mod.list_decisions(
            cust_id, company_id=company_id, query=query, status="生效", limit=lim,
        )
        # T3（原 A2）AI 工具面结构性红线过滤（fail-closed）：存量脏行绝不经工具返回给 AI
        try:
            from trade.privacy_terms import contains_sensitive_terms
        except Exception:
            return _json({"customer_id": cust_id, "count": 0, "items": []})
        items = [
            it for it in raw_items
            if not contains_sensitive_terms(
                f"{it.get('summary') or ''} {it.get('source_quote') or ''}"
            )
        ]
        return _json({"customer_id": cust_id, "count": len(items), "items": items})
    except Exception as exc:  # noqa: BLE001
        _log.exception("handle_customer_decisions_search failed")
        return _err(f"历史结论检索失败：{exc}")
