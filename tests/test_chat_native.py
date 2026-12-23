"""問答用原生工具調用（#42）。

三層：
  1. 工具的參數說明（JSON Schema）和函數一一對應
  2. 原生循環：一輪調幾個工具、參數錯誤交還模型、步數上限、數字核對、選協議
  3. 線路格式：chat completions 用假的 httpx；Claude 用真的 anthropic SDK 打到本機的假服務器，
     確認發出去的請求（工具定義、tool_result、原樣帶回的助手內容、後備 beta）是 SDK 和接口要的樣子
"""
import inspect
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from crudelab.indicators import IndicatorEngine
from crudelab.llm import chat
from crudelab.llm.base import LLMError, LLMProvider, ToolCall, ToolTurn
from crudelab.llm.limits import LimitedProvider
from crudelab.llm.providers import OpenAICompatibleProvider
from crudelab.schema import LLMSettings

# ------------------------------ 1. 參數說明 ------------------------------


def test_schemas_match_the_tool_functions():
    for name, (func, _) in chat.TOOLS.items():
        params = list(inspect.signature(func).parameters.values())[1:]            # 去掉 ctx
        schema = chat.SCHEMAS[name]
        assert set(schema["properties"]) == {p.name for p in params}, name
        assert set(schema["required"]) == {p.name for p in params if p.default is inspect.Parameter.empty}, name
        assert schema["additionalProperties"] is False
    specs = chat.tool_specs()
    assert [s.name for s in specs] == list(chat.TOOLS) and all(" — " not in s.description for s in specs)


# ------------------------------ 2. 原生循環 ------------------------------

class NativeScript(LLMProvider):
    """按劇本逐輪回覆的原生工具調用假模型，記下每輪收到的消息。"""
    name, model, supports_tools = "fake", "fake-native", True

    def __init__(self, *turns: ToolTurn, final: str | None = None):
        self.turns, self.seen, self.final, self.asked = list(turns), [], final, []

    def complete(self, system, user, **k):
        # 原生協議只有一種情況走這裡：查滿了次數，不帶工具讓它就已經查到的作答
        if self.final is None:
            raise AssertionError("原生協議不應該走 complete")
        self.asked.append({"system": system, "user": user})
        return self.final

    def chat_tools(self, system, messages, tools, *, max_tokens=4000):
        self.seen.append({"system": system, "messages": [dict(m) for m in messages], "tools": tools})
        return self.turns.pop(0)


def calls(*items) -> ToolTurn:
    return ToolTurn(text="", calls=[ToolCall(f"c{i}", name, args) for i, (name, args) in enumerate(items)],
                    raw={"marker": len(items)})


def test_native_loop_parallel_calls_and_guard(loaded, cfg):
    value = IndicatorEngine(loaded, cfg).summary("SPR_BRENT_WTI")["last_value"]
    provider = NativeScript(
        calls(("search", {"query": "Brent"}), ("get_values", {"code": "SPR_BRENT_WTI", "last": 3})),
        ToolTurn(text=f"Brent − WTI 最新為 {value:.2f} 美元/桶。"))
    history = [{"role": "user", "content": "先前的問題"}, {"role": "assistant", "content": "先前的回答"}]
    result = chat.answer(provider, loaded, cfg, "價差多少？", history, protocol="native")
    assert result["protocol"] == "native" and result["guard_passed"]
    assert [s["tool"] for s in result["steps"]] == ["search", "get_values"]
    first, second = provider.seen
    assert [m["role"] for m in first["messages"]] == ["user", "assistant", "user"]
    assert first["messages"][-1]["text"] == "價差多少？" and "JSON" not in first["system"]
    assert {t.name for t in first["tools"]} == set(chat.TOOLS)
    raw, results = second["messages"][-2:]                       # 助手這一輪原樣帶回，兩個結果一次交回
    assert raw == {"role": "assistant", "raw": {"marker": 2}} and results["role"] == "tool_results"
    assert [r[0] for r in results["results"]] == ["c0", "c1"] and not any(r[2] for r in results["results"])
    assert json.loads(results["results"][1][1])["code"] == "SPR_BRENT_WTI"

    made_up = NativeScript(ToolTurn(text="Brent 大約在 88.5 美元。"))
    bad = chat.answer(made_up, loaded, cfg, "Brent 多少錢？", protocol="native")
    assert not bad["guard_passed"] and bad["unknown_numbers"] == ["88.5"]


def test_native_bad_calls_go_back_to_the_model_and_steps_are_capped(loaded, cfg):
    broken = ToolTurn(text="", calls=[ToolCall("a", "get_values", None, "參數不是合法的 JSON"),
                                      ToolCall("b", "delete_everything", {}),
                                      ToolCall("c", "get_values", {"wrong": 1})], raw="r1")
    provider = NativeScript(broken, ToolTurn(text="好的。"))
    result = chat.answer(provider, loaded, cfg, "隨便問問", protocol="native")
    returned = provider.seen[1]["messages"][-1]["results"]
    assert all(bad for _, _, bad in returned) and "合法的 JSON" in returned[0][1]
    assert "沒有名為 delete_everything" in returned[1][1] and "參數不對" in returned[2][1]
    assert [s["tool"] for s in result["steps"]] == ["delete_everything", "get_values"]    # 解析失敗的不算一步

    # 查滿了次數還要查：不再給工具，讓它就已經查到的作答（原來直接報錯，前面查到的全白費）
    greedy = NativeScript(calls(*[("get_signals", {})] * (chat.MAX_STEPS + 2)), calls(("get_signals", {})),
                          final="查到了各模組的信號，但查詢次數用完了，沒查到你要的另一項。")
    result = chat.answer(greedy, loaded, cfg, "一直查", protocol="native")
    assert result["out_of_steps"] and len(result["steps"]) == chat.MAX_STEPS and "次數用完" in result["answer"]
    over = greedy.seen[1]["messages"][-1]["results"]
    assert sum(1 for _, text, _ in over if "上限" in text) == 2                         # 多出的兩個沒有執行
    last = greedy.asked[0]
    assert "不能再查" in last["system"] and "第 8 次：get_signals" in last["user"]
    assert "一直查" in last["user"]
    silent = NativeScript(calls(*[("get_signals", {})] * chat.MAX_STEPS), calls(("get_signals", {})), final="  ")
    with pytest.raises(LLMError, match="仍沒有得出回答"):                          # 連這一次也答不出來：照原來的報錯
        chat.answer(silent, loaded, cfg, "一直查", protocol="native")


def test_protocol_choice():
    class Compatible(NativeScript):
        name = "compatible"
    native = NativeScript()
    for provider, setting, expected in ((native, "auto", "json"), (native, "native", "native"),
                                        (Compatible(), "auto", "json"), (Compatible(), "native", "native")):
        assert chat.protocol_for(provider, setting) == expected
    native.name = "deepseek"
    assert chat.protocol_for(native, "auto") == "native" and chat.protocol_for(native, "json") == "json"

    class TextOnly(LLMProvider):
        name, model = "deepseek", "x"

        def complete(self, *a, **k):
            return ""
    assert chat.protocol_for(TextOnly(), "native") == "json"                     # 不支持就只能用通用協議


def test_each_native_round_goes_through_the_limits(loaded, cfg):
    from crudelab.models import LLMCall
    inner = NativeScript(calls(("get_signals", {})), ToolTurn(text="好的。"))
    inner.name = "deepseek"
    limited = LimitedProvider(inner, LLMSettings(min_interval_seconds=0), "chat")
    assert limited.supports_tools and chat.answer(limited, loaded, cfg, "信號？")["protocol"] == "native"
    assert [c.purpose for c in loaded.query(LLMCall).all()] == ["chat", "chat"]          # 兩輪各記一次


# ------------------------------ 3a. chat completions 線路格式 ------------------------------

def test_chat_completions_wire_format(monkeypatch):
    sent, replies = [], [
        {"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "reasoning_content": "先查一下",
            "tool_calls": [{"id": "call_1", "type": "function",
                            "function": {"name": "get_values", "arguments": "{\"code\": \"BRENT_M1\"}"}},
                           {"id": "call_2", "type": "function",
                            "function": {"name": "search", "arguments": "{oops"}}]}}],
         "usage": {"prompt_tokens": 100, "completion_tokens": 20}},
        {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "答案"}}]}]

    def post(url, json=None, timeout=None, headers=None):
        sent.append(json)
        return httpx.Response(200, json=replies.pop(0), request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", post)
    p = OpenAICompatibleProvider("deepseek", "https://api.example.test", "k", "m", thinking=True)
    turn = p.chat_tools("系統", [{"role": "user", "text": "問題"}], chat.tool_specs())
    assert [c.name for c in turn.calls] == ["get_values", "search"] and turn.calls[0].args == {"code": "BRENT_M1"}
    assert turn.calls[1].args is None and "JSON" in turn.calls[1].error and p.last_usage == (100, 20)
    body = sent[0]
    assert body["messages"][0] == {"role": "system", "content": "系統"} and body["tool_choice"] == "auto"
    assert body["tools"][0]["type"] == "function" and body["tools"][0]["function"]["parameters"]["type"] == "object"
    assert body["thinking"] == {"type": "enabled"} and body["max_tokens"] > 4000

    results = {"role": "tool_results", "results": [("call_1", "{}", False), ("call_2", "錯", True)]}
    final = p.chat_tools("系統", [{"role": "user", "text": "問題"}, {"role": "assistant", "raw": turn.raw}, results],
                         chat.tool_specs())
    assert final.text == "答案" and not final.calls
    msgs = sent[1]["messages"]
    assert msgs[2]["reasoning_content"] == "先查一下" and len(msgs[2]["tool_calls"]) == 2   # 思考內容同一題內帶回
    assert msgs[3:] == [{"role": "tool", "tool_call_id": "call_1", "content": "{}"},
                        {"role": "tool", "tool_call_id": "call_2", "content": "錯"}]


def test_chat_completions_rejection_suggests_json_protocol(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda url, **k: httpx.Response(400, json={"error": "secret detail"},
                                                                      request=httpx.Request("POST", url)))
    p = OpenAICompatibleProvider("compatible", "https://llm.example.test", "k", "m")
    with pytest.raises(LLMError, match="chat_protocol: json") as err:
        p.chat_tools("s", [{"role": "user", "text": "q"}], chat.tool_specs())
    assert err.value.status == 400 and "secret detail" not in str(err.value)            # 不轉述對方原文


# ------------------------------ 3b. Claude 線路格式（真的 SDK） ------------------------------

@pytest.fixture()
def claude_server():
    pytest.importorskip("anthropic")
    state = {"requests": [], "replies": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append({"path": self.path, "beta": self.headers.get("anthropic-beta"), "body": body})
            reply = state["replies"].pop(0)
            payload = sse(reply) if body.get("stream") else json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if body.get("stream") else "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()


def claude(url: str, model: str):
    import anthropic

    from crudelab.llm.providers import AnthropicProvider
    provider = AnthropicProvider(model, "test-key-not-real")
    provider._client = anthropic.Anthropic(api_key="test-key-not-real", base_url=url, max_retries=0)
    return provider


def message(content, stop="tool_use", model="claude-opus-5-5", usage=None):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": content,
            "stop_reason": stop, "stop_sequence": None, "usage": usage or {"input_tokens": 50, "output_tokens": 10}}


def sse(reply: dict) -> bytes:
    """把一條完整的回覆拆成接口流式返回時的事件序列（和真實接口同樣的事件類型和順序）。"""
    usage = reply["usage"]
    events: list[dict] = [{"type": "message_start", "message": {
        **reply, "content": [], "stop_reason": None,
        "usage": {**{k: v for k, v in usage.items() if k != "iterations"}, "output_tokens": 1}}}]
    for i, block in enumerate(reply["content"]):
        if block["type"] == "text":
            start, deltas = {"type": "text", "text": ""}, [{"type": "text_delta", "text": block["text"]}]
        elif block["type"] == "thinking":
            start = {"type": "thinking", "thinking": "", "signature": ""}
            deltas = [{"type": "signature_delta", "signature": block["signature"]}]
        elif block["type"] == "tool_use":
            start = {**block, "input": {}}
            text = json.dumps(block["input"])
            deltas = [{"type": "input_json_delta", "partial_json": part} for part in (text[:3], text[3:])]
        else:                                           # fallback 塊：開始事件裡就是完整的一塊，沒有增量
            start, deltas = block, []
        events.append({"type": "content_block_start", "index": i, "content_block": start})
        events += [{"type": "content_block_delta", "index": i, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": i})
    events.append({"type": "message_delta", "delta": {"stop_reason": reply["stop_reason"], "stop_sequence": None},
                   "usage": {k: v for k, v in usage.items() if k in ("output_tokens", "iterations")}})
    events.append({"type": "message_stop"})
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def test_claude_wire_format_with_real_sdk(claude_server):
    claude_server["replies"] += [
        message([{"type": "thinking", "thinking": "", "signature": "sig-1"},
                 {"type": "tool_use", "id": "toolu_1", "name": "get_values", "input": {"code": "BRENT_M1"}},
                 {"type": "tool_use", "id": "toolu_2", "name": "get_signals", "input": {}}]),
        message([{"type": "text", "text": "答案"}], stop="end_turn")]
    p = claude(claude_server["url"], "claude-opus-5-5")
    turn = p.chat_tools("系統", [{"role": "user", "text": "問題"}], chat.tool_specs())
    assert [(c.id, c.name, c.args) for c in turn.calls] == [("toolu_1", "get_values", {"code": "BRENT_M1"}),
                                                            ("toolu_2", "get_signals", {})]
    assert p.last_usage == (50, 10)
    first = claude_server["requests"][0]
    assert first["path"].startswith("/v1/messages") and "server-side-fallback-2026-07-01" in first["beta"]
    assert first["body"]["fallbacks"] == "default" and "tool_choice" not in first["body"]   # 不強制調用
    assert first["body"]["tools"][0]["input_schema"]["additionalProperties"] is False
    assert first["body"]["stream"] is True                                  # 一律流式：高強度思考一輪可以幾分鐘
    # 緩存：系統提示有一個固定的讀取點，頂層的標記讓逐輪變長的對話也緩存
    assert first["body"]["system"] == [{"type": "text", "text": "系統", "cache_control": {"type": "ephemeral"}}]
    assert first["body"]["cache_control"] == {"type": "ephemeral"}
    # 沒選思考強度：兩個參數都不發，用模型自己的預設（不按型號猜它支持什麼）
    assert "thinking" not in first["body"] and "output_config" not in first["body"]
    assert "eager_input_streaming" not in first["body"]["tools"][0]

    final = p.chat_tools("系統", [{"role": "user", "text": "問題"}, {"role": "assistant", "raw": turn.raw},
                                  {"role": "tool_results", "results": [("toolu_1", "{}", False),
                                                                       ("toolu_2", "錯", True)]}],
                         chat.tool_specs())
    assert final.text == "答案" and not final.calls
    msgs = claude_server["requests"][1]["body"]["messages"]
    assert msgs[1]["role"] == "assistant" and msgs[1]["content"][0] == {
        "type": "thinking", "thinking": "", "signature": "sig-1"}                    # 思考塊原樣帶回
    assert msgs[2] == {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "{}", "is_error": False},
        {"type": "tool_result", "tool_use_id": "toolu_2", "content": "錯", "is_error": True}]}


def test_claude_refusal_and_plain_endpoint(claude_server):
    claude_server["replies"] += [message([], stop="refusal"),
                                 message([{"type": "text", "text": "好"}], stop="end_turn", model="claude-haiku-5-5")]
    with pytest.raises(LLMError, match="拒絕"):
        claude(claude_server["url"], "claude-opus-5-5").chat_tools("s", [{"role": "user", "text": "q"}], [])
    assert claude(claude_server["url"], "claude-haiku-5-5").chat_tools(
        "s", [{"role": "user", "text": "q"}], chat.tool_specs()).text == "好"
    plain = claude_server["requests"][1]
    assert not (plain["beta"] or "") and "fallbacks" not in plain["body"]          # 沒有後備的型號走普通接口


def test_claude_effort_is_sent_only_when_chosen_and_sizes_the_reply(claude_server):
    """思考強度：選了才發（adaptive 思考 + output_config.effort）；思考算在輸出長度裡，強度越高留得越多。
    Opus 5.6 也走服務端後備。"""
    from crudelab.llm.providers import AnthropicProvider
    done = message([{"type": "text", "text": "好"}], stop="end_turn", model="claude-opus-5-6")
    sent = {}
    for effort in (None, "low", "medium", "high", "xhigh", "max"):
        claude_server["replies"].append(done)
        p = claude(claude_server["url"], "claude-opus-5-6")
        p.effort = effort
        assert p.complete("系統", "問題", max_tokens=2000) == "好"
        sent[effort] = claude_server["requests"][-1]
    assert "thinking" not in sent[None]["body"] and "output_config" not in sent[None]["body"]
    for effort in ("low", "medium", "high", "xhigh", "max"):
        body = sent[effort]["body"]
        assert body["thinking"] == {"type": "adaptive"} and body["output_config"] == {"effort": effort}
        assert "budget_tokens" not in json.dumps(body) and "temperature" not in body      # 新型號會拒絕這兩樣
    assert [sent[e]["body"]["max_tokens"] for e in (None, "low", "medium", "high", "xhigh", "max")] == [
        16000, 16000, 16000, 32000, 64000, 64000]
    assert "server-side-fallback-2026-07-01" in sent["high"]["beta"] and sent["high"]["body"]["fallbacks"] == "default"
    assert AnthropicProvider("claude-opus-5-6", "test-key-not-real", effort="high").effort == "high"
    assert AnthropicProvider("claude-opus-5-6", "test-key-not-real", effort="").effort is None


def test_claude_usage_counts_cached_tokens_and_every_attempt(claude_server):
    """用量：緩存寫入和讀取的也是這次處理的 token，計入輸入；換過後備模型時每一次嘗試都算。"""
    claude_server["replies"] += [
        message([{"type": "text", "text": "好"}], stop="end_turn", model="claude-haiku-5-5",
                usage={"input_tokens": 40, "cache_creation_input_tokens": 300, "cache_read_input_tokens": 5000,
                       "output_tokens": 12}),
        message([{"type": "text", "text": "好"}], stop="end_turn", usage={
            "input_tokens": 70, "output_tokens": 20, "iterations": [
                {"type": "message", "model": "claude-opus-5-6", "input_tokens": 60, "output_tokens": 3,
                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
                {"type": "fallback_message", "model": "claude-opus-5-5", "input_tokens": 70, "output_tokens": 20,
                 "cache_creation_input_tokens": 10, "cache_read_input_tokens": 0}]})]
    p = claude(claude_server["url"], "claude-haiku-5-5")
    p.complete("s", "u")
    assert p.last_usage == (5340, 12)
    p = claude(claude_server["url"], "claude-opus-5-6")
    p.complete("s", "u")
    assert p.last_usage == (140, 23)


def test_claude_reply_after_a_mid_turn_fallback(claude_server):
    """中途被安全策略攔下、換後備模型接着答：最後一個 fallback 塊之前的思考塊和工具調用是被拒絕的那個模型留下的，
    不執行、也不帶回下一輪；它前面的文字和 fallback 塊留在原位；之後的原樣（官方對帶回內容的要求）。"""
    switch = {"type": "fallback", "from": {"model": "claude-opus-5-6"}, "to": {"model": "claude-opus-5-5"}}
    claude_server["replies"] += [
        message([{"type": "thinking", "thinking": "", "signature": "sig-old"},
                 {"type": "text", "text": "先查"},
                 {"type": "tool_use", "id": "toolu_old", "name": "get_signals", "input": {}},
                 switch,
                 {"type": "thinking", "thinking": "", "signature": "sig-new"},
                 {"type": "tool_use", "id": "toolu_new", "name": "get_values", "input": {"code": "BRENT_M1"}}],
                model="claude-opus-5-5"),
        message([{"type": "text", "text": "答案"}], stop="end_turn", model="claude-opus-5-5")]
    p = claude(claude_server["url"], "claude-opus-5-6")
    turn = p.chat_tools("系統", [{"role": "user", "text": "問題"}], chat.tool_specs())
    assert [(c.id, c.name) for c in turn.calls] == [("toolu_new", "get_values")] and turn.text == "先查"
    p.chat_tools("系統", [{"role": "user", "text": "問題"}, {"role": "assistant", "raw": turn.raw},
                          {"role": "tool_results", "results": [("toolu_new", "{}", False)]}], chat.tool_specs())
    echoed = claude_server["requests"][1]["body"]["messages"][1]["content"]
    assert [b["type"] for b in echoed] == ["text", "fallback", "thinking", "tool_use"]
    assert echoed[1] == switch and echoed[2]["signature"] == "sig-new" and echoed[3]["id"] == "toolu_new"


def test_claude_runs_tools_only_when_it_stopped_for_them(claude_server):
    """不是因為要調工具而停下的回覆（例如正常結束），裡面就算有工具調用也不執行。"""
    claude_server["replies"].append(message(
        [{"type": "text", "text": "夠了"}, {"type": "tool_use", "id": "toolu_1", "name": "get_signals", "input": {}}],
        stop="end_turn"))
    turn = claude(claude_server["url"], "claude-opus-5-6").chat_tools("s", [{"role": "user", "text": "q"}],
                                                                     chat.tool_specs())
    assert turn.text == "夠了" and not turn.calls


def test_claude_errors_say_what_to_do():
    """錯誤訊息用我們自己的話：400 時提示思考強度可能不被這個型號支持；截斷時提示調低強度。"""
    pytest.importorskip("anthropic")
    import anthropic
    import httpx2

    from crudelab.llm.providers import AnthropicProvider

    def failing(status):
        def handler(request):
            return httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "secret-detail"}})
        p = AnthropicProvider("claude-test", "test-key-not-real", effort="xhigh")
        p._client = anthropic.Anthropic(api_key="test-key-not-real", max_retries=0,
                                        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
        return p
    for status, words in ((400, "思考強度「xhigh」"), (404, "沒有 claude-test 這個模型"), (403, "沒有權限"),
                          (429, "頻率限制"), (529, "過載")):
        with pytest.raises(LLMError) as caught:
            failing(status).complete("s", "u")
        assert words in str(caught.value) and "secret-detail" not in str(caught.value), status
        assert caught.value.status == status


# ------------------------------ 各家的問答額度 ------------------------------

def test_a_provider_with_a_bigger_budget_gets_more_lookups_in_the_same_rounds(loaded, cfg):
    """Claude 一輪能同時查好幾個數：次數給得多（24），但問模型的輪數各家一樣，一題仍然最多調用 10 次大模型。"""
    from crudelab.llm.providers import AnthropicProvider
    assert (AnthropicProvider.chat_steps, AnthropicProvider.chat_result_chars) == (24, 20000)
    assert (LLMProvider.chat_steps, LLMProvider.chat_result_chars) == (chat.MAX_STEPS, chat.MAX_RESULT_CHARS)

    class Roomy(NativeScript):
        chat_steps, chat_result_chars = 24, 20000

    three = [("get_signals", {})] * 3
    roomy = Roomy(*[calls(*three)] * 4, ToolTurn(text="信號都查到了。"))
    result = chat.answer(roomy, loaded, cfg, "信號？", protocol="native")
    assert len(result["steps"]) == 12 and not result.get("out_of_steps")            # 預設額度到第 8 次就停了
    assert "最多 24 次" in roomy.seen[0]["system"] and f"最多 {chat.MAX_ROUNDS} 輪" in roomy.seen[0]["system"]
    # 輪數不隨額度變：每輪都還要查，問滿 MAX_ROUNDS 輪就停，改為就已查到的作答
    endless = Roomy(*[calls(("get_signals", {}))] * 20, final="只查到信號。")
    result = chat.answer(endless, loaded, cfg, "信號？", protocol="native")
    assert len(endless.seen) == chat.MAX_ROUNDS and result["out_of_steps"] and len(result["steps"]) == chat.MAX_ROUNDS
    # 套上調用限制之後額度和思考強度照樣透出來
    roomy.effort = "high"
    limited = LimitedProvider(roomy, LLMSettings(), "chat")
    assert (limited.chat_steps, limited.chat_result_chars, limited.effort) == (24, 20000, "high")
    # 單次結果給模型看的長度跟着額度走
    long = {"rows": ["數" * 50] * 300}
    assert len(chat._shown(long)) < 7100 < len(chat._shown(long, 20000)) < 20100
