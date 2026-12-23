"""自查（2026-12-23）問答頁：獨立審查在瀏覽器裡復現出來的問題，每條一個回歸測試。

運行：CRUDELAB_E2E=1 pytest tests/e2e
大模型的接口（/api/llm、/api/chat/stream）在瀏覽器裡攔下來用假的回覆，不發任何真實請求。
"""
import json
import os
import re

import pytest

if not os.environ.get("CRUDELAB_E2E"):
    pytest.skip("瀏覽器巡檢默認不跑：設 CRUDELAB_E2E=1", allow_module_level=True)
playwright = pytest.importorskip("playwright.sync_api")

from .test_pages import CHAT_ON, WIDTH, browser, reply, servers, sse_body  # noqa: E402, F401  （夾具和假回覆）

STORE = "chat-conversations"


def fake_llm(page, answer: str = "好", sent: list | None = None) -> None:
    page.route("**/api/llm", lambda route: route.fulfill(json=CHAT_ON))

    def stream(route):
        if sent is not None:
            sent.append(json.loads(route.request.post_data))
        route.fulfill(content_type="text/event-stream", body=sse_body(reply(answer)))
    page.route("**/api/chat/stream", stream)


def open_chat(page, servers, seed=None, current: str | None = None):  # noqa: F811
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector("#q")
    if seed is not None:
        page.evaluate("([key, value, current]) => { localStorage.setItem(key, value);"
                      " if (current) sessionStorage.setItem('chat-current', current); }",
                      [STORE, seed if isinstance(seed, str) else json.dumps(seed), current])
        page.reload()
        page.wait_for_selector("#q")


def talk(n: int, long_at: int | None = None) -> list[dict]:
    """n 組問答。long_at 那一組的回答超過 8000 字，而且第 8000 個位置正好是一個表情（兩個單位）的前半個。"""
    turns = []
    for i in range(1, n + 1):
        answer = "甲" * 7999 + "😀" + "乙" * 50 if i == long_at else f"回答 {i}"
        turns += [{"role": "user", "content": f"問題 {i}"}, {"role": "assistant", "content": answer, "steps": []}]
    return turns


@pytest.fixture()
def page(browser):  # noqa: F811
    p = browser.new_page(viewport={"width": WIDTH, "height": 900})
    p.errors = []
    p.on("pageerror", lambda e: p.errors.append(str(e)))
    yield p
    assert not p.errors, p.errors
    p.close()


def test_chat_works_on_a_plain_http_lan_address(servers):  # noqa: F811
    """內網用 http 加主機名 / IP 訪問（README 的 --host 0.0.0.0）時瀏覽器不給 crypto.randomUUID 和剪貼板接口。
    原來一送出就報錯、什麼都沒發出去（本機地址上是好的，所以測試一直沒發現）。"""
    port = servers["front"].rsplit(":", 1)[1]
    with playwright.sync_playwright() as p:
        chrome = p.chromium.launch(executable_path=os.environ.get("CRUDELAB_CHROMIUM") or None,
                                   args=["--host-resolver-rules=MAP crude.lan 127.0.0.1"])
        try:
            tab = chrome.new_page(viewport={"width": WIDTH, "height": 900})
            errors, sent = [], []
            tab.on("pageerror", lambda e: errors.append(str(e)))
            fake_llm(tab, "Brent 80。", sent)
            tab.goto(f"http://crude.lan:{port}/#chat")
            tab.wait_for_selector("#q")
            assert tab.evaluate("[window.isSecureContext, typeof crypto.randomUUID]") == [False, "undefined"]
            tab.fill("#q", "Brent 多少？")
            tab.keyboard.press("Enter")
            tab.locator(".msg-a .md", has_text="Brent 80。").wait_for()
            assert len(sent) == 1 and not errors
            tab.click("[data-copy]")                     # 沒有剪貼板接口也不報錯（換一種做法複製）
            tab.wait_for_timeout(200)
            assert tab.locator("[data-copy]").inner_text() in ("已複製", "複製不了") and not errors
        finally:
            chrome.close()


def test_a_long_conversation_keeps_working(page, servers):  # noqa: F811
    """接口一次最多收 40 條歷史、每條 8000 字、問題 2000 字。原來整個對話都帶上：問到第 22 題接口拒收，
    這個對話從此問不了；截到 8000 字時把表情從中間切開，接口也拒收。現在只帶最近 40 條、不切半個字符；
    問題太長說人話，不發出去。"""
    sent: list = []
    fake_llm(page, "第 26 題的回答", sent)
    seed = [{"id": "c1", "title": "長對話", "at": "2026-12-23T00:00:00Z", "turns": talk(25, 24)}]
    open_chat(page, servers, seed, "c1")
    page.fill("#q", "第 26 題")
    page.keyboard.press("Enter")
    page.locator(".msg-a .md", has_text="第 26 題的回答").wait_for()
    history = sent[0]["history"]
    assert len(history) == 40 and history[0] == {"role": "user", "content": "問題 6"}
    assert all(len(t["content"]) <= 8000 for t in history)
    cut = next(t["content"] for t in history if t["content"].startswith("甲"))
    assert len(cut) == 7999 and not re.search(r"[\ud800-\udfff]", cut)      # 表情整個不要，不留半個
    page.fill("#q", "很" * 2001)
    page.keyboard.press("Enter")
    assert "問題太長了（2001 字）" in page.inner_text("#msg") and len(sent) == 1
    assert len(page.input_value("#q")) == 2001                             # 寫的東西還在，可以改短


def test_a_failure_is_reported_even_after_moving_to_another_conversation(page, servers):  # noqa: F811
    """等回答的時候開了新對話，那一題失敗了：原來問題和錯誤都悄悄沒了（只在還看着那個對話時才顯示）。"""
    held = []
    page.route("**/api/llm", lambda route: route.fulfill(json=CHAT_ON))
    page.route("**/api/chat/stream", lambda route: held.append(route))
    open_chat(page, servers, "[]")
    page.fill("#q", "很用心寫的一個問題")
    page.keyboard.press("Enter")
    page.wait_for_selector(".msg-a.live")
    page.click("#new")
    held[0].fulfill(content_type="text/event-stream",
                    body='data: {"type": "error", "message": "對方回報錯誤 529"}\n\n')
    page.locator("#msg", has_text="沒有答成").wait_for()
    assert "很用心寫的一個問題" in page.inner_text("#msg") and "對方回報錯誤 529" in page.inner_text("#msg")
    assert page.input_value("#q") == ""                  # 不是這個對話的問題，不塞進這裡的輸入框
    page.click("#new")                                   # 換對話之後提示不跟着走
    assert page.inner_text("#msg").strip() == ""


def test_finishing_an_answer_does_not_move_what_the_user_is_reading(page, servers):  # noqa: F811
    """等回答時往上翻、展開了前面某個回答的「依據」：回答到了整頁重畫，原來會跳到最底、展開的都收起來。"""
    held = []
    page.route("**/api/llm", lambda route: route.fulfill(json=CHAT_ON))
    page.route("**/api/chat/stream", lambda route: held.append(route))
    turns = talk(12)
    for t in turns:
        if t["role"] == "assistant":
            t["content"] = "很長的回答。\n\n" * 12
    open_chat(page, servers, [{"id": "c1", "title": "對話", "at": "2026-12-23T00:00:00Z", "turns": turns}], "c1")
    page.fill("#q", "新的問題")
    page.keyboard.press("Enter")
    page.wait_for_selector(".msg-a.live")
    page.evaluate("document.querySelector('#scroll').scrollTop = 600")
    page.locator(".msg-a details.steps").nth(1).evaluate("d => { d.open = true; }")
    held[0].fulfill(content_type="text/event-stream", body=sse_body(reply("新的回答")))
    page.locator(".msg-a .md", has_text="新的回答").wait_for()
    assert page.evaluate("document.querySelector('#scroll').scrollTop") == 600
    assert page.locator(".msg-a details.steps").nth(1).evaluate("d => d.open")
    page.evaluate("document.querySelector('#scroll').scrollTop = 1e9")     # 本來就在最底的，新回答到了跟到最底
    page.fill("#q", "再問一個")
    page.keyboard.press("Enter")
    page.wait_for_selector(".msg-a.live")
    held[1].fulfill(content_type="text/event-stream", body=sse_body(reply("最後的回答")))
    page.locator(".msg-a .md", has_text="最後的回答").wait_for()
    assert page.evaluate("(() => { const b = document.querySelector('#scroll');"
                         " return b.scrollHeight - b.scrollTop - b.clientHeight; })()") < 5


def test_text_in_angle_brackets_stays_in_the_answer(page, servers):  # noqa: F811
    """回答裡帶尖括號的字原來整個不見了（「價差 <WTI> 與 <Brent>」變成「價差  與 」），一個孤零零的 <title>
    還會把後面的內容吞掉。現在照原樣顯示成文字；真的腳本照樣不會執行。"""
    answer = ("價差 <WTI> 與 <Brent>。\n\n<title>標題\n\n後面的內容。\n\n"
              "<script>window.pwned = 1</script><img src=x onerror=\"window.pwned = 1\">")
    fake_llm(page, answer)
    open_chat(page, servers, "[]")
    page.fill("#q", "q")
    page.keyboard.press("Enter")
    page.locator(".msg-a .md", has_text="後面的內容").wait_for()
    text = page.inner_text(".msg-a .md")
    assert "價差 <WTI> 與 <Brent>" in text and "<title>標題" in text and "<script>" in text
    assert page.evaluate("window.pwned") is None and not page.locator(".msg-a .md img, .msg-a .md script").count()


@pytest.mark.parametrize("stored", ["{}", '"x"', "5", "[null]", '[{"id": "a", "title": "t", "turns": "x"}]',
                                    '[{"id": "a", "title": "t", "turns": [null, {"role": "assistant", "content": "a",'
                                    ' "steps": 5, "sources": {}}]}]'])
def test_odd_things_in_storage_do_not_break_the_page(page, servers, stored):  # noqa: F811
    """存儲裡的對話列表不是這一版寫的樣子（對象、字串、裡面有空值、字段類型不對）：原來整頁只剩一句報錯，
    每次進來都一樣，只能手動清存儲。現在形狀不對的不要，頁面照常能用。"""
    fake_llm(page, "好")
    open_chat(page, servers, stored, "a")
    page.fill("#q", "還能問嗎")
    page.keyboard.press("Enter")
    page.locator(".msg-a .md", has_text="好").wait_for()


def test_a_full_browser_storage_does_not_swallow_the_answer(page, servers):  # noqa: F811
    """瀏覽器的存儲滿了（或被禁用）：原來問題和答完的回答一起消失，沒有任何提示（畫面只從存儲裡讀）。
    現在這一頁照樣看得到，並且說明沒能保存。"""
    fake_llm(page, "花了錢得到的回答")
    open_chat(page, servers, "[]")
    page.evaluate("""() => { const real = Storage.prototype.setItem;
        Storage.prototype.setItem = function (key, value) {
            if (this === localStorage && key === 'chat-conversations')
                throw new DOMException('full', 'QuotaExceededError');
            return real.call(this, key, value); }; }""")
    page.fill("#q", "存不下的問題")
    page.keyboard.press("Enter")
    page.locator(".msg-a .md", has_text="花了錢得到的回答").wait_for()
    assert "存不下的問題" in page.inner_text("#log") and "沒能保存" in page.inner_text("#unsaved")


def test_two_tabs_on_one_conversation_keep_each_answer_with_its_question(browser, servers):  # noqa: F811
    """同一個對話開在兩個分頁裡，第一個還沒答完第二個又問：原來第二個分頁把第一個的問題當成沒人要的清掉，
    第一個的回答回來就接在第二個問題後面，存下來是「問二、答一、答二」，之後每次都帶着這段配錯的歷史。"""
    context = browser.new_context(viewport={"width": WIDTH, "height": 900})
    first, second = context.new_page(), context.new_page()
    held = []
    try:
        first.route("**/api/llm", lambda route: route.fulfill(json=CHAT_ON))
        first.route("**/api/chat/stream", lambda route: held.append(route))
        fake_llm(second, "庫存的回答")
        seed = [{"id": "c1", "title": "對話", "at": "2026-12-23T00:00:00Z", "turns": talk(1)}]
        open_chat(first, servers, seed, "c1")
        first.fill("#q", "油價的問題")
        first.keyboard.press("Enter")
        first.wait_for_selector(".msg-a.live")
        second.goto(f"{servers['front']}/#chat")
        second.wait_for_selector("#q")
        second.evaluate("sessionStorage.setItem('chat-current', 'c1')")
        second.reload()
        second.wait_for_selector("#q")
        second.fill("#q", "庫存的問題")
        second.keyboard.press("Enter")
        second.locator(".msg-a .md", has_text="庫存的回答").wait_for()
        held[0].fulfill(content_type="text/event-stream", body=sse_body(reply("油價的回答")))
        first.locator(".msg-a .md", has_text="油價的回答").wait_for()
        turns = json.loads(first.evaluate("localStorage.getItem('chat-conversations')"))[0]["turns"]
        said = [t["content"] for t in turns]
        assert said == ["問題 1", "回答 1", "庫存的問題", "庫存的回答", "油價的問題", "油價的回答"]
    finally:
        context.close()
