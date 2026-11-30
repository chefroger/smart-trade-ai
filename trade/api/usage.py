"""
Trade AI Assistant — 用量与费用只读汇总接口（终审工单 P1）。

端点：
  GET /usage/summary?period=today|7d|30d — 返回本公司在指定窗口的 token、调用次数、缓存命中率与估算费用。

原则：仅展示，不拦截、不加付费门禁、读库异常降级返回全零。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Response

from trade import usage as usage_module
from trade.api.deps import require_company
from trade.database import get_connection

_log = logging.getLogger(__name__)

router = APIRouter(tags=["usage"])

_PERIOD_DAYS: dict[str, int] = {
    "today": 1,
    "7d": 7,
    "30d": 30,
}


@router.get("/usage/summary")
def usage_summary(
    response: Response,
    period: str = "today",
    cid: int = Depends(require_company),
):
    """按公司返回今日 / 近 7 天 / 近 30 天的用量与估算费用（只读，不拦截）。"""
    response.headers["Cache-Control"] = "no-store"
    key = (period or "today").strip().lower()
    if key not in _PERIOD_DAYS:
        raise HTTPException(
            status_code=400,
            detail="period must be one of: today, 7d, 30d",
        )

    try:
        conn = get_connection()
        try:
            if key == "today":
                data = usage_module.today_summary(conn, company_id=cid)
            else:
                data = usage_module.summary(conn, days=_PERIOD_DAYS[key], company_id=cid)
        finally:
            conn.close()
        return {
            "period": key,
            "calls": int(data.get("calls") or 0),
            "total_tokens": int(data.get("total_tokens") or 0),
            "cache_hit_rate": float(data.get("cache_hit_rate") or 0.0),
            "cost_cny": data.get("total_cost_cny"),
            "cost_usd": float(data.get("total_cost_usd") or 0.0),
            "chat_cost_cny": data.get("chat_cost_cny"),
            "chat_cost_usd": float(data.get("chat_cost_usd") or 0.0),
            "search_calls": int(data.get("search_calls") or 0),
            "search_cost_cny": data.get("search_cost_cny"),
            "search_cost_usd": float(data.get("search_cost_usd") or 0.0),
            "search_by_provider": list(data.get("search_by_provider") or []),
            "cost_note": str(data.get("cost_note") or "估算，以 DeepSeek 账单为准"),
            "unknown_model_calls": int(data.get("unknown_model_calls") or 0),
            "by_skill": list(data.get("by_skill") or [])[:10],
            "by_day": list(data.get("by_day") or []),
        }
    except Exception as exc:  # noqa: BLE001 — 读库异常降级返回全零，不打挂页面
        _log.warning("读取用量汇总失败（降级返回 0）：%s", exc)
        rate = usage_module.resolve_usd_cny_rate()
        return {
            "period": key,
            "calls": 0,
            "total_tokens": 0,
            "cache_hit_rate": 0.0,
            "cost_cny": 0.0 if rate is not None else None,
            "cost_usd": 0.0,
            "chat_cost_cny": 0.0 if rate is not None else None,
            "chat_cost_usd": 0.0,
            "search_calls": 0,
            "search_cost_cny": 0.0 if rate is not None else None,
            "search_cost_usd": 0.0,
            "search_by_provider": [],
            "cost_note": "估算，以 DeepSeek 账单为准",
            "unknown_model_calls": 0,
            "by_skill": [],
            "by_day": [],
        }
