"""檢查修復的瀏覽器回歸：快速切換頁面、問答中途切走、預案的持續天數。

運行：CRUDELAB_E2E=1 pytest tests/e2e
大模型的接口（/api/llm、/api/chat/stream）在瀏覽器裡攔下來用假的回覆，不發任何真實請求。
"""
import json
import os

import pytest

if not os.environ.get("CRUDELAB_E2E"):
    pytest.skip("瀏覽器巡檢默認不跑：設 CRUDELAB_E2E=1", allow_module_level=True)
playwright = pytest.importorskip("playwright.sync_api")

from .test_pages import WIDTH, browser, servers  # noqa: E402, F401  （夾具：演示數據的前後台、瀏覽器）

LLM = {"provider": "deepseek", "provider_name": "DeepSeek", "model": "fake-model", "thinking": False, "source": "後台",
       "supports_thinking": True, "key_name": "DEEPSEEK_API_KEY", "key_set": True, "configured": True, "message": "ok"}


def reply(n: int) -> dict:
    return {"answer": f"假的回答 {n}", "steps": [], "guard_passed": True, "unknown_numbers": [], "provider": "deepseek",
            "model": "fake-model", "protocol": "native"}


@pytest.fixture()
def page(browser):  # noqa: F811
    p = browser.new_page(viewport={"width": WIDTH, "height": 900})
    p.errors = []
    p.on("pageerror", lambda e: p.errors.append(str(e)))
    yield p
    p.close()


def nav(page, name: str) -> None:
    page.click(f'#nav button[data-page="{name}"]')


def stored(page) -> list[dict]:
    """瀏覽器裡存着的對話（只有一個時就是它的問答）。"""
    conversations = json.loads(page.evaluate("() => localStorage.getItem('chat-conversations')") or "[]")
    return conversations[0]["turns"] if conversations else []


def bubbles(page) -> list[str]:
    """頁面上的問和答，各取開頭幾個字。等回答時那一塊進度不算。"""
    return page.eval_on_selector_all(".msg-u, .msg-a:not(.live) .md",
                                     "els => els.map((b) => b.textContent.trim().slice(0, 6))")


def done(n: int) -> dict:
    """推送接口答完時返回的內容。"""
    return {"content_type": "text/event-stream",
            "body": f"data: {json.dumps({'type': 'done', 'result': reply(n)}, ensure_ascii=False)}\n\n"}


def test_slow_page_cannot_overwrite_the_page_opened_after_it(servers, page):  # noqa: F811
    """切得快：總覽的數據還沒回來就點了問答，總覽之後回來的數據不能把問答頁蓋掉。"""
    held = []
    page.route("**/api/llm", lambda route: route.fulfill(json=LLM))
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector("#q")
    page.route("**/api/**", lambda route: route.fallback() if route.request.url.endswith("/api/llm")
               else held.append(route))
    nav(page, "overview")
    page.wait_for_function("() => document.querySelector('main').textContent.startsWith('載入中')")
    page.wait_for_timeout(300)
    assert held, "總覽應該已經發出請求"
    nav(page, "chat")
    page.wait_for_selector("#q")
    page.unroute("**/api/**")
    for _ in range(20):                               # 放行總覽的請求（它後面還會接著發別的）
        while held:
            held.pop().continue_()
        page.wait_for_timeout(100)
    page.wait_for_timeout(1000)
    assert page.inner_text("main h2") == "問答" and page.locator("#q").count() == 1
    assert page.evaluate("() => [...document.querySelector('main').children].map((c) => c.dataset.page)") == ["chat"]
    assert page.inner_text("#nav button.on") == "問答" and not page.errors


def test_chat_answer_survives_switching_pages(servers, page):  # noqa: F811
    """問答中途切到別的頁面：問題和回答都要留著，回來能看到；選字時的 Enter 不送出；沒答成的問題退回輸入框。"""
    held, sent = [], []

    def on_chat(route):
        sent.append(route.request.post_data_json)
        held.append(route)
    page.route("**/api/llm", lambda route: route.fulfill(json=LLM))
    page.route("**/api/chat/stream", on_chat)
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector("#q")

    # 輸入法選字時按 Enter：不送出
    page.fill("#q", "油價")
    for init in ("{ key: 'Enter', isComposing: true, keyCode: 229 }", "{ key: 'Enter', keyCode: 229 }"):
        page.evaluate("init => document.querySelector('#q').dispatchEvent(new KeyboardEvent('keydown', "
                      "{ bubbles: true, cancelable: true, ...eval('(' + init + ')') }))", init)
    page.wait_for_timeout(200)
    assert not sent and page.input_value("#q") == "油價"

    # 1. 問了就切走，回答在別的頁面時到達
    page.fill("#q", "問題一")
    page.press("#q", "Enter")
    page.wait_for_selector("#stop:not([hidden])")                              # 等回答時「送出」換成「停止」
    assert page.is_hidden("#send") and [t["role"] for t in stored(page)] == ["user"]      # 問題先存好了
    nav(page, "calendar")
    page.wait_for_function("() => !document.querySelector('#q')")
    held.pop().fulfill(**done(1))
    page.wait_for_function("() => JSON.parse(localStorage.getItem('chat-conversations'))[0].turns.length === 2")
    page.wait_for_timeout(200)
    assert page.locator(".msg-u, .msg-a").count() == 0 and not page.errors     # 沒有往別的頁面上寫
    nav(page, "chat")
    page.wait_for_selector(".msg-a")
    assert bubbles(page) == ["問題一", "假的回答 1"] and page.is_visible("#send") and page.is_hidden("#stop")

    # 2. 問了、切走、回答到之前又回來：看得到問題和進度，回答到了接在後面
    page.fill("#q", "問題二")
    page.click("#send")
    nav(page, "calendar")
    page.wait_for_function("() => !document.querySelector('#q')")
    nav(page, "chat")
    page.wait_for_selector(".msg-a.live")
    assert bubbles(page) == ["問題一", "假的回答 1", "問題二"] and "思考中" in page.inner_text(".msg-a.live .progress")
    assert page.is_hidden("#send") and page.is_visible("#stop")
    held.pop().fulfill(**done(2))
    page.wait_for_function("() => document.querySelectorAll('.msg-a:not(.live)').length === 2")
    assert bubbles(page) == ["問題一", "假的回答 1", "問題二", "假的回答 2"] and page.inner_text("#msg") == ""
    assert [t["role"] for t in sent[-1]["history"]] == ["user", "assistant"]

    # 3. 不在頁面上時失敗了：回來時問題退回輸入框、看得到錯誤，對話沒有多出半截
    page.fill("#q", "問題三")
    page.click("#send")
    nav(page, "calendar")
    page.wait_for_function("() => !document.querySelector('#q')")
    held.pop().fulfill(status=502, json={"detail": "假的失敗"})
    page.wait_for_function("() => JSON.parse(localStorage.getItem('chat-conversations'))[0].turns.length === 4")
    nav(page, "chat")
    page.wait_for_selector("#q")
    assert len(bubbles(page)) == 4 and page.input_value("#q") == "問題三" and "假的失敗" in page.inner_text("#msg")
    page.click("#new")                                                         # 開新對話：畫面清空，舊的留在列表裡
    assert page.locator(".msg-u, .msg-a").count() == 0 and page.locator(".conv").count() == 1 and not page.errors


def test_playbook_days_and_backtest_step_must_be_whole_numbers(servers, page):  # noqa: F811
    """持續天數填「30天」：提示並且不發請求（以前悄悄變成一直持續）。回測的間隔同理。"""
    created = page.request.post(f"{servers['front']}/api/events",
                                data={"title": "巡檢用事件", "status": "ongoing", "category": "chokepoint"})
    assert created.ok
    sent = []
    page.route("**/apply-playbook", lambda route: (sent.append(route.request.post_data_json),
                                                   route.fulfill(status=400, json={"detail": "到此為止"})))
    page.goto(f"{servers['front']}/#events")
    page.locator("[data-quantify]").first.click()
    page.wait_for_selector("#pb-apply")
    for bad in ("30天", "0", "1.5", "-3"):
        page.fill('[data-days="0"]', bad)
        page.click("#pb-apply")
        page.wait_for_selector("#pb-msg .msg.bad")
        assert "持續天數要填 1 以上的整數" in page.inner_text("#pb-msg") and not sent, bad
    page.fill('[data-days="0"]', "45")
    page.click("#pb-apply")
    page.wait_for_function("() => document.querySelector('#pb-msg').textContent.includes('到此為止')")
    assert sent[0]["impacts"][0]["duration_days"] == 45
    page.fill('[data-days="0"]', "")                                            # 不填 = 一直持續，照舊
    page.click("#pb-apply")
    page.wait_for_timeout(300)
    assert sent[1]["impacts"][0]["duration_days"] is None

    runs = []
    page.route("**/api/backtests", lambda route: route.fallback() if route.request.method != "POST" else (
        runs.append(route.request.post_data_json), route.fulfill(status=400, json={"detail": "到此為止"})))
    nav(page, "backtest")
    page.wait_for_selector("#go")
    page.fill("#step", "5天")
    page.click("#go")
    page.wait_for_selector("#msg .msg.bad")
    assert "間隔要填 1 以上的整數" in page.inner_text("#msg") and not runs
    page.fill("#step", "5")
    page.click("#go")
    page.wait_for_function("() => document.querySelector('#msg').textContent.includes('到此為止')")
    assert runs[0]["step"] == 5 and not page.errors
