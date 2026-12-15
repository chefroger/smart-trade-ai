"""M8（L3）：客户历史结论摘要（memory_decisions）存取、中文 LIKE 检索与作废屏蔽。"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import time
from datetime import datetime
from typing import Any

from trade.database import begin_immediate, get_connection
from trade.privacy_terms import contains_sensitive_terms

_log = logging.getLogger(__name__)

_SUMMARY_MAX = 80
_QUOTE_MAX = 300
_MIN_DECISION_QUOTE_CHARS = 6
_MEANINGFUL_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_ALNUM_TOKEN_RE = re.compile(r"[A-Za-z0-9]{2,}")
_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?%?")
# T1（原 A1）：中文比例/折数/量词数字表达式（不含「一般/一致/一定」等非数词成语）
_CN_NUM_TOKEN_RE = re.compile(
    r"一半|半价"
    r"|[一二两三四五六七八九十]+(?:[一二三四五六七八九])?[成折倍]"
    r"|[一二两三四五六七八九十百千万]+(?:万|千|百|个|套|件|箱|台|条|批|天|周|月|年|元|块|美元|欧元|人民币|pcs)",
    re.IGNORECASE,
)

# 仅靠极泛化连接/客套词组不得通过 quote 词组重合守卫
_STOP_CJK_BIGRAMS = frozenset({
    "同意", "确认", "客户", "我们", "我方", "对方", "已经", "可以", "采用",
    "安排", "进行", "后续", "目前", "相关", "继续", "决定", "方案", "要求",
    "问题", "情况", "表示", "沟通", "说明", "计划", "准备", "需要",
})
_STOP_EN_TOKENS = frozenset({
    "we", "to", "of", "in", "on", "at", "by", "or", "is", "be", "as", "an",
    "it", "for", "and", "the", "our", "you", "your", "will", "with", "that",
    "this", "from", "have", "been", "are", "was", "were", "not", "but", "all",
    "can", "has", "had", "may", "per", "they", "their", "them",
})

# T1（原 A1）结构性主防线：涉及价格/让步/运费/费用承担/赔付/付款/交期等交易条款语义的结论，
# 一律降为「待确认」（不自动注入 AI，须人工确认），与第一轮交易条款红线对齐
_TRADE_TERM_KEYWORDS_CJK = (
    # 价格与财务让步
    "价格", "定价", "报价", "售价", "单价", "总价", "金额", "货款", "账款",
    "降价", "涨价", "调价", "下调", "折扣", "打折", "折让", "让利", "优惠",
    "返利", "减免", "免费", "半价", "抹零",
    # 运费与费用承担
    "运费", "包邮", "免运", "费用", "杂费", "税费", "清关费", "保险费", "承担",
    # 赔付、退款与违约
    "赔付", "赔偿", "补偿", "退款", "退还", "退货款", "扣款", "罚款", "违约金", "索赔",
    "质保", "保修",
    # 付款与账期
    "付款", "结款", "结算", "定金", "订金", "尾款", "预付", "账期", "赊账",
    "信用证", "分期", "全款", "佣金",
    # 交期与贸易条款（与第一轮 7 大交易条款槽位对齐）
    "交期", "货期", "船期", "装运期", "起订量",
    "贸易术语", "装运港", "出货港",
)
_TRADE_TERM_KEYWORDS_EN_RE = re.compile(
    r"\b(?:prices?|pricing|discounts?|freights?|shipping\s+(?:costs?|fees?)|free\s+shipping|"
    r"compensations?|refunds?|penalt(?:y|ies)|payments?|deposits?|l/c|t/t|"
    r"fob|cif|ddp|exw|moq|lead\s+times?|delivery\s+times?|warrant(?:y|ies)|incoterms?|"
    r"rebates?|waiv(?:e|ed|ing)|costs?|fees?|charges?|credit\s+terms?|net\s+\d+)\b",
    re.IGNORECASE,
)


def _cjk_bigrams(text: str) -> set[str]:
    """提取文本中全部连续双字中文词组（排除纯泛化客套停用词组）。"""
    out: set[str] = set()
    for run in _CJK_RUN_RE.findall(text):
        for idx in range(len(run) - 1):
            bg = run[idx : idx + 2]
            if bg not in _STOP_CJK_BIGRAMS:
                out.add(bg)
    return out


def _is_grounded_decision_quote(summary: str, quote: str) -> bool:
    """T1（原 A1）：校验 AI 结论的 quote 是否具备足够信息量且与 summary 有词组级实质重合。"""
    if len(_MEANINGFUL_CHAR_RE.findall(quote)) < _MIN_DECISION_QUOTE_CHARS:
        return False
    # 优先要求中文连续双字非停用词组至少重合 1 组（防「同」「意」散字托底编造）
    sum_bg = _cjk_bigrams(summary)
    quo_bg = _cjk_bigrams(quote)
    if sum_bg & quo_bg:
        return True
    # 英文/数字词（≥2 字符且非纯虚词）至少重合 1 个
    sum_alnum = {t.lower() for t in _ALNUM_TOKEN_RE.findall(summary) if t.lower() not in _STOP_EN_TOKENS}
    quo_alnum = {t.lower() for t in _ALNUM_TOKEN_RE.findall(quote) if t.lower() not in _STOP_EN_TOKENS}
    return bool(sum_alnum & quo_alnum)


def _numbers_grounded_in_quote(summary: str, quote: str) -> bool:
    """T1（原 A1）：校验 summary 中的阿拉伯数字/百分比与中文比例/折数/量词数字均在 quote 中有出处。"""
    sum_nums = _NUMBER_TOKEN_RE.findall(summary)
    if sum_nums:
        quo_nums = set(_NUMBER_TOKEN_RE.findall(quote))
        for num in sum_nums:
            # 含百分号的数字必须以相同百分号形式出现；纯数字须精确出现在 quote 的数字集合中
            if num not in quo_nums:
                return False
    # 中文比例/折数/量词数字（如「一半」「三成」「五折」「十天」）亦须在 quote 中出现
    sum_cn_nums = _CN_NUM_TOKEN_RE.findall(summary)
    if sum_cn_nums:
        quo_lower = quote.lower()
        for cn_num in sum_cn_nums:
            if cn_num.lower() not in quo_lower:
                return False
    return True


def _contains_trade_term_keywords(summary: str) -> bool:
    """T1（原 A1）：判断结论摘要是否涉及交易条款/价格让步/费用承担/赔付/交期等须人工确认事项。"""
    if any(kw in summary for kw in _TRADE_TERM_KEYWORDS_CJK):
        return True
    return bool(_TRADE_TERM_KEYWORDS_EN_RE.search(summary))


def decisions_available() -> bool:
    """探测 memory_decisions 表是否已存在（缺表时优雅降级，不阻断主流程）。"""
    conn = None
    try:
        conn = get_connection()
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_decisions'"
        ).fetchone()
        return row is not None
    except (sqlite3.Error, OSError):
        return False
    finally:
        if conn is not None:
            conn.close()


def decision_fingerprint(company_id: int, customer_id: int, summary: str) -> str:
    """计算历史结论去重指纹：与 fact_fingerprint 同口径不绑定公司/客户 ID，避免跨机导入重编号失配。"""
    from trade.profile import norm

    _ = (company_id, customer_id)  # 唯一索引本身已按 (customer_id, fingerprint) 作用域隔离
    payload = f"dec:{norm(summary)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _make_decision_suppression_fp(
    company_id: int,
    source_type: str,
    source_ref: int | None,
    quote_or_summary: str,
) -> str:
    """按来源（chat / email）计算屏蔽指纹，防同对话或同邮件作废后再次生成。"""
    from trade.memory_curation import (
        make_email_suppression_fingerprint,
        make_suppression_fingerprint,
    )

    ref_id = int(source_ref or 0)
    if source_type == "email":
        return make_email_suppression_fingerprint(company_id, ref_id, quote_or_summary)
    return make_suppression_fingerprint(company_id, ref_id, quote_or_summary)


def ingest_ai_decision(
    *,
    company_id: int,
    customer_id: int,
    summary: str,
    source_type: str = "chat",
    source_ref: int | None = None,
    source_quote: str = "",
    happened_at: str | None = None,
    force_pending: bool = False,
) -> str:
    """写入一条 AI 识别出的客户历史业务结论。

    返回：'inserted' | 'duplicate' | 'suppressed' | 'dropped'。
    含家庭称谓硬红线拦截、屏蔽指纹检查与活跃行指纹去重；DB 异常降级不抛穿。
    """
    clean_summary = str(summary or "").strip()[:_SUMMARY_MAX]
    clean_quote = str(source_quote or "").strip()[:_QUOTE_MAX]
    if not clean_summary:
        return "dropped"
    # 家庭称谓与礼物/回扣红线：绝不写入结论库（亦绝不进导出包与 AI 注入）
    if contains_sensitive_terms(f"{clean_summary} {clean_quote}"):
        return "dropped"
    # T6-1：收紧 source_type="manual" 豁免后门（全仓无生产调用方），所有来源统一走防编造与条款门控
    src_type = source_type if source_type in ("chat", "email", "manual") else "chat"
    if not _is_grounded_decision_quote(clean_summary, clean_quote):
        return "dropped"
    if not _numbers_grounded_in_quote(clean_summary, clean_quote):
        return "dropped"
    if not decisions_available():
        return "dropped"

    # T1（原 A1）交易条款语义 + T2（原 B1）来信方向门控（force_pending）一律降级「待确认」
    init_status = (
        "待确认"
        if force_pending or _contains_trade_term_keywords(clean_summary)
        else "生效"
    )
    # C10（M8-3）：检查屏蔽指纹（同时按 summary 与 quote 双口径查，同对话/同邮件换 quote 不复活；换源仍可入库）
    if src_type in ("chat", "email") and source_ref is not None:
        try:
            from trade.memory_curation import is_suppressed

            sup_candidates = {
                _make_decision_suppression_fp(company_id, src_type, source_ref, clean_summary),
            }
            if clean_quote:
                sup_candidates.add(
                    _make_decision_suppression_fp(company_id, src_type, source_ref, clean_quote)
                )
            if any(is_suppressed(company_id, "decision", sfp) for sfp in sup_candidates):
                return "suppressed"
        except Exception:
            pass

    from trade.profile import norm as _profile_norm

    fp = decision_fingerprint(company_id, customer_id, clean_summary)
    norm_summary = _profile_norm(clean_summary)
    legacy_fp = hashlib.sha256(
        f"dec:{int(company_id)}:{int(customer_id)}:{norm_summary}".encode()
    ).hexdigest()[:32]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    hap = str(happened_at or "").strip()[:19] or now

    conn = None
    try:
        conn = get_connection()
        begin_immediate(conn)
        # C11（M8-4）：校验 customer_id 归属当前 company_id，防止跨公司错挂
        owner = conn.execute(
            "SELECT 1 FROM customers WHERE id = ? AND company_id = ?",
            (customer_id, company_id),
        ).fetchone()
        if owner is None:
            conn.rollback()
            _log.warning(
                "memory_decisions 拒绝跨公司写入 company=%s customer=%s",
                company_id, customer_id,
            )
            return "dropped"
        # C9（M8-2）：双口径查重（兼容历史旧指纹 + 归一化 summary 比对，避免存量旧行重复生效）
        existing_rows = conn.execute(
            "SELECT id, fingerprint, summary FROM memory_decisions "
            "WHERE company_id = ? AND customer_id = ? AND status <> '已作废'",
            (company_id, customer_id),
        ).fetchall()
        for er in existing_rows:
            if (
                er["fingerprint"] in (fp, legacy_fp)
                or _profile_norm(str(er["summary"] or "")) == norm_summary
            ):
                conn.commit()
                return "duplicate"
        conn.execute(
            "INSERT INTO memory_decisions ("
            "company_id, customer_id, source_type, source_ref, summary, source_quote, "
            "happened_at, status, fingerprint, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                company_id, customer_id, src_type, source_ref,
                clean_summary, clean_quote, hap, init_status, fp, now, now,
            ),
        )
        conn.commit()
        return "inserted"
    except sqlite3.IntegrityError:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return "duplicate"
    except (sqlite3.Error, OSError):
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        _log.warning("memory_decisions 写入失败 customer=%s", customer_id, exc_info=True)
        return "dropped"
    finally:
        if conn is not None:
            conn.close()


def _escape_like(text: str) -> str:
    """转义 LIKE 通配符，防止用户输入 % / _ 导致全表误匹配。"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_decisions(
    customer_id: int,
    *,
    company_id: int,
    query: str = "",
    status: str = "生效",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """查询客户的历史结论摘要；支持中文子串 LIKE 实时检索（天然支持 2 字中文词）。"""
    if not decisions_available():
        return []
    lim = max(1, min(int(limit), 200))
    q = str(query or "").strip()
    conn = None
    try:
        conn = get_connection()
        sql = (
            "SELECT id, company_id, customer_id, source_type, source_ref, summary, "
            "source_quote, happened_at, status, created_at, updated_at "
            "FROM memory_decisions WHERE company_id = ? AND customer_id = ?"
        )
        params: list[Any] = [company_id, customer_id]
        if status == "visible":
            # 前端画像页展示全部未作废结论（待确认置顶，方便业务员一键确认或作废）
            sql += " AND status IN ('生效', '待确认')"
        elif status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        if q:
            like_pat = f"%{_escape_like(q)}%"
            sql += " AND (summary LIKE ? ESCAPE '\\' OR source_quote LIKE ? ESCAPE '\\')"
            params.extend([like_pat, like_pat])
        if status == "visible":
            sql += " ORDER BY CASE WHEN status = '待确认' THEN 0 ELSE 1 END, happened_at DESC, id DESC LIMIT ?"
        else:
            sql += " ORDER BY happened_at DESC, id DESC LIMIT ?"
        params.append(lim)
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    except (sqlite3.Error, OSError):
        return []
    finally:
        if conn is not None:
            conn.close()


# ==== M10 客户历史问题召回 ====

_HISTORY_CUES = re.compile(
    r"上次|之前|以前|当时|历史|上回|上月|上周|去年|还记得|为什么|怎么定的|"
    r"\b(?:last time|previously|earlier|history|remember|why|last week|last month)\b",
    re.I,
)
_QUESTION_FILLER = re.compile(
    r"为什么|有没有|怎么|什么|如何|哪[个次天]|客户|我们|他们|对方|是否|已经|"
    r"没有|关于|原因|当时|帮我|查[下询]|一下|[了的是没吗呢啊和与在把]"
)
_RECALL_WORDS = re.compile(r"[a-z0-9]+(?:[-./][a-z0-9]+)*")
_QUESTION_STOP = _STOP_EN_TOKENS | {"what", "how", "when", "did", "do", "about", "please", "us", "not"}


def recall_decisions(customer_id: int, *, company_id: int, question: str) -> list[dict[str, Any]] | None:
    """只为明确的历史问题检索。None 表示保持默认顺序，空列表表示没有可靠候选。"""
    text = question[:512].lower()
    # 普通聊天和关闭开关时保持原有最近两条的行为。
    if not text or not _HISTORY_CUES.search(text):
        return None
    topic = _QUESTION_FILLER.sub(" ", _HISTORY_CUES.sub(" ", text))
    # 明确的 ISO 日期匹配事件发生日，不当作产品型号。
    event_date = re.search(r"(?<![a-z0-9])\d{4}-\d{2}-\d{2}(?![a-z0-9])", topic)
    if event_date:
        topic = topic.replace(event_date[0], " ")
    words = _RECALL_WORDS.findall(topic)
    terms = [word for word in words if len(word) >= 2 and word not in _QUESTION_STOP]
    terms.extend(sorted(_cjk_bigrams(topic)))
    terms = list(dict.fromkeys(terms))[:12]
    # “上次怎么定的”没有主题，直接沿用最近两条。
    if not terms and not event_date:
        return None

    # 型号在候选截断前按整词核对，避免大量 AX-100 挤掉更早的 AX-10。
    codes = {word for word in terms if any(ch.isdigit() for ch in word)}
    predicates = []
    params = []
    for term in terms:
        # 中文直接检索原列，避免逐词重复拼接长引文和转换大小写。
        if term.isascii():
            predicates.append("(instr(lower(summary), ?) OR instr(lower(source_quote), ?))")
        else:
            predicates.append("(instr(summary, ?) OR instr(source_quote, ?))")
        params.extend((term, term))
    score = " + ".join(predicates) or "1"
    # 只拼接固定表达式，所有问题词均用参数绑定。
    filters = ["company_id=?", "customer_id=?", "status='生效'"]
    bindings = [*params, company_id, customer_id]
    # 用户指定日期时不返回其他日期的事件。
    if event_date:
        filters.append("substr(happened_at, 1, 10)=?")
        bindings.append(event_date[0])
    # 先由 SQLite 筛掉不含型号的记录，再核对边界，避免逐行调用 Python。
    if codes:
        first = next(i for i, word in enumerate(terms) if word in codes)
        filters.extend((predicates[first], "code_match(summary, source_quote)"))
        bindings.extend((terms[first], terms[first]))
    # 未提供型号时至少匹配一个主题词。
    elif terms:
        filters.append("(" + " OR ".join(predicates) + ")")
        bindings.extend(params)
    sql = (
        "SELECT id, source_type, source_ref, happened_at, summary, source_quote, "
        f"({score}) AS score FROM memory_decisions "
        f"WHERE {' AND '.join(filters)} ORDER BY score DESC, happened_at DESC, id DESC LIMIT 40"
    )
    deadline = time.monotonic() + 0.05
    conn = None
    try:
        conn = get_connection()
        conn.execute("PRAGMA busy_timeout=20")
        conn.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
        # 仅有型号约束的请求需要逐行核对完整编号。
        if codes:
            conn.create_function(
                "code_match", 2,
                lambda summary, quote: codes.issubset(_RECALL_WORDS.findall(f"{summary} {quote}".lower())),
            )
        rows = conn.execute(sql, bindings).fetchall()
    except (sqlite3.Error, OSError):
        # 超时、旧库缺表或读锁只跳过本次召回，绝不阻塞主聊天。
        _log.debug("历史结论召回不可用", exc_info=True)
        return []
    finally:
        # 无论超时还是正常返回都释放本次只读连接。
        if conn is not None:
            conn.close()

    seen = set()
    matches = []
    for row in rows:
        # 旧库的摘要和依据均需通过敏感内容过滤。
        if contains_sensitive_terms(f"{row['summary']} {row['source_quote']}"):
            continue
        source = (row["source_type"], row["source_ref"], None if row["source_ref"] else row["id"])
        # 同一原始事件最多占一个位置。
        if source in seen:
            continue
        seen.add(source)
        matches.append(dict(row))
        # 不占用交易条款与禁忌的画像预算。
        if len(matches) == 2:
            break
    return matches


def confirm_decision(
    decision_id: int,
    *,
    customer_id: int,
    company_id: int,
) -> dict[str, Any] | None:
    """确认一条待确认的历史结论并转为生效（已作废或不存在返回 None）。"""
    if not decisions_available():
        return None
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = None
    try:
        conn = get_connection()
        begin_immediate(conn)
        row = conn.execute(
            "SELECT * FROM memory_decisions "
            "WHERE id = ? AND company_id = ? AND customer_id = ?",
            (decision_id, company_id, customer_id),
        ).fetchone()
        # 不存在或已作废的结论不允许直接转正
        if not row or row["status"] == "已作废":
            conn.rollback()
            return None
        row_dict = dict(row)
        # T3 确认面复查敏感红线：直写脏行也不允许经确认接口转为生效
        if contains_sensitive_terms(
            f"{row_dict.get('summary') or ''} {row_dict.get('source_quote') or ''}"
        ):
            conn.rollback()
            return None
        # 已生效时幂等返回，仅在待确认状态执行更新
        if row_dict["status"] != "生效":
            conn.execute(
                "UPDATE memory_decisions SET status = '生效', updated_at = ? "
                "WHERE id = ? AND company_id = ? AND customer_id = ?",
                (now, decision_id, company_id, customer_id),
            )
            row_dict["status"] = "生效"
            row_dict["updated_at"] = now
        conn.commit()
        return row_dict
    except (sqlite3.Error, OSError):
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return None
    finally:
        if conn is not None:
            conn.close()


def confirm_all_pending_decisions(
    customer_id: int,
    *,
    company_id: int,
) -> int:
    """T1 配套批量确认：将该客户名下全部「待确认」历史结论批量转为「生效」，返回转正条数。"""
    if not decisions_available():
        return 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = None
    try:
        conn = get_connection()
        begin_immediate(conn)
        # T3 批量确认同样复查敏感红线，仅对非敏感待确认行转正
        pending_rows = conn.execute(
            "SELECT id, summary, source_quote FROM memory_decisions "
            "WHERE company_id = ? AND customer_id = ? AND status = '待确认'",
            (company_id, customer_id),
        ).fetchall()
        safe_ids = [
            int(r["id"]) for r in pending_rows
            if not contains_sensitive_terms(
                f"{r['summary'] or ''} {r['source_quote'] or ''}"
            )
        ]
        confirmed = 0
        for did in safe_ids:
            cur = conn.execute(
                "UPDATE memory_decisions SET status = '生效', updated_at = ? "
                "WHERE id = ? AND company_id = ? AND customer_id = ? AND status = '待确认'",
                (now, did, company_id, customer_id),
            )
            confirmed += int(cur.rowcount or 0)
        conn.commit()
        return confirmed
    except (sqlite3.Error, OSError):
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return 0
    finally:
        if conn is not None:
            conn.close()


def void_decision(
    decision_id: int,
    *,
    customer_id: int,
    company_id: int,
) -> dict[str, Any] | None:
    """作废一条历史结论并写入屏蔽指纹，防止同对话/同邮件重复生成。"""
    if not decisions_available():
        return None
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = None
    row_dict: dict[str, Any] | None = None
    try:
        conn = get_connection()
        begin_immediate(conn)
        row = conn.execute(
            "SELECT * FROM memory_decisions "
            "WHERE id = ? AND company_id = ? AND customer_id = ?",
            (decision_id, company_id, customer_id),
        ).fetchone()
        if not row:
            conn.rollback()
            return None
        row_dict = dict(row)
        conn.execute(
            "UPDATE memory_decisions SET status = '已作废', updated_at = ? "
            "WHERE id = ? AND company_id = ? AND customer_id = ?",
            (now, decision_id, company_id, customer_id),
        )
        conn.commit()
        row_dict["status"] = "已作废"
        row_dict["updated_at"] = now
    except (sqlite3.Error, OSError):
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        return None
    finally:
        if conn is not None:
            conn.close()

    # C10（M8-3）：写入屏蔽指纹（绑定归一化 summary 与原 quote 双口径，防同对话/同邮件换 quote 复活）
    if row_dict and row_dict.get("source_type") in ("chat", "email") and row_dict.get("source_ref") is not None:
        try:
            from trade.memory_curation import add_suppression

            src_t = str(row_dict["source_type"])
            src_r = int(row_dict["source_ref"])
            sum_txt = str(row_dict.get("summary") or "").strip()
            quo_txt = str(row_dict.get("source_quote") or "").strip()
            for txt in {t for t in (sum_txt, quo_txt) if t}:
                add_suppression(
                    company_id, "decision",
                    _make_decision_suppression_fp(company_id, src_t, src_r, txt),
                )
        except Exception:
            pass
    return row_dict
