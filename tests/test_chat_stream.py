"""問答的邊查邊推送（POST /api/chat/stream）：進度事件的順序、最後的結果、出錯、中途停掉。"""
import asyncio
import json
import threading

import pytest

from crudelab.api.routes import chat as chat_route
from crudelab.llm import chat as chat_service
from crudelab.llm.base import LLMCancelled, LLMError, LLMProvider, ToolCall, ToolTurn
from crudelab.llm.limits import LimitedProvider
from crudelab.models import AuditLog, LLMCall, LLMPause
from crudelab.schema import LLMSettings


class Talker(LLMProvider):
    """第一輪查一次信號，第二輪一小段一小段地把回答寫出來（像能流式輸出的那幾家）。"""
    name, model, supports_tools = "deepseek", "fake-stream", True      # 這個名字在 auto 下走原生工具調用

    def __init__(self, fail: Exception | None = None):
        self.fail, self.rounds = fail, 0

    def complete(self, system, user, **k):
        raise AssertionError("不該走到這裡")

    def chat_tools(self, system, messages, tools, *, max_tokens=4000):
        self.rounds += 1
        if self.rounds == 1:
            return ToolTurn(text="", calls=[ToolCall("c1", "get_signals", {})], raw={"r": 1})
        if self.fail is not None:
            raise self.fail
        for piece in ("信號", "查到了", "。"):
            if self.on_text:
                self.on_text(piece)
        return ToolTurn(text="信號查到了。")


def events_of(response) -> list[dict]:
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def test_answer_reports_progress_in_order(loaded, cfg):
    seen = []
    result = chat_service.answer(Talker(), loaded, cfg, "信號？", protocol="native", on_event=seen.append)
    assert [e["type"] for e in seen] == ["round", "step", "round", "text", "text", "text"]
    assert seen[1]["step"] == result["steps"][0] and seen[1]["step"]["tool"] == "get_signals"
    assert "".join(e["text"] for e in seen if e["type"] == "text") == result["answer"] == "信號查到了。"
    quiet = Talker()
    chat_service.answer(quiet, loaded, cfg, "信號？", protocol="native")       # 沒有人聽：照樣回答，不掛回調
    assert quiet.on_text is None
    limited = LimitedProvider(Talker(), LLMSettings(min_interval_seconds=0), "chat")
    limited.listen(print)                                                     # 套了調用限制也轉得到裡面那一家
    assert limited.inner.on_text is print


def test_stream_endpoint_pushes_events_then_the_result(sites, session, monkeypatch):
    monkeypatch.setattr(chat_route, "get_provider", lambda *a, **k: Talker())
    front = sites["front"]
    events = events_of(front.post("/api/chat/stream", json={"question": "信號？"}))
    assert [e["type"] for e in events] == ["round", "step", "round", "text", "text", "text", "done"]
    result = events[-1]["result"]
    assert result["answer"] == "信號查到了。" and result["guard_passed"] and len(result["steps"]) == 1
    session.expire_all()
    logged = [a for a in session.query(AuditLog).all() if a.action == "chat"]
    assert len(logged) == 1 and logged[0].detail["tools"] == ["get_signals"]    # 和不推送的接口一樣記操作日誌
    # 出錯：前面的進度照樣有，最後一條是 error，訊息是給人看的那一句
    monkeypatch.setattr(chat_route, "get_provider", lambda *a, **k: Talker(LLMError("對方回報錯誤 529", status=529)))
    events = events_of(front.post("/api/chat/stream", json={"question": "信號？"}))
    assert [e["type"] for e in events] == ["round", "step", "round", "error"] and "529" in events[-1]["message"]
    # 程序自己的錯誤：不把原文推給頁面，只說類型
    monkeypatch.setattr(chat_route, "get_provider", lambda *a, **k: Talker(RuntimeError("內部細節 /secret/path")))
    events = events_of(front.post("/api/chat/stream", json={"question": "信號？"}))
    assert events[-1]["type"] == "error" and "RuntimeError" in events[-1]["message"]


def test_stream_endpoint_refuses_like_the_plain_one(sites):
    front = sites["front"]
    assert front.post("/api/chat/stream", json={"question": "x"}).status_code == 409          # 沒配大模型
    assert front.post("/api/chat/stream", json={"question": ""}).status_code == 422
    assert sites["admin"].post("/api/chat/stream", json={"question": "x"}).status_code == 404  # 後台沒有問答


def test_closing_the_stream_stops_the_work(sites, session, monkeypatch):
    """頁面關掉或按了停止：連接一斷，這一題在下一次有進度時中止，不再往下查。"""
    gate, outcome = threading.Event(), {}

    class Slow(Talker):
        def chat_tools(self, system, messages, tools, *, max_tokens=4000):
            self.rounds += 1
            if self.rounds > 1:
                gate.wait(10)                               # 等測試把連接關掉
            return ToolTurn(text="", calls=[ToolCall(f"c{self.rounds}", "get_signals", {})], raw={"r": self.rounds})

    provider = Slow()
    real = chat_service.answer

    def watched(*a, **k):
        try:
            return real(*a, **k)
        except BaseException as exc:
            outcome["error"] = exc
            raise
        finally:
            outcome["done"] = True
    monkeypatch.setattr(chat_route, "get_provider", lambda *a, **k: provider)
    monkeypatch.setattr(chat_service, "answer", watched)
    state = sites["front"].app.state.crudelab
    response = chat_route.chat_stream(chat_route.ChatRequest(question="信號？"), state=state, actor="tester")

    async def read_three_then_hang_up() -> list[str]:
        stream = response.body_iterator
        first = [await anext(stream), await anext(stream), await anext(stream)]
        await stream.aclose()                                          # 連接斷了
        gate.set()
        for _ in range(100):
            if outcome.get("done"):
                break
            await asyncio.sleep(0.05)
        return first
    first = asyncio.run(read_three_then_hang_up())                     # round、step、round：第二輪正卡在模型那裡
    assert [json.loads(e[6:])["type"] for e in first] == ["round", "step", "round"]
    assert isinstance(outcome.get("error"), LLMCancelled) and provider.rounds == 2      # 第二輪回來之後沒有再往下做
    session.expire_all()
    assert not [a for a in session.query(AuditLog).all() if a.action == "chat"]          # 沒答完的不記成一次問答


def test_a_stopped_question_is_not_counted_as_a_connection_failure(session):
    """使用者自己停掉的：調用記錄裡記成失敗（狀態 200），但不算「連不上」，連停三次也不會觸發自動暫停。"""
    class Stopped(Talker):
        def chat_tools(self, *a, **k):
            raise LLMCancelled()

    assert LLMCancelled().status == 200
    for _ in range(3):
        with pytest.raises(LLMCancelled):
            LimitedProvider(Stopped(), LLMSettings(min_interval_seconds=0), "chat").chat_tools("s", [], [])
    session.expire_all()
    assert [c.http_status for c in session.query(LLMCall).all()] == [200, 200, 200]
    assert session.get(LLMPause, "deepseek") is None
