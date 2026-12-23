"""瀏覽器巡檢：用演示數據啟動前台和後台，逐頁打開（淺色 / 深色），檢查腳本錯誤、錯誤提示、橫向滾動、卡在載入中。

默認不跑（要瀏覽器，慢）。運行：CRUDELAB_E2E=1 pytest tests/e2e
CI 裡單獨一步運行。本機已有 Chromium 時可以用 CRUDELAB_CHROMIUM=瀏覽器路徑 指定，不用另外下載。
頁面清單從 web/js/app.js 讀，新增頁面自動納入。
"""
import os
import re
import socket
import threading
import time
from pathlib import Path

import pytest

if not os.environ.get("CRUDELAB_E2E"):
    pytest.skip("瀏覽器巡檢默認不跑：設 CRUDELAB_E2E=1", allow_module_level=True)
playwright = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
APP_JS = ROOT / "src" / "crudelab" / "web" / "js" / "app.js"
WIDTH = 1366                     # 主攻電腦端：常見的最小筆記本寬度


def pages() -> dict[str, list[str]]:
    text = APP_JS.read_text(encoding="utf-8")
    out = {}
    for site in ("front", "admin"):
        block = re.search(site + r':\s*\[(.*?)\]\s*,?\s*(?:admin:|\}\[)', text, re.S).group(1)
        out[site] = re.findall(r'\["(\w+)",\s*"', block)
    return out


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    import uvicorn

    from crudelab import db
    from crudelab.api.app import create_app
    from crudelab.config import load_config
    from crudelab.imports import commit_batch, preview_file
    from crudelab.master import sync_to_db
    from crudelab.sample import last_weekday, write_sample_workbook
    from crudelab.settings import Settings
    root = tmp_path_factory.mktemp("e2e")
    ports = {"front": free_port(), "admin": free_port()}
    os.environ["CRUDELAB_FRONT_URL"] = f"http://127.0.0.1:{ports['front']}"
    os.environ["CRUDELAB_ADMIN_URL"] = f"http://127.0.0.1:{ports['admin']}"
    settings = Settings(config_dir=ROOT / "config", data_dir=root / "data",
                        database_url=f"sqlite:///{root / 'data' / 'e2e.db'}",
                        front_url=os.environ["CRUDELAB_FRONT_URL"], admin_url=os.environ["CRUDELAB_ADMIN_URL"])
    db.init_engine(settings)
    with db.session_scope() as s:
        sync_to_db(s, load_config(settings.config_dir))
    xlsx = root / "sample.xlsx"
    write_sample_workbook(xlsx, days=300, end=last_weekday())
    with db.session_scope() as s:
        commit_batch(s, preview_file(s, settings, xlsx.read_bytes(), "sample.xlsx", "demo")["batch_id"])
    running = []
    for site, port in ports.items():
        server = uvicorn.Server(uvicorn.Config(create_app(settings, site), host="127.0.0.1", port=port,
                                               log_level="warning"))
        threading.Thread(target=server.run, daemon=True).start()
        running.append(server)
    for server in running:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
    yield {site: f"http://127.0.0.1:{port}" for site, port in ports.items()}
    for server in running:
        server.should_exit = True


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        executable = os.environ.get("CRUDELAB_CHROMIUM") or None
        b = p.chromium.launch(executable_path=executable)
        yield b
        b.close()


def check_page(page, url: str) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"腳本錯誤：{e}"))
    page.on("console", lambda m: m.type == "error" and errors.append(f"控制台錯誤：{m.text}"))
    page.goto(url)
    try:
        page.wait_for_function("() => !document.querySelector('main').textContent.startsWith('載入中')", timeout=15000)
    except playwright.TimeoutError:
        errors.append("15 秒還在載入")
    page.wait_for_timeout(300)
    errors += [f"錯誤提示：{t[:120]}" for t in page.locator(".msg.bad").all_inner_texts()]
    if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
        errors.append(f"寬度 {WIDTH} 時出現橫向滾動條")
    return errors


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("site", ["front", "admin"])
def test_every_page_opens_cleanly(servers, browser, site, scheme):
    problems = []
    for name in pages()[site]:                      # 每頁一個新分頁：錯誤監聽不會串到下一頁
        page = browser.new_page(viewport={"width": WIDTH, "height": 900}, color_scheme=scheme)
        problems += [f"{site}#{name}：{p}" for p in check_page(page, f"{servers[site]}/#{name}")]
        page.close()
    assert not problems, "\n".join(problems)


def test_overview_matches_admin_series(servers, browser):
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    try:
        page.goto(f"{servers['front']}/#overview")
        tile = page.locator(".tile").filter(has_text="有數據的序列")
        counts = tile.locator(".v").inner_text()
        rows = page.request.get(f"{servers['admin']}/api/series").json()
        covered = sum(row["n"] > 0 for row in rows)
        assert counts == f"{covered} / {len(rows)}"
        assert f"缺 {len(rows) - covered} 條" in tile.inner_text()
        assert f"{sum(row['n'] for row in rows):,} 個數據點" in page.locator(".tiles").inner_text()
        page.goto(tile.locator("a").get_attribute("href"))
        page.locator("#empty").check()
        assert page.locator("#tbl tr.click").count() == len(rows) - covered
    finally:
        page.close()


def test_key_interactions(servers, browser):
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#spreads")
    page.locator("tr[data-ind=\"SPR_BRENT_WTI\"]").click()      # 指標詳情：有數據才畫得出走勢圖，順帶證明數據導入了
    page.wait_for_selector("#board .chart.tv canvas")                  # 可縮放的走勢圖畫在畫布上，不是 svg
    page.wait_for_selector("#curves svg")                               # 期貨曲線
    page.goto(f"{servers['front']}/#outlook")
    page.locator("tr[data-module]").first.click()                        # 信號明細
    page.wait_for_selector("#signals table")
    page.select_option("#tz", "America/Los_Angeles")                     # 時區切換後頁面重畫
    page.wait_for_selector("tr[data-module]")
    page.goto(f"{servers['front']}/#positioning")
    page.wait_for_selector("tr[data-ind]")
    assert not errors, errors
    assert len(pages()["front"]) >= 10 and len(pages()["admin"]) >= 9


def test_import_page_asks_again_when_a_hand_mapped_column_looks_wrong(servers, browser, tmp_path):
    """導入頁：表頭認不出來的列手動指到布倫特，數值差了 100 倍。點「確認入庫」被服務端攔下，頁面要把問題列出來、
    要求勾選；不勾不能入庫，勾了才入庫。做完把這一批撤銷，不影響別的巡檢。"""
    import json
    from datetime import date, timedelta
    from urllib.request import Request, urlopen
    start = date(2001, 1, 1)                                   # 很早的日期：不影響頁面上的近期數據
    lines = ["Date,My Brent col", *[f"{start + timedelta(days=i)},{7000 + 10 * i}" for i in range(5)]]
    path = tmp_path / "mine.csv"
    path.write_text("\n".join(lines), encoding="utf-8")
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    page.set_input_files("#file", str(path))
    page.select_option("#src", "excel_other")
    page.click("#go")
    page.wait_for_selector("#commit")
    assert page.locator("#hold").count() == 0                  # 預覽時這一列沒有對應，查不出問題
    page.select_option("select[data-key]", "BRENT_M1")
    try:
        page.click("#commit")
        page.wait_for_selector("#hold #holdok")
        assert "單位多半不對" in page.locator("#hold").inner_text()
        assert not page.locator("#holdok").is_checked() and page.locator(".msg.ok").count() == 0
        page.click("#commit")                                   # 沒勾：不發請求，仍然沒入庫
        page.wait_for_timeout(300)
        assert page.locator(".msg.ok").count() == 0
        page.check("#holdok")
        page.click("#commit")
        page.wait_for_selector(".msg.ok")
        assert "入庫完成：新增 5" in page.locator(".msg.ok").inner_text()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == "mine.csv" and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_china_trade_filters_only_count_matching_cargo(servers, browser, tmp_path):
    import io

    from openpyxl import load_workbook

    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    with page.expect_download() as download:
        page.locator('a[href$="china_trades.xlsx"]').click()
    book = load_workbook(io.BytesIO(download.value.path().read_bytes()))
    for i, (state, grade, terminal, eta) in enumerate([
        ("In Transit", "ESPO", "Rizhao", "2025-01-10"), ("Scheduled", "ESPO", "Rizhao", "2025-01-09"),
        ("In Transit", "ESPO", "Dalian", "2025-01-08"), ("In Transit", "Oman", "Rizhao", None),
    ]):
        book.active.append(["2025-01-04 00:00", f"A{i}", "Ship <One>", "", state, 720000, grade, "Unknown",
                            "Unknown", "China", "", terminal, eta, ""])
    path = tmp_path / "trades.xlsx"
    book.save(path)
    page.set_input_files("#file", str(path))
    page.click("#go")
    page.click("#commit")
    page.wait_for_selector(".msg.ok")
    page.goto(f"{servers['front']}/#arrivals")
    page.click('[data-view="cargo"]')
    page.select_option('[data-field="province"]', "山東")
    page.click('[data-pick="ESPO"]')
    assert "2 筆" in page.inner_text("#totals")
    page.select_option("#window", "7")
    assert "1 筆" in page.inner_text("#totals")
    lines = page.inner_text("#lines")
    assert "A0" in lines and "72.00" in lines and "Ship <One>" in lines and "A1" not in lines and "A2" not in lines
    page.click("#clear")
    page.select_option("#window", "unknown")
    assert "A3" in page.inner_text("#lines") and "1 筆" in page.inner_text("#totals")
    page.click('[data-view="sd"]')
    assert "地煉加工量" in page.inner_text("#sd")
    assert not errors
    page.close()


def test_arrival_tables_have_a_weekly_chart_that_can_focus_on_one_item(servers, browser, tmp_path):
    """赴華到港的每張拆分表上面有一張按周的堆疊柱圖；點表裡的一行或圖例，圖上只看那一項，再點回到堆疊。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS_NAME, table
    daily = {**{d: [6000.0, 4000.0, 1000.0] for d in range(-30, 0)}, 0: [700.0, 0, 0], 3: [0, 2100.0, 500.0]}
    path = tmp_path / STATUS_NAME.replace("trade status", "grade")
    path.write_bytes(table(["ESPO", "Tupi", "Oman"], daily))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    page.set_input_files("#file", str(path))
    page.click("#go")
    page.click("#commit")
    page.wait_for_selector(".msg.ok")
    try:
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        chart = page.locator("[data-split] [data-chart]").first
        chart.locator("svg").wait_for()
        assert chart.locator(".legend button").count() == 3
        assert chart.locator("svg g rect[fill='var(--stack-1)']").count() > 0
        assert chart.locator("svg g rect[fill='var(--stack-2)']").count() > 0           # 堆疊：第二項也在
        page.locator("[data-split] tr.pick", has_text="Tupi").first.click()
        chart.locator("svg g rect[fill='var(--stack-2)']").first.wait_for()            # 圖是重畫的，等它畫出來
        assert chart.locator("svg g rect[fill='var(--stack-1)']").count() == 0          # 只看 Tupi：別的顏色不見了
        assert "只看「Tupi」" in page.locator("[data-split] [data-chart-note]").first.inner_text()
        chart.locator('[data-focus=""]').click()
        chart.locator("svg g rect[fill='var(--stack-1)']").first.wait_for()
        box = chart.locator("svg rect.hit").bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + 40)
        assert "合計" in chart.locator(".tip").inner_text() and "萬桶" in chart.locator(".tip").inner_text()
        page.locator('[data-split] [data-measure="share"]').first.click()     # 切到佔比：每根柱到 100%
        chart.locator("svg text", has_text="100%").first.wait_for()
        assert "佔當周合計 %" in chart.locator(".legend").inner_text()
        page.locator("[data-split] tr.pick", has_text="Tupi").first.click()     # 佔比 + 只看一項
        # 單項的佔比是折線，不是柱（水平的線沒有高度，等它出現在頁面裡就行）
        chart.locator("svg g.trace path[stroke='var(--stack-2)']").first.wait_for(state="attached")
        assert chart.locator("svg g rect[fill^='var(--stack-']").count() == 0
        assert chart.locator("svg g.trace path[stroke-dasharray]").count() == 1            # 還沒到的幾周是虛線
        assert chart.locator("svg g.trace circle").count() >= 4
        assert "現在看的是佔比" in page.locator("[data-split] [data-chart-note]").first.inner_text()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_indicator_chart_can_zoom_to_recent_history(servers, browser):
    """指標詳情的走勢圖能縮放：打開時看最近一年，按鈕切到近 1 月 / 全部，滾輪縮放後按鈕不再算選中；
    鼠標移上去上方的讀數跟着變；頁面最下面有圖表庫的署名鏈接（許可要求），圖下面不再每張重複。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#spreads")
    page.locator("tr[data-ind]").first.click()
    chart = page.locator(".chart.tv")
    chart.locator("canvas").first.wait_for()
    chart.locator("[data-range].on").wait_for()
    assert chart.locator("[data-range].on").inner_text() in ("1 年", "全部")
    assert page.locator('footer.site-foot a[href="https://www.tradingview.com/"]').count() == 1
    assert page.locator("footer.site-foot").is_visible()                    # 有走勢圖：頁腳顯示署名
    assert chart.locator('a[href="https://www.tradingview.com/"]').count() == 0
    latest = chart.locator(".tv-read").inner_text()
    chart.locator("[data-range]:not([hidden])").first.click()                # 最短的一段
    assert chart.locator("[data-range].on").count() == 1
    box = chart.locator(".tv-plot").bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.5)
    page.wait_for_function("(old) => document.querySelector('.tv-read').textContent !== old", arg=latest)
    page.mouse.wheel(0, 400)
    page.wait_for_function("() => !document.querySelector('.chart.tv [data-range].on')")
    page.locator("tr[data-ind]").nth(1).click()                              # 換一個指標：舊圖收掉，只剩一張
    page.wait_for_function("() => document.querySelectorAll('.chart.tv').length === 1")
    assert not errors, errors
    page.close()


def test_long_history_charts_are_zoomable_everywhere(servers, browser):
    """歷史長的走勢圖都換成了可縮放的：煉廠毛利走勢、價格與公允價值、後台序列詳情（回測頁有結果時也是）。
    換一個口徑重畫時沿用上次看的那一段。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#refinery")
    page.locator("#hist .chart.tv canvas").first.wait_for()
    if page.locator("#basis button").count() > 1:
        page.locator("#hist [data-range]:not([hidden])").first.click()
        picked = page.locator("#hist [data-range].on").inner_text()
        page.locator("#basis button").nth(1).click()
        page.wait_for_function("(p) => document.querySelector('#hist [data-range].on')?.textContent === p", arg=picked)
    page.goto(f"{servers['front']}/#outlook")
    fair = page.locator(".fv-chart .chart.tv")
    fair.locator("canvas").first.wait_for()
    assert "公允價值" in fair.locator(".tv-read").inner_text()                # 兩條線：讀數兼圖例
    page.goto(f"{servers['admin']}/#series")
    page.locator("#tbl tr.click").first.click()
    page.locator("#detail .chart.tv canvas").first.wait_for()
    assert page.locator('footer.site-foot a[href="https://www.tradingview.com/"]').count() == 1
    assert not errors, errors
    page.close()


def test_zoomable_chart_edge_cases(servers, browser):
    """可縮放走勢圖的邊界（第四輪審計）：一個點都沒有、夾着空值、上次看的那一段和這次的數據不重疊，都不出錯，
    後兩種照樣畫成可縮放的圖（原來會退回舊圖）；圖表庫第一次沒載入成功，下一張圖會再試一次。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#overview")
    failed = {"n": 0}

    def flaky(route):                                   # 第一次載入圖表庫失敗（例如服務正在重啟），之後正常
        if failed["n"] == 0:
            failed["n"] += 1
            route.abort()
        else:
            route.continue_()
    page.route("**/vendor/lightweight-charts/**", flaky)
    result = page.evaluate("""async () => {
      const { timeChart, timeLines } = await import('/static/js/timechart.js');
      const host = document.createElement('div'); host.style.width = '600px'; document.body.prepend(host);
      const days = (from, n) => Array.from({ length: n }, (_, i) => {
        const d = new Date(from + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + i);
        return d.toISOString().slice(0, 10); });
      const wait = (ms) => new Promise((r) => setTimeout(r, ms));
      const out = {};
      host.append(timeChart([]));                                                     // 一個點都沒有
      out.empty = host.lastElementChild.textContent;
      const first = timeChart(days('2025-01-01', 50).map((date, i) => ({ date, value: i })));
      host.append(first); await wait(800);                                            // 庫載入失敗：退回舊圖
      out.firstIsOld = !host.querySelector('.chart.tv') && !!host.querySelector('svg');
      const withNull = days('2025-01-01', 50).map((date, i) => ({ date, value: i % 7 ? i : null }));
      host.append(timeLines([{ name: 'a', points: withNull }]));                     // 夾着空值：再試一次，載入成功
      const memory = { label: null, range: { from: '2018-01-01', to: '2018-06-01' } }; // 和數據不重疊
      host.append(timeChart(days('2025-01-01', 400).map((date, i) => ({ date, value: i })), { memory }));
      await wait(1500);
      out.canvasCharts = [...host.querySelectorAll('.chart.tv')].filter((c) => c.querySelector('canvas')).length;
      out.memoryButton = host.querySelectorAll('.chart.tv')[1]?.querySelector('[data-range].on')?.textContent;
      host.remove();
      return out;
    }""")
    assert "數據點不足" in result["empty"]
    assert result["firstIsOld"] and result["canvasCharts"] == 2 and result["memoryButton"] == "1 年"
    assert failed["n"] == 1 and not errors, errors
    page.close()


def test_switching_terminals_from_the_legend_keeps_the_terminal_view(servers, browser, tmp_path):
    """卸貨碼頭那張圖：點了某個碼頭後，再點圖例裡另一個碼頭，原來會切回按省的數據去找碼頭名，整張圖變空（第四輪複查）。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS_NAME, table
    daily = {d: [3000.0, 2000.0, 1000.0] for d in range(-30, 10)}
    path = tmp_path / STATUS_NAME.replace("trade status", "destination installation")
    path.write_bytes(table(["Rizhao", "Dalian", "Yantai"], daily))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    page.set_input_files("#file", str(path))
    page.click("#go")
    page.click("#commit")
    page.wait_for_selector(".msg.ok")
    try:
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        panel = page.locator("[data-split]", has=page.locator("details")).first
        panel.locator("[data-chart] svg").wait_for()
        panel.locator("details summary").click()
        row = panel.locator('details tr.pick[data-focus="Rizhao"]')          # 鍵是 Kpler 的英文名，顯示的是中文名
        assert row.locator("td").first.inner_text() == "日照"
        assert row.locator("td span").first.get_attribute("title") == "Kpler 上的名字：Rizhao"
        row.click()
        chart = panel.locator("[data-chart]")
        chart.locator('.legend [data-focus="Dalian"]').click()
        chart.locator("svg g rect[fill^='var(--stack-']").first.wait_for()            # 換成 Dalian 之後照樣有柱
        assert "只看「大連」" in panel.locator("[data-chart-note]").inner_text()
        assert chart.locator('.legend [data-focus="Dalian"]').inner_text() == "大連"
        assert chart.locator(".legend button", has_text="其他").count() == 0
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_chart_credit_only_shows_on_pages_with_a_zoomable_chart(servers, browser):
    """頁腳那行圖表庫署名：頁面上有可縮放的走勢圖才顯示；後台的其他頁面、切走之後都不顯示。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    assert not page.locator("footer.site-foot").is_visible()
    page.goto(f"{servers['admin']}/#series")
    page.locator("#tbl tr.click").first.click()
    page.locator("#detail .chart.tv canvas").first.wait_for()
    page.locator("footer.site-foot").wait_for(state="visible")
    page.goto(f"{servers['admin']}/#import")                               # 切到沒有走勢圖的頁面：又藏起來
    page.wait_for_selector("#file")
    page.locator("footer.site-foot").wait_for(state="hidden")
    page.close()


def test_other_is_hidden_when_it_is_most_of_the_chart(servers, browser, tmp_path):
    """按周堆疊圖最多 16 種顏色，其餘歸「其他」。「其他」佔一半以上（例如九十個油種）時默認不畫，
    圖例上寫它佔多少，點一下畫出來；提示框裡照樣列出「其他」和它裡面最大的幾項。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS_NAME, table
    names = [f"Grade {i:02d}" for i in range(40)]                       # 40 個一樣大：前 16 個 40%，「其他」60%
    daily = {d: [250.0] * 40 for d in range(-30, 5)}
    path = tmp_path / STATUS_NAME.replace("trade status", "grade")
    path.write_bytes(table(names, daily))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    page.set_input_files("#file", str(path))
    page.click("#go")
    page.click("#commit")
    page.wait_for_selector(".msg.ok")
    try:
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        chart = page.locator("[data-split] [data-chart]").first
        chart.locator("svg").wait_for()
        assert chart.locator(".legend button:not([data-other]):not([data-focus=''])").count() == 16
        other = chart.locator("[data-other]")
        assert "其他 60%" in other.inner_text() and "off" in other.get_attribute("class")
        assert chart.locator("svg g rect[fill='var(--other-fill)']").count() == 0       # 默認不畫
        chart.scroll_into_view_if_needed()
        box = chart.locator("svg rect.hit").bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.1, box["y"] + 100)
        chart.locator(".tip", has_text="其他 24 項（沒畫）").wait_for()
        other.click()
        chart.locator("svg g rect[fill='var(--other-fill)']").first.wait_for()          # 點一下畫出來
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_generic_grades_are_tagged_on_the_grade_table(servers, browser, tmp_path):
    """油種表：Kpler 的泛稱（ME、Arab）前面加 unspec-、後面跟說明，圖例也加前綴；表頭標出每列品種未確認的佔比；
    注意事項默認收起，點開才看到。具體品種（ESPO）照原樣；點選還是按 Kpler 的原名。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS_NAME, table
    daily = {**{d: [6000.0, 2000.0, 1000.0, 1000.0] for d in range(-30, 0)},
             **{d: [1000.0, 3000.0, 0, 0] for d in range(0, 7)}}
    path = tmp_path / STATUS_NAME.replace("trade status", "grade")
    path.write_bytes(table(["ESPO", "ME", "Arab", "Arab M"], daily))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    page.set_input_files("#file", str(path))
    page.click("#go")
    page.click("#commit")
    page.wait_for_selector(".msg.ok")
    try:
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        panel = page.locator("[data-split]", has=page.locator("h2", has_text="按油種"))
        panel.locator("[data-chart] svg").wait_for()
        cells = [t.split("\n")[0] for t in panel.locator("table tr.pick td:first-child").all_inner_texts()]
        assert "unspec-ME中東原油（品種未確認）" in [c.replace(" ", "") for c in cells]
        assert "unspec-Arab沙特原油（等級未確認）" in [c.replace(" ", "") for c in cells]
        assert "ESPO" in cells and "Arab M" in cells                                   # 具體品種不加
        assert panel.locator("table tr.pick[data-focus='ME']").count() == 1            # 點選的鍵沒變
        legend = panel.locator("[data-chart] .legend").inner_text()
        assert "unspec-ME" in legend and "unspec-Arab" in legend
        head = panel.locator("table tr").first.inner_text()
        assert "品種未確認佔比 30%" in head and "品種未確認佔比 75%" in head
        notes = panel.locator("details.howto")
        assert notes.get_attribute("open") is None and notes.locator("li").count() == 7
        assert not notes.locator("li").first.is_visible()
        notes.locator("summary").click()
        assert notes.locator("li").first.is_visible()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_split_chart_switches_between_weeks_and_months(servers, browser, tmp_path):
    """赴華到港下面的拆分圖：右上角「按周 / 按月」切換。按月是自然月、只畫排滿整月的；下載日所在的月下半截實心（已到）、
    上半截斜紋（還沒到）；圖下面那句話寫明和按周不同的地方；提示框給日均。切回按周和原來一樣。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import QUALITIES, QUALITY_NAME, table
    path = tmp_path / QUALITY_NAME                                       # 2026-12-14 下載，09-30 排到 2027-02-08
    path.write_bytes(table(QUALITIES, {d: [6000.0, 3000.0, 1000.0] for d in range(-75, 57)}, days=(-75, 56)))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    page.set_input_files("#file", str(path))
    page.click("#go")
    page.click("#commit")
    page.wait_for_selector(".msg.ok")
    try:
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        panel = page.locator("[data-split]").first
        chart, note = panel.locator("[data-chart]"), panel.locator("[data-chart-note]")
        chart.locator("svg").wait_for()
        assert "萬桶 / 周" in chart.locator(".legend").inner_text() and "每根柱是 7 天" in note.inner_text()
        assert "on" in panel.locator('[data-period="week"]').get_attribute("class")
        panel.locator('[data-period="month"]').click()
        assert "on" in panel.locator('[data-period="month"]').get_attribute("class")
        assert "萬桶 / 月" in chart.locator(".legend").inner_text()
        ticks = chart.locator("svg text").all_text_contents()
        assert [t for t in ticks if t.startswith("202")] == ["2026-10", "2026-11", "2026-12", "2027-01"]
        fills = [bar.locator("rect").evaluate_all("list => list.map((r) => r.getAttribute('fill'))")
                 for bar in chart.locator("svg > g").all()]
        assert [len(f) for f in fills] == [3, 3, 6, 3]                   # 12 月：三項已到的在下、三項還沒到的在上
        assert all(not f.startswith("url(") for f in fills[0]) and all(f.startswith("url(") for f in fills[3])
        assert [f.startswith("url(") for f in fills[2]] == [False] * 3 + [True] * 3
        text = note.inner_text()
        assert "自然月" in text and "2026-12 是下載日所在的月" in text and "2027-01 整月還沒到" in text
        chart.scroll_into_view_if_needed()
        box = chart.locator("svg rect.hit").bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.62, box["y"] + 60)            # 第三根：12 月
        tip = chart.locator(".tip")
        tip.wait_for()
        assert "2026-12（31 天）" in tip.inner_text() and "日均 10,000 千桶/日" in tip.inner_text()
        assert "其中還沒到的 18,000 萬桶" in tip.inner_text()
        panel.locator('[data-measure="share"]').click()                  # 佔比也按月
        assert "佔當月合計 %" in chart.locator(".legend").inner_text()
        panel.locator('[data-period="week"]').click()
        assert "佔當周合計 %" in chart.locator(".legend").inner_text() and "每根柱是 7 天" in note.inner_text()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_stack_colours_follow_what_the_chart_shows(servers, browser, tmp_path):
    """堆疊圖哪些項上色，看圖上畫出來的那一整段時間，不看表：每根柱裡最大的 3 項一定上色，其餘按整段的合計從大到小補，
    一共 16 個，圖例也按整段的合計排。所以早先的大項（表只看近 30 天，裡面沒有它）和只在某個月冒頭的項都看得到。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS_NAME, table
    small = [f"Small {i:02d}" for i in range(30)]                        # 30 個小的，一個比一個小一點
    names = ["Old Big", "Steady", "Spike", *small]
    daily = {}
    for d in range(-75, 57):                                             # 2026-12-14 下載：09-30 排到 2027-02-08
        old = 5000.0 if d <= -44 else 0.0                                # 只在 10 月到過（10-31 是下載日前 44 天）
        spike = 400.0 if 18 <= d <= 48 else 0.0                          # 只在 2027 年 1 月有
        daily[d] = [old, 3000.0, spike, *[300.0 - i for i in range(30)]]
    path = tmp_path / STATUS_NAME.replace("trade status", "grade")
    path.write_bytes(table(names, daily, days=(-75, 56)))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    page.set_input_files("#file", str(path))
    page.click("#go")
    page.click("#commit")
    page.wait_for_selector(".msg.ok")
    try:
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        panel = page.locator("[data-split]", has=page.locator("h2", has_text="按油種"))
        chart = panel.locator("[data-chart]")
        chart.locator("svg").wait_for()
        assert panel.locator("tr.pick", has_text="Old Big").count() == 0             # 表裡沒有它
        panel.locator('[data-period="month"]').click()
        coloured = chart.locator(".legend button:not([data-other]):not([data-focus=''])")
        legend = coloured.all_inner_texts()
        assert len(legend) == 16 and legend[:3] == ["Steady", "Old Big", "Small 00"]   # 按 10 月到 1 月的合計排
        assert "Spike" in legend                                         # 合計最小，但在 1 月那根柱裡排第二
        assert "Small 12" in legend and "Small 13" not in legend         # 補到 16 個為止，後面的歸「其他」
        assert chart.locator("svg g rect[fill='var(--stack-16)'], svg g rect[fill^='url(#'][fill$='-15)']").count() > 0
        assert "其他" in chart.locator("[data-other]").inner_text()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_board_follows_the_menu_sections(servers, browser):
    """指標頁按 config/menu.yaml 的子菜單排：常顯的在外面，其餘收起，主位置在別處的再放一次並標出來；
    頁面頂上有子菜單的跳轉，網址 #頁面/子菜單 直接到那一塊。後台的指標頁沒有子菜單，照舊按 group 分組。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#balance")
    page.wait_for_selector("#board .panel[data-section]")
    assert page.locator(".subnav button").all_inner_texts() == [
        "平衡表", "庫存季節性", "機構預測", "OPEC+ 供應", "非 OPEC 供應", "需求", "庫存", "貿易流"]
    opec = page.locator('#board .panel[data-section="opec"]')
    assert opec.locator(":scope > .scroll tr[data-ind]").count() == 5            # 常顯
    assert opec.locator("details tr[data-ind]").count() == 36                    # 其餘收起
    hidden = opec.locator('tr[data-ind="OPEC_OVER_SAUDI"]')
    assert not hidden.is_visible()
    opec.locator("details summary").click()
    hidden.click()                                                               # 收起的點開之後照樣能看走勢
    page.locator("#board .detail h2", has_text="沙特超產").wait_for()
    flows = page.locator('#board .panel[data-section="flows"]')
    also = flows.locator('tr[data-ind="FRT_TD3C_BBL"]')                          # 主位置在地域價差，這裡再放一次
    assert also.is_visible() and also.locator(".tag[title='主位置：地域價差 › 運費與套利']").count() == 1
    also.click()
    page.locator("#board .detail h2", has_text="中東→中國 VLCC").wait_for()
    page.locator('.subnav button[data-jump="stocks"]').click()
    page.wait_for_function("location.hash === '#balance/stocks'")
    page.wait_for_function("""() => { const r = document.querySelector('[data-section="stocks"]')
                                .getBoundingClientRect(); return r.top >= 0 && r.top < 200; }""")
    page.goto(f"{servers['front']}/#refinery/chem")                              # 直接開到某個子菜單
    page.wait_for_selector('#board .panel[data-section="chem"]')
    page.wait_for_function("""() => { const r = document.querySelector('[data-section="chem"]').getBoundingClientRect();
                              return r.top >= 0 && r.top < window.innerHeight; }""")
    assert page.locator("nav button.on").inner_text() == "煉廠盈利"
    page.goto(f"{servers['admin']}/#indicators")
    page.wait_for_selector("#board .panel")
    assert page.locator("#board .panel[data-section]").count() == 0 and page.locator(".subnav").count() == 0
    page.close()
    assert not errors, errors


def test_nav_dropdown_lists_submenus_and_jumps(servers, browser):
    """鼠標停在標題上，標題欄下面滑出通欄的下拉菜單，列出那一頁的子菜單；橫着移到別的標題只換內容；
    點子菜單到那一頁的那一塊（已經在那一頁就只滾過去，不重畫）；沒有子菜單的標題、Esc、移開都會關。後台沒有下拉。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#spreads")
    page.wait_for_selector("#board .panel[data-section]")
    sheet = page.locator(".nav-sheet")
    assert not sheet.is_visible()
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    body = page.locator(".nav-sheet-body.on")
    assert body.locator(".lead b").inner_text() == "供需平衡"
    assert body.locator("a strong").all_inner_texts() == [
        "平衡表", "庫存季節性", "機構預測", "OPEC+ 供應", "非 OPEC 供應", "需求", "庫存", "貿易流"]
    assert body.locator("a", has_text="庫存").last.locator("small").inner_text() == "美國、OECD、中國港口"
    assert page.locator('nav button[data-page="balance"]').get_attribute("aria-expanded") == "true"
    page.hover('nav button[data-page="calendar"]')                               # 橫着移：不關，換內容
    page.locator(".nav-sheet-body.on .lead b", has_text="財經日曆").wait_for()
    assert "open" in sheet.get_attribute("class")
    page.hover('nav button[data-page="chat"]')                                   # 沒有子菜單的標題：關掉
    page.wait_for_selector(".nav-sheet:not(.open)", state="attached")
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a[data-sub="stocks"]').click()              # 換頁並落到那一塊
    page.wait_for_selector('#board .panel[data-section="stocks"]')
    page.wait_for_function("location.hash === '#balance/stocks'")
    page.wait_for_function("""() => { const r = document.querySelector('[data-section="stocks"]')
                                .getBoundingClientRect(); return r.top >= 0 && r.top < 300; }""")
    assert page.locator("nav button.on").inner_text() == "供需平衡" and "open" not in sheet.get_attribute("class")
    page.evaluate("document.querySelector('.page').dataset.mark = 'same'")       # 已經在這一頁：只滾過去，不重畫
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a[data-sub="opec"]').click()
    page.wait_for_function("location.hash === '#balance/opec'")
    assert page.evaluate("document.querySelector('.page').dataset.mark") == "same"
    page.hover('nav button[data-page="refinery"]')
    page.wait_for_selector(".nav-sheet.open")
    page.keyboard.press("Escape")                                                # 焦點不在菜單裡時 Esc 不管；移開才關
    page.mouse.move(600, 700)
    page.wait_for_selector(".nav-sheet:not(.open)", state="attached")
    page.locator('nav button[data-page="outlook"]').focus()                      # 鍵盤：↓ 進菜單，Esc 關並回到標題
    page.keyboard.press("ArrowDown")
    page.wait_for_selector(".nav-sheet.open")
    assert page.evaluate("document.activeElement.dataset.sub") == "signals"
    page.keyboard.press("Escape")
    page.wait_for_selector(".nav-sheet:not(.open)", state="attached")
    assert page.evaluate("document.activeElement.dataset.page") == "outlook"
    page.goto(f"{servers['admin']}/#series")
    page.wait_for_selector("nav button.on")
    assert page.locator(".nav-sheet").count() == 0
    page.close()
    assert not errors, errors


def test_every_submenu_has_a_landing_spot(servers, browser):
    """config/menu.yaml 裡每個子菜單，在那一頁上都要有落點（data-section 的區塊，或頁面自己的分頁 data-view）：
    不然下拉菜單裡點了只會換頁、落不到那一塊。"""
    import json
    from urllib.request import urlopen
    with urlopen(f"{servers['front']}/api/menu") as response:
        menu = json.load(response)
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    missing = []
    for item in menu:
        if not item["sections"]:
            continue
        page.goto(f"{servers['front']}/#{item['key']}")
        page.wait_for_function("(id) => document.querySelector('.page')?.dataset.page === id && "
                               "!document.querySelector('.page > p.muted:only-child')", arg=item["key"])
        page.wait_for_selector(".page [data-section], .page [data-view]")
        for section in item["sections"]:
            key = section["key"]
            if not page.locator(f'.page [data-section="{key}"], .page [data-view="{key}"]').count():
                missing.append(f"{item['title']} › {section['title']}（{key}）")
    page.close()
    assert not missing, missing
