"""檢查修復的回歸測試：大模型（數字核對、問答循環、供應商接入、調用限制、配置）以及事件、報告表格的幾處。

全部用假的供應商和假的 httpx，不發任何真實請求。
"""
import io
import json
from datetime import date

import httpx
import pytest
from sqlalchemy import insert, select

from crudelab import events, jin10, projection, report_docx, reports
from crudelab.llm import LLMError, chat, get_provider, limits, status
from crudelab.llm.base import LLMProvider, ToolCall, ToolTurn
from crudelab.llm.guard import unknown_numbers
from crudelab.llm.limits import LimitedProvider
from crudelab.llm.providers import AnthropicProvider
from crudelab.llm.registry import save_choice
from crudelab.llm.tasks import extract_events
from crudelab.models import LLMCall, LLMPause, utcnow
from crudelab.schema import LLMSettings

KEY = "deepseek-" + "fake-key-" + "7d21c9"       # 測試用的假密鑰：拼出來的，不寫成一整串
CLAUDE_KEY = "anthropic-" + "fake-key-" + "not-real"
FAST = dict(provider="deepseek", model="test-model", min_interval_seconds=0)


@pytest.fixture()
def deepseek(monkeypatch, session):
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    for name in ("CRUDELAB_LLM_PROVIDER", "CRUDELAB_LLM_MODEL", "CRUDELAB_LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    return session


def reply_with(monkeypatch, payload, code: int = 200) -> None:
    """讓假的 DeepSeek 對每個請求都回這個 JSON。"""
    monkeypatch.setattr(httpx, "post", lambda url, json=None, **kw: httpx.Response(
        code, request=httpx.Request("POST", url), json=payload))


class Native(LLMProvider):
    """按劇本逐輪回覆的原生工具調用假模型；劇本用完後一直重複最後一輪。"""
    name, model, supports_tools = "fake", "fake-native", True

    def __init__(self, *turns: ToolTurn):
        self.turns, self.seen = list(turns), []

    def complete(self, *a, **k):
        raise AssertionError("原生協議不應該走 complete")

    def chat_tools(self, system, messages, tools, *, max_tokens=4000):
        self.seen.append([dict(m) for m in messages])
        return self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]


class Script(LLMProvider):
    """通用協議的假模型：按順序回覆給定的文字。"""
    name, model = "fake", "fake-json"

    def __init__(self, *replies: str):
        self.replies = list(replies)

    def complete(self, system, user, *, json=False, max_tokens=4000):
        return self.replies.pop(0)


# ------------------------------ C1 數字核對 ------------------------------

def test_guard_checks_numbers_glued_to_chinese_characters():
    """中文行文不加空格：緊貼在中文字後面的數字也要核對。"""
    text = "油價漲至85.5美元/桶，預計上漲15%，庫存增加350萬桶"
    assert unknown_numbers(text, "布倫特為70美元") == ["85.5", "15", "350"]
    assert unknown_numbers("布倫特收在70美元", "布倫特為70美元") == []
    assert unknown_numbers("價差擴大到−3.2美元，約合漲了25%", '{"value": -3.2, "share": 0.25}') == []
    assert unknown_numbers("庫存為430,000桶，產量1,234.5千桶", "庫存 430000，產量 1234.5") == []
    assert unknown_numbers("庫存為431,000桶", "庫存 430000") == ["431,000"]


def test_guard_ignores_codes_and_known_dates():
    """代碼裡的數字不算；日期在依據裡出現過就不算（兩種寫法都一樣）。"""
    reference = '{"code": "CRK_US_321", "date": "2026-10-23", "value": 24.49}'
    assert unknown_numbers("CRK_US_321 和 TS_BRENT_M1_M3 在2026-10-23是24.49", reference) == []
    assert unknown_numbers("截至2026年10月23日，裂解價差為24.49美元", reference) == []
    assert unknown_numbers("截至2026年10月27日", reference) == ["27"]
    assert unknown_numbers("M1合約、Q3、第3季", "") == []                    # 緊貼字母的不算；3 本來就在容許的小整數裡


def test_guard_comma_is_only_a_thousands_separator():
    """「81,66和1.5」是三個數；逗號後面不是三位數字就不是千分位。"""
    assert unknown_numbers("分別是81,66和1.5", "81 66 1.5") == []
    assert unknown_numbers("分別是81,66和1.5", "") == ["81", "66", "1.5"]
    assert unknown_numbers("共430,000桶", "8166") == ["430,000"]


# ------------------------------ H43 / M30 問答循環 ------------------------------

def test_native_loop_stops_when_the_model_keeps_sending_broken_arguments(loaded, cfg):
    """參數解析失敗的調用不算一步，但輪數有上限：不會一直問到每日額度用完。"""
    broken = ToolTurn(text="", calls=[ToolCall("c1", "get_values", None, "參數不是合法的 JSON")], raw={"x": 1})
    provider = Native(broken)
    with pytest.raises(LLMError, match=f"查了 {chat.MAX_STEPS} 步仍沒有得出回答"):
        chat.answer(provider, loaded, cfg, "隨便問問", protocol="native")
    assert len(provider.seen) == chat.MAX_STEPS + 1

    recovered = Native(broken, broken, ToolTurn(text="好的。"))                 # 壞了兩輪後改正：照常回答，壞的不進步驟
    assert chat.answer(recovered, loaded, cfg, "隨便問問", protocol="native")["steps"] == []


@pytest.mark.parametrize("name, args", [
    ("get_values", {"code": "SPR_BRENT_WTI", "last": "abc"}), ("get_values", {"code": "SPR_BRENT_WTI", "last": None}),
    ("get_values", {"code": "SPR_BRENT_WTI", "last": float("nan")}),
    ("get_values", {"code": "SPR_BRENT_WTI", "last": float("inf")}), ("get_values", {"code": ["x"]}),
    ("get_values", {"code": "SPR_BRENT_WTI", "scenario": {"a": 1}}), ("search", {"query": None}),
    ("what_if", {"parameters": "abc"}), ("what_if", {"parameters": [1]}),
    ("what_if", {"adjustments": [{"target": "BAL_GLOBAL_S_OPEC", "delta": 1}], "price_adjustment": "abc"}),
    ("what_if", {"adjustments": "abc"}), ("what_if", {"watch": 5, "price_adjustment": 1}),
])
def test_wrong_argument_types_go_back_to_the_model(loaded, cfg, name, args):
    """模型給的參數類型不對：交還給模型改正（{"error": …}），不變成 500。"""
    provider = Native(ToolTurn(text="", calls=[ToolCall("c", name, args)], raw={}), ToolTurn(text="好的。"))
    result = chat.answer(provider, loaded, cfg, "隨便問問", protocol="native")
    assert result["answer"] == "好的。"
    [step] = result["steps"]
    assert step["tool"] == name and (set(step["result"]) == {"error"} or name == "search")
    json.dumps(result, default=str)                                             # 結果能序列化給頁面


def test_json_protocol_does_not_trust_numbers_the_model_put_in_tool_arguments(loaded, cfg):
    """模型自己寫進工具參數的數字不能算「查到的」。使用者問題和歷史對話裡的數字仍然算。"""
    provider = Script(json.dumps({"tool": "search", "args": {"query": "88.5"}}),
                      json.dumps({"answer": "Brent 大約在 88.5 美元。"}))
    result = chat.answer(provider, loaded, cfg, "Brent 多少錢？", protocol="json")
    assert result["guard_passed"] is False and result["unknown_numbers"] == ["88.5"]

    history = [{"role": "user", "content": "假設 Brent 在 77.7"}, {"role": "assistant", "content": "好。"}]
    provider = Script(json.dumps({"answer": "你說的是 77.7，現在問的是 66.6。"}))
    assert chat.answer(provider, loaded, cfg, "那 66.6 呢？", history, protocol="json")["guard_passed"] is True


def test_history_always_starts_with_a_user_turn(loaded, cfg):
    """歷史以助手開頭（截斷後常見）時去掉開頭的助手輪：Claude 不接受以助手開頭的對話。"""
    provider = Native(ToolTurn(text="好"))
    history = [{"role": "assistant", "content": "先前的回答"}, {"role": "assistant", "content": "又一個"},
               {"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"}]
    chat.answer(provider, loaded, cfg, "q", history, protocol="native")
    assert [(m["role"], m["text"]) for m in provider.seen[0]] == [("user", "u1"), ("assistant", "a1"), ("user", "q")]

    long = [{"role": "user" if i % 2 else "assistant", "content": f"t{i}"}
            for i in range(2 * chat.MAX_HISTORY_TURNS + 1)]
    provider = Native(ToolTurn(text="好"))
    chat.answer(provider, loaded, cfg, "q", long, protocol="native")
    assert provider.seen[0][0]["role"] == "user" and provider.seen[0][0]["text"] == "t1"


# ------------------------------ M30-3 / M30-4 兼容接口的回覆 ------------------------------

def test_truncated_replies_are_recorded_as_200_and_do_not_pause(deepseek, monkeypatch):
    """對方正常應答、只是回覆被截斷：記 200，不算「連不上」，連著幾次也不暫停。"""
    reply_with(monkeypatch, {"choices": [{"message": {"content": "半截"}, "finish_reason": "length"}],
                             "usage": {"prompt_tokens": 400, "completion_tokens": 2000}})
    provider = get_provider("chat", LLMSettings(**FAST))
    for _ in range(4):
        with pytest.raises(LLMError, match="截斷") as failure:
            provider.complete("s", "u")
        assert failure.value.status == 200 and not isinstance(failure.value, limits.LLMLimitError)
    deepseek.expire_all()
    assert [(c.status, c.http_status) for c in deepseek.scalars(select(LLMCall))] == [("failed", 200)] * 4
    assert deepseek.get(LLMPause, "deepseek") is None

    reply_with(monkeypatch, {"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]})
    with pytest.raises(LLMError, match="沒有回覆內容") as failure:
        provider.chat_tools("s", [{"role": "user", "text": "q"}], chat.tool_specs())
    assert failure.value.status == 200


def test_connection_failures_still_pause(deepseek, monkeypatch):
    """真的連不上（沒有狀態碼）照舊：連續 3 次就暫停。"""
    def post(url, json=None, **kw):
        raise httpx.ConnectError("boom")
    monkeypatch.setattr(httpx, "post", post)
    provider = get_provider("chat", LLMSettings(**FAST))
    for _ in range(3):
        with pytest.raises(LLMError, match="連不上"):
            provider.complete("s", "u")
    deepseek.expire_all()
    assert "連續 3 次" in deepseek.get(LLMPause, "deepseek").reason


@pytest.mark.parametrize("payload", [
    {"choices": [None]}, {"choices": [{"message": None, "finish_reason": "stop"}]}, {"choices": [{"message": "x"}]},
    {"choices": None}, {"choices": []}, {"choices": [{"message": {"content": None, "tool_calls": [None]}}]},
    {"choices": [{"message": {"content": ["不是文字"]}}]}, [1, 2],
])
def test_malformed_replies_become_llm_errors(deepseek, monkeypatch, payload):
    """畸形的回覆一律是 LLMError（格式不符合預期或沒有回覆內容），不是 AttributeError / TypeError。"""
    reply_with(monkeypatch, payload)
    provider = get_provider("chat", LLMSettings(**FAST, max_requests_per_minute=100))
    for call in (lambda: provider.complete("s", "u"),
                 lambda: provider.chat_tools("s", [{"role": "user", "text": "q"}], chat.tool_specs())):
        with pytest.raises(LLMError, match="格式不符合預期|沒有回覆內容") as failure:
            call()
        assert failure.value.status == 200


# ------------------------------ M30-6 抽取事件 ------------------------------

def test_blank_title_drops_one_draft_not_the_whole_extraction(sites, cfg, monkeypatch):
    """標題只有空白的那一條算丟棄，其餘草稿照常保存。"""
    class Fake(LLMProvider):
        name, model = "fake", "m"

        def complete(self, *a, **k):
            return json.dumps({"events": [{"title": "   "}, {"title": "  正常事件  "}, {"title": ""}]})

    found, dropped = extract_events(Fake(), "文字", cfg)
    assert [e.title for e in found] == ["正常事件"] and dropped == 2

    from crudelab.api.routes import geo
    monkeypatch.setattr(geo, "get_provider", lambda *a, **k: Fake())
    r = sites["front"].post("/api/events/extract", json={"text": "這是一段足夠長的新聞文字，用來測試。"})
    assert r.status_code == 200, r.text
    assert r.json()["dropped"] == 2 and [e["title"] for e in sites["front"].get("/api/events").json()] == ["正常事件"]


# ------------------------------ Claude 的接入 ------------------------------

def test_claude_client_never_retries_and_uses_the_configured_timeout(session, monkeypatch):
    """SDK 預設會自動重試 2 次：必須關掉。超時用 config/llm.yaml 的 timeout_seconds，但至少 600 秒：
    流式接收時它管的是「多久沒收到任何東西」，高強度思考開頭可能靜默較久。"""
    pytest.importorskip("anthropic")
    from crudelab.llm import registry
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAUDE_KEY)
    for name in ("CRUDELAB_LLM_MODEL", "CRUDELAB_LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CRUDELAB_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("CRUDELAB_LLM_MODEL", "claude-test")
    provider = registry._raw_provider(LLMSettings(timeout_seconds=77))
    assert isinstance(provider, AnthropicProvider)
    assert provider._client.max_retries == 0 and provider._client.timeout == 600 and provider.effort is None
    assert AnthropicProvider("claude-test", CLAUDE_KEY)._client.max_retries == 0


def test_claude_small_requests_get_a_small_but_workable_max_tokens():
    """連通測試只要 50 個 token：不留一般調用那麼多（舊型號不接受 16000），但也不能照 50 給。
    思考關不掉的型號（Opus 5.6）會先把這 50 用完，連通測試就報「被截斷」；一般調用仍留出思考的長度。"""
    pytest.importorskip("anthropic")
    provider, sent = AnthropicProvider("claude-test", CLAUDE_KEY), []

    class Block:
        type, text = "text", "正常"

    class Reply:
        content, stop_reason = [Block()], "end_turn"

    provider._create = lambda request: sent.append(request) or Reply()         # type: ignore[method-assign]
    assert provider.complete("s", "連通測試", max_tokens=50) == "正常"
    provider.complete("s", "u", max_tokens=2000)
    provider.chat_tools("s", [{"role": "user", "text": "q"}], [], max_tokens=2000)
    provider.complete("s", "u", max_tokens=32000)
    assert [r["max_tokens"] for r in sent] == [4000, 16000, 16000, 32000]


# ------------------------------ H44-2 同時失敗時的暫停記錄 ------------------------------

def test_pause_row_conflict_does_not_leave_the_call_running(deepseek, monkeypatch):
    """兩個請求同時失敗、搶著建同一行暫停記錄：輸的那個改為更新已有的行，調用記錄照常收尾，原本的錯誤照常拋出。"""
    reply_with(monkeypatch, {"error": "no"}, code=401)
    real_rule = limits._pause_rule

    def rule_after_someone_else_inserted(http_status, strikes, session, provider):
        # 模擬另一個進程在「讀到沒有暫停」和「插入暫停」之間先插了一行（繞過這個會話的緩存）
        session.execute(insert(LLMPause).values(provider=provider, until=utcnow(), reason="別的請求先寫的", strikes=0))
        return real_rule(http_status, strikes, session, provider)
    monkeypatch.setattr(limits, "_pause_rule", rule_after_someone_else_inserted)

    with pytest.raises(LLMError, match="401") as failure:
        get_provider("chat", LLMSettings(**FAST)).complete("s", "u")
    assert failure.value.status == 401
    deepseek.expire_all()
    [call] = deepseek.scalars(select(LLMCall))
    assert (call.status, call.http_status) == ("failed", 401) and call.finished_at is not None
    pause = deepseek.get(LLMPause, "deepseek")
    assert pause.reason == "密鑰無效或沒有權限" and pause.until > utcnow()
    assert limits.usage(deepseek, "deepseek")["running"] == 0


def test_bookkeeping_failure_never_hides_the_original_error(deepseek, monkeypatch):
    """記錄失敗這一步自己出錯時，使用者看到的仍然是原本的錯誤。"""
    reply_with(monkeypatch, {"error": "no"}, code=401)

    def broken(self, *args):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(LimitedProvider, "_finish", broken)
    with pytest.raises(LLMError, match="401"):
        get_provider("chat", LLMSettings(**FAST)).complete("s", "u")


# ------------------------------ H45 兼容接口的地址 ------------------------------

def test_compatible_base_url_survives_a_resave(sites, deepseek, monkeypatch):
    """頁面再保存一次（沒有重新填地址）不能把已存的接口地址清空；頁面能拿到已存的地址來預填。"""
    monkeypatch.setenv("CRUDELAB_LLM_API_KEY", "compat-" + "fake-key-" + "123456")
    from crudelab import credentials
    monkeypatch.setattr(credentials, "_cache", None)
    admin, url = sites["admin"], "https://llm.example.invalid/v1"
    body = {"provider": "compatible", "model": "m-a", "thinking": False}
    assert admin.put("/api/llm/choice", json={**body, "base_url": url}).status_code == 200
    state = admin.get("/api/llm/usage").json()["status"]
    assert state["base_url"] == url and state["configured"] is True

    for blank in (None, "", "   "):                                              # 頁面沒填時送的是 null
        r = admin.put("/api/llm/choice", json={**body, "model": "m-b", "base_url": blank})
        assert r.status_code == 200 and r.json()["base_url"] == url
    state = admin.get("/api/llm/usage").json()["status"]
    assert (state["model"], state["base_url"], state["configured"]) == ("m-b", url, True)

    other = "https://other.example.invalid/v1"                                    # 填了新的就換
    assert admin.put("/api/llm/choice", json={**body, "base_url": other}).json()["base_url"] == other
    assert admin.put("/api/llm/choice", json={**body, "base_url": "http://plain.example.invalid"}).status_code == 400
    # 換了供應商：不把上一家的地址帶過去
    assert admin.put("/api/llm/choice", json={"provider": "deepseek", "model": "d"}).json()["base_url"] == ""
    assert admin.put("/api/llm/choice", json=body).json()["base_url"] == ""
    assert status(LLMSettings())["configured"] is False


def test_save_choice_keeps_stored_base_url_only_for_the_same_provider(session):
    save_choice(session, "compatible", "m", False, "t", "https://a.example.invalid/v1")
    session.flush()
    assert save_choice(session, "compatible", "m2", False, "t", None)["base_url"] == "https://a.example.invalid/v1"
    assert save_choice(session, "openai", "gpt", False, "t", None)["base_url"] == ""


# ------------------------------ 事件、報告表格、推演提示、快訊連結 ------------------------------

def test_event_draft_must_be_a_bool(sites, session, cfg):
    """draft 給 null：乾淨的 400，不是資料庫的 IntegrityError。"""
    front = sites["front"]
    created = front.post("/api/events", json={"title": "測試事件"}).json()
    r = front.patch(f"/api/events/{created['id']}", json={"draft": None})
    assert r.status_code == 400 and "draft" in r.json()["detail"]
    with pytest.raises(events.EventError, match="draft"):
        events.update(session, cfg, created["id"], {"draft": "yes"})
    assert front.patch(f"/api/events/{created['id']}", json={"draft": False}).status_code == 200


def test_report_tables_escape_pipes_and_newlines():
    """格子裡的豎線和換行不能把表格拆壞；Word 版按沒有轉義的豎線拆，格子內容原樣還原。"""
    lines = reports._table(["事件", "狀態"], [["紅海|航道受阻\n第二行", "持續中"], ["普通", "a\r\nb"]])
    assert lines == ["| 事件 | 狀態 |", "|---|---|", "| 紅海\\|航道受阻 第二行 | 持續中 |", "| 普通 | a b |", ""]

    from docx import Document
    document = Document(io.BytesIO(report_docx.to_docx("# 報告\n\n" + "\n".join(lines), title="t")))
    [table] = document.tables
    assert [[c.text for c in row.cells] for row in table.rows] == [
        ["事件", "狀態"], ["紅海|航道受阻 第二行", "持續中"], ["普通", "a b"]]
    assert report_docx._cells("| a | | b\\| |") == ["a", "", "b|"]


def test_weekly_report_survives_an_event_title_with_a_pipe(loaded, cfg):
    events.create(loaded, cfg, title="紅海|航道受阻\n第二行", status="ongoing", started_on=date(2026, 10, 1))
    loaded.flush()
    markdown = reports.generate(loaded, cfg, "weekly").markdown
    [row] = [line for line in markdown.splitlines() if "航道受阻" in line]
    assert row.startswith("| 紅海\\|航道受阻 第二行 | ") and len(report_docx._cells(row)) == 5


def test_probability_problem_message_shows_one_decimal(session, cfg):
    """99.6% 不能顯示成「是 100%，不等於 100%」。"""
    p = projection.create(session, "測試")
    for share in (0.33, 0.33):
        projection.add_case(session, cfg, p.id, "分支", None, share)
    for case in projection.compute(session, cfg, p.id)["cases"]:
        if case["probability"] == 1.0:                                          # 新建時自帶的基準分支
            projection.update_case(session, case["id"], probability=0.336)
    session.flush()
    result = projection.compute(session, cfg, p.id)
    assert result["total_probability"] == pytest.approx(0.996)
    assert any("機率之和是 99.6%，不等於 100%" in problem for problem in result["problems"])


@pytest.mark.parametrize("raw, kept", [
    ("https://flash.jin10.com/detail/1", "https://flash.jin10.com/detail/1"), ("HTTP://x.example/a", "HTTP://x.example/a"),
    ("  https://x.example/a ", "https://x.example/a"), ("javascript:alert(1)", None), ("data:text/html,x", None),
    ("//x.example/a", None), ("", None), (None, None), (123, None),
])
def test_flash_url_must_be_http(raw, kept):
    """快訊的原文連結只收 http(s)：頁面會把它放進連結裡。"""
    assert jin10._http_url(raw) == kept


def test_guard_number_forms_that_used_to_slip_through():
    """千分位後面還跟着數字的不是千分位；「.85」「1.5e6」也要核對；14.5% 寫成 15% 是正常的進位。"""
    assert unknown_numbers("共 81,1000 桶", "81 和 1000") == []
    assert unknown_numbers("共 81,100999 桶", "81") == ["100999"]
    assert unknown_numbers("相關係數 .85", "0.5") == [".85"] and unknown_numbers("相關係數 .85", "0.85") == []
    assert unknown_numbers("約 1.5e6 桶", "1500000") == [] and unknown_numbers("約 2e6 桶", "1500000") == ["2e6"]
    assert unknown_numbers("佔 15%", '{"share": 0.145}') == []
    assert unknown_numbers("佔 16%", '{"share": 0.145}') == ["16"]
    assert unknown_numbers("約 1e309 桶", "100") == ["1e309"]                  # 無窮大：不報錯，算對不上
    assert unknown_numbers("參考", "1e309") == []


def test_get_values_returns_recent_history_not_only_forecasts(session, cfg):
    """帶預測期的指標：最近幾期要取到已經發生的為止。最後 10 個點全是未來的預測時，不能把預測當近期走勢交給模型。"""
    from datetime import date

    import pandas as pd

    from crudelab.indicators import IndicatorEngine
    from crudelab.ingest import Obs, write_observations
    first = pd.Timestamp(date.today()).to_period("M").to_timestamp() - pd.DateOffset(months=6)
    months = pd.date_range(first, periods=30, freq="MS")
    write_observations(session, [Obs("IEA_STK_OECD_TOTAL", m.date(), 2700.0 + i) for i, m in enumerate(months)],
                       "manual")
    session.commit()
    code = next(c for c, i in cfg.indicators.items() if i.formula.strip() == "IEA_STK_OECD_TOTAL")
    out = chat.tool_get_values(chat._Ctx(session, cfg, IndicatorEngine(session, cfg)), code, last=5)
    assert out["forecast_until"] and len(out["points"]) == 5
    assert out["points"][-1]["date"] == out["last_date"] <= date.today().isoformat()
