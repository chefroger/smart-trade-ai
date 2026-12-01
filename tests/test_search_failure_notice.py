"""W7：联网搜索失败或部分超时时在回答开头明确提示，不换源、不碰计费。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trade.api.chat import _ensure_search_failure_notice  # noqa: E402
from trade.partial_report import CompletedToolTracker, classify_tool_outcome  # noqa: E402


def test_classify_tool_outcome_cases():
    # DeepSeek 成功
    assert classify_tool_outcome("web_search", json.dumps({"success": True, "results": [{"url": "https://a.com"}]})) == "ok"
    # DeepSeek 失败 JSON
    assert classify_tool_outcome("web_search", json.dumps({"success": False, "error": "timeout"})) == "failed"
    # partial: true
    assert classify_tool_outcome("web_search", json.dumps({"success": True, "partial": True, "results": []})) == "partial"
    # Tavily 兜底成功（带 fallback_from）→ 算 ok，不提示
    assert classify_tool_outcome("web_search", json.dumps({"fallback_from": "deepseek", "results": [{"url": "https://b.com"}]})) == "ok"
    # web_extract 部分条目带 error → partial；全部条目带 error → failed
    assert classify_tool_outcome("web_extract", json.dumps({"results": [{"url": "https://a.com"}, {"url": "https://b.com", "error": "403"}]})) == "partial"
    assert classify_tool_outcome("web_extract", json.dumps({"results": [{"url": "https://b.com", "error": "403"}]})) == "failed"
    # 空结果 → failed
    assert classify_tool_outcome("web_search", "") == "failed"
    assert classify_tool_outcome("web_search", None) == "failed"


def test_ensure_search_failure_notice_behavior():
    # 没有调用时不加
    t_empty = CompletedToolTracker()
    assert _ensure_search_failure_notice("原始回答", t_empty) == "原始回答"

    # 全部成功（含 Tavily 兜底成功）时不加
    t_ok = CompletedToolTracker()
    t_ok.on_complete("web_search", {"query": "q1"}, json.dumps({"success": True, "results": []}))
    t_ok.on_complete("web_search", {"query": "q2"}, json.dumps({"fallback_from": "deepseek", "results": []}))
    assert _ensure_search_failure_notice("原始回答", t_ok) == "原始回答"

    # 部分失败时在开头加提示且计数正确，不提费用/额度/上限
    t_fail = CompletedToolTracker()
    t_fail.on_complete("web_search", {"query": "q1"}, json.dumps({"success": True}))
    t_fail.on_complete("web_search", {"query": "q2"}, json.dumps({"success": False, "error": "502"}))
    t_fail.on_complete("web_search", {"query": "q3"}, json.dumps({"success": True, "partial": True}))
    t_fail.on_complete("web_extract", {"url": "u1"}, json.dumps({"success": False, "error": "timeout"}))
    out = _ensure_search_failure_notice("结论如下", t_fail)
    assert out.startswith("【联网搜索】本轮 web_search 失败 1/3 次、部分超时 1 次；web_extract 失败 1/1 次、部分失败 0 次。")
    assert out.endswith("\n\n结论如下")
    for forbidden in ("费用", "额度", "上限"):
        assert forbidden not in out

    # 仅 web_extract 部分失败时，文案必须体现部分失败次数而非全 0
    t_we_partial = CompletedToolTracker()
    t_we_partial.on_complete("web_search", {"query": "q1"}, json.dumps({"success": True}))
    t_we_partial.on_complete(
        "web_extract",
        {"urls": ["u1", "u2"]},
        json.dumps({"results": [{"url": "u1"}, {"url": "u2", "error": "403"}]}),
    )
    out_partial = _ensure_search_failure_notice("正文", t_we_partial)
    assert "web_extract 失败 0/1 次、部分失败 1 次" in out_partial


def test_hard_timeout_call_not_double_counted():
    tracker = CompletedToolTracker()
    tracker.on_complete(
        "web_search",
        {"query": "slow"},
        json.dumps({"success": False, "error": "interrupted"}),
        count_search=False,
    )
    assert tracker.search_stats()["web_search"] == {"calls": 0, "failed": 0, "partial": 0}
    assert _ensure_search_failure_notice("降级回答", tracker) == "降级回答"
