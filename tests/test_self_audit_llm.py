"""自查（2026-12-23）問答後端：獨立審查復現出來的問題，每條一個回歸測試。

Claude 那一層用官方 SDK 對着本機的假服務器跑：思考期間（對方只發心跳）要停得下來、超時要斷得開，
中途斷線、沒收完的回覆要報成明白的錯，停掉和斷掉的也要記下用了多少 token。"""
import socket
import threading
import time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_chat_native import NativeScript, claude, message, sse
from test_chat_tools import ctx_of

from crudelab.api.routes import chat as chat_route
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.llm import chat
from crudelab.llm.base import LLMCancelled, LLMError, LLMProvider, ToolCall, ToolTurn
from crudelab.llm.limits import LimitedProvider
from crudelab.models import LLMCall
from crudelab.schema import LLMSettings

REPLY = sse(message([{"type": "text", "text": "Brent 現在是 80。"}], stop="end_turn", model="claude-opus-5-6",
                    usage={"input_tokens": 500, "output_tokens": 20})).decode()
START, REST = REPLY.split("\n\n", 1)                 # 開頭那條事件（裡面有輸入用了多少 token）和其餘的


@pytest.fixture()
def slow_claude():
    """能控制節奏的假接口。plan 是一串動作：("send", 文字) 發一段、("ping", 秒) 這麼久只發心跳（思考時就是這樣）、
    ("drop",) 不收尾直接斷線、("end",) 正常收尾。"""
    pytest.importorskip("anthropic")
    state: dict = {"plan": []}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def chunk(self, text: str) -> None:
            data = text.encode()
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for step in state["plan"]:
                    if step[0] == "send":
                        self.chunk(step[1])
                    elif step[0] == "ping":
                        end = time.monotonic() + step[1]
                        while time.monotonic() < end:
                            self.chunk('event: ping\ndata: {"type": "ping"}\n\n')
                            time.sleep(0.1)
                    elif step[0] == "quiet":            # 這麼久什麼都不發，連心跳都沒有
                        time.sleep(step[1])
                    elif step[0] == "drop":             # 真的把線掐掉（光 close 的話讀寫用的文件對象還佔着連接）
                        self.close_connection = True
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return
                    elif step[0] == "end":
                        self.wfile.write(b"0\r\n\r\n")
            except OSError:                             # 那一頭先斷了（測的就是這個）
                state["client_left"] = True

        def log_message(self, *a):
            pass

        def handle(self):
            try:
                super().handle()
            except OSError:
                state["client_left"] = True
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()


def test_stop_during_thinking_closes_the_connection_and_keeps_the_usage(slow_claude):
    """思考時對方只發心跳，接收的循環收不到任何事件。原來只在收到文字時檢查，按了停止也要等到思考完才停，
    停掉的調用一直算「進行中」，連停兩題第三題就被並發上限擋住。現在不到一秒就斷開，已經知道的 token 數照記。"""
    slow_claude["plan"] = [("send", START + "\n\n"), ("ping", 8.0), ("send", REST), ("end",)]
    provider = claude(slow_claude["url"], "claude-opus-5-6")
    stopped = threading.Event()
    provider.stop_when(stopped.is_set)
    threading.Timer(0.4, stopped.set).start()
    began = time.monotonic()
    with pytest.raises(LLMCancelled):
        provider.complete("s", "q")
    assert time.monotonic() - began < 3.0
    assert provider.last_usage[0] == 500                 # 輸入的 token 在開頭那條事件裡就有
    # 連心跳都沒有的時候也要馬上斷開（光關閉連接叫不醒卡在讀取裡的線程，要等對方下一次發數據：這裡是 12 秒後）
    slow_claude["plan"] = [("send", START + "\n\n"), ("quiet", 12.0), ("send", REST), ("end",)]
    provider = claude(slow_claude["url"], "claude-opus-5-6")
    stopped = threading.Event()
    provider.stop_when(stopped.is_set)
    threading.Timer(0.4, stopped.set).start()
    began = time.monotonic()
    with pytest.raises(LLMCancelled):
        provider.complete("s", "q")
    assert time.monotonic() - began < 3.0


def test_turn_limit_holds_while_only_pings_arrive(slow_claude):
    slow_claude["plan"] = [("send", START + "\n\n"), ("ping", 8.0), ("send", REST), ("end",)]
    provider = claude(slow_claude["url"], "claude-opus-5-6")
    provider.TURN_LIMIT = 0.5
    began = time.monotonic()
    with pytest.raises(LLMError, match="還沒有答完") as caught:
        provider.complete("s", "q")
    assert time.monotonic() - began < 3.0 and not isinstance(caught.value, LLMCancelled)


def test_a_dropped_or_unfinished_stream_is_an_error_not_an_answer(slow_claude):
    """收到一半斷線：SDK 不把它包成自己的錯誤類型，原來直接冒到最外面變成 500。
    對方沒發結束事件就正常關了連接：手上只有半截回覆，原來當成完整的答案給出去。"""
    half = REST.split("event: content_block_stop")[0]    # 文字發了，結束事件沒發
    slow_claude["plan"] = [("send", START + "\n\n"), ("send", half), ("drop",)]
    provider = claude(slow_claude["url"], "claude-opus-5-6")
    with pytest.raises(LLMError, match="中途斷了|提前結束"):
        provider.complete("s", "q")
    assert provider.last_usage[0] == 500
    slow_claude["plan"] = [("send", START + "\n\n"), ("send", half), ("end",)]
    with pytest.raises(LLMError, match="提前結束"):
        claude(slow_claude["url"], "claude-opus-5-6").chat_tools("s", [{"role": "user", "text": "q"}], [])
    slow_claude["plan"] = [("send", REPLY), ("end",)]    # 完整的照常
    assert claude(slow_claude["url"], "claude-opus-5-6").complete("s", "q") == "Brent 現在是 80。"


def test_a_stopped_question_frees_its_slot(slow_claude, loaded, cfg):
    """整條路走一遍：問答把「停了沒有」交給接入那一層（套了調用限制也交得進去），停掉之後那一筆調用記成結束，
    不再佔着並發名額。"""
    slow_claude["plan"] = [("send", START + "\n\n"), ("ping", 8.0), ("send", REST), ("end",)]
    limited = LimitedProvider(claude(slow_claude["url"], "claude-opus-5-6"),
                              LLMSettings(min_interval_seconds=0, max_concurrent=1), "chat")
    stopped = threading.Event()
    threading.Timer(0.4, stopped.set).start()
    with pytest.raises(LLMCancelled):
        chat.answer(limited, loaded, cfg, "q", protocol="native", on_event=lambda e: None, should_stop=stopped.is_set)
    assert limited.inner.should_stop is None             # 用完摘掉
    loaded.expire_all()
    call = loaded.query(LLMCall).one()
    assert call.status != "running" and call.http_status == 200 and call.prompt_tokens == 500


def test_text_written_before_a_paused_turn_stays_in_the_answer(loaded, cfg):
    """聯網搜索時對方可能把一輪暫停：暫停之前已經寫出來的那段和後面接着寫的是同一段回答。原來只留後半段
    （頁面上邊出字邊顯示時兩段都有，答完卻少了前半段）。中間去查了數據的話，查之前的話不算進回答。"""
    class Online(NativeScript):
        web = True
    provider = Online(ToolTurn(text="第一部分。", raw=[{"t": 1}], paused=True), ToolTurn(text="第二部分。"))
    assert chat.answer(provider, loaded, cfg, "q", protocol="native")["answer"] == "第一部分。第二部分。"
    provider = Online(ToolTurn(text="我先查一下。", raw=[{"t": 1}], paused=True),
                      ToolTurn(text="", calls=[ToolCall("c1", "get_signals", {})], raw={"r": 1}),
                      ToolTurn(text="查到了。"))
    assert chat.answer(provider, loaded, cfg, "q", protocol="native")["answer"] == "查到了。"


def test_number_guard_only_trusts_successful_lookups_and_cited_text(loaded, cfg):
    """搜索結果的標題、網址裡的數字不算依據（要出現在引用的原文裡才算）；出錯的調用把模型自己寫的參數帶回來，也不算。"""
    class Online(NativeScript):
        web = True
    searched = [{"query": "Brent", "result": {"pages": [{"title": "Brent 跌至 55.5 美元", "url": "https://a.example/x",
                                                          "page_age": "2026-12-20"}]}}]
    uncited = Online(ToolTurn(text="", calls=[ToolCall("c1", "get_signals", {})], raw={"r": 1}, web=searched),
                     ToolTurn(text="Brent 現在大約 55.5 美元。"))
    result = chat.answer(uncited, loaded, cfg, "Brent 多少？", protocol="native")
    assert result["unknown_numbers"] == ["55.5"] and not result["guard_passed"]
    cite = [{"url": "https://a.example/x", "title": "t", "cited_text": "Brent 收在 55.5 美元"}]
    cited = Online(ToolTurn(text="", calls=[ToolCall("c1", "get_signals", {})], raw={"r": 1}, web=searched),
                   ToolTurn(text="Brent 現在大約 55.5 美元。", sources=cite))
    assert chat.answer(cited, loaded, cfg, "Brent 多少？", protocol="native")["guard_passed"]
    echoed = NativeScript(ToolTurn(text="", calls=[ToolCall("c1", "calc", {"formula": "88.5 美元"})], raw={"r": 1}),
                          ToolTurn(text="Brent 大約在 88.5 美元。"))
    result = chat.answer(echoed, loaded, cfg, "Brent 多少錢？", protocol="native")
    assert "error" in result["steps"][0]["result"] and result["unknown_numbers"] == ["88.5"]


def test_calc_total_refuses_a_result_denser_than_its_frequency(session, cfg):
    """月度的量直接乘日度的價：公式標的頻率是月度，算出來卻是每天一個值。原來 how=total 給每個值都乘上當月天數，
    大了 30 倍，還通得過數字核對。現在說明原因、告訴模型改用 month_avg。"""
    points = [Obs("KPLER_IMP_CHINA", date(2026, 10, 1), 9000.0), Obs("KPLER_IMP_CHINA", date(2026, 11, 1), 11000.0)]
    points += [Obs("BRENT_M1", date(2026, 10, 1) + timedelta(days=n), 80.0) for n in range(31)]
    points += [Obs("BRENT_M1", date(2026, 11, 1) + timedelta(days=n), 90.0) for n in range(30)]
    points.append(Obs("BRENT_M1", date(2026, 12, 1), 85.0))          # 12 月有了數，11 月才算過完、有月均
    write_observations(session, points, "manual")
    session.commit()
    ctx, span = ctx_of(session, cfg), {"date_from": "2026-10-01", "date_to": "2026-11-30", "how": "total"}
    right = chat._run_tool(ctx, "calc", {"formula": "KPLER_IMP_CHINA * month_avg(BRENT_M1) / 100000", **span})
    assert right["value"] == pytest.approx((9000 * 31 * 80 + 11000 * 30 * 90) / 1e5) and right["days"] == 61
    mixed = chat._run_tool(ctx, "calc", {"formula": "KPLER_IMP_CHINA * BRENT_M1 / 100000", **span})
    assert "month_avg" in mixed["error"] and "value" not in mixed
    # 沒有混頻率的照舊；不要求合計時混了也照樣能看每天的值
    assert chat._run_tool(ctx, "calc", {"formula": "KPLER_IMP_CHINA", **span})["value"] == 9000 * 31 + 11000 * 30
    assert chat._run_tool(ctx, "calc", {"formula": "KPLER_IMP_CHINA * BRENT_M1", "how": "mean"})["n"] == 61


def test_calc_does_plain_arithmetic_and_leaves_the_shared_results_alone(loaded, cfg):
    """只有數字的算式直接算（原來報一句 AttributeError）；calc 用的臨時配置不再把請求之間共用的計算結果整個換掉。"""
    from crudelab import indicators
    ctx = ctx_of(loaded, cfg)
    assert chat._run_tool(ctx, "calc", {"formula": "8973.5 * 7.33"})["value"] == pytest.approx(65775.755)
    growth = chat._run_tool(ctx, "calc", {"formula": "(61000 - 58000) / 58000 * 100"})
    assert growth["value"] == pytest.approx(5.1724, abs=1e-4)
    assert "算不出來" in chat._run_tool(ctx, "calc", {"formula": "1 / 0"})["error"]
    IndicatorEngine(loaded, cfg)                         # 平台自己的引擎掛上共用的結果
    before = indicators._shared
    assert chat._run_tool(ctx, "calc", {"formula": "BRENT_M1 * 2", "how": "last"})["n"] > 0
    assert indicators._shared is before


class Broken(LLMProvider):
    name, model, supports_tools = "deepseek", "fake", True

    def complete(self, system, user, **k):
        raise AssertionError("不該走到這裡")

    def chat_tools(self, system, messages, tools, *, max_tokens=4000):
        raise RuntimeError("(sqlite3.OperationalError) database is locked [SQL: INSERT INTO llm_call …] "
                           "/srv/app/secret/path")


def test_stream_error_tells_the_page_only_the_kind_of_error(sites, monkeypatch):
    """意料之外的錯誤：推給頁面的只有類型。原來把異常的原文也推過去了（裡面可能有 SQL 語句、服務器上的路徑）。"""
    monkeypatch.setattr(chat_route, "get_provider", lambda *a, **k: Broken())
    text = sites["front"].post("/api/chat/stream", json={"question": "q"}).text
    assert "RuntimeError" in text and "詳情見服務器日誌" in text
    assert "sqlite3" not in text and "secret/path" not in text and "INSERT" not in text


def test_stop_does_not_wait_for_a_slow_chat_completions_reply(monkeypatch):
    """DeepSeek 這類接口不是流式的：按了停止不再等對方回完（思考模式下可以好幾分鐘）。沒人要停時和原來一樣直接發。"""
    import httpx

    from crudelab.llm.providers import OpenAICompatibleProvider
    release, seen = threading.Event(), []

    def slow_post(url, **kwargs):
        seen.append(threading.current_thread().name)
        release.wait(10)
        return httpx.Response(200, json={"choices": [{"message": {"content": "好"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 5, "completion_tokens": 1}},
                              request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", slow_post)
    provider = OpenAICompatibleProvider("deepseek", "http://x.invalid/v1", "k", "m")
    stopped = threading.Event()
    provider.stop_when(stopped.is_set)
    threading.Timer(0.3, stopped.set).start()
    began = time.monotonic()
    with pytest.raises(LLMCancelled):
        provider.complete("s", "q")
    assert time.monotonic() - began < 3.0 and seen == ["llm-request"]
    release.set()
    provider.stop_when(None)                             # 沒人要停：就在當前線程發，和原來一樣
    assert provider.complete("s", "q") == "好" and seen[-1] != "llm-request"
