"""
Trade AI Assistant — AI 聊天 API 路由。

端点：
  POST /chat         — 同步聊天（线程池 + 600s 超时）
  POST /chat/stream  — SSE 流式聊天（asyncio.Queue + 心跳 + 断连取消）
"""

from __future__ import annotations

import asyncio
import json as _json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse

from trade import chat_memory, doc_cache
from trade import library as library_module
from trade import usage as usage_module
from trade.agent_context import bind_company, bind_tool_evidence, extract_user_paths
from trade.api.deps import require_company
from trade.api.models import ChatRequest
from trade.chat_blocks import parse_trade_json_blocks
from trade.database import get_connection
from trade.doc_extract import resolve_extraction_model, warm_cache
from trade.doc_scope import (
    SCOPE_LOCATE,
    SCOPE_SUMMARY,
    detect_request_scope,
    scope_allows_cache,
)
from trade.document_task import (
    DocumentTask,
    format_incomplete_report,
    should_enforce_document_gate,
)
from trade.helpers import build_query, configured_run_budget_seconds, create_agent
from trade.hermes_chat_memory_plugin import soft_budget as soft_budget_mod
from trade.hermes_chat_memory_plugin.doc_skip import register as register_doc_skip
from trade.hermes_chat_memory_plugin.doc_skip import release as release_doc_skip
from trade.hermes_compat import release_read_coverage, snapshot_read_coverage
from trade.partial_report import (
    CompletedToolTracker,
    build_partial_report,
    build_summary_prompt,
)
from trade.prompt import detect_reply_language
from trade.read_evidence import ReadEvidenceCollector

_log = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])

# SSE 流的 agent 兜底超时（秒）。网站诊断等长任务也应在该时限内完成；
# 超时后必须下发 error 事件并中止 agent，不能让流无声结束。
# 提为模块常量是为了可测 —— 超时路径以前没有测试覆盖（它的 error 事件曾被丢弃）。
_STREAM_DEADLINE_SECONDS = 1800.0
# SSE 静默心跳间隔（秒）：超过该时长无事件时发 `: ping` 及在跑工具的 `tool_progress`。
_HEARTBEAT_INTERVAL_SECONDS = 15.0
# 单工具硬超时监视轮询间隔（秒）；测试可缩短以加速验证。
_TOOL_WATCHDOG_POLL_SECONDS = 1.0

# 同步聊天的 Agent 兜底超时（秒）。提为模块常量以便测试缩短。
_SYNC_TIMEOUT_SECONDS = 600.0
# 给「总结/收尾」留出的余量：预算必须小于外层超时，否则 Hermes 按 1500s
# 计划收尾，外层 600s 先到 → 用户只拿到超时中止（审计 P2-5）。
_SYNC_BUDGET_MARGIN_SECONDS = 60


def _sync_run_budget() -> int | None:
    """同步端点的单轮预算 = min(配置值, 外层超时 - 余量)。

    用户显式调低预算时尊重更小的值；关闭预算（0/负数）时返回 None 不传。
    下限 1s：只防「超时-余量」算出 0/负数，不再把用户配置的小值抬到 30s
    （W15 O-23）。
    """
    budget = configured_run_budget_seconds()
    if budget is None:
        return None
    cap = int(_SYNC_TIMEOUT_SECONDS - _SYNC_BUDGET_MARGIN_SECONDS)
    return max(1, min(budget, cap))


def _external_paths_hint(paths: list[str]) -> str:
    """用户本轮贴出外部文件时追加的提示：只读授权 + 敏感信息不复述。"""
    listed = "\n".join(f"- {p}" for p in paths)
    return (
        "## 本轮用户显式贴出的文件\n"
        "用户已在消息里亲手给出下列文件路径，本轮可只读访问这些精确文件：\n"
        f"{listed}\n"
        "只能读这些文件本身，不能据此访问目录、其它文件或执行它们。\n"
        "回答或写草稿时不要复述密码、密钥、token 原文；需要提及时打码或只讲结论。"
    )


# ── OSINT 交付兜底（2026-11-23 工单 P0-C）──────────────────────────────────
_OSINT_SKILL = "b2b-osint"
# 算「成功跑过制裁筛查」的工具：后台任务启动即可（它自带制裁层），
# 或 terminal 里显式跑 trade.osint。
_OSINT_TOOL_NAMES = frozenset({"osint_job_start", "osint_job_result"})
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", re.IGNORECASE)
# 疑问/指代词：出现时不允许把整句当筛查目标
_QUESTION_MARKERS_RE = re.compile(
    r"这个|这家|该|是不是|吗|靠谱|怎么样|如何|谁|哪|什么|请问|客户|买家|卖家|"
    r"有没有|能否|能不能|是否|可以|风险|制裁|合作|做生意|背调|看看|看一下|核查",
)
# 短句兜底前先剥掉查询动词（O-新2 / S2）：「帮我查一下华为」的目标是「华为」，
# 不是整句。剥完仍为空或仍含指代/疑问词时照旧不猜。
_LEAD_VERB_RE = re.compile(
    r"^\s*(?:请|麻烦)?\s*(?:帮我)?\s*"
    r"(?:查一查|查一下|调查一下|核实一下|了解一下|核查一下|背调一下|"
    r"查查|查下|看一下|看看|调查|核实|了解|核查|背调|查)\s*",
)
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
# 拉丁专名：首字母大写、至少 3 个字母（排除 LED/ABC 这类全大写短缩写）
_LATIN_PROPER_RE = re.compile(r"(?<![A-Za-z])[A-Z][A-Za-z'’\-]{2,}(?![A-Za-z])")
# 这些大写词不是筛查对象（句子首词/疑问/动词/国家形容词）
_LATIN_COMMON = frozenset({
    "find", "search", "look", "sanction", "sanctions", "risk", "hi",
    "hello", "dear", "thank", "thanks", "but", "if", "or", "for",
    "with", "from", "about", "by", "to", "in", "on", "was", "were",
    "has", "have", "had", "will", "may", "might", "must", "shall",
    "here", "there", "now", "then", "so", "also", "just", "only",
    "german", "chinese", "american", "british", "french", "japanese",
    "korean", "indian", "italian", "spanish", "russian", "brazilian",
    "vietnamese", "turkish", "dutch", "polish", "mexican", "canadian",
    "australian", "european", "african", "asian",
})
# 中文目标抽取前剥掉的疑问/泛用词（保留公司名里的行业词，交给 normalize 处理）
_CJK_STRIP_RE = re.compile(
    r"有没有|能否|能不能|是不是|是否|可以|请问|帮我|帮忙|麻烦|关于|有关|"
    r"制裁|合作|做生意|风险|靠谱|情况|资料|信息|背景|产品|业务|"
    r"这个|这家|那个|那家|我们|你们|他们|对方|买家|卖家|客户|骗子|"
    r"被|遭|受到|吗|呢|吧|一下|核查|背调|看看|看一下",
)


def _extract_latin_proper(text: str, stopwords: frozenset[str]) -> str | None:
    """取句子里第一个像专名的拉丁词（S2：专名优先）。"""
    blocked = stopwords | _LATIN_COMMON
    for token in _LATIN_PROPER_RE.findall(text):
        if token.casefold() in blocked:
            continue
        if token.isupper() and len(token) <= 4:
            continue
        return token
    return None


def _extract_cjk_candidate(text: str) -> str | None:
    """剥掉查询动词与疑问/泛用词后，剩下的中文串（2-20 字）才是目标。

    O-新29（已知局限，2026-11-25 记）：多目标句子（「华为和中兴有没有被
    制裁」）不按「和/与/及」拆分 —— 「和」是合法公司名用字（和记黄埔、
    仁和药业），硬拆会误伤真实名称。当前把整串当一个目标；无命中时只写
    「未执行（中文名）」，不会产生假绿字。多目标逐个比对单独立项。
    """
    stripped = _LEAD_VERB_RE.sub("", text)
    stripped = _CJK_STRIP_RE.sub("", stripped)
    match = re.search(r"[\u4e00-\u9fff]{2,20}", stripped)
    return match.group(0) if match else None


def _osint_target_info(query: str) -> tuple[str | None, str]:
    """取制裁筛查对象，并说明它的形态（S2）。

    返回 (target, reason)：
      - (名字, "")       —— 英文/拼音目标，正常比对名单；
      - (中文名, "cjk")  —— 目标只含中文；本地名单以英文为主，无命中时
                            不得宣称「未命中」；
      - (None, "ambiguous") —— 取不到对象（疑问/指代句），按未执行处理。
    """
    text = " ".join(str(query or "").split())
    if not text:
        return None, "ambiguous"
    try:
        from trade.osint.orchestrator import _split_type_prefix, _split_username_prefix
        from trade.skill_router import _NAME_STOPWORDS, extract_osint_name

        target, forced = _split_type_prefix(text)
        target, _ = _split_username_prefix(target)
        name = extract_osint_name(target)
        if forced and target:
            # 显式前缀后可能还跟着问句（company:Acme Trading 有没有被制裁）：
            # 能从剩余文本里取出名字就用名字，否则整段就是目标。
            chosen = name or target
            return chosen, ("cjk" if _CJK_CHAR_RE.search(chosen) else "")
        match = _EMAIL_RE.search(text)
        if match:
            return match.group(0), ""
        if name:
            return name, ("cjk" if _CJK_CHAR_RE.search(name) else "")
        # S2 专名优先：「能不能和 Rosneft 做生意」没有查询意图词，
        # 上面的 extract_osint_name 取不到，但 Rosneft 就是要筛查的对象。
        proper = _extract_latin_proper(text, _NAME_STOPWORDS)
        if proper:
            return proper, ""
        match = _DOMAIN_RE.search(text)
        if match:
            return match.group(0), ""
        # 中文目标：剥掉疑问/泛用词后剩下的中文串（S2 中文名判定）。
        cjk = _extract_cjk_candidate(text)
        if cjk:
            return cjk, "cjk"
        # 短句兜底只接受「没有疑问/指代词」的裸目标（如「某某公司」「Huawei」）。
        # 含「这个/这家/是不是/吗/靠谱」等一律不猜 —— 拿整句比对名单会把
        # 「这个买家是不是骗子」筛成绿色「未命中」（W2）。
        # O-新2：先剥查询动词，让「帮我查一下华为」仍能筛查「华为」。
        if len(text) <= 30 and not _QUESTION_MARKERS_RE.search(text):
            stripped = _LEAD_VERB_RE.sub("", text).strip()
            if stripped:
                return stripped, ("cjk" if _CJK_CHAR_RE.search(stripped) else "")
    except Exception:
        _log.exception("提取 OSINT 目标失败")
    return None, "ambiguous"


def _osint_target_from_query(query: str) -> str | None:
    """兼容旧调用方：只返回目标，不带形态标记（见 `_osint_target_info`）。"""
    return _osint_target_info(query)[0]


def _osint_sanctions_used(tools: CompletedToolTracker) -> bool:
    """本轮是否成功调用过 OSINT 工具（后台任务或 terminal 跑 trade.osint）。"""
    for item in tools.snapshot():
        name = str(item.get("name") or "")
        if name in _OSINT_TOOL_NAMES:
            return True
        if name in ("terminal", "bash", "execute_code"):
            detail = str(item.get("detail") or "")
            if "trade.osint" in detail or "osint_job" in detail:
                return True
    return False


def _missing_lists_note(lists: dict) -> str:
    """degraded 时列出未就绪的名单（S3：结论不完整必须写明）。"""
    missing = [
        info.get("label") or code
        for code, info in lists.items()
        if info.get("degraded")
    ]
    if not missing:
        return ""
    return "；" + "、".join(f"{label}未就绪" for label in missing[:6]) + "，结论不完整"


def _sanctions_fallback_text(query: str) -> str:
    """用本地制裁库补一段结论（<1 秒，无网络下载）。

    S2：中文目标无命中时不得写「未命中」——本地名单以英文/拼音为主，
    中文名无法直接比对；只给出「未执行（中文名）」，让用户补英文名。
    S3：名单不全（coverage.degraded）但已有命中时，必须把命中如实报出来，
    同时说明还有哪些名单未就绪，不能整个藏掉。
    """
    target, reason = _osint_target_info(query)
    if not target:
        return "制裁名单筛查：未执行（无法从问题中确定筛查对象）"
    try:
        from trade.osint.sanctions import check_sanctions

        result = check_sanctions(target)
    except Exception as exc:  # noqa: BLE001 —— 兜底失败不能影响主回答
        _log.exception("交付前制裁兜底失败")
        return f"制裁名单筛查：未执行（{type(exc).__name__}: {exc}）"

    coverage = result.get("coverage") or {}
    lists = coverage.get("lists") or {}
    degraded = bool(coverage.get("degraded", True))
    total = int(coverage.get("total_entries") or 0)
    hits = result.get("hits") or []
    missing_note = _missing_lists_note(lists) if degraded else ""

    if result.get("is_sanctioned"):
        top = "、".join(
            f"{hit.get('list_label') or hit.get('list')}: {hit.get('matched_value')}"
            for hit in hits[:3]
        )
        tail = f"{missing_note}。" if missing_note else "。"
        return (
            f"制裁名单筛查：⚠️ 命中（{top}）{tail}"
            "强烈建议拒绝交易或咨询法律部门。"
        )
    if hits:
        tail = f"{missing_note}。" if missing_note else "。"
        return (
            f"制裁名单筛查：发现 {len(hits)} 条疑似匹配（非精确），"
            f"需人工核查{tail}"
        )
    # 没有命中：先判中文目标，再判名单是否就绪。
    if reason == "cjk":
        return (
            "制裁名单筛查：未执行（名单为英文/拼音，中文名称无法比对，"
            "请提供英文或拼音名称）"
        )
    if degraded:
        return "制裁名单筛查：未执行（本地名单未就绪，不构成「无制裁记录」的结论）"
    stale = [
        f"{info.get('label', code)} 过期 {float(info.get('stale_hours') or 0):.0f} 小时"
        for code, info in lists.items()
        if info.get("stale")
    ]
    stale_note = ("；" + "、".join(stale[:3])) if stale else ""
    return (
        f"制裁名单筛查：未命中（已比对 {len(lists)} 份名单、本地 {total} 条"
        f"{stale_note}）。"
    )


def _ensure_sanctions_section(
    *, query: str, response: str, skill: str, tools: CompletedToolTracker,
) -> str:
    """命中 b2b-osint 但没跑过 OSINT 工具、或缺制裁段落时，补一段本地结论。

    条件（工单 P0-C）：本轮命中 OSINT，且
      - 没有成功调用过 osint_job_start / trade.osint，或
      - 回答里没有「制裁」段落。
    两个条件都满足（工具跑过且回答已写制裁）才跳过。
    """
    if skill != _OSINT_SKILL or not response:
        return response
    if _osint_sanctions_used(tools) and "制裁" in response:
        return response
    return f"{response}\n\n【制裁名单筛查】\n{_sanctions_fallback_text(query)}"


def _ensure_search_failure_notice(response: str, tools: CompletedToolTracker) -> str:
    """本轮 web_search / web_extract 有失败或部分超时时，在回答开头明确提示。"""
    stats = tools.search_stats()
    ws = stats.get("web_search") or {}
    we = stats.get("web_extract") or {}
    ws_failed = int(ws.get("failed") or 0)
    ws_partial = int(ws.get("partial") or 0)
    we_failed = int(we.get("failed") or 0)
    we_partial = int(we.get("partial") or 0)
    if (ws_failed + ws_partial + we_failed + we_partial) == 0:
        return response
    notice = (
        f"【联网搜索】本轮 web_search 失败 {ws_failed}/{int(ws.get('calls') or 0)} 次、"
        f"部分超时 {ws_partial} 次；web_extract 失败 {we_failed}/{int(we.get('calls') or 0)} 次、"
        f"部分失败 {we_partial} 次。"
        "以下结论可能缺少网上来源，请以带链接的条目为准。"
    )
    return f"{notice}\n\n{response}" if response else notice


def _path_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _classify_user_paths(query: str, cid: int) -> list[str]:
    """用户本轮亲手贴出、且允许 AI 只读访问的文件清单。

    2026-10-29 起不再有「待确认」往返：用户贴出路径本身就是授权
    （自己电脑上的自己的文件，不需要再打一句「确认读取」）。
    仍保留一条：~/.trade 下但不是本公司目录（其它公司/全局数据）不进清单 ——
    多公司隔离是产品口径，不因放宽守卫而放开。
    """
    from trade.database import get_connection
    from trade.helpers import _allowed_path_roots
    from trade.library import _FORBIDDEN_DIRS
    from trade.post_install.skills import _get_trade_home

    paths = extract_user_paths(query)
    if not paths:
        return []

    roots: list[Path] = []
    try:
        for root in _allowed_path_roots(cid):
            try:
                roots.append(Path(root).resolve())
            except OSError:
                continue
    except Exception:
        roots = []
    try:
        trade_home = Path(_get_trade_home()).resolve()
    except Exception:
        trade_home = None

    # 收集其他公司的桌面工作目录与文档库目录，防止通过用户消息贴路径越权读取他司文件
    other_company_roots: list[Path] = []
    try:
        conn = get_connection()
        try:
            for row in conn.execute(
                "SELECT id FROM companies WHERE is_active = 1 AND id <> ?", (cid,)
            ).fetchall():
                other_id = int(row["id"])
                for r in _allowed_path_roots(other_id):
                    try:
                        other_company_roots.append(Path(r).resolve())
                    except OSError:
                        continue
        finally:
            conn.close()
    except Exception:
        other_company_roots = []

    allowed: list[str] = []
    for raw in paths:
        path = Path(raw)
        in_own_roots = any(_path_under(path, root) for root in roots)
        # 1) 系统敏感目录（~/.hermes、~/.ssh、/etc 等）一律硬拦
        if not in_own_roots and any(_path_under(path, fb) for fb in _FORBIDDEN_DIRS):
            continue
        # 2) ~/.trade 下、但不是本公司目录：其它公司数据 / 全局数据，硬拦
        if trade_home is not None and _path_under(path, trade_home) and not in_own_roots:
            continue
        # 3) 其他公司的桌面工作目录或文档库目录，硬拦
        if not in_own_roots and any(_path_under(path, o_root) for o_root in other_company_roots):
            continue
        allowed.append(raw)
    return allowed


def _is_length_truncated(agent) -> bool:
    """检测 agent 最后一次模型响应是否因 finish_reason=length 被截断（P8）。"""
    if agent is None:
        return False
    for attr in ("last_finish_reason", "_last_finish_reason", "finish_reason"):
        val = getattr(agent, attr, None)
        if isinstance(val, str) and val.strip().lower() == "length":
            return True
    return False


def _abort_running_agent(agent) -> None:
    """超时 / 客户端放弃后，尽力让仍在跑的 agent 停下来（审计 P1-21）。

    只 set 一个取消标记是不够的：`run_in_executor` 的 Future 取消**停不掉线程**，
    `agent.chat()` 里正在执行的工具调用会继续跑、继续烧 token。Hermes 提供了
    跨线程的 `interrupt()` / `hard_interrupt()`（工具侧按线程检查中断位），
    这是唯一真正能让工具停下的手段。

    但它们是上游内部 API：新旧版本可能没有。拿不到就只靠调用方的取消标记
    挡住重试与落库 —— 中断失败绝不能让超时响应变成 500。
    """
    if agent is None:
        return
    for attempt in (
        lambda: agent.hard_interrupt("trade: request timed out"),
        lambda: agent.interrupt("trade: request timed out", hard_cancel=True),
        lambda: agent.interrupt("trade: request timed out"),
    ):
        try:
            attempt()
            return
        except (AttributeError, TypeError):
            continue  # 该版本没有这个方法/签名，换下一种
        except Exception:
            _log.warning("Failed to interrupt timed-out agent", exc_info=True)
            return

# ── 简单内存限流（per-process，按公司隔离）──────────────────────────────────
# 每个公司 60 秒窗口内最多 20 次 chat 请求（含 sync + SSE）
_MAX_CHAT_PER_MINUTE = 20
_WINDOW_SECONDS = 60.0
_chat_timestamps: dict[int, list[float]] = {}  # company_id → [timestamps]
_rate_limit_lock = threading.Lock()

# 定期清理：每小时扫描一次，删除超过 1 小时无活跃时间戳的 company entry，
# 防止 _chat_timestamps 和 _last_skill_per_company 无界增长导致内存泄漏。
# 阈值 3600s 远大于限流窗口 60s，不会误清活跃公司。
_STALE_THRESHOLD = 3600.0

def _cleanup_rate_limit_dicts():
    while True:
        time.sleep(3600)
        now = time.time()
        with _rate_limit_lock:
            stale = [
                cid for cid, stamps in _chat_timestamps.items()
                if not stamps or all(now - t > _STALE_THRESHOLD for t in stamps)
            ]
            for cid in stale:
                del _chat_timestamps[cid]
        # 同时清理 skill 缓存中超过阈值的 company entry
        with _skill_cache_lock:
            # 只能清理在 _chat_timestamps 中也被清理的条目，
            # 确保活跃公司的 skill 缓存不会被误删
            for cid in stale:
                _last_skill_per_company.pop(cid, None)

# 进程内 skill 缓存：记录每个 company 上次使用的 skill 名称，用于跳过重复注入
_last_skill_per_company: dict[int, str] = {}
_skill_cache_lock = threading.Lock()

_cleanup_thread = threading.Thread(target=_cleanup_rate_limit_dicts, daemon=True)
_cleanup_thread.start()


def _check_chat_rate_limit(company_id: int) -> bool:
    """检查指定公司是否超过 chat 限流阈值。返回 True 表示允许继续。"""
    global _chat_timestamps
    now = time.time()
    with _rate_limit_lock:
        stamps = _chat_timestamps.get(company_id, [])
        stamps = [t for t in stamps if now - t < _WINDOW_SECONDS]
        if len(stamps) >= _MAX_CHAT_PER_MINUTE:
            _chat_timestamps[company_id] = stamps
            return False
        stamps.append(now)
        _chat_timestamps[company_id] = stamps
        return True


def _extract_and_cache_skill(
    cid: int,
    full_query: str,
    skill_hint: str | None,
    *,
    raw_query: str = "",
) -> str | None:
    """提取本次请求实际注入/匹配的 skill 名称并缓存（工单 #7）。

    优先级：
      1. skill_hint 中的 "## 当前技能：{name}"（OSINT 等系统层注入）；
      2. 若传入 raw_query，直接使用 skill_router.match_skill_routed(raw_query) 的真实路由结果，
         避免从拼入历史对话的 full_query 里正则误抓上一轮技能名；
      3. 兜底从 full_query 匹配 "## 技能触发：{name}"。
    """
    import re as _re

    current_skill: str | None = None
    hint_match = _re.search(r'##\s*当前技能[：:]\s*(\S+)', skill_hint or '')
    if hint_match:
        current_skill = hint_match.group(1)
    elif raw_query:
        try:
            from trade import skill_router as _sr

            matched = _sr.match_skill_routed(raw_query)
            if isinstance(matched, dict) and matched.get("name"):
                current_skill = str(matched["name"]).strip()
        except Exception:  # noqa: BLE001 — 路由异常退回正则兜底
            current_skill = None
    if not current_skill:
        trigger_match = _re.search(r'##\s*技能触发[：:]\s*(\S+)', full_query)
        if trigger_match:
            current_skill = trigger_match.group(1)

    with _skill_cache_lock:
        if current_skill:
            _last_skill_per_company[cid] = current_skill
    return current_skill


def _resolve_usage_skill(
    current_skill: str | None,
    *,
    context: str = "",
    tools_tracker: CompletedToolTracker | None = None,
) -> str:
    """确定写入 usage_ledger 的最终 skill 名称，杜绝空串与背调误归类（工单 #7）。

    规则：
      - 若本轮实际调用了背调工具（osint_job_start / osint_job_result）或请求 context='osint'，
        统一记为 'b2b-osint'；
      - 否则使用实际注入的 current_skill；
      - 未命中任何技能的普通对话 / 跟进邮件统一记为 'chat'（绝不记空串）。
    """
    ctx = (context or "").strip().lower()
    if ctx == "osint":
        return "b2b-osint"
    if tools_tracker is not None:
        used_names = {
            str(item.get("name") or "")
            for item in tools_tracker.snapshot()
        }
        # 本轮实际执行了背调作业工具时，无论前置路由结果如何都归类为 b2b-osint
        if used_names & _OSINT_TOOL_NAMES:
            return "b2b-osint"
    cleaned = (current_skill or "").strip()
    return cleaned if cleaned else "chat"


def _read_agent_tokens(agent) -> int:
    """读取运行中 agent 的累计 token 数（输入 + 输出），字段缺失时返回 0。"""
    if agent is None:
        return 0
    prompt = usage_module._to_nonneg_int(getattr(agent, "session_prompt_tokens", 0))
    completion = usage_module._to_nonneg_int(getattr(agent, "session_completion_tokens", 0))
    if not prompt:
        raw_in = usage_module._to_nonneg_int(getattr(agent, "session_input_tokens", 0))
        cache_read = usage_module._to_nonneg_int(getattr(agent, "session_cache_read_tokens", 0))
        prompt = raw_in + cache_read if raw_in > 0 else raw_in
    if not completion:
        completion = usage_module._to_nonneg_int(getattr(agent, "session_output_tokens", 0))
    return prompt + completion


# 审计 P2-39：软预算读取失败时的进程内缓存与保守兜底值（不阻塞聊天、也不放开为无限）
_LAST_SOFT_BUDGET: dict[tuple[int, str], int | None] = {}
_FALLBACK_SOFT_BUDGET_TOKENS = 80_000


def _resolve_chat_soft_budget(company_id: int, skill: str) -> int | None:
    """查询本次对话的软 token 预算；读库异常时回退上次缓存或保守默认值（不阻塞聊天）。"""
    cache_key = (int(company_id), str(skill or ""))
    conn = None
    try:
        conn = get_connection()
        budget = usage_module.resolve_soft_token_budget(conn, company_id, skill)
        _LAST_SOFT_BUDGET[cache_key] = budget
        return budget
    except Exception as exc:  # noqa: BLE001 — 读库失败不阻塞聊天，用缓存/保守默认值兜底
        fallback = _LAST_SOFT_BUDGET.get(cache_key, _FALLBACK_SOFT_BUDGET_TOKENS)
        _log.warning("软预算读取失败，使用兜底值 %s: %s", fallback, exc)
        return fallback
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _append_soft_budget_notice(text: str, task_id: str | None) -> str:
    """若本轮触发了软预算提前收尾且正文尚未写明，自动在开头补上说明。"""
    if not text or not task_id:
        return text
    notice = soft_budget_mod.format_wrapup_notice(task_id)
    if not notice or "因达到本次预算提前收尾" in text:
        return text
    return f"> {notice}\n\n{text}"

def _validate_scope(payload, cid: int) -> None:
    """校验 payload 里的 customer_id / library_id 属于当前公司。

    不校验会在切公司后产生"公司 B + 客户 A"的错标行，之后按客户过滤时
    反而把它当作 A 的历史读出（2026-10-25 审计 P1-19）。
    """
    if payload.customer_id is not None:
        from trade import customer as customer_module

        if not customer_module.get(payload.customer_id, company_id=cid):
            raise HTTPException(
                status_code=400,
                detail="customer_id does not belong to the current company.",
            )
    if payload.library_id is not None:
        if not library_module.get(payload.library_id, company_id=cid):
            raise HTTPException(
                status_code=400,
                detail="library_id does not belong to the current company.",
            )


def _parse_osint_job_attachment(result) -> dict | None:
    """从 osint_job_start 的返回值里取出 {job_id,target}（只认插件自己的 JSON 结构）。

    工具返回值经 SSE 的 result_preview 截断到 300 字符，前端解析不可靠，
    所以由后端在 tool_complete 之后补发一条 job_attached。
    """
    data = result
    if isinstance(data, str):
        try:
            data = _json.loads(data)
        except ValueError:
            return None
    if not isinstance(data, dict):
        return None
    job_id = data.get("job_id")
    if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id <= 0:
        return None
    return {
        "job_id": job_id,
        "target": str(data.get("target") or "")[:200],
        # 复用 10 分钟内的已完成任务时，前端不该挂一个永远不动的 task 面板
        "status": str(data.get("status") or "")[:20],
    }


def _document_gate(
    document_task,
    request_task_id: str,
    collector,
    *,
    request_scope: str = "full_read",
    cache_evidence: dict | None = None,
):
    """取读取证据并判定完成度；两份来源都没有证据时返回 None（降级放行）。

    优先用 Hermes 的读取快照（含页数/Sheet/扫描页等结构化信息）。公开版
    Hermes 没有这个对外接口，回退到工具回调自收集的证据，这样不依赖
    Hermes 上游改动也能做完整性判定。

    `cache_evidence` 只覆盖本次跳过的文件；同一文件若本次真的读了，
    全文证据覆盖缓存证据（缓存不得冒充全文已读）。
    """
    evidence: dict = dict(cache_evidence or {})
    hermes_evidence = snapshot_read_coverage(request_task_id)
    if hermes_evidence:
        evidence.update(hermes_evidence)
    elif collector is not None:
        collected = collector.snapshot()
        if collected:
            evidence.update(collected)
    if not evidence:
        _log.warning("No read evidence available; document gate skipped")
        return None
    return document_task.evaluate(evidence, request_scope=request_scope)


_MAX_CACHE_PROMPT_FILES = 30
_MAX_CACHE_SUMMARY_CHARS = 300


def _load_cache_hits(document_task, tenant_id: int, request_scope: str):
    """查本租户缓存，返回 (cache_evidence, skip_paths, prompt_block)。

    只有 summary/locate 才查缓存；每个文件按当前字节哈希精确匹配，
    内容一变旧行自然不命中。缓存不可用时静默返回空（本次照常全文读）。
    """
    if (document_task is None or not doc_cache.cache_enabled()
            or not scope_allows_cache(request_scope)):
        return {}, set(), ""
    resolved = resolve_extraction_model()
    if resolved is None:
        return {}, set(), ""
    model_key = resolved[2]

    hits: list[tuple[object, object, str]] = []
    conn = None
    try:
        conn = get_connection()
        for item in document_task.files:
            try:
                digest = doc_cache.file_sha256(item.path)
            except OSError:
                continue
            entry = doc_cache.get(
                conn, tenant_id=tenant_id, sha256=digest, model=model_key
            )
            if entry is not None and entry.cacheable_info:
                hits.append((item, entry, digest))
    except (sqlite3.Error, OSError, ValueError) as exc:
        _log.warning("读取文档缓存失败，按未命中处理：%s", exc)
        return {}, set(), ""
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    if not hits:
        return {}, set(), ""

    evidence: dict[str, dict] = {}
    skip_paths: set[str] = set()
    lines: list[str] = [
        "[文档缓存（仅用于概览/定位）]",
        "以下是已有提取摘要的文件；具体数字/条款/原文仍须本次全文核对，"
        "不得用缓存回答具体事实：",
    ]
    shown = 0
    for item, entry, digest in hits:
        summary = (entry.summary_text or "").strip()[:_MAX_CACHE_SUMMARY_CHARS]
        if not summary:
            # 没有摘要就没有可注入的内容：不拦读取，让模型自己去读。
            continue
        if shown >= _MAX_CACHE_PROMPT_FILES:
            break
        path_key = str(item.path)
        lines.append(f"- {item.relative_path}：{summary}")
        shown += 1
        # 只有真正写进提示的文件才登记跳过/证据（审计 P1-3）。
        skip_paths.add(path_key)
        evidence[path_key] = {
            "source": "cache",
            "cache_complete": True,
            "doc_kind": entry.doc_kind,
            "allowed_scope": [SCOPE_SUMMARY, SCOPE_LOCATE],
            "tenant_id": str(tenant_id),
            "sha256": digest,
            "model": entry.model,
            "extractor_version": entry.extractor_version,
            "extracted_at": entry.extracted_at,
        }
    if not shown:
        return {}, set(), ""
    return evidence, skip_paths, "\n".join(lines)


def _warm_cache_paths(paths, tenant_id: int) -> None:
    """后台预热给定文件；绝不阻塞响应，失败静默。"""
    if not doc_cache.cache_enabled() or not paths:
        return
    # 没有配置对话模型就不必起线程（也让测试环境保持安静）。
    if resolve_extraction_model() is None:
        return
    try:
        threading.Thread(
            target=lambda: warm_cache(list(paths), tenant_id=tenant_id), daemon=True
        ).start()
    except Exception as exc:
        _log.debug("启动缓存预热线程失败：%s", exc)


def _warm_after_read(request_task_id, collector, tenant_id: int) -> None:
    """按本次真实读取证据预热（不依赖门禁是否通过）。

    门禁只负责"是否给出结论"；读到哪些文件就预热哪些，否则概览/定位
    永远等不到缓存（2026-11-09 基准：缓存收益为 0 的直接原因）。
    """
    paths: set[str] = set()
    if request_task_id:
        snapshot = snapshot_read_coverage(request_task_id)
        for path, record in (snapshot or {}).items():
            if isinstance(record, dict) and record.get("complete") is True:
                paths.add(str(path))
    if collector is not None:
        for path, record in (collector.snapshot() or {}).items():
            if isinstance(record, dict) and record.get("complete") is True:
                paths.add(str(path))
    if paths:
        _warm_cache_paths(paths, tenant_id)


@router.get("/usage/today")
def usage_today(response: Response, cid: int = Depends(require_company)):
    """今日 token 用量（仅提示，不拦截聊天）。

    上限只影响界面配色与文案（超过后标红），聊天照常执行 —— 用户 2026-10-26
    明确要求「提示但不拦」。

    必须是 no-store：额度每天在变、后台代码升级后阈值也会变，浏览器拿旧响应
    会一直显示旧值（实测升级后仍显示 2,000,000）。
    """
    response.headers["Cache-Control"] = "no-store"
    used, limit, read_failed = usage_module.daily_budget_state_checked(cid)
    cost_cny = None
    cost_usd = 0.0
    calls = 0
    search_calls = 0
    search_cost_usd = 0.0
    search_cost_cny = None
    try:
        conn = get_connection()
        try:
            tsum = usage_module.today_summary(conn, company_id=cid)
            cost_cny = tsum.get("total_cost_cny")
            cost_usd = float(tsum.get("total_cost_usd") or 0.0)
            calls = int(tsum.get("calls") or 0)
            search_calls = int(tsum.get("search_calls") or 0)
            search_cost_usd = float(tsum.get("search_cost_usd") or 0.0)
            search_cost_cny = tsum.get("search_cost_cny")
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — 费用汇总读取失败标 read_failed，不阻塞响应
        read_failed = True
    return {
        "used": used,
        "limit": limit,  # 0 = 不限
        "exceeded": bool(limit and used >= limit),
        "read_failed": read_failed,
        "cost_cny": cost_cny,
        "cost_usd": cost_usd,
        "calls": calls,
        "search_calls": search_calls,
        "search_cost_usd": search_cost_usd,
        "search_cost_cny": search_cost_cny,
    }


# ── 同步聊天 ──────────────────────────────────────────────────────────────

# ── 付费技能门控（侧边栏合并为统一「对话」后，osint / docgen 边界下沉到后端） ──
_PAID_CHAT_SKILLS: dict[str, str] = {
    "b2b-osint": "客户背调",
    "b2b-email-intel": "客户背调",
    "b2b-doc-generation": "文档生成",
}
_PAID_CHAT_CONTEXTS: dict[str, str] = {
    "osint": "客户背调",
    "docgen": "文档生成",
}


_ONBOARDING_OSINT_TRIAL_KIND = "onboarding_osint"


def _consume_onboarding_osint_trial(company_id: int) -> bool:
    """检查并消耗首次引导的 1 次免费 OSINT 背调体验额度。

    复用来回存在的 ``trial_events`` 表（免迁移），整机仅放行 1 次，
    既解决新用户引导第 2 步撞 402 付费门禁的冲突，又不破坏正式 OSINT 付费边界。
    """
    try:
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM trial_events WHERE kind = ?",
                (_ONBOARDING_OSINT_TRIAL_KIND,),
            ).fetchone()
            if row and int(row[0] or 0) > 0:
                return False
            conn.execute(
                "INSERT INTO trial_events (ts, company_id, kind) VALUES (?, ?, ?)",
                (time.time(), int(company_id or 0), _ONBOARDING_OSINT_TRIAL_KIND),
            )
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception:
        return False


def _require_paid_chat_skill(
    query: str,
    context: str = "",
    *,
    company_id: int = 0,
    is_onboarding: bool = False,
) -> None:
    """拦截试用用户通过统一对话触发客户背调（osint）或文档生成（docgen）。

    与 transfer._require_paid_feature 保持一致：仅当许可证状态明确非 active
    时返回 402；许可证读取异常时 fail-open 放行（可用性优先）。
    首次引导流程（is_onboarding=True）允许 1 次免费客户背调体验。
    """
    from trade import skill_router as _sr

    feature_label = ""
    matched = _sr.match_skill_routed(query)
    matched_name = matched.get("name", "") if isinstance(matched, dict) else ""
    # 命中付费技能时按技能名判定
    if matched_name in _PAID_CHAT_SKILLS:
        feature_label = _PAID_CHAT_SKILLS[matched_name]
    else:
        ctx_key = (context or "").strip().lower()
        # 显式传入付费 context（如历史旧客户端或直接调接口）同样拦截
        if ctx_key in _PAID_CHAT_CONTEXTS:
            feature_label = _PAID_CHAT_CONTEXTS[ctx_key]

    # 普通对话 / 免费技能不触发付费门控
    if not feature_label:
        return

    try:
        from trade.license import ensure_license_state

        state, _message = ensure_license_state()
    except Exception:  # noqa: BLE001 — 读不到许可证状态时不阻断付费用户
        return

    # 试用或未激活状态：首次引导放行 1 次客户背调体验，其余返回 402 引导激活
    if state != "active":
        if is_onboarding and feature_label == "客户背调" and _consume_onboarding_osint_trial(company_id):
            return
        raise HTTPException(
            status_code=402,
            detail=f"{feature_label}为付费功能，激活后可用。",
        )


@router.post("/chat")
async def trade_chat(
    payload: ChatRequest,
    cid: int = Depends(require_company),
):
    """同步聊天。"""
    from trade.license import check_license
    lic_ok, lic_msg = check_license(cid)
    if not lic_ok:
        raise HTTPException(status_code=402, detail=lic_msg)

    query = payload.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="query is required")

    if not _check_chat_rate_limit(cid):
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后重试。")
    _validate_scope(payload, cid)
    _require_paid_chat_skill(
        query,
        payload.context or "",
        company_id=cid,
        is_onboarding=bool(payload.onboarding),
    )

    # 读取上次使用的 skill 名称（用于跳过重复注入）
    with _skill_cache_lock:
        last_skill = _last_skill_per_company.get(cid)

    full_query, skill_hint = build_query(
        cid, payload.library_id, query, customer_id=payload.customer_id,
        last_skill_name=last_skill,
        # 回复语言跟随**用户这句话**：中文回中文、英文回英文；
        # 界面语言只作「判不出来时」的兜底（2026-11-02 口径）。
        language=detect_reply_language(query, payload.language or "zh"),
    )
    # 用户本轮亲手贴出的文件 → 直接只读放行（贴出来即授权，不再二次确认）
    user_paths = _classify_user_paths(query, cid)
    if user_paths:
        skill_hint = (skill_hint or "") + "\n\n" + _external_paths_hint(user_paths)

    # 从 full_query 或 skill_hint 中提取当前匹配的 skill 名称并缓存
    current_skill = _extract_and_cache_skill(cid, full_query, skill_hint, raw_query=query)
    request_scope = detect_request_scope(query)
    gate_required = bool(payload.library_id and should_enforce_document_gate(query))
    # 概览/定位只把缓存摘要当上下文，不参与门禁（2026-11-09 审计 P1-1）。
    cache_context = bool(
        payload.library_id and not gate_required
        and doc_cache.cache_enabled() and scope_allows_cache(request_scope)
    )
    document_task = None
    if gate_required or cache_context:
        library = library_module.get(payload.library_id, company_id=cid)
        if library:
            document_task = DocumentTask.from_root(library["root_path"])
            if document_task.truncated or not document_task.files:
                # 目录过大或没有可分析文件：无法可靠判定完整性，退回普通问答。
                _log.info("Document plan skipped (truncated=%s, files=%d)",
                          document_task.truncated, len(document_task.files))
                document_task = None

    cache_evidence: dict = {}
    skip_paths: set[str] = set()
    cache_block = ""
    if document_task is not None and cache_context:
        # 哈希/查库是阻塞 I/O：放进线程，避免卡住事件循环。
        cache_evidence, skip_paths, cache_block = await asyncio.to_thread(
            _load_cache_hits, document_task, cid, request_scope
        )
        if cache_block:
            full_query = full_query + "\n\n" + cache_block
        # 只有概览才硬跳过；定位要自己判断关键词，不能拦读取。
        if request_scope != SCOPE_SUMMARY:
            skip_paths = set()

    _MAX_AGENT_RETRIES = 2  # 最多重试 2 次（共 3 次尝试），与 SSE 流式端点保持一致

    # 超时后主线程要靠它中断仍在跑的 agent；列表用于跨线程传引用
    agent_holder: list = []
    usage_skill = _resolve_usage_skill(current_skill, context=payload.context or "")
    soft_budget_limit = _resolve_chat_soft_budget(cid, usage_skill)

    request_task_id = (
        f"trade-doc-{cid}-{time.time_ns()}"
        if (document_task or soft_budget_limit)
        else None
    )
    if document_task and request_task_id and skip_paths:
        register_doc_skip(request_task_id, skip_paths)
    if request_task_id and soft_budget_limit:
        soft_budget_mod.register(
            request_task_id,
            soft_budget_limit,
            skill=usage_skill,
            token_reader=lambda: _read_agent_tokens(agent_holder[-1] if agent_holder else None),
        )
    # 回调收集的证据：公开版 Hermes 没有对外读取快照接口，靠这个兜底。
    # 即使没有文档计划也收集（用于"读到哪些就预热哪些"）。
    evidence = ReadEvidenceCollector()
    # 所有工具调用的完成记录：任务中止时写「已查渠道」，以及只基于已有结果总结
    tools = CompletedToolTracker()

    def _sync_tool_start(tc_id, name, args):
        tools.on_start(name, args)
        evidence.on_start(tc_id, name, args)

    def _sync_tool_complete(tc_id, name, args, result):
        tools.on_complete(name, args, result)
        evidence.on_complete(tc_id, name, args, result)
        if request_task_id and soft_budget_limit and agent_holder:
            soft_budget_mod.sync_tokens(request_task_id, _read_agent_tokens(agent_holder[-1]))

    cancelled = threading.Event()

    def _summarize_after_tools(reason: str) -> tuple[str, str]:
        """工具已跑过：只基于已有结果做**一次**总结调用，不再整轮重跑。

        enabled_toolsets=[] 禁用工具 —— 总结不应该再执行任何工具（否则就是
        换一种方式重跑）。总结失败时退回本地生成的未完成报告，绝不丢证据。

        总结成功也标 **partial**（审计 P2-3）：本轮 Agent 并没有产出最终回答，
        这只是凭部分工具结果整理的半成品 —— 必须跳过长期记忆，否则以后会把
        它当成正式结论注入后续对话。
        """
        try:
            agent = create_agent(
                ephemeral_system_prompt=skill_hint,
                skill_name=current_skill,
                enabled_toolsets=[],
                run_budget_seconds=_sync_run_budget(),
            )
            agent_holder.clear()
            agent_holder.append(agent)
            if cancelled.is_set():
                return "", "failed"
            sum_start = time.monotonic()
            text = agent.chat(build_summary_prompt(query, tools))
            usage_module.record_agent_usage(
                agent,
                company_id=cid,
                skill=_resolve_usage_skill(current_skill, context=payload.context or "", tools_tracker=tools),
                duration_ms=int((time.monotonic() - sum_start) * 1000),
            )
            if text and not cancelled.is_set():
                return text, "partial"
        except Exception:
            _log.exception("总结调用失败（已有工具结果）")
        return build_partial_report(reason, tools, evidence), "partial"

    def _call_agent() -> tuple[str, str]:
        """返回 (回复文本, 状态)；状态 = ok | partial | failed。

        partial = 任务中止时生成的「未完成报告」：有已完成的工具结果，
        但没有最终回答。failed = 连工具都没跑成的失败兜底文案。
        """
        last_error = ""
        for attempt in range(_MAX_AGENT_RETRIES + 1):
            # 已超时：不再发起新尝试（用户早已拿到"已中止"）
            if cancelled.is_set():
                return "", "failed"
            try:
                agent = create_agent(
                    ephemeral_system_prompt=skill_hint,
                    skill_name=current_skill,
                    tool_start_callback=_sync_tool_start,
                    tool_complete_callback=_sync_tool_complete,
                    run_budget_seconds=_sync_run_budget(),
                )
                agent_holder.clear()
                agent_holder.append(agent)
                # 守卫不可用时不允许跑工具（agent 已构造，插件钩子能力此刻已知）
                from trade.bootstrap import tool_guard_chat_block_reason

                block_reason = tool_guard_chat_block_reason()
                if block_reason:
                    return block_reason, "failed"
                # 构造期间已超时：别再启动这一轮（主线程的 abort 会正好错过它）
                if cancelled.is_set():
                    return "", "failed"
                # 绑定公司身份：chat-memory 等插件工具只认服务端绑定，
                # 不再信任模型自填的 company_id（审计 P0-2）。
                attempt_start = time.monotonic()
                try:
                    with bind_company(
                        cid, payload.customer_id,
                        user_paths=user_paths,
                    ), bind_tool_evidence(
                        # 动态供应：osint_fact_save 在 agent 运行中调用，要看到
                        # 此刻已完成工具的参数/结果（P1-D 来源核验）
                        lambda: [
                            f"{item.get('detail', '')} {item.get('preview', '')}"
                            for item in tools.snapshot()
                        ],
                    ):
                        if request_task_id and callable(getattr(agent, "run_conversation", None)):
                            result = agent.run_conversation(full_query, task_id=request_task_id)["final_response"]
                        else:
                            result = agent.chat(full_query)
                finally:
                    # 不论成功/失败（含被中断）都把这次尝试的 token 记账：
                    # 失败的重试同样烧钱，漏记会让额度形同虚设（审计 P1-16）。
                    usage_module.record_agent_usage(
                        agent,
                        company_id=cid,
                        skill=_resolve_usage_skill(current_skill, context=payload.context or "", tools_tracker=tools),
                        duration_ms=int((time.monotonic() - attempt_start) * 1000),
                    )
                if cancelled.is_set():
                    # 超时后迟到的结果：用户已收到中止提示，不能再当成功回复
                    return "", "failed"
                if result:
                    return result, "ok"
                # 空响应：本轮已经跑过工具 → 不再整轮重跑（会重复执行工具），
                # 改为「只基于已有结果出总结」的一次调用。
                if tools.has_completed():
                    return _summarize_after_tools("Agent 返回空响应")
                if attempt < _MAX_AGENT_RETRIES:
                    _log.warning("Agent returned empty, retry %d/%d", attempt + 1, _MAX_AGENT_RETRIES)
                    time.sleep(2 ** attempt)
                    continue
                return "Agent 返回了空响应。", "failed"
            except ImportError as exc:
                _log.error("AI Agent 模块导入失败: %s", exc, exc_info=True)
                return "⚠️ AI Agent 模块未加载。", "failed"
            except RuntimeError as e:
                last_error = str(e)
                from trade.helpers import ProviderConfigError

                # 确定性配置缺失（未配模型/缺 Key）不重试，直接返回错误提示
                if isinstance(e, ProviderConfigError):
                    return f"⚠️ {e}", "failed"
                # 已经跑过工具：重跑整轮会重复执行工具，只做一次总结
                if tools.has_completed():
                    return _summarize_after_tools(f"Agent 报错：{e}")
                if attempt < _MAX_AGENT_RETRIES:
                    _log.warning("Agent RuntimeError, retry %d/%d: %s", attempt + 1, _MAX_AGENT_RETRIES, e)
                    time.sleep(2 ** attempt)
                    continue
                return f"⚠️ {e}", "failed"
            except Exception as e:
                last_error = str(e) or f"Agent call failed (attempt {attempt + 1})"
                _log.exception("Agent call failed (attempt %d/%d)", attempt + 1, _MAX_AGENT_RETRIES)
                if tools.has_completed():
                    return _summarize_after_tools(f"Agent 异常：{e}")
                if attempt < _MAX_AGENT_RETRIES:
                    time.sleep(2 ** attempt)
                    continue
            except BaseException as e:
                # 与 _run_agent（stream）对称：Hermes 可能以 BaseException 结束，例如
                # hermes_bootstrap 的 RelaunchExit 继承 SystemExit。它穿过
                # asyncio.wait_for 后，uvicorn 的 ExceptionMiddleware 同样只捕
                # Exception → 会一路穿透到 ASGI 栈，最坏情况整个服务进程退出。
                # 同步端点没有"稍后重试"的余地，如实上报即可。
                _log.error(
                    "Agent terminated with %s: %s", type(e).__name__, e, exc_info=True
                )
                return f"⚠️ Agent 异常终止（{type(e).__name__}）：{e}", "failed"
        fallback = f"⚠️ Agent 调用失败: {last_error}" if last_error else "⚠️ Agent 调用失败，请稍后重试。"
        return fallback, "failed"

    loop = asyncio.get_running_loop()
    try:
        response, status = await asyncio.wait_for(
            loop.run_in_executor(None, _call_agent),
            timeout=_SYNC_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        # Future 取消停不掉线程：先置取消标记（挡住重试与落库），
        # 再尽力中断 agent，让正在跑的工具调用停下来（审计 P1-21）。
        cancelled.set()
        _abort_running_agent(agent_holder[0] if agent_holder else None)
        if tools.has_completed():
            # 已经跑过工具：留下「未完成报告」（partial=true），别让证据消失
            response = build_partial_report("超过 10 分钟自动中止", tools, evidence)
            status = "partial"
        else:
            response = "⏰ Agent 执行时间过长（超过 10 分钟），已自动中止。请简化问题后重试。"
            status = "failed"

    agent_ok = status == "ok"
    partial = status == "partial"

    gate_result = None
    incomplete = False
    if gate_required and document_task and request_task_id:
        try:
            if agent_ok:
                gate_result = _document_gate(
                    document_task, request_task_id, evidence,
                    request_scope=request_scope, cache_evidence=cache_evidence,
                )
                if gate_result is not None and gate_result.status == "incomplete":
                    # 不通过时把原因作为回答返回，既不丢用户提问也不给不完整结论。
                    incomplete = True
                    response = format_incomplete_report(gate_result)
        finally:
            # 读到哪些就预热哪些（不依赖门禁是否通过），再释放读记录。
            _warm_after_read(request_task_id, evidence, cid)
            release_read_coverage(request_task_id)
            release_doc_skip(request_task_id)

    if not gate_required:
        # 没有门禁的普通请求：回调证据同样可以预热（有 task_id 时也读快照）。
        _warm_after_read(request_task_id, evidence, cid)

    if cache_block and not gate_required and agent_ok:
        response += (
            f"\n\n（本次参考了 {len(cache_evidence)} 个文件的缓存摘要；"
            "具体事实请以本次读取为准。）"
        )

    # 交付前制裁兜底（工单 P0-C）：路由命中 OSINT 却没有跑过工具/没写制裁段落。
    if agent_ok or partial:
        response = _ensure_sanctions_section(
            query=query, response=response,
            skill=current_skill or "", tools=tools,
        )
        response = _ensure_search_failure_notice(response, tools)
        response = _append_soft_budget_notice(response, request_task_id)

    if request_task_id and soft_budget_limit:
        soft_budget_mod.release(request_task_id)

    lib_name = ""
    if payload.library_id:
        lib = library_module.get(payload.library_id, company_id=cid)
        if lib:
            lib_name = lib["name"]

    # 失败兜底文案（超时 / 模块未加载 / Agent 异常）不写入历史：
    # 它们不是对用户的回答，存档后会被后续轮次当作上下文注入（审计 P1-21）。
    # W10：剥除 trade-json 围栏后再入库/回传，避免气泡里露出原始 JSON。
    response_blocks = None
    if response and (agent_ok or partial):
        # 总结成功也走 partial：它的文本同样可能带 trade-json 围栏，
        # 不入库剥离就会在气泡/历史里露出原始 JSON。
        response, response_blocks = parse_trade_json_blocks(response)
    conv = None
    if agent_ok or partial:
        conv = chat_memory.save_with_context(
            company_id=cid, library_id=payload.library_id, query=query,
            response=response, library_name=lib_name,
            customer_id=payload.customer_id,
            files_read=([{"file": path, "status": "complete"} for path in gate_result.complete]
                        if gate_result else None),
            context=payload.context or "",
            skill=current_skill or "",
            blocks=response_blocks,
            partial=partial,
            retain_to_memory=not partial,
        )
        # 正常回复落库后在后台非阻塞触发记忆识别，任何异常不影响聊天返回
        if conv and conv.get("id") and not partial:
            try:
                from trade.memory_curation import schedule_curation

                schedule_curation(cid, int(conv["id"]))
            except Exception:
                _log.warning("memory_curation 调度失败", exc_info=True)
    payload_out = {"response": response, "conversation": conv}
    if response_blocks:
        payload_out["blocks"] = response_blocks
    if partial:
        # 前端可据此区分「最终回答」与「任务中止时的未完成报告」
        payload_out["partial"] = True
    if cache_evidence and not gate_required:
        # 概览/定位用了哪些文件的缓存摘要（不是“已读”，只是上下文来源）
        payload_out["analysis_cache_context"] = sorted(
            Path(path).name for path in cache_evidence
        )
    if gate_result is not None:
        payload_out["analysis_skipped"] = gate_result.skipped
        if gate_result.coverage_note:
            # 能力边界如实披露（原版 Hermes 无结构化读取快照时）
            payload_out["analysis_note"] = gate_result.coverage_note
        if incomplete:
            payload_out["analysis_incomplete"] = True
    return payload_out


# ── SSE 流式聊天 ──────────────────────────────────────────────────────────

@router.post("/chat/stream")
async def trade_chat_stream(
    payload: ChatRequest,
    cid: int = Depends(require_company),
):
    """SSE 流式聊天，实时推送 Agent 工具调用进度。

    使用 asyncio.Queue + call_soon_threadsafe 替代 queue.Queue + executor 轮询，
    每条 SSE 连接只占用 1 条线程。客户端断连时通过 CancelledError 取消 agent。
    """
    from trade.license import check_license
    lic_ok, lic_msg = check_license(cid)
    if not lic_ok:
        raise HTTPException(status_code=402, detail=lic_msg)

    query = payload.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="query is required")

    if not _check_chat_rate_limit(cid):
        raise HTTPException(status_code=429, detail="请求过于频繁，请稍后重试。")
    _validate_scope(payload, cid)
    _require_paid_chat_skill(
        query,
        payload.context or "",
        company_id=cid,
        is_onboarding=bool(payload.onboarding),
    )

    # 读取上次使用的 skill 名称（用于跳过重复注入）
    with _skill_cache_lock:
        last_skill = _last_skill_per_company.get(cid)

    full_query, skill_hint = build_query(
        cid, payload.library_id, query, customer_id=payload.customer_id,
        last_skill_name=last_skill,
        # 回复语言跟随**用户这句话**：中文回中文、英文回英文；
        # 界面语言只作「判不出来时」的兜底（2026-11-02 口径）。
        language=detect_reply_language(query, payload.language or "zh"),
    )
    # 用户本轮亲手贴出的文件 → 直接只读放行（贴出来即授权，不再二次确认）
    user_paths = _classify_user_paths(query, cid)
    if user_paths:
        skill_hint = (skill_hint or "") + "\n\n" + _external_paths_hint(user_paths)

    # 从 full_query 或 skill_hint 中提取当前匹配的 skill 名称并缓存
    current_skill = _extract_and_cache_skill(cid, full_query, skill_hint, raw_query=query)
    request_scope = detect_request_scope(query)
    gate_required = bool(payload.library_id and should_enforce_document_gate(query))
    # 概览/定位只把缓存摘要当上下文，不参与门禁（2026-11-09 审计 P1-1）。
    cache_context = bool(
        payload.library_id and not gate_required
        and doc_cache.cache_enabled() and scope_allows_cache(request_scope)
    )
    document_task = None
    if gate_required or cache_context:
        library = library_module.get(payload.library_id, company_id=cid)
        if library:
            document_task = DocumentTask.from_root(library["root_path"])
            if document_task.truncated or not document_task.files:
                # 目录过大或没有可分析文件：无法可靠判定完整性，退回普通问答。
                _log.info("Document plan skipped (truncated=%s, files=%d)",
                          document_task.truncated, len(document_task.files))
                document_task = None

    cache_evidence: dict = {}
    skip_paths: set[str] = set()
    cache_block = ""
    if document_task is not None and cache_context:
        # 哈希/查库是阻塞 I/O：放进线程，避免卡住 SSE 事件循环。
        cache_evidence, skip_paths, cache_block = await asyncio.to_thread(
            _load_cache_hits, document_task, cid, request_scope
        )
        if cache_block:
            full_query = full_query + "\n\n" + cache_block
        # 只有概览才硬跳过；定位要自己判断关键词，不能拦读取。
        if request_scope != SCOPE_SUMMARY:
            skip_paths = set()

    agent_holder: list = []  # 断连/超时时靠它中断仍在跑的 agent（见 _abort_running_agent）
    usage_skill = _resolve_usage_skill(current_skill, context=payload.context or "")
    soft_budget_limit = _resolve_chat_soft_budget(cid, usage_skill)

    request_task_id = (
        f"trade-doc-{cid}-{time.time_ns()}"
        if (document_task or soft_budget_limit)
        else None
    )
    if document_task and request_task_id and skip_paths:
        register_doc_skip(request_task_id, skip_paths)
    if request_task_id and soft_budget_limit:
        soft_budget_mod.register(
            request_task_id,
            soft_budget_limit,
            skill=usage_skill,
            token_reader=lambda: _read_agent_tokens(agent_holder[-1] if agent_holder else None),
        )
    # 回调收集的证据：公开版 Hermes 没有对外读取快照接口，靠这个兜底。
    # 即使没有文档计划也收集（用于"读到哪些就预热哪些"）。
    evidence = ReadEvidenceCollector()
    # 所有工具调用的完成记录：任务中止时写「已查渠道」，以及只基于已有结果总结
    tools = CompletedToolTracker()

    loop = asyncio.get_running_loop()
    event_queue: asyncio.Queue = asyncio.Queue(maxsize=1000)

    async def _put_critical(item) -> None:
        """终态事件背压入队，但最多等 30 秒。

        客户端断连后队列没人消费，无超时的 put 会留下永不完成的 task。
        """
        try:
            await asyncio.wait_for(event_queue.put(item), timeout=30)
        except TimeoutError:
            _log.warning("SSE critical event dropped after 30s: %s", item[0])

    def _emit_threadsafe(event_type: str, data: dict | None = None):
        """工作线程通过 call_soon_threadsafe 投递到 asyncio queue。

        进度类事件（tool_* / thinking）队列满可丢，保证 SSE 不堵死。
        response / error / done / analysis_gate 是终态或门禁结论，改走
        create_task(put) 背压等待，避免用户只看到「工具跑完了却没有回复」。
        """
        critical = event_type in ("response", "error", "done", "analysis_gate")

        def _safe_put(ev_type, ev_data):
            if critical:
                # 终态事件必须送达；队列满时等待空位，但必须有上限
                asyncio.create_task(_put_critical((ev_type, ev_data)))
                return
            try:
                event_queue.put_nowait((ev_type, ev_data))
            except asyncio.QueueFull:
                _log.warning("SSE event queue full, dropping event: %s", ev_type)

        loop.call_soon_threadsafe(_safe_put, event_type, data or {})

    # 正在运行中的工具（tc_id -> (name, start_monotonic)），供 15s 心跳下发真实已用秒数
    running_tools: dict[str, tuple[str, float]] = {}
    running_tools_lock = threading.Lock()

    def _tool_start(tc_id, name, args):
        with running_tools_lock:
            running_tools[tc_id] = (name, time.monotonic())
        tools.on_start(name, args)
        if evidence is not None:
            evidence.on_start(tc_id, name, args)
        _emit_threadsafe("tool_start", {"tool_call_id": tc_id, "name": name, "args": args})

    def _tool_complete(tc_id, name, args, result):
        with running_tools_lock:
            running_tools.pop(tc_id, None)
        # 证据收集与 SSE 推送解耦：队列满丢事件不影响完整性判定。
        with partial_lock:
            hard_timed_out = bool(partial_state.get("hard_timeout_hit"))
        tools.on_complete(name, args, result, count_search=not hard_timed_out)
        if evidence is not None:
            evidence.on_complete(tc_id, name, args, result)
        if request_task_id and soft_budget_limit and agent_holder:
            soft_budget_mod.sync_tokens(request_task_id, _read_agent_tokens(agent_holder[-1]))
        preview = ""
        if isinstance(result, str):
            preview = result[:300]
        elif isinstance(result, (list, dict)):
            preview = _json.dumps(result, ensure_ascii=False)[:300]
        _emit_threadsafe("tool_complete", {
            "tool_call_id": tc_id, "name": name, "result_preview": preview,
        })
        # 后台背调刚启动：补一条 job_attached，前端据此把 task 面板挂进当前气泡，
        # 不必解析被截断的 result_preview（工单 §4-B1）。
        if name == "osint_job_start":
            attached = _parse_osint_job_attachment(result)
            if attached:
                _emit_threadsafe("job_attached", attached)

    _MAX_AGENT_RETRIES = 2
    cancel_event = threading.Event()  # 客户端断连时置位，阻止重试继续浪费 token

    # ── 未完成报告（P0-5）───────────────────────────────────────────────
    partial_lock = threading.Lock()
    # 只写一次（超时分支与 finally 都会尝试）；W12：finalizing=True 表示
    # 正常回答正在落库，此时任何「未完成报告」都不能再写第二条历史。
    partial_state = {"saved": False, "finalizing": False}
    delivered = {"ok": False}          # 正常回答是否已落库并下发

    def _save_partial(reason: str) -> tuple[str | None, int | None]:
        """把「未完成报告」写进历史（幂等）。没有完成的工具调用则不写。"""
        if not tools.has_completed():
            return None, None
        with partial_lock:
            # 正常回答已经交付、或正在落库：不能再补写「未完成报告」
            # （审计 P1-1 / W12：超时分支可能在 _finalize 写库期间并发进来）。
            if delivered["ok"] or partial_state["saved"] or partial_state["finalizing"]:
                return None, None
            partial_state["saved"] = True
        text = build_partial_report(reason, tools, evidence)
        conv_id = None
        try:
            conv = chat_memory.save_with_context(
                company_id=cid, library_id=payload.library_id, query=query,
                response=text, customer_id=payload.customer_id,
                context=payload.context or "", skill=current_skill or "",
                partial=True, retain_to_memory=False,
            )
            if conv:
                conv_id = conv.get("id")
        except Exception:
            _log.exception("save partial report failed")
        return text, conv_id

    def _emit_partial_response(text: str | None, conv_id: int | None) -> None:
        """把未完成报告作为 response 事件下发（前端据此显示半成品）。"""
        if not text:
            _emit_threadsafe("error", {"message": "Agent 未能产出结果，请稍后重试。"})
            return
        _emit_threadsafe("response", {
            "text": text,
            "elapsed_sec": 0.0,
            "conversation_id": conv_id,
            "partial": True,
        })

    def _summarize_after_tools(reason: str) -> str | None:
        """工具已跑过：只基于已有结果做**一次**总结（工具禁用，不重跑）。"""
        _emit_threadsafe("thinking", {"message": "正在根据已完成的工具结果整理答复..."})
        try:
            agent = create_agent(
                ephemeral_system_prompt=skill_hint,
                skill_name=current_skill,
                enabled_toolsets=[],
            )
            agent_holder.clear()
            agent_holder.append(agent)
            if cancel_event.is_set():
                return None
            sum_start = time.monotonic()
            text = agent.chat(build_summary_prompt(query, tools))
            usage_module.record_agent_usage(
                agent,
                company_id=cid,
                skill=_resolve_usage_skill(current_skill, context=payload.context or "", tools_tracker=tools),
                duration_ms=int((time.monotonic() - sum_start) * 1000),
            )
            if text and not cancel_event.is_set():
                return text
        except Exception:
            _log.exception("总结调用失败（已有工具结果）")
        return None

    def _finish_after_tools(reason: str) -> str | None:
        """工具已跑过时的收尾：先试一次总结，不行就落未完成报告。

        总结成功也按 partial 落库/下发（审计 P2-3）：它是凭部分工具结果整理的
        半成品，不是本轮 Agent 的最终回答，不能进长期记忆。
        """
        summary = _summarize_after_tools(reason)
        if summary:
            # 确保用户明确看到哪一步超时/未完成、哪些结论未核实，不补编内容
            if reason and reason not in summary:
                summary = (
                    f"⚠️ 说明：{reason}，以下内容仅基于已完成步骤的结果整理，"
                    f"未完成步骤涉及的信息尚未核实。\n\n{summary}"
                )
            return _finalize(summary, 0.0, partial=True)
        text, conv_id = _save_partial(reason)
        _emit_partial_response(text, conv_id)
        return None

    def _finalize(result: str, elapsed: float, *, partial: bool = False) -> str | None:
        """收尾：门禁判定 → 保存历史 → 下发 response 事件。

        partial=True 表示 result 是「凭已完成的工具结果整理的半成品」，
        保存时标 partial 并跳过长期记忆，下发时带 partial 标记（审计 P2-3）。
        """
        gate_result = None
        if document_task and request_task_id:
            try:
                if gate_required and result:
                    gate_result = _document_gate(
                        document_task, request_task_id, evidence,
                        request_scope=request_scope,
                        cache_evidence=cache_evidence,
                    )
                    if gate_result is not None:
                        if gate_result.status == "incomplete":
                            # 不通过时把原因作为回答下发，不报错也不给不完整结论。
                            result = format_incomplete_report(gate_result)
                        _emit_threadsafe("analysis_gate", {
                            "status": gate_result.status,
                            "files": gate_result.complete,
                            "cache_files": gate_result.cache_complete,
                            "missing": gate_result.missing,
                            "errors": gate_result.errors,
                            "skipped": gate_result.skipped,
                            "coverage_note": gate_result.coverage_note,
                        })
                elif result and cache_block and not gate_required:
                    result += (
                        f"\n\n（本次参考了 {len(cache_evidence)} 个文件的缓存摘要；"
                        "具体事实请以本次读取为准。）"
                    )
            finally:
                # 读到哪些就预热哪些（不依赖门禁是否通过），再释放读记录。
                _warm_after_read(request_task_id, evidence, cid)
                release_read_coverage(request_task_id)
                release_doc_skip(request_task_id)
        elif not gate_required:
            # 没有门禁的普通请求：回调证据同样可以预热（有 task_id 时也读快照）。
            _warm_after_read(request_task_id, evidence, cid)

        lib_name = ""
        if payload.library_id:
            lib = library_module.get(payload.library_id, company_id=cid)
            if lib:
                lib_name = lib["name"]

        # 客户端已断连/已超时：迟到的回答不能再写进历史 —— 用户已经收到
        # 中止提示，存档后会被下一轮当上下文注入（复审 P1-21 残口）。
        if cancel_event.is_set():
            return None

        # W12：从这里到落库完成，超时分支/finally 的 _save_partial 必须让路，
        # 否则「落库期间断开」会写出两条历史（正常回答 + 未完成报告）。
        with partial_lock:
            partial_state["finalizing"] = True

        # 交付前制裁兜底（工单 P0-C）：与同步端点同一规则。
        if result:
            result = _ensure_sanctions_section(
                query=query, response=result,
                skill=current_skill or "", tools=tools,
            )
            result = _ensure_search_failure_notice(result, tools)
            result = _append_soft_budget_notice(result, request_task_id)

        # W10：先剥 trade-json 围栏，再入库并推 SSE（失败静默为纯文本）
        reply_text = result or "Agent 返回了空响应。"
        reply_blocks = None
        try:
            reply_text, reply_blocks = parse_trade_json_blocks(reply_text)
        except Exception:
            reply_blocks = None

        # 先保存对话，再发送响应 —— 确保前端能拿到 conversation_id 做评分
        conv_id = None
        try:
            conv = chat_memory.save_with_context(
                company_id=cid, library_id=payload.library_id,
                query=query, response=reply_text,
                library_name=lib_name,
                customer_id=payload.customer_id,
                files_read=([{"file": path, "status": "complete"} for path in gate_result.complete]
                            if gate_result else None),
                context=payload.context or "",
                skill=current_skill or "",
                blocks=reply_blocks,
                partial=partial,
                retain_to_memory=not partial,
            )
            if conv:
                conv_id = conv.get("id")
                # 正常回复落库后在后台非阻塞触发记忆识别，任何异常不影响流式响应
                if conv_id and not partial:
                    try:
                        from trade.memory_curation import schedule_curation

                        schedule_curation(cid, int(conv_id))
                    except Exception:
                        _log.warning("memory_curation 调度失败", exc_info=True)
        except Exception as exc:
            _log.exception("save_with_context failed in stream")
            # 不能静默：回答能显示但 conversation_id 为空，评分/引用链路
            # 会断，用户却不知道（审计 P2-33）。发一条警告事件让前端提示。
            _emit_threadsafe("warning", {
                "message": f"对话已回复，但保存到历史失败（{type(exc).__name__}），"
                           "本轮无法评分或后续引用。",
            })

        resp_payload = {
            "text": reply_text,
            "elapsed_sec": round(elapsed, 1),
            "conversation_id": conv_id,
        }
        if _is_length_truncated(agent_holder[-1] if agent_holder else None):
            resp_payload["truncated"] = True
        if reply_blocks:
            resp_payload["blocks"] = reply_blocks
        if partial:
            resp_payload["partial"] = True
        # 先置 delivered 再发 response（审计 P1-1）：反过来的话，事件循环
        # 可能先取到 response、break 进 finally，此时 delivered 仍为 False，
        # finally 会再写一条「客户端断开」的未完成报告。
        delivered["ok"] = True
        _emit_threadsafe("response", resp_payload)
        return result

    def _run_agent() -> str | None:
        last_error = ""
        for attempt in range(_MAX_AGENT_RETRIES + 1):
            # 客户端已断连，立即停止重试循环
            if cancel_event.is_set():
                _log.info("Agent cancelled by client disconnect, attempt %d", attempt + 1)
                return None
            try:
                if attempt == 0:
                    _emit_threadsafe("thinking", {"message": "正在分析问题..."})
                else:
                    _emit_threadsafe("thinking", {"message": f"正在重试（第 {attempt} 次）..."})
                agent = create_agent(
                    tool_start_callback=_tool_start,
                    tool_complete_callback=_tool_complete,
                    ephemeral_system_prompt=skill_hint,
                    skill_name=current_skill,
                    run_budget_seconds=_sync_run_budget(),
                )
                agent_holder.clear()
                agent_holder.append(agent)
                # 守卫不可用时不允许跑工具（与同步端点一致）
                from trade.bootstrap import tool_guard_chat_block_reason

                block_reason = tool_guard_chat_block_reason()
                if block_reason:
                    _emit_threadsafe("error", {"message": block_reason})
                    return None
                # 断连/超时发生在构造期间：别再启动这一轮
                if cancel_event.is_set():
                    return None
                start = time.time()
                attempt_start = time.monotonic()
                # 问题 2-C：单工具硬超时监视线程（网页抓取/浏览器/搜索等按配置设上限）
                from trade.tool_timeouts import resolve_tool_timeout

                tool_timeout_hit: list[tuple[str, float]] = []
                watchdog_stop = threading.Event()

                def _tool_timeout_watchdog(stop_ev, hit_list, target_agent) -> None:
                    while not stop_ev.wait(_TOOL_WATCHDOG_POLL_SECONDS):
                        if cancel_event.is_set():
                            return
                        with running_tools_lock:
                            snap = list(running_tools.values())
                        now_m = time.monotonic()
                        for t_name, t_start in snap:
                            limit_s = resolve_tool_timeout(t_name)
                            if limit_s is not None and (now_m - t_start) >= limit_s:
                                hit_list.append((t_name, limit_s))
                                with partial_lock:
                                    partial_state["hard_timeout_hit"] = True
                                _log.warning(
                                    "Tool %s exceeded hard timeout %.1fs; aborting agent",
                                    t_name, limit_s,
                                )
                                _abort_running_agent(target_agent)
                                return

                watchdog_thread = threading.Thread(
                    target=_tool_timeout_watchdog,
                    args=(watchdog_stop, tool_timeout_hit, agent),
                    name="trade-tool-timeout-watchdog",
                    daemon=True,
                )
                watchdog_thread.start()
                # 同同步端点：把公司身份绑进本次 agent 调用的上下文。
                try:
                    with bind_company(
                        cid, payload.customer_id,
                        user_paths=user_paths,
                    ), bind_tool_evidence(
                        # 动态供应：osint_fact_save 在 agent 运行中调用，要看到
                        # 此刻已完成工具的参数/结果（P1-D 来源核验）
                        lambda: [
                            f"{item.get('detail', '')} {item.get('preview', '')}"
                            for item in tools.snapshot()
                        ],
                    ):
                        if request_task_id and callable(getattr(agent, "run_conversation", None)):
                            result = agent.run_conversation(full_query, task_id=request_task_id)["final_response"]
                        else:
                            result = agent.chat(full_query)
                finally:
                    watchdog_stop.set()
                    watchdog_thread.join(timeout=1.0)
                    if tool_timeout_hit:
                        with running_tools_lock:
                            running_tools.clear()
                    # 断连/失败同样记账：本次尝试的 token 已经花掉了（审计 P1-16）
                    usage_module.record_agent_usage(
                        agent,
                        company_id=cid,
                        skill=_resolve_usage_skill(current_skill, context=payload.context or "", tools_tracker=tools),
                        duration_ms=int((time.monotonic() - attempt_start) * 1000),
                    )
                elapsed = time.time() - start

                # 命中单工具硬超时：基于已完成工具结果降级作答并标记 partial=True
                if tool_timeout_hit:
                    hit_name, hit_limit = tool_timeout_hit[0]
                    reason = f"{hit_name} 超时（{int(hit_limit)} 秒）"
                    if tools.has_completed():
                        return _finish_after_tools(reason)
                    return _finalize(
                        f"⚠️ {reason}，此前尚无已完成的工具结果，相关结论尚未核实，请缩小范围后重试。",
                        elapsed,
                        partial=True,
                    )

                if not result:
                    # 空响应：本轮已经跑过工具 → 不再整轮重跑（会重复执行工具），
                    # 只基于已有结果做一次总结；总结也失败则落未完成报告。
                    if tools.has_completed():
                        return _finish_after_tools("Agent 返回空响应")
                    if attempt < _MAX_AGENT_RETRIES:
                        if cancel_event.is_set():
                            return None
                        _log.warning("Agent returned empty in stream, retry %d/%d", attempt + 1, _MAX_AGENT_RETRIES)
                        time.sleep(2 ** attempt)
                        continue
                    # 审计 P2-15：重试耗尽后仍为空响应，按失败处理，绝不作为正常回答入库及长期记忆
                    _emit_threadsafe("error", {"message": "Agent 返回了空响应，请稍后重试。"})
                    return None

                return _finalize(result, elapsed)
            except ImportError as exc:
                _log.error("AI Agent 模块导入失败 (stream): %s", exc, exc_info=True)
                _emit_threadsafe("error", {"message": "AI Agent 模块未加载。"})
                return None
            except RuntimeError as e:
                last_error = str(e)
                from trade.helpers import ProviderConfigError

                # 确定性配置缺失（未配模型/缺 Key）不重试，立即向前端发 error 事件
                if isinstance(e, ProviderConfigError):
                    _emit_threadsafe("error", {"message": last_error})
                    return None
                # 已经跑过工具：重跑整轮会重复执行工具，只做一次总结
                if tools.has_completed():
                    return _finish_after_tools(f"Agent 报错：{e}")
                if attempt < _MAX_AGENT_RETRIES and not cancel_event.is_set():
                    _log.warning("Agent RuntimeError in stream, retry %d/%d: %s", attempt + 1, _MAX_AGENT_RETRIES, e)
                    time.sleep(2 ** attempt)
                    continue
                _emit_threadsafe("error", {"message": last_error})
                return None
            except Exception as e:
                if locals().get("tool_timeout_hit"):
                    hit_name, hit_limit = tool_timeout_hit[0]
                    reason = f"{hit_name} 超时（{int(hit_limit)} 秒）"
                    if tools.has_completed():
                        return _finish_after_tools(reason)
                    return _finalize(
                        f"⚠️ {reason}，此前尚无已完成的工具结果，相关结论尚未核实，请缩小范围后重试。",
                        0.0,
                        partial=True,
                    )
                last_error = str(e) or f"Agent stream failed (attempt {attempt + 1})"
                _log.exception("Agent stream failed (attempt %d/%d)", attempt + 1, _MAX_AGENT_RETRIES)
                if tools.has_completed():
                    return _finish_after_tools(f"Agent 异常：{e}")
                if attempt < _MAX_AGENT_RETRIES and not cancel_event.is_set():
                    time.sleep(2 ** attempt)
                    continue
                _emit_threadsafe("error", {"message": f"⚠️ {last_error}"})
                return None
            except BaseException as e:
                # Hermes 可能以 BaseException 结束 —— 例如 hermes_bootstrap 的
                # RelaunchExit 继承 SystemExit（它会把 server.py 重新 exec 到 Hermes
                # 自带的 store python，而那里没有 trade 包）。`except Exception` 抓不到
                # 这类异常，agent 线程会静默死亡：前端既收不到 response 也收不到 error，
                # 只能落兜底文案「Agent 未返回有效回复」（客户机实测，2026-10-08）。
                # 它也不是瞬时故障，重试无意义，如实上报即可。
                _log.error(
                    "Agent terminated with %s: %s", type(e).__name__, e, exc_info=True
                )
                _emit_threadsafe(
                    "error",
                    {"message": f"⚠️ Agent 异常终止（{type(e).__name__}）：{e}"},
                )
                return None
        _emit_threadsafe("error", {"message": "Agent 重试耗尽，请稍后重试。"})
        return None

    async def _event_stream():
        def _sse(ev_type: str, payload: dict) -> str:
            return f"event: {ev_type}\ndata: {_json.dumps(payload, ensure_ascii=False)}\n\n"

        agent_task = loop.run_in_executor(None, _run_agent)
        # 30 分钟 Agent 兜底超时 — 网站诊断等长任务也应在 30min 内完成
        # 超时后发 error 事件并取消 agent，防止永久挂起
        deadline = time.time() + _STREAM_DEADLINE_SECONDS
        timed_out = {"value": False}
        terminal_emitted = False
        try:
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    # 直接 yield，不能走 _emit_threadsafe：那条路径要等下一轮事件循环
                    # 才往队列里 put，而这里紧接着就 break，队列里的 error 永远不会被
                    # 取到（历史 bug —— 超时后用户只看到「未返回有效回复」，既不知道
                    # 是超时、也不知道任务已被中止）。
                    _log.error("Agent stream exceeded %.0fs deadline; aborting", _STREAM_DEADLINE_SECONDS)
                    timed_out["value"] = True
                    # 已跑过工具 → 留下未完成报告（partial=true），别让证据消失。
                    # SQLite 写入放到线程里，别在 async 生成器里同步阻塞事件循环。
                    partial_text, _conv_id = await asyncio.to_thread(
                        _save_partial, "超过 30 分钟自动中止",
                    )
                    message = "⏰ Agent 执行超过 30 分钟，已自动中止。请简化问题或联系支持。"
                    if partial_text:
                        message = f"{message}\n\n{partial_text}"
                    yield _sse("error", {"message": message})
                    break
                try:
                    # 取心跳间隔（默认 15s）与剩余 deadline 的较小值，确保 deadline 到期时能及时触发
                    wait_sec = min(_HEARTBEAT_INTERVAL_SECONDS, remaining)
                    ev_type, ev_data = await asyncio.wait_for(event_queue.get(), timeout=wait_sec)
                except TimeoutError:
                    if agent_task.done():
                        # 任务已结束、队列里却没有终止事件 —— 说明它是异常收场的。
                        # 不取 exception() 会让失败彻底静默（还会打出
                        # "Future exception was never retrieved" 警告），
                        # 前端只能落到兜底文案。取出来即当作 error 下发。
                        if not agent_task.cancelled():
                            exc = agent_task.exception()
                            if exc is not None:
                                _log.error("Agent task died without emitting: %r", exc)
                                yield _sse("error", {
                                    "message": f"⚠️ Agent 失败（{type(exc).__name__}）：{exc}"
                                })
                        break
                    yield ": ping\n\n"
                    # 长工具运行期间每 15 秒推送一次真实已用秒数（不报估计剩余时间或百分比）
                    with running_tools_lock:
                        active_snap = list(running_tools.items())
                    now_mono = time.monotonic()
                    for active_tc_id, (active_name, start_mono) in active_snap:
                        yield _sse("tool_progress", {
                            "tool_call_id": active_tc_id,
                            "name": active_name,
                            "elapsed_s": int(max(0.0, now_mono - start_mono)),
                        })
                    continue

                if ev_type in ("response", "error"):
                    terminal_emitted = True
                yield _sse(ev_type, ev_data)
                if ev_type in ("response", "error"):
                    break
        finally:
            # 客户端断连 / 超时 / 异常 → 先发取消信号让 Agent 线程退出重试循环，
            # 再尽力中断它：Future.cancel() 停不掉线程里正在跑的工具调用，
            # 只有 Hermes 的 interrupt() 能让工具侧看到中断位（审计 P1-21）。
            cancel_event.set()
            if not agent_task.done():
                # 已收到终止事件（response/error）说明 Agent 已收尾，只是 to_thread Future
                # 在当前事件循环 tick 尚未标为 done()，此时不再误触发 _abort_running_agent。
                if not terminal_emitted:
                    _abort_running_agent(agent_holder[0] if agent_holder else None)
                    agent_task.cancel()
                try:
                    await agent_task
                except (asyncio.CancelledError, Exception):
                    pass
            # 线程里的 release 可能赶在 error 事件之后才执行；这里兜底一次，
            # 保证流结束（异常/断连/超时）时跳过集合与软预算状态一定被释放。
            if document_task and request_task_id:
                try:
                    release_read_coverage(request_task_id)
                    release_doc_skip(request_task_id)
                except Exception:
                    _log.exception("release read coverage / doc skip failed")
            if request_task_id and soft_budget_limit:
                try:
                    soft_budget_mod.release(request_task_id)
                except Exception:
                    _log.exception("release soft budget failed")
            # 没有正常下发回答（超时 / 断连 / 用户停止 / Agent 报错）但已有
            # 工具结果 → 补一份未完成报告进历史（幂等：超时分支可能已写过）。
            if not delivered["ok"]:
                reason = (
                    "超过 30 分钟自动中止"
                    if timed_out["value"]
                    else "客户端断开或用户停止"
                )
                await asyncio.to_thread(_save_partial, reason)
            yield "event: done\ndata: {}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
        },
    )
