"""思考強度（只有 Claude 支持）：後台保存、問答頁逐題另選、套到 Claude 的請求上。"""
import pytest

from crudelab.llm import LLMNotConfigured, get_provider, status
from crudelab.llm import chat as chat_service
from crudelab.llm.providers import AnthropicProvider
from crudelab.llm.registry import EFFORTS, save_choice
from crudelab.schema import LLMSettings

KEY = "anthropic-" + "fake-key-" + "not-real"


@pytest.fixture()
def claude_key(monkeypatch, session):
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    for name in ("CRUDELAB_LLM_PROVIDER", "CRUDELAB_LLM_MODEL", "CRUDELAB_LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    return session


def test_effort_is_saved_for_claude_only(claude_key):
    session = claude_key
    assert list(EFFORTS) == ["low", "medium", "high", "xhigh", "max"]           # 接口要的寫法，由低到高
    assert save_choice(session, "anthropic", "claude-opus-5-6", False, "t", effort="high")["effort"] == "high"
    session.commit()
    st = status(LLMSettings())
    assert st["supports_effort"] and st["effort"] == "high" and st["configured"]
    assert [e["code"] for e in st["efforts"]] == list(EFFORTS) and st["efforts"][3]["name"] == "很高"
    assert get_provider("chat", LLMSettings()).effort == "high"
    # 沒選：不存、不發，用模型自己的預設
    assert save_choice(session, "anthropic", "claude-opus-5-6", False, "t")["effort"] == ""
    session.commit()
    assert status(LLMSettings())["effort"] is None and get_provider("chat", LLMSettings()).effort is None
    # 別家沒有這個參數：給了也不存
    assert save_choice(session, "deepseek", "m", True, "t", effort="max")["effort"] == ""
    session.commit()
    assert status(LLMSettings())["supports_effort"] is False
    # 不認識的寫法直接報錯，不悄悄當成沒選
    with pytest.raises(LLMNotConfigured, match="不認識的思考強度"):
        save_choice(session, "anthropic", "claude-opus-5-6", False, "t", effort="extreme")


def test_one_question_can_use_another_effort(claude_key):
    """問答頁逐題另選：只管這一次，不改後台存的；不給就用後台存的；這一家不支持時不起作用。"""
    session = claude_key
    save_choice(session, "anthropic", "claude-opus-5-6", False, "t", effort="medium")
    session.commit()
    once = get_provider("chat", LLMSettings(), effort="max")
    assert isinstance(once.inner, AnthropicProvider) and once.effort == once.inner.effort == "max"
    assert get_provider("chat", LLMSettings()).effort == "medium"
    assert get_provider("chat", LLMSettings(), effort="").effort == "medium"
    with pytest.raises(LLMNotConfigured, match="不認識的思考強度"):
        get_provider("chat", LLMSettings(), effort="extreme")


def test_admin_page_saves_effort_and_the_chat_api_passes_it_on(sites, claude_key, monkeypatch):
    admin, front = sites["admin"], sites["front"]
    listed = {p["code"]: p for p in admin.get("/api/llm/usage").json()["providers"]}
    assert listed["anthropic"]["effort"] is True and listed["deepseek"]["effort"] is False
    body = {"provider": "anthropic", "model": "claude-opus-5-6", "thinking": False, "effort": "xhigh"}
    assert admin.put("/api/llm/choice", json=body).json()["effort"] == "xhigh"
    assert admin.put("/api/llm/choice", json={**body, "effort": "extreme"}).status_code == 400
    shown = front.get("/api/llm").json()                    # 問答頁靠這個決定顯不顯示強度的選單、預設是哪一檔
    assert shown["supports_effort"] and shown["effort"] == "xhigh" and len(shown["efforts"]) == 5

    asked = []

    def fake_answer(provider, session, cfg, question, history=None, protocol="auto"):
        asked.append(provider.effort)
        return {"answer": "好", "steps": [], "unknown_numbers": [], "guard_passed": True, "provider": provider.name,
                "model": provider.model, "protocol": "native", "effort": provider.effort}
    monkeypatch.setattr(chat_service, "answer", fake_answer)
    assert front.post("/api/chat", json={"question": "q"}).json()["effort"] == "xhigh"
    assert front.post("/api/chat", json={"question": "q", "effort": "low"}).json()["effort"] == "low"
    assert front.post("/api/chat", json={"question": "q", "effort": None}).json()["effort"] == "xhigh"
    assert asked == ["xhigh", "low", "xhigh"]
    assert front.post("/api/chat", json={"question": "q", "effort": "extreme"}).status_code == 409


def test_usage_log_shows_the_effort(claude_key, monkeypatch):
    """調用記錄裡標上這次用的強度（後台「最近的調用」那一欄）。"""
    from sqlalchemy import select

    from crudelab.models import LLMCall
    session = claude_key
    save_choice(session, "anthropic", "claude-opus-5-6", False, "t", effort="high")
    session.commit()
    provider = get_provider("test", LLMSettings(min_interval_seconds=0))
    monkeypatch.setattr(provider.inner, "complete", lambda *a, **k: "正常")
    assert provider.complete("s", "u", max_tokens=50) == "正常"
    session.expire_all()
    assert session.scalars(select(LLMCall.model)).all() == ["claude-opus-5-6（high）"]


def test_web_search_switch_is_saved_for_claude_only(sites, claude_key):
    """聯網搜索是後台的開關，預設關，只有 Claude 有；存下來之後問答用的那個對象帶着它。"""
    session, admin = claude_key, sites["admin"]
    listed = {p["code"]: p for p in admin.get("/api/llm/usage").json()["providers"]}
    assert listed["anthropic"]["web"] is True and listed["deepseek"]["web"] is False
    body = {"provider": "anthropic", "model": "claude-opus-5-6", "thinking": False}
    assert admin.put("/api/llm/choice", json=body).json()["web"] is False              # 不給就是關
    assert status(LLMSettings())["web"] is False and get_provider("chat", LLMSettings()).web is False
    assert admin.put("/api/llm/choice", json={**body, "web": True}).json()["web"] is True
    st = sites["front"].get("/api/llm").json()
    assert st["supports_web"] is True and st["web"] is True
    provider = get_provider("chat", LLMSettings())
    assert provider.web is True and provider.inner.web is True
    assert save_choice(session, "deepseek", "m", False, "t", web=True)["web"] is False   # 別家沒有，給了也不存
    session.commit()
    st = status(LLMSettings())
    assert st["supports_web"] is False and st["web"] is False
