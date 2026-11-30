"""问题 2-C 网站诊断类工具硬超时中断并基于已完成结果降级回答测试（虚构夹具）。"""

from __future__ import annotations

import json
import threading
import time
from unittest.mock import patch

import pytest

from trade.tool_timeouts import resolve_tool_timeout


class _ScriptedAgent:
    """按脚本依次运行虚构工具，支持被 hard_interrupt 中断的虚构 Agent。"""

    def __init__(self, script: list[tuple[str, float]], on_start=None, on_complete=None):
        self.tool_start_callback = on_start
        self.tool_complete_callback = on_complete
        self._script = script
        self._interrupted = threading.Event()

    def hard_interrupt(self, _reason: str = "") -> None:
        """响应监视线程的中断信号。"""
        self._interrupted.set()

    def chat(self, query: str) -> str:
        # 总结调用（enabled_toolsets=[]）直接返回基于已有结果的降级总结
        if not self._script:
            return "基于 fake_fetch 结果的初步建议：页面加载较慢。"
        return self.run_conversation(query)["final_response"]

    def run_conversation(self, query: str, task_id=None) -> dict:  # noqa: ARG002
        for idx, (tool_name, duration) in enumerate(self._script):
            tc_id = f"tc-{idx}"
            if self.tool_start_callback:
                self.tool_start_callback(tc_id, tool_name, {"step": idx})
            if duration > 10:
                # 模拟卡死工具，等待被监视线程中断
                self._interrupted.wait(timeout=5.0)
                if self._interrupted.is_set():
                    return {"final_response": ""}
            else:
                time.sleep(duration)
            if self.tool_complete_callback:
                self.tool_complete_callback(tc_id, tool_name, {}, f"{tool_name} result ok")
        return {"final_response": "全部完成"}


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    """解析 SSE 文本为 (event_type, payload) 列表。"""
    events: list[tuple[str, dict]] = []
    ev = ""
    data_str = ""
    for line in raw.splitlines():
        if line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            data_str = line[6:].strip()
        elif line == "" and ev and data_str:
            events.append((ev, json.loads(data_str)))
            ev = ""
            data_str = ""
    return events


@pytest.fixture
def company(monkeypatch, tmp_path):
    """构造临时隔离公司夹具（虚构夹具）。"""
    monkeypatch.setenv("TRADE_HOME", str(tmp_path))
    import trade.database as _db

    monkeypatch.setattr(_db, "_get_db_path", lambda: tmp_path / "trade.db")
    from trade.database import init_db

    init_db()

    import trade.company as co

    def _setup(name, slug, suggested_name=""):
        wd = tmp_path / (suggested_name or name)
        wd.mkdir(parents=True, exist_ok=True)
        for cat, _ in co._WORK_DIR_CATEGORIES:
            (wd / cat).mkdir(parents=True, exist_ok=True)
        return wd, True

    monkeypatch.setattr(co, "_setup_work_directory", _setup)
    return co.create(name="Timeout Co", slug="timeout-co")


def test_resolve_tool_timeout_categories_and_env_override(monkeypatch):
    """验证 toml 分类默认超时与 TRADE_TOOL_TIMEOUTS 环境变量覆盖。"""
    monkeypatch.delenv("TRADE_TOOL_TIMEOUTS", raising=False)
    assert resolve_tool_timeout("web_fetch") == 60.0
    assert resolve_tool_timeout("browser_navigate") == 120.0
    assert resolve_tool_timeout("web_search") == 40.0
    assert resolve_tool_timeout("read_file") is None

    monkeypatch.setenv("TRADE_TOOL_TIMEOUTS", "fake_browser=2,web_fetch=0")
    assert resolve_tool_timeout("fake_browser") == 2.0
    assert resolve_tool_timeout("web_fetch") is None


async def test_slow_tool_is_interrupted_and_answer_uses_partial(company, monkeypatch):
    """慢工具超过硬超时后必须被中断，并基于已完成工具返回 partial=True 的 response，不发 error。"""
    import trade.api.chat as chat
    from trade.api.models import ChatRequest

    monkeypatch.setenv("TRADE_TOOL_TIMEOUTS", "fake_browser=0.2")

    def _make_agent(*_args, **kwargs):
        # enabled_toolsets=[] 表示总结降级调用
        if kwargs.get("enabled_toolsets") == []:
            return _ScriptedAgent([])
        return _ScriptedAgent(
            [("fake_fetch", 0.05), ("fake_browser", 999.0)],
            on_start=kwargs.get("tool_start_callback"),
            on_complete=kwargs.get("tool_complete_callback"),
        )

    with patch.object(chat, "_TOOL_WATCHDOG_POLL_SECONDS", 0.05), \
         patch.object(chat, "create_agent", side_effect=_make_agent), \
         patch.object(chat, "build_query", return_value=("Q", "H")), \
         patch.object(chat.chat_memory, "save_with_context", return_value={"id": 1}), \
         patch("trade.license.check_license", return_value=(True, "")):
        resp = await chat.trade_chat_stream(
            ChatRequest(query="分析示例网站优化建议"), company["id"]
        )
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace"))

    events = _parse_sse("".join(chunks))
    responses = [payload for ev, payload in events if ev == "response"]
    assert len(responses) == 1, events
    assert "fake_browser 超时" in responses[0]["text"]
    assert responses[0].get("partial") is True
    assert not any(ev == "error" for ev, _ in events)


def test_p3_2_enforce_budget_margin_auto_raises_when_too_low(caplog):
    """P3-2：硬超时配置小于总预算 + 10 秒时自动抬高并记录 warning。"""
    import logging

    from trade.tool_timeouts import _enforce_budget_margin

    with caplog.at_level(logging.WARNING):
        eff = _enforce_budget_margin(28.0, 25.0, "search")
    assert eff == 35.0
    assert "自动抬高" in caplog.text


async def test_p3_2_search_within_budget_does_not_abort_agent(company, monkeypatch):
    """P3-2（虚构夹具）：预算 25s + 硬超时 40s 下，慢搜索在预算内返回，不触发 _abort_running_agent。"""
    import trade.api.chat as chat
    from trade.api.models import ChatRequest

    monkeypatch.delenv("TRADE_TOOL_TIMEOUTS", raising=False)
    assert resolve_tool_timeout("web_search") == 40.0

    with patch.object(chat, "_TOOL_WATCHDOG_POLL_SECONDS", 0.02), \
         patch.object(chat, "_abort_running_agent", wraps=chat._abort_running_agent) as abort_spy, \
         patch.object(
             chat,
             "create_agent",
             side_effect=lambda *_a, **kw: _ScriptedAgent(
                 [("web_search", 0.08)],
                 on_start=kw.get("tool_start_callback"),
                 on_complete=kw.get("tool_complete_callback"),
             ),
         ), \
         patch.object(chat, "build_query", return_value=("Q", "H")), \
         patch.object(chat.chat_memory, "save_with_context", return_value={"id": 1}), \
         patch("trade.license.check_license", return_value=(True, "")):
        resp = await chat.trade_chat_stream(
            ChatRequest(query="搜索测试公司"), company["id"]
        )
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace"))

    assert abort_spy.call_count == 0
    events = _parse_sse("".join(chunks))
    responses = [p for ev, p in events if ev == "response"]
    assert len(responses) == 1
    assert responses[0]["text"] == "全部完成"
