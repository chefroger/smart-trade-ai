"""问题 2-B 长工具调用期间周期推送 tool_progress（工具名 + 真实已用秒数）测试（虚构夹具）。"""

from __future__ import annotations

import json
import time
from unittest.mock import patch

import pytest


class _SlowToolAgent:
    """模拟运行慢工具 fake_slow_fetch 的虚构 Agent。"""

    def __init__(self, hold_seconds: float = 0.28, on_start=None, on_complete=None):
        self.tool_start_callback = on_start
        self.tool_complete_callback = on_complete
        self._hold = hold_seconds

    def chat(self, query):  # noqa: ARG002
        return self.run_conversation(query)["final_response"]

    def run_conversation(self, query, task_id=None):  # noqa: ARG002
        if self.tool_start_callback:
            self.tool_start_callback("tc-slow-1", "fake_slow_fetch", {"url": "https://example.invalid"})
        time.sleep(self._hold)
        if self.tool_complete_callback:
            self.tool_complete_callback("tc-slow-1", "fake_slow_fetch", {}, "ok")
        return {"final_response": "完成诊断"}


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    """解析 SSE 文本流为 (event_type, payload) 列表。"""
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
    return co.create(name="Progress Co", slug="progress-co")


async def test_progress_event_carries_tool_name_and_elapsed(company):
    """慢工具运行期间必须收到至少 2 条 tool_progress，携带真实工具名和单调非降整数秒。"""
    import trade.api.chat as chat
    from trade.api.models import ChatRequest

    def _make_agent(*_args, **kwargs):
        return _SlowToolAgent(
            hold_seconds=0.3,
            on_start=kwargs.get("tool_start_callback"),
            on_complete=kwargs.get("tool_complete_callback"),
        )

    # 加速心跳间隔到 0.08s，避免单测真睡 35 秒
    with patch.object(chat, "_HEARTBEAT_INTERVAL_SECONDS", 0.08), \
         patch.object(chat, "create_agent", side_effect=_make_agent), \
         patch.object(chat, "build_query", return_value=("Q", "H")), \
         patch.object(chat.chat_memory, "save_with_context", return_value={"id": 1}), \
         patch("trade.license.check_license", return_value=(True, "")):
        resp = await chat.trade_chat_stream(
            ChatRequest(query="分析示例网站"), company["id"]
        )
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8", "replace"))

    events = _parse_sse("".join(chunks))
    prog = [payload for ev, payload in events if ev == "tool_progress"]
    assert len(prog) >= 2, events
    assert all(p["name"] == "fake_slow_fetch" for p in prog)
    assert all(p["tool_call_id"] == "tc-slow-1" for p in prog)
    elapsed_list = [p["elapsed_s"] for p in prog]
    assert elapsed_list == sorted(elapsed_list)
    assert all(isinstance(v, int) and v >= 0 for v in elapsed_list)
