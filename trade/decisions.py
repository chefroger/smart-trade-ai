"""M8（L3）：客户历史结论摘要（memory_decisions）存取、中文 LIKE 检索与作废屏蔽。"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from datetime import datetime
from typing import Any

from trade.database import begin_immediate, get_connection
from trade.privacy_terms import contains_family_terms

_log = logging.getLogger(__name__)

_SUMMARY_MAX = 80
_QUOTE_MAX = 300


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
) -> str:
    """写入一条 AI 识别出的客户历史业务结论。

    返回：'inserted' | 'duplicate' | 'suppressed' | 'dropped'。
    含家庭称谓硬红线拦截、屏蔽指纹检查与活跃行指纹去重；DB 异常降级不抛穿。
    """
    clean_summary = str(summary or "").strip()[:_SUMMARY_MAX]
    clean_quote = str(source_quote or "").strip()[:_QUOTE_MAX]
    if not clean_summary:
        return "dropped"
    # 家庭称谓硬红线：绝不写入结论库（亦绝不进导出包与 AI 注入）
    if contains_family_terms(f"{clean_summary} {clean_quote}"):
        return "dropped"
    if not decisions_available():
        return "dropped"

    src_type = source_type if source_type in ("chat", "email", "manual") else "chat"
    # 检查屏蔽指纹（同对话/同邮件作废过的不再生成）
    if src_type in ("chat", "email") and source_ref is not None:
        try:
            from trade.memory_curation import is_suppressed

            sup_fp = _make_decision_suppression_fp(
                company_id, src_type, source_ref, clean_quote or clean_summary,
            )
            if is_suppressed(company_id, "decision", sup_fp):
                return "suppressed"
        except Exception:
            pass

    fp = decision_fingerprint(company_id, customer_id, clean_summary)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    hap = str(happened_at or "").strip()[:19] or now

    conn = None
    try:
        conn = get_connection()
        begin_immediate(conn)
        clash = conn.execute(
            "SELECT id FROM memory_decisions "
            "WHERE company_id = ? AND customer_id = ? AND fingerprint = ? AND status <> '已作废'",
            (company_id, customer_id, fp),
        ).fetchone()
        if clash is not None:
            conn.commit()
            return "duplicate"
        conn.execute(
            "INSERT INTO memory_decisions ("
            "company_id, customer_id, source_type, source_ref, summary, source_quote, "
            "happened_at, status, fingerprint, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, '生效', ?, ?, ?)",
            (
                company_id, customer_id, src_type, source_ref,
                clean_summary, clean_quote, hap, fp, now, now,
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
        if status and status != "all":
            sql += " AND status = ?"
            params.append(status)
        if q:
            like_pat = f"%{_escape_like(q)}%"
            sql += " AND (summary LIKE ? ESCAPE '\\' OR source_quote LIKE ? ESCAPE '\\')"
            params.extend([like_pat, like_pat])
        sql += " ORDER BY happened_at DESC, id DESC LIMIT ?"
        params.append(lim)
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    except (sqlite3.Error, OSError):
        return []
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

    # 写入屏蔽指纹（静默降级）
    if row_dict and row_dict.get("source_type") in ("chat", "email") and row_dict.get("source_ref") is not None:
        try:
            from trade.memory_curation import add_suppression

            sup_fp = _make_decision_suppression_fp(
                company_id,
                str(row_dict["source_type"]),
                int(row_dict["source_ref"]),
                str(row_dict.get("source_quote") or row_dict.get("summary") or ""),
            )
            add_suppression(company_id, "decision", sup_fp)
        except Exception:
            pass
    return row_dict
