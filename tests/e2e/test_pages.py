"""瀏覽器巡檢：用演示數據啟動前台和後台，逐頁打開（淺色 / 深色），檢查腳本錯誤、錯誤提示、橫向滾動、卡在載入中。

默認不跑（要瀏覽器，慢）。運行：CRUDELAB_E2E=1 pytest tests/e2e
CI 裡單獨一步運行。本機已有 Chromium 時可以用 CRUDELAB_CHROMIUM=瀏覽器路徑 指定，不用另外下載。
頁面清單從 web/js/app.js 讀，新增頁面自動納入。
"""
import json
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


def stack(chart) -> dict:
    """赴華到港的堆疊圖是用 ECharts 畫在畫布上的，頁面裡查不到一段一段的柱：圖把自己的圖表對象掛在放圖的元素上
    （el.stack，見 web/js/stackchart.js），從那裡讀畫了什麼。series 不含看不見的那兩條（滑塊輪廓、柱頂合計）。"""
    chart.locator("canvas").first.wait_for()
    return chart.evaluate("""el => {
      const o = el.stack.chart.getOption();
      const all = o.series.filter(Boolean);                  // 換過序列之後，原來的位置上會留空
      return { labels: o.xAxis[0].data, zoom: [o.dataZoom[0].startValue, o.dataZoom[0].endValue], ymax: o.yAxis[0].max,
        totals: all.find((s) => s.id === "total")?.label.show ?? false,
        series: all.filter((s) => !["outline", "total", "ahead"].includes(s.id)).map((s) => ({
          id: s.id, name: s.name, type: s.type, color: s.itemStyle && s.itemStyle.color, data: s.data,
          hatched: Boolean(s.itemStyle && s.itemStyle.decal),
          dashed: Array.isArray(s.lineStyle && s.lineStyle.type) })) };
    }""")


def drawn(chart) -> set[str]:
    """圖上畫出來的各項的名字（有量的柱或線）。"""
    return {s["name"] for s in stack(chart)["series"] if any(s["data"])}


def point_at(chart, index: int, value: float | None = None) -> tuple[float, float]:
    """第 index 根柱在頁面上的位置；給了 value 就是縱軸上那個數的高度，不給就是圖的半腰。"""
    chart.scroll_into_view_if_needed()
    return tuple(chart.evaluate("""(el, [i, v]) => {
      const c = el.stack.chart, box = el.querySelector("canvas").getBoundingClientRect();
      const label = c.getOption().xAxis[0].data[i];
      const x = c.convertToPixel({ xAxisIndex: 0 }, label);
      const y = v == null ? box.height / 2 : c.convertToPixel({ yAxisIndex: 0 }, v);
      return [box.left + x, box.top + y];
    }""", [index, value]))


def ahead_band(chart) -> list[float] | None:
    """「還沒到」那塊底色在畫布上的左右兩邊，和它應該蓋住的那幾根柱的格子的左右兩邊：
    [左, 右, 該有的左, 該有的右]。"""
    chart.locator("canvas").first.wait_for()
    return chart.evaluate("""el => {
      const c = el.stack.chart, o = c.getOption(), weeks = el.stack.model.weeks, n = weeks.length;
      const from = weeks.findIndex((w) => w.ahead && !w.as_of);
      let band = null;
      c.getModel().eachSeries((sm) => {
        if (sm.id === "ahead") c.getViewOfSeriesModel(sm).group.traverse((g) => { if (g.type === "rect") band = g; });
      });
      if (from < 0 || !band) return null;
      const centre = (i) => c.convertToPixel({ xAxisIndex: 0 }, o.xAxis[0].data[i]);
      const half = n > 1 ? (centre(1) - centre(0)) / 2 : band.shape.width / 2;
      return [band.shape.x, band.shape.x + band.shape.width, centre(from) - half, centre(n - 1) + half].map(Math.round);
    }""")


def states(chart, name: str) -> dict:
    """某一項的兩條柱（已到的實心、還沒到的斜紋）現在各是什麼樣：亮着（emphasis）、變淡（blur）還是平常。"""
    return chart.evaluate("""(el, name) => {
      const c = el.stack.chart, out = {};
      c.getModel().eachSeries((sm) => {
        if (sm.name !== name) return;
        const seen = new Set();
        const view = c.getViewOfSeriesModel(sm);
        view.group.traverse((g) => { for (const state of g.currentStates ?? []) seen.add(state); });
        out[sm.id.split(":")[0]] = seen.has("emphasis") ? "emphasis" : seen.has("blur") ? "blur" : "normal";
      });
      return out;
    }""", name)


def hover_bar(page, chart, index: int):
    """鼠標停在第 index 根柱上，回傳提示框。"""
    page.mouse.move(*point_at(chart, index))
    tip = chart.locator(".stack-tip")
    tip.wait_for()
    return tip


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
    """逐筆船貨頁：先傳按船貨狀態的到港表，再傳同一次下載的兩份逐筆清單；頁面在同一次下載裡交叉篩選。
    清單沒滾到底就導出的，預覽時就拒收並說明原因。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_trades import AS_OF, export, fleet, name_of, quarter, status_table
    cargoes = fleet()
    files = {name_of("trade status"): status_table(cargoes), "export.xlsx": export(quarter(cargoes, 2026, 4)),
             "export-2.xlsx": export(quarter(cargoes, 2027, 1)),
             "export-short.xlsx": export([c for c in quarter(cargoes, 2026, 4) if c["day"].day >= 20])}
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    try:
        page.set_input_files("#file", str(tmp_path / "export.xlsx"))          # 還沒有到港表：拒收
        page.click("#go")
        page.wait_for_selector("#out .msg.bad")
        assert "先導入那張表" in page.inner_text("#out")
        for name in (name_of("trade status"), "export.xlsx"):
            page.set_input_files("#file", str(tmp_path / name))
            page.click("#go")
            page.wait_for_selector("#commit")
            page.click("#commit")
            page.wait_for_selector(".msg.ok")
        assert "還沒有逐筆清單" in page.inner_text("#out")                     # 下個季度的還沒導
        page.set_input_files("#file", str(tmp_path / "export-short.xlsx"))
        page.click("#go")
        page.wait_for_selector("#out .msg.bad")
        assert "沒滾到最底下" in page.inner_text("#out")
        page.set_input_files("#file", str(tmp_path / "export-2.xlsx"))
        page.click("#go")
        page.wait_for_selector("#commit")
        assert "每一天、每種狀態都一致" in page.inner_text("#out")
        page.click("#commit")
        page.wait_for_selector(".msg.ok")
        assert "已經由逐筆清單算出來" in page.inner_text("#out")
        assert "逐筆清單 · China · 2027-01-01 至 2027-01-31 · 155 筆" in page.inner_text("#hist")
        page.goto(f"{servers['front']}/#arrivals")
        page.wait_for_selector('[data-view="cargo"]')
        # 導入過逐筆清單，默認開的仍是第一個分頁（到港總量與結構），不是逐筆船貨
        assert "on" in page.locator('[data-view="flows"]').get_attribute("class")
        assert page.locator("#flows").is_visible() and not page.locator("#cargo").is_visible()
        page.click('[data-view="cargo"]')
        assert f"{AS_OF} 02:13 下載" in page.inner_text("#cargo")
        page.select_option('[data-field="province"]', "山東")
        page.click('[data-pick="ESPO"]')
        assert "79 筆" in page.inner_text("#totals")                # 下載日前 30 天起，每天一筆 ESPO 卸在日照
        page.select_option("#window", "7")
        assert "7 筆" in page.inner_text("#totals")
        lines = page.inner_text("#lines")
        assert "TANKER" in lines and "Market,Port" in lines
        # 來源國、目的港、碼頭顯示中文名；鼠標停上去是 Kpler 的原名；篩選的值還是原名
        assert "俄羅斯" in lines and "日照地區" in lines and "Rizhao" not in lines and "Russian" not in lines
        assert page.locator('#lines span[title="Rizhao Area"]').first.inner_text() == "日照地區"
        assert page.locator('[data-field="origin"] option[value="Russian Federation"]').inner_text() == "俄羅斯"
        assert page.locator('[data-field="port"] option[value="China"]').inner_text() == "港口未定"
        page.select_option("#window", "late")
        assert "0 筆" in page.inner_text("#totals") and "沒有符合條件的分貨" in page.inner_text("#pivot")
        page.click("#clear")
        page.select_option("#group", "origin")                                 # 按來源國匯總：名字是中文，點了照樣篩
        assert "沙特" in page.inner_text("#pivot") and "Saudi" not in page.inner_text("#pivot")
        page.click('[data-pick="Saudi Arabia"]')
        assert "79 筆" in page.inner_text("#totals")
        page.click("#clear")
        page.select_option('[data-field="quality"]', "未歸類")                 # 沒導過按油種、按品質的表：分類推不出來
        assert f"{5 * 79} 筆" in page.inner_text("#totals")
        page.click('[data-view="flows"]')
        assert "未歸類" in page.inner_text("#flows") and "萬噸" in page.inner_text("#flows")
        origin = page.inner_text('[data-anchor="by_origin_country"]')        # 按來源國：表和圖例裡的國名是中文
        assert "俄羅斯" in origin and "沙特" in origin and "Russian Federation" not in origin
        named = page.locator('[data-anchor="by_origin_country"] span[title="Kpler 上的名字：Iraq"]')
        assert named.first.inner_text() == "伊拉克"                             # 鼠標停上去是 Kpler 的原名
        # 圖上方的分段開關：一格比一格多去掉一類還沒到的貨（全部 → 去除排期未裝 → 去除正在裝 → 去除在途）。只管圖
        panel = page.locator('[data-anchor="by_origin_country"]')
        cut, chart = panel.locator(".cut-tabs"), panel.locator("[data-chart]")
        assert cut.locator("button").all_inner_texts() == ["全部", "去除排期未裝", "去除正在裝", "去除在途"]
        assert cut.locator("button.on").inner_text() == "全部"                  # 預設還是原來的樣子

        def drawn() -> tuple[int, int, list[str]]:
            rows = stack(chart)["series"]
            size = lambda part: round(sum(v or 0 for r in part for v in r["data"]))      # noqa: E731
            return size(rows), size([r for r in rows if r["hatched"]]), [r["id"] for r in rows]
        everything, table = drawn(), panel.locator(".scroll table").first.inner_text()
        cut.locator('[data-cut="scheduled"]').click()
        assert cut.evaluate("(el) => el.style.getPropertyValue('--seg-i')") == "1"
        no_plan = drawn()
        assert no_plan[0] < everything[0] and no_plan[1] < everything[1]          # 排期未裝的不畫了：斜紋的少了
        assert no_plan[2] == everything[2]                                       # 哪些國家上色、什麼順序不跟着變
        assert "現在不畫排期未裝的貨" in panel.locator("[data-chart-note]").inner_text()
        cut.locator('[data-cut="loading"]').click()
        assert drawn()[:2] == no_plan[:2]                                        # 這份數據裡沒有正在裝的：一樣
        cut.locator('[data-cut="transit"]').click()
        arrived = drawn()
        assert arrived[1] == 0 and 0 < arrived[0] < no_plan[0]                   # 只剩已到的：沒有斜紋
        assert "現在只畫已到港的" in panel.locator("[data-chart-note]").inner_text()
        assert panel.locator(".scroll table").first.inner_text() == table        # 下面的表不跟着變
        cut.locator('[data-cut="all"]').click()
        assert drawn() == everything
        other = page.locator('[data-anchor="by_grade"] .cut-tabs button.on')     # 各張圖各管各的
        assert other.inner_text() == "全部"
        page.click('[data-view="sd"]')
        assert "地煉加工量" in page.inner_text("#sd") and "萬噸" in page.inner_text("#sd")
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] in files and b["status"] != "reverted"]
        for batch in sorted(mine, reverse=True):                               # 清單先撤，它們對着的那份表最後撤
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_the_daily_arrivals_chart_tells_each_day_on_hover_and_can_be_zoomed(servers, browser, tmp_path):
    """赴華到港最上面按日的那張圖（已到、已裝船在途、排期未裝）和下面幾張一樣用 ECharts 畫：
    鼠標停在哪一天就出那一天的數，滾輪能放大，底下有滑塊；樣子和原來一樣（還沒到的是斜紋，標出從哪天起還沒到）。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS, STATUS_NAME
    path = tmp_path / STATUS_NAME
    path.write_bytes(STATUS)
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
        slot = page.locator("#arr-head [data-daily]")
        slot.locator("canvas").first.wait_for()
        seen = slot.evaluate("""(el) => {
          const o = el.daily.chart.getOption(), all = o.series.filter(Boolean), days = o.xAxis[0].data;
          const at = days.indexOf("2026-12-14"), bars = all.filter((x) => x.type === "bar");
          return { engine: el.daily.engine, days: days.length, ids: all.map((x) => x.id),
            today: Object.fromEntries(bars.map((x) => [x.id, x.data[at]])),
            hatched: Object.fromEntries(bars.map((x) => [x.id, Boolean(x.itemStyle.decal)])),
            rolling: all.find((x) => x.id === "rolling").data.slice(at - 1, at + 1),
            zoom: [o.dataZoom[0].start, o.dataZoom[0].end], kinds: o.dataZoom.map((z) => z.type),
            slider: o.dataZoom[1].show,
            ahead: days[el.daily.model.firstAhead], tip: el.daily.model.tip(at) };
        }""")
        assert seen["engine"] == "echarts" and seen["days"] == 87
        assert seen["ids"] == ["outline", "delivered", "loaded", "planned", "rolling", "ahead"]
        # 下載日那天：已到 4,000（實心）在下，已裝船在途 5,000（斜紋）在上；排期未裝那天沒有
        assert seen["today"] == {"delivered": 4000, "loaded": 5000, "planned": None}
        assert seen["hatched"] == {"delivered": False, "loaded": True, "planned": True}
        assert seen["rolling"] == [10000, pytest.approx((6 * 10000 + 9000) / 7)]       # 7 天滾動平均：當天和前 6 天
        assert seen["zoom"] == [0, 100] and seen["kinds"] == ["inside", "slider"] and seen["slider"] is True
        assert seen["ahead"] == "2026-12-15"                                     # 虛線標在第一天還沒到的柱前
        assert "2026-12-14（周一）" in seen["tip"] and "合計 <b>9,000</b> 千桶" in seen["tip"]
        legend = slot.locator(".legend").inner_text()
        assert all(word in legend for word in ("已到", "已裝船在途", "排期未裝", "7 天滾動平均", "千桶/日"))
        # 鼠標停在圖上：出那一天的提示（哪一天、合計、各段、7 天平均）
        plot = slot.locator(".plot")
        plot.scroll_into_view_if_needed()
        box = plot.bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.2, box["y"] + box["height"] * 0.5)
        tip = slot.locator(".stack-tip")
        tip.wait_for()
        text = tip.inner_text()
        assert "2026-11-" in text and "合計 10,000 千桶" in text and "已到" in text and "7 天平均 10,000" in text
        page.mouse.move(box["x"] + box["width"] * 0.62, box["y"] + box["height"] * 0.5)   # 下載日往後的
        page.wait_for_function(
            "() => document.querySelector('[data-daily] .stack-tip')?.textContent.includes('（還沒到）')")
        assert "已裝船在途" in tip.inner_text()
        # 滾輪放大：看的那一段變窄
        for _ in range(3):
            page.mouse.wheel(0, -240)
        page.wait_for_function("""() => {
          const z = document.querySelector('[data-daily]').daily.chart.getOption().dataZoom[0];
          return z.end - z.start < 99;
        }""")
        # 切到別的分頁再回來、換單位都重畫：圖還在，不報錯
        page.click('[data-view="cargo"]')
        page.click('[data-view="flows"]')
        assert slot.locator("canvas").count() >= 1
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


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
        assert drawn(chart) == {"ESPO", "Tupi", "Oman"}                         # 堆疊：三項都在
        assert chart.locator(".legend button").count() == 3
        page.locator("[data-split] tr.pick", has_text="Tupi").first.click()
        assert drawn(chart) == {"Tupi"}                                         # 只看 Tupi：別的不畫了
        assert "只看「Tupi」" in page.locator("[data-split] [data-chart-note]").first.inner_text()
        chart.locator('[data-focus=""]').click()
        assert drawn(chart) == {"ESPO", "Tupi", "Oman"}
        tip = hover_bar(page, chart, 1)
        assert "合計" in tip.inner_text() and "萬桶" in tip.inner_text()
        page.mouse.click(*point_at(chart, 1, 1000))                             # 點柱子最下面那一段（ESPO 4,200 萬桶）
        assert drawn(chart) == {"ESPO"}
        assert "on" in chart.locator('.legend [data-focus="ESPO"]').get_attribute("class")
        page.mouse.click(*point_at(chart, 1, 1000))                             # 再點一下回到全部
        assert drawn(chart) == {"ESPO", "Tupi", "Oman"}
        page.locator('[data-split] [data-measure="share"]').first.click()     # 切到佔比：每根柱到 100%
        assert stack(chart)["ymax"] == 100
        assert "佔當周合計 %" in chart.locator(".legend").inner_text()
        page.locator("[data-split] tr.pick", has_text="Tupi").first.click()     # 佔比 + 只看一項
        lines = stack(chart)["series"]                                          # 單項的佔比是折線，不是柱
        assert [(x["type"], x["name"], x["dashed"]) for x in lines] == [("line", "Tupi", False), ("line", "Tupi", True)]
        assert sum(v is not None for v in lines[0]["data"]) == 4                # 已到的 4 周是實線
        coming = [v for v in lines[1]["data"] if v is not None]                 # 還沒到的接着畫虛線
        # 虛線從最後一個已到的點接出來，那個點不再畫一個空心圈蓋住它本來的實心點（第六輪審計）
        assert len(coming) >= 2 and coming[0]["symbol"] == "none" and not isinstance(coming[1], dict)
        surface = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--surface').trim()")
        assert lines[1]["color"] == surface and lines[0]["color"] != surface    # 空心點的心是底色，不是寫死的白
        assert "現在看的是佔比" in page.locator("[data-split] [data-chart-note]").first.inner_text()
        # 先切到別的分頁（圖被藏起來，尺寸是 0）再離開這一頁：圖表對象也要釋放掉。原來只靠「尺寸變了」發現自己被換走，
        # 藏着的時候尺寸不會再變，圖表和深淺色的監聽就一直留着（第十輪審計 M10）
        page.evaluate("""() => {
          window.__charts = [...document.querySelectorAll("[data-split] [data-chart]")].map((el) => el.stack.chart)
            .concat([document.querySelector("[data-daily]").daily.chart]);
        }""")
        assert page.evaluate("window.__charts.map((c) => Boolean(c.isDisposed()))") == [False, False]
        page.click('[data-view="sd"]')
        page.wait_for_timeout(300)                   # 等「尺寸變成 0」那一次通知過去：之後離開，尺寸不會再變
        page.evaluate("location.hash = '#overview'")
        page.wait_for_function("() => window.__charts.every((c) => c.isDisposed())")
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_a_late_failure_of_an_earlier_click_leaves_the_newer_detail_alone(servers, browser):
    """指標看板：連點兩行，先點的那一行的數晚失敗時，不能清掉後點那一行已經畫好的詳情（第十輪審計 M13）。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{servers['front']}/#spreads")
        rows = page.locator("tr[data-ind]")
        rows.first.wait_for()
        first = rows.nth(0).get_attribute("data-ind")
        held = []
        page.route(f"**/api/indicators/{first}/data", lambda route: held.append(route))
        rows.nth(0).click()
        for _ in range(60):
            if held:
                break
            page.wait_for_timeout(50)
        rows.nth(1).click()
        title = page.locator(".split > .detail h2")
        title.wait_for()
        second = title.inner_text()
        held[0].fulfill(status=500, content_type="application/json", body='{"detail": "先點的那一行出錯了"}')
        page.wait_for_timeout(400)
        assert title.count() == 1 and title.inner_text() == second
        assert "先點的那一行出錯了" not in page.locator(".split > .detail").inner_text()
    finally:
        page.close()
    assert not errors, errors


def test_report_and_backtest_pages_stack_into_one_column_on_a_phone(servers, browser):
    """報告、回測兩頁左邊一欄是定寬的。原來寬度寫成行內樣式，蓋過了窄屏的規則：手機上右邊那一欄被壓成 0，
    看不了（第十輪審計 M11）。寬屏照舊是兩欄。"""
    columns = "(el) => getComputedStyle(el).gridTemplateColumns.split(' ').length"
    for width, expected in ((390, 1), (1400, 2)):
        page = browser.new_page(viewport={"width": width, "height": 800})
        try:
            for name in ("reports", "backtest"):
                page.goto(f"{servers['front']}/#{name}")
                split = page.locator(".split.left")
                split.wait_for()
                assert split.evaluate(columns) == expected, (name, width)
                assert split.evaluate("(el) => el.lastElementChild.getBoundingClientRect().width") > 200, (name, width)
        finally:
            page.close()


def test_chat_side_list_can_be_closed_on_a_phone(servers, browser):
    """手機上問答的對話列表是蓋在上面的一塊，會蓋住開它的按鈕。原來只能選一個對話才關得掉：
    現在點列表外面、按 Esc 都收起來（第十輪審計 M12）。"""
    page = browser.new_page(viewport={"width": 390, "height": 800})
    try:
        page.goto(f"{servers['front']}/#chat")
        page.locator("#side-toggle").click()
        page.locator(".chatx.side-open #side").wait_for()
        side = page.locator("#side").bounding_box()
        chat = page.locator(".chatx").bounding_box()
        # 貼着問答這一塊的左上角，不漂到頁面外
        assert abs(side["x"] - chat["x"]) < 2 and abs(side["y"] - chat["y"]) < 2
        page.mouse.click(side["x"] + side["width"] + 40, side["y"] + 200)              # 點列表外面
        page.wait_for_function("() => !document.querySelector('.chatx').classList.contains('side-open')")
        page.locator("#side-toggle").click()
        page.locator(".chatx.side-open #side").wait_for()
        page.locator("#side").click(position={"x": 20, "y": 300})                      # 點列表裡面的空白：不收
        assert page.locator(".chatx.side-open").count() == 1
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.querySelector('.chatx').classList.contains('side-open')")
    finally:
        page.close()


def test_feed_mix_page_keeps_thirds_and_tries_on_the_chosen_day(servers, browser):
    """後台進料配比（第十輪審計 M14）：存進去的 33.33333 / 33.33333 / 33.33334 再打開要原樣顯示
    （原來只留 4 位，變成三個 33.3333，下次保存合計差一點點被拒絕）；「試算」把生效日期一起送，和保存按同一天檢查。
    不保存任何東西：配比是在接口的回應裡改的。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors, sent = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def thirds(route):
        response = route.fetch()
        models = response.json()
        for i, feed in enumerate(models[0]["feeds"]):
            feed["weight"] = [0.3333333, 0.3333333, 0.3333334][i] if i < 3 else 0
        route.fulfill(response=response, json=models)

    page.route("**/api/feed-mix", thirds)
    page.on("request", lambda r: sent.append(r.post_data_json) if r.url.endswith("/preview") else None)
    try:
        page.goto(f"{servers['admin']}/#feedmix")
        panel = page.locator("[data-model]").first
        shares = panel.locator("tr td:nth-child(2) input")
        shares.first.wait_for()
        assert shares.count() >= 3
        assert [shares.nth(i).input_value() for i in range(3)] == ["33.33333", "33.33333", "33.33334"]
        assert panel.locator("#sum").inner_text().startswith("100")
        panel.locator('[data-key="__date"]').fill("2026-11-03")
        panel.locator('[data-act="try"]').click()
        for _ in range(80):
            if sent:
                break
            page.wait_for_timeout(50)
        assert sent[0]["valid_from"] == "2026-11-03"
        thirds_sent = sorted(v for v in sent[0]["values"].values() if isinstance(v, float) and 0.3 < v < 0.34)
        assert thirds_sent == pytest.approx([0.3333333, 0.3333333, 0.3333334]) and sum(thirds_sent) == pytest.approx(1)
    finally:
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


def test_refinery_whatif_inputs_are_folded_until_asked(servers, browser):
    """煉廠模型的明細和試算：平時只有數，沒有填數的格子；按「試算」才露出來，填完按「計算」或回車出結果；
    再按一次收起格子，結果留着；「清除試算」回到基準。露出、收起不重畫：填到一半的數還在。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors, asked = [], []                                                  # asked：每次試算送出去的內容
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: asked.append(r.post_data_json) if r.url.endswith("/scenario") else None)
    page.goto(f"{servers['front']}/#refinery/models/model_cn_fuel_sd")
    box = page.locator('[data-anchor="margin_whatif"] .whatif')
    box.wait_for()
    controls, fold = box.locator("input:visible, select:visible"), box.locator("#fold")
    heads = lambda i: box.locator("table").nth(i).locator("th:visible").all_inner_texts()      # noqa: E731
    assert controls.count() == 0 and box.locator("#run").is_hidden()         # 平時：只有數
    assert fold.inner_text() == "試算" and fold.get_attribute("aria-expanded") == "false"
    assert heads(0) == ["項目", "基準"] and "價格變動" not in heads(1) and "手填貼水" not in heads(2)
    assert box.locator(".whatif-grid > .wide table").count() == 1            # 按油種算的原料那張橫跨整行
    total = box.locator("table").first.locator("tr.total td.n:not(.edit)")
    margin = total.first.inner_text()
    fold.click()                                                             # 露出格子
    assert controls.count() > 20 and box.locator("#run").is_visible()
    assert fold.inner_text() == "收起" and fold.get_attribute("aria-expanded") == "true"
    assert heads(0) == ["項目", "改為", "基準"] and "價格變動" in heads(1) and "手填貼水" in heads(2)
    assert box.locator(".read:visible").count() == 0                         # 露出格子後，同一個數不再另寫一遍
    shift = box.locator("input[data-price]").first
    shift.fill("100")
    weight = box.locator("input.num.edit[data-param]").first                 # 第一個產品的收率
    was = weight.input_value()
    weight.fill("0.28")
    fold.click()                                                             # 收起再露出：填的數還在
    assert controls.count() == 0
    fold.click()
    assert shift.input_value() == "100"
    grade = box.locator("tr[data-mode]").first                   # 換口徑：這一行記下選了哪個（用不上的格子變淡）
    grade.locator("select").select_option("1")
    assert grade.get_attribute("data-mode") == "1"
    shift.press("Enter")                                                     # 回車就算，只算一次；改過的都送出去了
    box.locator("#reset").wait_for()
    assert len(asked) == 1
    assert asked[0]["shifts"] == {shift.get_attribute("data-price"): 100}
    assert asked[0]["parameters"] == {weight.get_attribute("data-param"): 0.28,
                                      grade.locator("select").get_attribute("data-param"): 1}
    assert weight.input_value() == "0.28"
    assert page.evaluate("document.activeElement?.dataset?.price") == shift.get_attribute("data-price")  # 焦點放回去
    result = box.locator(".whatif-result").inner_text()
    assert result.startswith(f"毛利 {margin} → ") and controls.count() > 20  # 算完格子還露着
    assert heads(0) == ["項目", "改為", "基準", "試算", "差異"]
    assert box.locator("input[data-price]").first.input_value() == "100"
    with page.expect_response(lambda r: r.url.endswith("/scenario")):        # 重畫過之後再按回車：還是一次請求
        box.locator("input[data-price]").first.press("Enter")
    page.wait_for_timeout(300)                                   # 重畫之後多聽了一遍的話，多出來的請求這時也發出去了
    assert len(asked) == 2
    box.locator("#fold").click()                                 # 收起：結果留着，改過的寫明原來是多少
    assert controls.count() == 0 and box.locator(".whatif-result").is_visible()
    assert heads(0) == ["項目", "基準", "試算", "差異"]
    assert box.locator(".was").all_inner_texts() == ["原 8,373.00"]          # 只有填了價格變動的那一個價格標成改過
    assert box.locator("table").nth(1).locator(".read").first.inner_text() == f"{was} → 0.28"
    box.locator("#reset").click()                                            # 清除：回到基準，還是收着的
    box.locator(".whatif-result").wait_for(state="detached")
    assert controls.count() == 0 and heads(0) == ["項目", "基準"]
    assert total.first.inner_text() == margin
    # 填了不是數的：不送出去，說清楚。在表的最下面填、按回車，提示在停住的那一條裡，眼前看得到（原來畫在視窗外面）
    box.locator("#fold").click()
    last = box.locator("input.num.edit[data-param]").last
    last.scroll_into_view_if_needed()
    last.fill("abc")
    last.press("Enter")
    box.locator("#smsg .msg.bad").wait_for()
    seen, gap = page.evaluate("""() => { const r = document.querySelector('#smsg .msg').getBoundingClientRect();
        const bar = document.querySelector('header').getBoundingClientRect().bottom;
        const stuck = document.querySelector('.whatif-bar').getBoundingClientRect().top;
        return [r.top >= bar && r.bottom <= innerHeight, stuck - bar]; }""")
    assert seen and len(asked) == 2
    assert -2 <= gap <= 2                                        # 那一條貼着標題欄停住：不留空，也不被它蓋住
    box.locator("#fold").click()                                 # 收起：這句報錯是格子裡的事，不留在只讀的表上面
    assert box.locator("#smsg .msg.bad").is_hidden()
    box.locator("#fold").click()                                 # 再露出來：格子裡還是 abc，報錯也還在
    assert box.locator("#smsg .msg.bad").is_visible() and last.input_value() == "abc"
    last.fill("0")                                               # 露着的時候清除：格子還露着，填的價格變動清掉了
    box.locator("input[data-price]").first.fill("50")
    box.locator("input[data-price]").first.press("Enter")
    box.locator("#reset").click()
    box.locator(".whatif-result").wait_for(state="detached")
    assert controls.count() > 20 and box.locator("input[data-price]").first.input_value() == ""
    dim = box.locator('tr[data-mode="4"] input.diff').first                  # 用不上的手填格子是淡的；正在填的不淡
    assert dim.evaluate("el => getComputedStyle(el).opacity") == "0.45"
    dim.focus()
    assert dim.evaluate("el => getComputedStyle(el).opacity") == "1"
    page.close()
    assert not errors, errors


def test_refinery_late_answers_do_not_overwrite_what_was_asked_for_later(servers, browser):
    """煉廠頁三處先後（第八輪審計）：切模型切得快，慢的那個後回來不能蓋掉現在選的；
    按了「計算」沒等結果就按「清除試算」，結果回來不能把試算蓋回來；歸因的窗口連着點，只畫最後點的。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    # 在頁面裡把指定的請求拖慢（window.__slow：網址裡含這個字串的多等 600 毫秒）。不在測試這一頭攔：那樣會把點擊也卡住
    page.add_init_script("""(() => { const real = window.fetch.bind(window);
        window.fetch = (url, options) => window.__slow && String(url).includes(window.__slow)
            ? new Promise((done) => setTimeout(done, 600)).then(() => real(url, options)) : real(url, options); })()""")
    page.goto(f"{servers['front']}/#refinery/models/model_cn_fuel_sd")
    page.locator("#model .whatif").wait_for()
    name = lambda: page.locator("#model h2").first.inner_text()            # noqa: E731
    slow_one = name()
    page.locator('#models .tile[data-model="NWE_COMPLEX"]').click()
    page.wait_for_function("name => document.querySelector('#model h2')?.innerText !== name", arg=slow_one)
    fast = name()
    page.evaluate("window.__slow = '/refineries/CN_FUEL_SD'")
    page.locator('#models .tile[data-model="CN_FUEL_SD"]').click()         # 慢的
    page.locator('#models .tile[data-model="NWE_COMPLEX"]').click()        # 馬上換回快的
    page.wait_for_timeout(1200)                                            # 慢的那個這時早回來了
    assert name() == fast and page.locator('#models .tile.on').get_attribute("data-model") == "NWE_COMPLEX"
    page.evaluate("window.__slow = ''")
    page.locator('#models .tile[data-model="CN_FUEL_SD"]').click()         # 下面兩樣在山東這個模型上看
    page.locator("#model .whatif").wait_for()
    # 歸因：先點「一年」（慢），馬上點「一周」
    page.evaluate("window.__slow = 'days=365'")
    page.locator('#attr [data-days="365"]').click()
    page.locator('#attr [data-days="7"]').click()
    page.locator('#attr .tabs button.on[data-days="7"]').wait_for()        # 後點的先回來，畫上了
    page.wait_for_timeout(900)                                             # 先點的那個這時也回來了
    assert page.locator("#attr .tabs button.on").get_attribute("data-days") == "7"
    # 試算：先算出一次（才有「清除試算」），再算一次、不等結果就清除
    box = page.locator("#model .whatif")
    box.locator("#fold").click()
    box.locator("input[data-price]").first.fill("50")
    box.locator("#run").click()
    box.locator(".whatif-result").wait_for()
    page.evaluate("window.__slow = '/scenario'")
    box = page.locator("#model .whatif")
    box.locator("input[data-price]").first.fill("80")
    box.locator("#run").click()
    box.locator("#reset").click()
    assert page.locator("#model .whatif-result").count() == 0
    page.wait_for_timeout(900)
    assert page.locator("#model .whatif-result").count() == 0             # 晚回來的結果沒有把試算蓋回來
    page.close()
    assert not errors, errors


def test_help_hint_is_not_cut_inside_a_bracket(servers, browser):
    """問號的那句提示取說明的第一句。句讀在括號裡面的不算：中國原油月度平衡的說明是「…隱含庫存變動（正 = 累庫：…）」，
    原來斷在括號裡的冒號上，提示成了「…隱含庫存變動（正 = 累庫」，少半個括號（第八輪審計）。"""
    page = browser.new_page()
    page.goto(f"{servers['front']}/#overview")
    hint = """async (text) => { const ui = await import('/static/js/ui.js');
        const box = document.createElement('div');
        box.innerHTML = ui.help(ui.paragraphs(text));
        return box.querySelector('button.help').dataset.hint; }"""
    notes = ("產量 + 淨進口 − 煉廠加工 = 隱含庫存變動（正 = 累庫：進了商業庫存、戰略儲備，或者統計不到的地方）。 "
             "產量、淨進口是隆眾整理的統計局和海關數據。")
    assert page.evaluate(hint, notes) == "產量 + 淨進口 − 煉廠加工 = 隱含庫存變動"     # 太長：連括號一起不要
    assert page.evaluate(hint, "每噸原油的稅後毛利：收率按質量計。 第二句。") == "每噸原油的稅後毛利"
    assert page.evaluate(hint, "甲（乙：丙）丁；戊。") == "甲（乙：丙）丁"
    page.close()


def test_big_blocks_of_explanation_sit_behind_a_question_mark(servers, browser):
    """只有成段的大塊解釋（一百五十字以上，比如山東模型近千字的說明）收在名字後面的圓圈問號裡（ui.js 的 help）：
    鼠標停上去出一句提示，點一下出整段，再點一下、點別處、按 Esc 收起；面板不超出窗口；頁面重畫了面板跟着收。
    一兩行的說明照舊寫在頁面上，後台一處都不收。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 720})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#refinery/models/model_cn_fuel_sd")
    mark = page.locator("#model h2 button.help")
    mark.wait_for()
    tip, pop = page.locator(".help-tip"), page.locator(".help-pop")
    assert "收率按質量計" not in page.locator("#model").inner_text()          # 模型那一大段說明不在頁面上了
    assert mark.get_attribute("aria-expanded") == "false" and pop.count() == 0
    # 一兩行的說明沒有收：頁首那一句、歸因表頭旁邊那一句都還在頁面上，這一頁只有這一個問號
    assert "整廠毛利模型" in page.locator(".page > p.sub").first.inner_text()
    # 歸因那一塊要等接口回來才畫：等它出來再看（不等的話，機器慢的時候讀到的是空的——GitHub 上就這樣失敗過一次）
    page.locator("#attr").get_by_text("和這麼久之前比").wait_for()
    assert page.locator(".page button.help").count() == 1
    mark.hover()                                                             # 停上去：一句提示（說明的第一句）
    tip.wait_for()
    assert tip.inner_text() == "每噸原油的稅後毛利"
    mark.click()                                                             # 點一下：整段，分了段；提示收掉
    pop.wait_for()
    assert "收率按質量計" in pop.inner_text() and pop.locator("p").count() > 3 and tip.count() == 0
    assert mark.get_attribute("aria-expanded") == "true"
    inside = page.evaluate("""() => { const r = document.querySelector('.help-pop').getBoundingClientRect();
        const bar = document.querySelector('header').getBoundingClientRect().bottom;
        return r.top >= bar && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth; }""")
    assert inside   # 這一段很長：面板壓矮、裡面能滾，不伸到窗口外面
    mark.click()                                                             # 再點一下收起
    assert pop.count() == 0 and mark.get_attribute("aria-expanded") == "false"
    mark.click()
    pop.wait_for()
    page.keyboard.press("Escape")                                            # Esc 收起，焦點回到問號，不跳出提示
    assert pop.count() == 0 and mark.evaluate("el => el === document.activeElement")
    page.wait_for_timeout(250)
    assert tip.count() == 0
    mark.click()
    page.locator("#model h2").click(position={"x": 5, "y": 5})   # 點別處收起
    assert pop.count() == 0
    mark.click()
    pop.wait_for()
    page.locator('#models .tile[data-model="NWE_COMPLEX"]').click()          # 換一個模型，頁面重畫：面板跟着收
    pop.wait_for(state="detached")
    page.locator("#model .panel > p.sub").wait_for()             # 這個模型的說明只有一行：照舊寫在頁面上，沒有問號
    assert page.locator("#model h2 button.help").count() == 0
    page.locator('#models .tile[data-model="CN_FUEL_SD"]').click()
    page.locator("#model h2 button.help").wait_for()
    page.emulate_media(media="print")                                        # 打印時問號不出現
    assert not page.locator("#model h2 button.help").is_visible()
    page.emulate_media(media="screen")
    # 後台一處都不收：導入頁開頭那幾段說明照舊在頁面上
    for name in ("import", "backups", "schedule", "llm"):
        page.goto(f"{servers['admin']}/#{name}")
        page.wait_for_function("(id) => document.querySelector('.page')?.dataset.page === id && "
                               "!document.querySelector('.page').dataset.loading", arg=name)
        assert page.locator("button.help").count() == 0, name
    page.goto(f"{servers['admin']}/#import")
    page.wait_for_selector("#file")
    assert "不要求固定模板" in page.locator("main").inner_text()
    page.close()
    assert not errors, errors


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
    """卸貨碼頭那張：省和碼頭是一張分兩級的表，先看省，點開省才看到它的碼頭，點碼頭圖上才換成那個碼頭。
    點了某個碼頭後，再點圖例裡另一個碼頭，原來會切回按省的數據去找碼頭名，整張圖變空（第四輪複查）。"""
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
        panel = page.locator("[data-split]", has=page.locator("tr.grp")).first
        panel.locator("[data-chart] canvas").first.wait_for()
        chart = panel.locator("[data-chart]")
        # 省和碼頭是一張表：先只看到省，碼頭收在省下面；點省份只展開，圖不變；點碼頭，圖上才只看那個碼頭
        assert panel.locator("tr.grp b").all_inner_texts() == ["山東", "遼寧"]
        assert panel.locator("tr.child").count() == 3 and panel.locator("tr.child:visible").count() == 0
        assert panel.locator("details").count() == 0                                  # 原來另外收着的「各碼頭」表沒有了
        before = drawn(chart)
        assert before == {"山東", "遼寧"}
        shandong = panel.locator('tr.grp[data-group="山東"]')
        shandong.click()
        assert shandong.locator(".twist").get_attribute("aria-expanded") == "true"
        assert [r.locator("td").first.inner_text() for r in panel.locator("tr.child:visible").all()] == ["日照", "煙台"]
        assert drawn(chart) == before and "on" not in (shandong.get_attribute("class") or "")
        # 省那一行的到港量是它下面碼頭加起來的；合計那一行數的是碼頭
        assert "合計（3 個碼頭）" in panel.locator("table").inner_text()
        cells = lambda r: [c.inner_text() for c in r.locator("td.n").all()]            # noqa: E731
        kids = [cells(r) for r in panel.locator('tr.child[data-parent="山東"]').all()]
        number = lambda t: float(t.replace(",", "").replace("%", "") or 0)             # noqa: E731
        assert number(cells(shandong)[0]) == sum(number(k[0]) for k in kids)
        shandong.locator(".twist").focus()                           # 鍵盤：箭頭是按鈕，回車收起、再回車展開
        page.keyboard.press("Enter")
        assert panel.locator("tr.child:visible").count() == 0
        page.keyboard.press("Enter")
        row = panel.locator('tr.child[data-focus="Rizhao"]')                 # 鍵是 Kpler 的英文名，顯示的是中文名
        assert row.locator("td").first.inner_text() == "日照"
        assert row.locator("td span").first.get_attribute("title") == "Kpler 上的名字：Rizhao"
        row.click()
        assert drawn(chart) == {"Rizhao"} and "on" in row.get_attribute("class")
        chart.locator('.legend [data-focus="Dalian"]').click()
        assert drawn(chart) == {"Dalian"}                                             # 換成 Dalian 之後照樣有柱
        assert "只看「大連」" in panel.locator("[data-chart-note]").inner_text()
        assert chart.locator('.legend [data-focus="Dalian"]').inner_text() == "大連"
        assert chart.locator(".legend button", has_text="其他").count() == 0
        dalian = panel.locator('tr.child[data-focus="Dalian"]')      # 它所在的省自己開了：看得到選中的是哪一行
        assert dalian.is_visible() and "on" in dalian.get_attribute("class")
        liaoning = panel.locator('tr.grp[data-group="遼寧"]')    # 自己收起來：切「佔比」「按月」不會又彈開
        liaoning.click()
        panel.locator('[data-measure="share"]').click()
        panel.locator('[data-period="month"]').click()
        assert liaoning.locator(".twist").get_attribute("aria-expanded") == "false" and not dalian.is_visible()
        assert drawn(chart) == {"Dalian"}
        panel.locator('[data-measure="amount"]').click()
        panel.locator('[data-period="week"]').click()
        liaoning.click()
        chart.locator('.legend [data-focus=""]').click()             # 看全部：回到按省堆疊，展開着的省不收
        assert drawn(chart) == before and panel.locator("tr.child:visible").count() == 3
        # 換一頁再回來：展開着的省還開着（換單位、換卸貨地重畫時也是）
        page.goto(f"{servers['front']}/#overview")
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        page.wait_for_selector("tr.grp")
        assert page.locator("tr.child:visible").count() == 3
        # 這一頁的分類圖在菜單第三級裡都有，名字對得上；從菜單的網址直接打開，落到那一塊、邊閃一下
        with urlopen(f"{servers['front']}/api/menu") as response:
            flows = next(s for p in json.load(response) if p["key"] == "arrivals"
                         for s in p["sections"] if s["key"] == "flows")
        anchors = page.locator('[data-anchor^="by_"]').evaluate_all("els => els.map((el) => el.dataset.anchor)")
        assert anchors == ["by_destination_installation"] and set(anchors) <= {c["key"] for c in flows["children"]}
        page.goto(f"{servers['front']}/#calendar")
        page.goto(f"{servers['front']}/#arrivals/flows/by_destination_installation")
        page.wait_for_selector('[data-anchor="by_destination_installation"].landed')
        assert "on" in page.locator('[data-view="flows"]').get_attribute("class")
        # 沒導入的那一張（按油種）：留在這個分頁、回到頁面頂上，分頁按鈕不被蓋住
        page.goto(f"{servers['front']}/#calendar")
        page.goto(f"{servers['front']}/#arrivals/flows/by_grade")
        page.wait_for_selector("section#flows.landed")
        assert page.evaluate("scrollY") == 0 and page.locator('[data-view="flows"]').is_visible()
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
        rest = lambda: [s for s in stack(chart)["series"] if s["id"] in ("arrived:", "coming:")]      # noqa: E731 「其他」那一段
        assert rest() == []                                                     # 默認不畫
        assert chart.locator(".legend button:not([data-other]):not([data-focus=''])").count() == 16
        other = chart.locator("[data-other]")
        assert "其他 60%" in other.inner_text() and "off" in other.get_attribute("class")
        assert "其他 24 項（沒畫）" in hover_bar(page, chart, 0).inner_text()
        other.click()
        assert any(rest()[0]["data"])                                           # 點一下畫出來
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_cutting_what_has_not_arrived_keeps_what_arrived_on_the_download_day(servers, browser):
    """圖上一類一類去掉還沒到的貨（charts.js 的 cutStack，第九輪審計）：
    - 下載日當天到的貨 Kpler 記成已到，按周的圖第 1 周從下載日起算、整段標着「還沒到」：
      去掉在途以後這部分要留着（實心），
      不能跟着清空，也不能整根畫成斜紋；
    - 清單裡的量比這根柱裡那一項還多、或者是柱裡沒有的項（Kpler 自己的拆分表和清單差一筆）時，斜紋不超過整根柱。"""
    page = browser.new_page()
    try:
        page.goto(f"{servers['front']}/#overview")
        bars = page.evaluate("""async () => {
          const { cutStack } = await import("/static/js/charts.js");
          // 沙特有 2000 是下載日當天已到的
          const first = { from: "2026-12-14", ahead: true, firm_share: 0.9, values: { Saudi: 3000, Iraq: 500 },
            aheadValues: {}, transit: { Saudi: 900 }, loading: { Saudi: 60 }, scheduled: { Saudi: 40, Iraq: 500 } };
          const later = { from: "2026-12-21", ahead: true, values: { Saudi: 800 }, aheadValues: {},
            transit: { Saudi: 700 }, loading: {}, scheduled: { Saudi: 100 } };
          // 表和清單對不上的一根
          const odd = { from: "2026-12-01", ahead: false, values: { Unknown: 400, Saudi: 100 }, aheadValues: {},
            transit: { Iraq: 400, Saudi: 250 }, loading: {}, scheduled: {} };
          const out = {};
          for (const cut of ["scheduled", "loading", "transit"]) {
            out[cut] = [first, later, odd].map((w) => cutStack(w, cut));
          }
          return out;
        }""")
        first, later, odd = bars["scheduled"]
        # 排期未裝的去掉；已到的 2000 是實心
        assert first["values"] == {"Saudi": 2960} and first["aheadValues"] == {"Saudi": 960}
        assert first["ahead"] is False and first["future"] is True          # 不整根畫斜紋；底色照舊從這一周起
        assert first["firm_share"] is None            # 去掉幾類以後不再帶整周的「已到加已裝船佔比」（第十輪審計 L7）
        assert later["values"] == {"Saudi": 700} and later["ahead"] is True            # 沒有已到的：整根斜紋
        assert bars["loading"][0]["values"] == {"Saudi": 2900} and bars["loading"][0]["aheadValues"] == {"Saudi": 900}
        first, later, odd = bars["transit"]
        # 只剩已到：下載日當天到的還在
        assert first["values"] == {"Saudi": 2000} and first["aheadValues"] == {} and first["ahead"] is False
        # 空的柱不算「還沒到的」
        assert later["values"] == {} and later["ahead"] is False and later["future"] is True
        # 對不上的那根：斜紋不超過那一項在柱裡的量，柱裡沒有的項不算
        assert bars["scheduled"][2]["values"] == {"Unknown": 400, "Saudi": 100}
        assert bars["scheduled"][2]["aheadValues"] == {"Saudi": 100}
    finally:
        page.close()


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
        panel.locator("[data-chart] canvas").first.wait_for()
        cells = [t.split("\n")[0] for t in panel.locator("table tr.pick td:first-child").all_inner_texts()]
        assert "unspec-ME中東原油（品種未確認）" in [c.replace(" ", "") for c in cells]
        assert "unspec-Arab沙特原油（等級未確認）" in [c.replace(" ", "") for c in cells]
        assert "ESPO" in cells and "Arab M" in cells                                   # 具體品種不加
        assert panel.locator("table tr.pick[data-focus='ME']").count() == 1            # 點選的鍵沒變
        legend = panel.locator("[data-chart] .legend").inner_text()
        assert "unspec-ME" in legend and "unspec-Arab" in legend
        head = panel.locator("table:not(.why) tr").first.inner_text()
        assert "品種未確認佔比 30%" in head and "品種未確認佔比 75%" in head
        notes = panel.locator("details.howto")
        assert notes.get_attribute("open") is None and notes.locator("li").count() == 5
        assert not notes.locator("li").first.is_visible()
        notes.locator("summary").click()
        assert notes.locator("li").first.is_visible()
        # 注意事項裡有一張表：各類泛稱為什麼沒認出、推斷是什麼油（平台的推斷，寫明不是 Kpler 的數）
        why = notes.locator("table.why")
        assert why.locator("tr").count() == 12
        assert why.locator("th").all_inner_texts() == ["泛稱", "未識別原因", "推斷的主要品種"]
        row = why.locator("tr", has_text="unspec-ME").inner_text()
        assert "裝貨港未識別" in row and "不是伊朗原油" in row and "Upper Zakum" in row
        assert "unspec-Brazil Crude" in why.inner_text() and "不是 Kpler 的數據" in notes.inner_text()
        assert panel.locator("table tr.pick[data-focus='ME']").count() == 1            # 沒有多出能點選的行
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
        assert not stack(chart)["totals"]                                # 按周不在柱頂寫合計
        assert "萬桶 / 周" in chart.locator(".legend").inner_text() and "每根柱是 7 天" in note.inner_text()
        assert "on" in panel.locator('[data-period="week"]').get_attribute("class")
        panel.locator('[data-period="month"]').click()
        assert "on" in panel.locator('[data-period="month"]').get_attribute("class")
        assert "萬桶 / 月" in chart.locator(".legend").inner_text()
        s = stack(chart)
        assert [label[:7] for label in s["labels"]] == ["2026-10", "2026-11", "2026-12", "2027-01"] and s["totals"]
        solid = [x for x in s["series"] if x["id"].startswith("arrived:")]
        hatch = [x for x in s["series"] if x["id"].startswith("coming:")]
        assert len(solid) == len(hatch) == 3
        assert not any(x["hatched"] for x in solid) and all(x["hatched"] for x in hatch)
        # 每個月畫了幾段：12 月三項已到的（實心）在下、三項還沒到的（斜紋）在上；1 月整月沒到，只有斜紋
        assert [sum(bool(x["data"][i]) for x in solid) for i in range(4)] == [3, 3, 3, 0]
        assert [sum(bool(x["data"][i]) for x in hatch) for i in range(4)] == [0, 0, 3, 3]
        assert [x["id"] for x in s["series"]] == [x["id"] for x in solid + hatch]          # 實心的一層在斜紋的一層下面
        text = note.inner_text()
        assert "自然月" in text and "2026-12 是下載日所在的月" in text and "2027-01 整月還沒到" in text
        # 「還沒到」的底色蓋滿 1 月那一整格。原來按柱子的中心畫，只有一根時寬度是 0，整塊和那行字都不見（第六輪審計）
        page.wait_for_timeout(700)                                       # 等切換的動畫放完
        left, right, want_left, want_right = ahead_band(chart)
        assert right - left > 50 and abs(left - want_left) <= 1 and abs(right - want_right) <= 1
        # 鼠標停在 11 月某一項已到的那一段上：同一項在 12 月、1 月還沒到的斜紋段一起亮，不跟着別的項變淡
        page.mouse.move(*point_at(chart, 1, 1000))
        page.wait_for_function("el => el.stack.model && true", arg=chart.element_handle())
        page.wait_for_timeout(300)
        bottom = solid[0]["name"]
        assert states(chart, bottom) == {"arrived": "emphasis", "coming": "emphasis"}
        assert states(chart, solid[1]["name"]) == {"arrived": "blur", "coming": "blur"}
        page.mouse.move(5, 5)
        tip = hover_bar(page, chart, 2)                                  # 第三根：12 月
        assert "2026-12（31 天）" in tip.inner_text() and "日均 10,000 千桶/日" in tip.inner_text()
        assert "其中還沒到的 18,000 萬桶" in tip.inner_text()
        panel.locator('[data-measure="share"]').click()                  # 佔比也按月
        assert "佔當月合計 %" in chart.locator(".legend").inner_text() and not stack(chart)["totals"]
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
        chart.locator("canvas").first.wait_for()
        assert panel.locator("tr.pick", has_text="Old Big").count() == 0             # 表裡沒有它
        panel.locator('[data-period="month"]').click()
        coloured = chart.locator(".legend button:not([data-other]):not([data-focus=''])")
        legend = coloured.all_inner_texts()
        assert len(legend) == 16 and legend[:3] == ["Steady", "Old Big", "Small 00"]   # 按 10 月到 1 月的合計排
        assert "Spike" in legend                                         # 合計最小，但在 1 月那根柱裡排第二
        assert "Small 12" in legend and "Small 13" not in legend         # 補到 16 個為止，後面的歸「其他」
        bars = [x for x in stack(chart)["series"] if x["id"].startswith("arrived:")]
        assert [x["name"] for x in bars[:2]] == ["Steady", "Old Big"] and len(bars) == 17    # 16 項加「其他」
        last = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--stack-16').trim()")
        assert bars[15]["color"] == last and bars[15]["name"] == "Spike"            # 第 16 種顏色也用上了
        assert "其他" in chart.locator("[data-other]").inner_text()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_stack_chart_when_everything_or_the_future_is_other(servers, browser, tmp_path):
    """第五輪審計裡堆疊圖的兩條。卸貨碼頭一個都沒歸省時（全在「未分省」，不上色），原來「其他」佔 100% 被自動藏起來，
    整張圖是空的：現在照畫。「其他」佔多少只按已到的量算：還沒到的船多半不知道卸哪個碼頭，
    按月看時下載日所在的那根柱裡這部分很大，原來會把「其他」算過一半、整塊不畫。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS_NAME, table
    name = STATUS_NAME.replace("trade status", "destination installation")
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def load(header, daily, days):
        path = tmp_path / name
        path.write_bytes(table(header, daily, days=days))
        page.goto(f"{servers['admin']}/#import")
        page.wait_for_selector("#file")
        page.set_input_files("#file", str(path))
        page.click("#go")
        page.click("#commit")
        page.wait_for_selector(".msg.ok")
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        panel = page.locator("[data-split]", has=page.locator("tr.grp")).first
        return panel, panel.locator("[data-chart]")

    def revert():
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()

    try:
        # 兩個平台不認識的碼頭：都在「未分省」
        unknown = {d: [6000.0, 4000.0] for d in range(-30, 10)}
        panel, chart = load(["New Terminal A", "New Terminal B"], unknown, (-30, 56))
        rest = [s for s in stack(chart)["series"] if s["id"] == "arrived:"]
        assert rest and any(rest[0]["data"])                               # 「其他」照畫，圖不是空的
        assert "off" not in (chart.locator("[data-other]").get_attribute("class") or "")
        revert()
        # 已到的都卸在日照；還沒到的都不知道卸哪（量很大）
        daily = {**{d: [10000.0, 0.0] for d in range(-75, 0)}, **{d: [0.0, 12000.0] for d in range(0, 57)}}
        panel, chart = load(["Rizhao", "Unknown"], daily, (-75, 56))
        panel.locator('[data-period="month"]').click()
        other = chart.locator("[data-other]")
        assert "其他 0%" in other.inner_text() and "off" not in (other.get_attribute("class") or "")
        assert drawn(chart) >= {"山東"} and any(s["id"] == "coming:" and any(s["data"]) for s in stack(chart)["series"])
    finally:
        revert()
        page.close()
    assert not errors, errors


def test_stack_chart_zooms_and_offers_ranges(servers, browser, tmp_path):
    """堆疊圖可以縮放：柱多的時候（按周往回四十多周）先只看近半年，上面有「近 3 個月 / 近 6 個月 / 全部」，
    點哪個看哪段；自己用滾輪縮放之後哪個都不亮；換成按月重新定看哪一段。歷史不夠長的檔位（近 1 年）不給。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import QUALITIES, QUALITY_NAME, table
    path = tmp_path / QUALITY_NAME                       # 2026-12-14 下載，往回 300 天（42 整周）、往後 8 周
    path.write_bytes(table(QUALITIES, {d: [6000.0, 3000.0, 1000.0] for d in range(-300, 57)}, days=(-300, 56)))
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
        chart, ranges = panel.locator("[data-chart]"), panel.locator("[data-ranges]")
        # 往回 42 周、往後 8 周，一共 50 根：先看最近 26 周和往後的 8 周
        assert len(stack(chart)["labels"]) == 50 and stack(chart)["zoom"] == [16, 49]
        left, right, want_left, want_right = ahead_band(chart)           # 還沒到的 8 周：從頭一根的左邊到末一根的右邊
        assert abs(left - want_left) <= 1 and abs(right - want_right) <= 1
        # 圖跨了兩年：提示框的日期帶年份（原來只寫月日，兩個 3 月分不清）；這一周跨年底時結束日也帶
        assert "2026-11-09 至 11-15" in hover_bar(page, chart, 37).inner_text()
        assert "2026-12-28 至 2027-01-03" in hover_bar(page, chart, 44).inner_text()
        page.mouse.move(5, 5)
        assert ranges.locator("button").all_inner_texts() == ["近 3 個月", "近 6 個月", "全部"]
        assert ranges.locator("button.on").inner_text() == "近 6 個月"
        ranges.locator("button", has_text="全部").click()
        assert stack(chart)["zoom"] == [0, 49] and ranges.locator("button.on").inner_text() == "全部"
        ranges.locator("button", has_text="近 3 個月").click()
        assert stack(chart)["zoom"] == [29, 49]
        page.mouse.move(*point_at(chart, 40))
        page.mouse.wheel(0, -300)                                        # 滾輪放大：看的段變短，上面那排哪個都不亮
        page.wait_for_function(
            "el => { const z = el.stack.chart.getOption().dataZoom[0]; return z.endValue - z.startValue < 20; }",
            arg=chart.element_handle())
        assert ranges.locator("button.on").count() == 0
        panel.locator('[data-period="month"]').click()                   # 按月：9 個整月加兩個沒到齊的，全看
        months = stack(chart)
        assert months["zoom"] == [0, len(months["labels"]) - 1] and ranges.locator("button.on").inner_text() == "全部"
        assert ranges.locator("button").all_inner_texts() == ["近 3 個月", "近 6 個月", "全部"]
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_stack_chart_falls_back_to_the_plain_one_without_the_library(servers, browser, tmp_path):
    """圖表庫載入不了（文件丟了、網絡斷了一下）：退回原來用 SVG 畫的那張，內容一樣，只是不能縮放，
    也沒有選時間段的那排。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import QUALITIES, QUALITY_NAME, table
    path = tmp_path / QUALITY_NAME
    path.write_bytes(table(QUALITIES, {d: [6000.0, 3000.0, 1000.0] for d in range(-75, 57)}, days=(-75, 56)))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    page.route("**/vendor/echarts/**", lambda route: route.abort())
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
        chart = panel.locator("[data-chart]")
        chart.locator("svg").wait_for()
        assert chart.evaluate("el => el.stack.engine") == "svg" and chart.locator("canvas").count() == 0
        # 最上面按日的那張也退回 SVG 畫的：內容一樣，只是不能縮放
        daily = page.locator("#arr-head [data-daily]")
        daily.locator("svg[aria-label='按日到港量']").wait_for()
        assert daily.evaluate("el => el.daily.engine") == "svg" and daily.locator("canvas").count() == 0
        assert "7 天滾動平均" in daily.locator(".legend").inner_text()
        assert not panel.locator("[data-ranges]").is_visible()
        assert chart.locator("svg g rect[fill='var(--stack-1)']").count() > 0
        assert chart.locator(".legend button").count() == 3
        panel.locator('[data-period="month"]').click()                   # 切換照樣能用
        chart.locator("svg text", has_text="2026-10").wait_for()
        fills = [bar.locator("rect").evaluate_all("list => list.map((r) => r.getAttribute('fill'))")
                 for bar in chart.locator("svg > g").all()]
        assert [len(f) for f in fills] == [3, 3, 6, 3]                   # 12 月：三項已到的在下、三項還沒到的在上
        chart.locator("svg rect.hit").scroll_into_view_if_needed()      # 圖可能在窗口下面：鼠標移不到窗口外面去
        box = chart.locator("svg rect.hit").bounding_box()
        page.mouse.move(box["x"] + box["width"] * 0.62, box["y"] + 60)
        chart.locator(".tip", has_text="2026-12（31 天）").wait_for()
        chart.locator(".legend button").first.click()                    # 點圖例只看一項
        assert "現在只看" in panel.locator("[data-chart-note]").inner_text()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def test_detail_column_stays_below_the_header_when_the_list_is_no_taller_than_it(servers, browser):
    """右邊的詳情欄滾到最底下不被頂進標題欄下面——左邊那一欄比它矮一點、或者矮得多的時候也一樣。
    頭一次修只管了左欄比窗口高的頁；左欄略矮的（常見的筆記本窗口開「資金與宏觀」）照樣被蓋住七八十像素（第八輪審計）。
    那時這一塊的高度是詳情欄撐起來的，沒有地方讓它黏着，頁面一滾它就跟着上去。"""
    probe = """() => { const d = document.querySelector('#board .detail').getBoundingClientRect();
        const bar = document.querySelector('header').getBoundingClientRect().bottom;
        return {top: Math.round(d.top), bar: Math.round(bar), y: Math.round(scrollY), h: Math.round(d.height),
                max: document.documentElement.scrollHeight - innerHeight}; }"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#positioning")
    page.wait_for_selector("#board tr[data-ind]")
    left = page.evaluate("document.querySelector('#board .split > div').getBoundingClientRect().height")

    def at_the_bottom(height: int) -> dict:
        page.set_viewport_size({"width": WIDTH, "height": height})
        page.locator("#board .detail").evaluate("el => el.replaceChildren()")
        page.locator("#board tr[data-ind]").first.click()
        page.locator("#board .detail canvas").first.wait_for()   # 走勢圖畫出來了：詳情欄是滿高
        page.locator("footer.site-foot").wait_for()
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        page.wait_for_function("scrollY + innerHeight >= document.documentElement.scrollHeight - 1")
        before = None
        for _ in range(20):                                      # 等它停住：連着兩次量到的一樣。一直在變就是在來回跳
            page.wait_for_timeout(250)
            now = page.evaluate(probe)
            if now == before:
                return now
            before = now
        raise AssertionError(f"詳情欄沒有停下來，還在變：{before}")

    # 窗口比左欄高四十像素：詳情欄的上限比左欄高一點，這一塊由它撐着
    seen = at_the_bottom(int(left) + 78 + 40)
    assert seen["max"] > 20 and seen["y"] == seen["max"]         # 頁面確實能滾（不然什麼都沒驗到）
    assert seen["bar"] <= seen["top"] < seen["bar"] + 20 and seen["h"] > 300
    # 左欄矮得多：把後面幾塊拿掉，只留頭一塊（行很少的頁就是這樣）
    page.evaluate("document.querySelectorAll('#board .split > div > .panel').forEach((p, i) => { if (i) p.remove(); })")
    short = page.evaluate("document.querySelector('#board .split > div').getBoundingClientRect().height")
    seen = at_the_bottom(int(short) + 78 + 220)
    assert seen["top"] >= seen["bar"] and seen["h"] > 160
    page.close()
    assert not errors, errors


def test_board_follows_the_menu_sections(servers, browser):
    """指標頁按 config/menu.yaml 的子菜單排：常顯的在外面，其餘收起，主位置在別處的再放一次並標出來；
    從標題欄的下拉菜單、或網址 #頁面/子菜單 直接到那一塊（頁面頂上原來另有一排跳轉，有了下拉菜單之後去掉了）。
    後台的指標頁沒有子菜單，照舊按 group 分組。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#balance")
    page.wait_for_selector("#board .panel[data-section]")
    assert page.locator("#board .panel[data-section] > h2").all_inner_texts() == [
        "機構預測", "OPEC+ 供應", "非 OPEC 供應", "需求", "庫存", "貿易流"]
    assert page.locator(".subnav").count() == 0                                  # 頁面頂上那一排跳轉沒有了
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
    # 右邊的詳情欄跟着滾，停在標題欄下面一點（原來為了讓出頁內那一排跳轉，停得低一截）。
    # 滾到頁面中段再看：這一行在最後一塊，點完時頁面已經在最底下，詳情欄的走勢圖畫出來、變高之後會被那一欄的底邊
    # 往上頂。原來在最底下直接看，只有趕在走勢圖畫出來之前才看得到它停在標題欄下面，機器慢就超時（GitHub 上紅過一次）
    page.evaluate("window.scrollTo(0, 2000)")
    page.wait_for_function("""() => { const top = document.querySelector('#board .detail').getBoundingClientRect().top;
                              const bar = document.querySelector('header').getBoundingClientRect().bottom;
                              return Math.abs(scrollY - 2000) < 2 && top >= bar && top < bar + 20; }""")
    # 滾到最底下：左邊那一欄的底邊升進了窗口，詳情欄自己變矮、停在原處，不被頂進標題欄下面
    # （原來整個被往上頂，標題和頭幾行被標題欄蓋住，最多七八十像素）。先等走勢圖畫出來——頁面最下面的署名跟着出現——
    # 詳情欄那時才是滿高，沒修之前就是從這時候起被頂上去的；趕在它前面看，修沒修都一樣
    page.locator("footer.site-foot").wait_for()
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_function("""() => { const d = document.querySelector('#board .detail').getBoundingClientRect();
        const bar = document.querySelector('header').getBoundingClientRect().bottom;
        const left = document.querySelector('#board .split > div').getBoundingClientRect().bottom;
        return scrollY + innerHeight >= document.documentElement.scrollHeight - 1
            && d.top >= bar && d.top < bar + 20 && d.bottom <= left + 1 && d.height > 300; }""")
    page.evaluate("document.querySelector('.page').dataset.mark = 'same'")
    page.hover('nav button[data-page="balance"]')                                # 從下拉菜單到另一塊：不換頁，滾過去
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a.l2[data-sub="stocks"]').click()
    page.wait_for_function("location.hash === '#balance/stocks'")
    page.wait_for_function("""() => {
        const top = document.querySelector('[data-section="stocks"]').getBoundingClientRect().top;
        const bar = document.querySelector('header').getBoundingClientRect().bottom;
        return top >= bar && top < bar + 30; }""")
    assert page.evaluate("document.querySelector('.page').dataset.mark") == "same"
    page.goto(f"{servers['front']}/#refinery/chem")                              # 直接開到某個子菜單
    page.wait_for_selector('#board .panel[data-section="chem"]')
    page.wait_for_function("""() => { const r = document.querySelector('[data-section="chem"]').getBoundingClientRect();
                              return r.top >= 0 && r.top < window.innerHeight; }""")
    assert page.locator("nav button.on").inner_text() == "煉廠盈利"
    page.goto(f"{servers['admin']}/#indicators")
    page.wait_for_selector("#board .panel")
    assert page.locator("#board .panel[data-section]").count() == 0
    page.close()
    assert not errors, errors


def test_nav_dropdown_does_not_get_stuck(servers, browser):
    """第五輪審計裡下拉菜單的幾條：用鍵盤把焦點移出去（Shift+Tab 退回標誌、從菜單裡 Tab 到頁面上）菜單要關，
    原來面板和暗掉的背景會一直留着、Esc 也關不掉；登錄過期時菜單要讓開；只讀帳號的菜單裡不列改東西的那幾項；
    屏幕矮時長菜單能滾動；按着 Ctrl 點菜單項不攔（留給瀏覽器開新分頁）。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector('nav button[data-page="balance"][aria-haspopup]')
    opened, closed = ".nav-sheet.open", ".nav-sheet:not(.open)"
    first = page.locator('nav button[data-page="overview"]')
    first.focus()
    page.keyboard.press("Tab")                                           # 鍵盤移到下一個標題：打開
    page.wait_for_selector(opened)
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Tab")                                     # 退出標題欄
    page.wait_for_selector(closed, state="attached")
    assert not page.locator(".nav-scrim.on").count()
    page.locator('nav button[data-page="balance"]').focus()
    page.keyboard.press("ArrowDown")                                     # 進菜單
    page.wait_for_selector(opened)
    page.keyboard.press("Tab")                                           # 菜單項不在 Tab 順序裡：焦點到了頁面上
    page.wait_for_selector(closed, state="attached")
    page.hover('nav button[data-page="journal"]')
    page.wait_for_selector(opened)
    assert page.locator(".nav-sheet-body.on a.l2 strong").all_inner_texts() == ["記一筆", "成績", "記錄"]
    page.evaluate("document.body.classList.add('readonly')")             # 只讀帳號：「記一筆」不列
    assert [a.inner_text().split("\n")[0] for a in page.locator(".nav-sheet-body.on a.l2").all() if a.is_visible()] == [
        "成績", "記錄"]
    # 只讀帳號用鍵盤：↓ 落到第一個看得見的項（原來去找藏起來的「記一筆」，落不上去，進不了菜單）
    page.mouse.move(600, 600)
    page.wait_for_selector(closed, state="attached")
    active = "document.activeElement?.dataset?.sub ?? document.activeElement?.tagName"
    page.locator('nav button[data-page="journal"]').focus()
    page.keyboard.press("ArrowDown")
    assert page.evaluate(active) == "score"
    page.keyboard.press("Escape")
    page.locator('nav button[data-page="events"]').focus()       # 頭一項「新增事件」藏着：↓ 落到第二項，轉一圈也跳過它
    seen = []
    for _ in range(4):
        page.keyboard.press("ArrowDown")
        seen.append(page.evaluate(active))
    assert seen == ["analogs", "flash", "library", "analogs"]
    page.keyboard.press("Escape")
    page.evaluate("document.body.classList.remove('readonly')")
    page.hover('nav button[data-page="journal"]')
    page.wait_for_selector(opened)
    page.evaluate("window.dispatchEvent(new Event('crudelab:login-required'))")      # 登錄過期
    page.wait_for_selector(closed, state="attached")
    page.set_viewport_size({"width": WIDTH, "height": 240})              # 屏幕很矮：供需平衡的八項裝不下
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(opened)
    sheet = page.locator(".nav-sheet")
    assert "clip" in sheet.get_attribute("class")
    assert sheet.evaluate("el => getComputedStyle(el).overflowY") == "auto"
    assert sheet.evaluate("el => el.scrollHeight > el.clientHeight")
    sheet.evaluate("el => { el.scrollTop = 60; }")                       # 往下滾了一段，再橫着移到另一個長菜單：從頭看
    page.hover('nav button[data-page="refinery"]')
    page.locator(".nav-sheet-body.on .lead b", has_text="煉廠盈利").wait_for()
    assert sheet.evaluate("el => el.scrollTop") == 0
    page.set_viewport_size({"width": WIDTH, "height": 900})              # 改窗口大小會關菜單
    page.mouse.move(600, 600)                                            # 先移開再移回來，才算重新停到標題上
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(opened)
    assert "clip" not in sheet.get_attribute("class")
    with page.context.expect_page() as fresh:                            # 按着 Ctrl 點：開新分頁，這一頁不動
        page.locator('.nav-sheet-body.on a.l2[data-sub="stocks"]').click(modifiers=["Control"])
    fresh.value.close()
    assert page.evaluate("location.hash") == "#chat"
    page.close()
    assert not errors, errors


def test_jump_target_stays_in_view(servers, browser):
    """直接打開 #頁面/子菜單：頁面上面的圖表是後到的，原來它們一到落點就被擠出屏幕。現在頭幾秒裡頁面變高會再對準，
    落點停在標題欄下面一點（不被它蓋住，也不空出一大截）。
    赴華到港從下拉菜單切到另一個分頁時回到頁面頂上；頁面還在載入時點的子菜單不丟。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#balance/stocks")
    page.wait_for_selector('#board .panel[data-section="stocks"]')
    page.wait_for_timeout(1500)                                          # 等後到的圖表都回來
    top, bar = page.evaluate("""[document.querySelector('[data-section=stocks]').getBoundingClientRect().top,
                                 document.querySelector('header').getBoundingClientRect().bottom]""")
    assert bar <= top < bar + 30, (top, bar)
    page.goto(f"{servers['front']}/#arrivals")
    page.wait_for_selector('[data-view="cargo"]')
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    page.hover('nav button[data-page="arrivals"]')
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a.l2[data-sub="cargo"]').click()
    page.wait_for_function("window.scrollY < 5")
    assert "on" in page.locator('[data-view="cargo"]').get_attribute("class")
    # 頁面還在載入時點了同一頁的另一個子菜單：載入完落到後點的那個
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector('nav button[data-page="balance"][aria-haspopup]')
    page.evaluate("""() => { location.hash = '#balance';
                             const page = document.querySelector('.page'); }""")
    page.wait_for_function("document.querySelector('.page')?.dataset.page === 'balance'")
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a.l2[data-sub="demand"]').click()
    page.wait_for_selector('#board .panel[data-section="demand"]')
    page.wait_for_function("location.hash === '#balance/demand'")
    page.wait_for_timeout(1500)                                          # 後到的圖表回來之後還在視野裡
    top = page.evaluate("document.querySelector('[data-section=demand]').getBoundingClientRect().top")
    assert 0 <= top < 300, top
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
    assert body.locator("a.l2 strong").all_inner_texts() == [
        "平衡表", "庫存季節性", "機構預測", "OPEC+ 供應", "非 OPEC 供應", "需求", "庫存", "貿易流"]
    assert body.locator("a.l2", has_text="庫存").last.locator("small").inner_text() == "美國、OECD、中國港口"
    assert body.locator(".nav-l2 .group > b").all_inner_texts() == ["圖表與模型", "指標"]
    assert page.locator('nav button[data-page="balance"]').get_attribute("aria-expanded") == "true"
    page.hover('nav button[data-page="calendar"]')                               # 橫着移：不關，換內容
    page.locator(".nav-sheet-body.on .lead b", has_text="財經日曆").wait_for()
    assert "open" in sheet.get_attribute("class")
    page.hover('nav button[data-page="chat"]')                                   # 沒有子菜單的標題：關掉
    page.wait_for_selector(".nav-sheet:not(.open)", state="attached")
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a.l2[data-sub="stocks"]').click()           # 換頁並落到那一塊
    page.wait_for_selector('#board .panel[data-section="stocks"]')
    page.wait_for_function("location.hash === '#balance/stocks'")
    page.wait_for_function("""() => { const r = document.querySelector('[data-section="stocks"]')
                                .getBoundingClientRect(); return r.top >= 0 && r.top < 300; }""")
    assert page.locator("nav button.on").inner_text() == "供需平衡" and "open" not in sheet.get_attribute("class")
    page.evaluate("document.querySelector('.page').dataset.mark = 'same'")       # 已經在這一頁：只滾過去，不重畫
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a.l2[data-sub="opec"]').click()
    page.wait_for_function("location.hash === '#balance/opec'")
    assert page.evaluate("document.querySelector('.page').dataset.mark") == "same"
    page.hover('nav button[data-page="refinery"]')
    page.wait_for_selector(".nav-sheet.open")
    page.keyboard.press("Escape")                                                # 焦點不在菜單裡 Esc 也關
    page.wait_for_selector(".nav-sheet:not(.open)", state="attached")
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


# 第三級裡要有數據才有落點的（沒有時點了留在它所在的子菜單）：這套測試數據裡沒有的那些，連原因列在這裡。
# 值是那一頁裡哪幾個代號；None = 那一頁的全部第三級
NEEDS_DATA = {
    "arrivals": None,                                   # 到港表、逐筆清單、山東的序列要導入過才有那幾塊
    "backtest": None,                                   # 要有一次跑完的回測才有結果
    "journal": None,                                    # 要有評過分的觀點才有那兩張表
    "reports": None,                                    # 要配置了大模型、報告帶解讀才有
    "events": None,                                     # 要有待確認的草稿才有那一塊
    "outlook": {"sensitivity", "cases", "sync_events", "add_case"},      # 要先建一個推演
}


def test_every_submenu_has_a_landing_spot(servers, browser):
    """config/menu.yaml 裡每個子菜單，在那一頁上都要有落點（data-section 的區塊，或頁面自己的分頁 data-view）：
    不然下拉菜單裡點了只會換頁、落不到那一塊。第三級也一樣：data-anchor 的元素，放指標的子菜單裡是那一行指標。
    沒有數據就不存在的那幾頁的第三級（NEEDS_DATA）這裡查不到：頁面腳本裡有沒有那個落點由 tests/test_menu.py 對着源碼查，
    到港的幾張分類圖另外在導入了到港表的測試裡查。"""
    import json
    from urllib.request import urlopen
    with urlopen(f"{servers['front']}/api/menu") as response:
        menu = json.load(response)
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    missing, checked = [], 0
    for item in menu:
        if not item["sections"]:
            continue
        page.goto(f"{servers['front']}/#{item['key']}")
        page.wait_for_function("(id) => document.querySelector('.page')?.dataset.page === id && "
                               "!document.querySelector('.page > p.muted:only-child')", arg=item["key"])
        page.wait_for_selector(".page [data-section], .page [data-view]")
        late = [c["key"] for s in item["sections"] for c in s["children"] if c["kind"] == "block"
                and not (item["key"] in NEEDS_DATA and c["key"] in (NEEDS_DATA[item["key"]] or {c["key"]}))]
        for key in late:                             # 後到的那幾塊（平衡表、模型、公允價值）：等它畫出來，不靠固定等
            try:
                page.locator(f'.page [data-anchor="{key}"]').first.wait_for(state="attached", timeout=8000)
            except Exception:                                            # 沒等到的在下面報出來
                pass
        for section in item["sections"]:
            key = section["key"]
            if not page.locator(f'.page [data-section="{key}"], .page [data-view="{key}"]').count():
                missing.append(f"{item['title']} › {section['title']}（{key}）")
            for child in section["children"]:
                if child["kind"] == "more":
                    found = page.locator(f'.page [data-section="{key}"] > details').count()
                elif child["kind"] == "indicator":
                    found = page.locator(f'.page [data-section="{key}"] tr[data-ind="{child["key"]}"]').count()
                elif item["key"] in NEEDS_DATA and child["key"] in (NEEDS_DATA[item["key"]] or {child["key"]}):
                    continue
                else:
                    found = page.locator(f'.page [data-anchor="{child["key"]}"]').count()
                checked += 1
                if found != 1:
                    missing.append(f"{item['title']} › {section['title']} › {child['title']}"
                                   f"（{child['key']}，找到 {found} 個）")
    page.close()
    assert not missing, missing
    assert checked > 100                                                 # 真的查到了第三級（指標就有一百多個）


def test_nav_third_level_shows_what_is_inside_a_section_and_lands_on_it(servers, browser):
    """下拉菜單分三欄：頁面名、子菜單、鼠標正停着的那個子菜單裡面的東西（圖表、切換項，或它常顯的指標）。
    斜着往右邊那一欄移，路上碰到別的子菜單不換；點第三級落到那一塊（切換項先切過去，指標選中那一行），那一塊的邊閃一下。
    鍵盤 → 進右邊、← 回來。舊的兩段網址（原來是子菜單、現在歸到第三級的）照樣落得到。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#calendar")
    page.wait_for_selector('nav button[data-page="balance"][aria-haspopup]')
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    body = page.locator(".nav-sheet-body.on")
    pane = body.locator(".kids.on")
    assert pane.get_attribute("data-for") == "tables"                    # 一打開：右邊是第一個有下一級的子菜單
    assert pane.locator("a.l3 strong").all_inner_texts() == [
        "中國原油平衡", "全球平衡", "美國原油平衡", "各期平衡圖", "情境調整"]
    assert body.locator('a.l2[data-sub="tables"]').get_attribute("aria-expanded") == "true"
    body.locator('a.l2[data-sub="stocks"]').hover()          # 停到放指標的子菜單上：右邊是它常顯的指標和「其餘 N 個」
    page.wait_for_function("document.querySelector('.nav-sheet-body.on .kids.on')?.dataset.for === 'stocks'")
    names = pane.locator("a.l3 strong").all_inner_texts()
    assert len(names) == 6 and names[-1].startswith("其餘 ") and pane.locator("a.l3.more").count() == 1
    assert pane.locator("a.l3").first.get_attribute("href") == "#balance/stocks/STK_US_CRUDE_VS_5Y"
    # 從「平衡表」斜着移到右邊最下面一項，路上要經過「庫存季節性」「機構預測」：右邊不能換
    body.locator('a.l2[data-sub="tables"]').hover()
    page.wait_for_function("document.querySelector('.nav-sheet-body.on .kids.on')?.dataset.for === 'tables'")
    start = body.locator('a.l2[data-sub="tables"]').bounding_box()
    end = pane.locator('a.l3[data-child="adjustments"]').bounding_box()
    page.mouse.move(start["x"] + start["width"] - 40, start["y"] + start["height"] - 6)
    page.mouse.move(end["x"] + 30, end["y"] + end["height"] / 2, steps=12)
    assert pane.get_attribute("data-for") == "tables"
    height = page.locator(".nav-sheet").evaluate("el => el.getBoundingClientRect().height")
    body.locator('a.l2[data-sub="seasonal"]').hover()            # 直着往下移到另一個子菜單：馬上換；面板不忽高忽低
    page.wait_for_function("document.querySelector('.nav-sheet-body.on .kids.on')?.dataset.for === 'seasonal'")
    assert page.locator(".nav-sheet").evaluate("el => el.getBoundingClientRect().height") == height
    pane.locator('a.l3[data-child="stock_relation"]').click()            # 點第三級：換頁，落到那一塊，邊閃一下
    page.wait_for_function("location.hash === '#balance/seasonal/stock_relation'")
    page.wait_for_selector('[data-anchor="stock_relation"].landed')
    page.wait_for_function("""() => { const r = document.querySelector('[data-anchor="stock_relation"]')
                                .getBoundingClientRect(); return r.top >= 0 && r.top < 320; }""")
    assert "open" not in page.locator(".nav-sheet").get_attribute("class")
    # 放指標的子菜單下面的一個指標：落到那一行、選中它，右邊出它的走勢；同一頁不重畫
    page.evaluate("document.querySelector('.page').dataset.mark = 'same'")
    page.hover('nav button[data-page="balance"]')
    page.wait_for_selector(".nav-sheet.open")
    body.locator('a.l2[data-sub="stocks"]').hover()
    page.wait_for_function("document.querySelector('.nav-sheet-body.on .kids.on')?.dataset.for === 'stocks'")
    pane.locator('a.l3[data-child="STK_US_CUSHING_VS_5Y"]').click()
    page.wait_for_selector('[data-section="stocks"] tr[data-ind="STK_US_CUSHING_VS_5Y"].sel')
    page.wait_for_selector(".detail h2")
    assert "STK_US_CUSHING_VS_5Y" in page.locator(".detail h2").inner_text()
    assert page.evaluate("location.hash") == "#balance/stocks/STK_US_CUSHING_VS_5Y"
    assert page.evaluate("document.querySelector('.page').dataset.mark") == "same"
    page.hover('nav button[data-page="balance"]')                # 「其餘 N 個」：落到那個子菜單，收起的那一摺打開
    page.wait_for_selector(".nav-sheet.open")
    assert pane.get_attribute("data-for") == "stocks"                    # 再打開：右邊還是剛才看的那個子菜單
    pane.locator("a.l3.more").click()
    page.wait_for_function("document.querySelector('[data-section=\"stocks\"] > details')?.open === true")
    # 落點讓出標題欄：「其餘 N 個」那一行看得到（原來貼着窗口頂，被蓋住了）
    page.wait_for_function("""() => {
        const top = document.querySelector('[data-section="stocks"] > details').getBoundingClientRect().top;
        const bar = document.querySelector('header').getBoundingClientRect().bottom;
        return top >= bar && top < bar + 40; }""")
    # 看板最上面那個子菜單裡的指標，從網址直接打開：它上面的平衡表是後到的，到了之後選中的那一行還在屏幕裡
    # （原來被擠到屏幕下面去了）
    page.goto(f"{servers['front']}/#calendar")
    page.goto(f"{servers['front']}/#balance/outlook/GLB_SUPPLY")
    page.wait_for_selector('[data-section="outlook"] tr[data-ind="GLB_SUPPLY"].sel')
    page.wait_for_selector('[data-anchor="balance_bars"]')
    page.wait_for_function("""() => {
        const r = document.querySelector('tr[data-ind="GLB_SUPPLY"]').getBoundingClientRect();
        const bar = document.querySelector('header').getBoundingClientRect().bottom;
        return r.top >= bar && r.bottom <= innerHeight; }""")
    # 切換項：某張平衡表。直接打開三段的網址，頁面畫完之後切到那一張
    page.goto(f"{servers['front']}/#calendar")
    page.goto(f"{servers['front']}/#balance/tables/table_us_crude")
    page.wait_for_selector('#tabs button[data-table="US_CRUDE"].on')
    page.wait_for_function("location.hash === '#balance/tables/table_us_crude'")
    # 鍵盤：↓ 進子菜單那一欄，→ 進右邊，↑↓ 只在右邊那一欄裡轉，← 回到它所屬的子菜單，Esc 關
    active = "[document.activeElement?.dataset?.sub, document.activeElement?.dataset?.child ?? null]"
    page.locator('nav button[data-page="spreads"]').focus()
    page.keyboard.press("ArrowDown")
    page.wait_for_selector(".nav-sheet.open")
    assert page.evaluate(active) == ["curves", None]
    page.keyboard.press("ArrowRight")
    assert page.evaluate(active) == ["curves", "curve_brent"]
    page.keyboard.press("ArrowUp")
    assert page.evaluate(active) == ["curves", "curve_ho"]
    page.keyboard.press("ArrowLeft")
    assert page.evaluate(active) == ["curves", None]
    page.keyboard.press("ArrowDown")                                     # 沒有下一級的子菜單：右邊留着原來的，→ 不動
    assert page.evaluate(active) == ["landed_basis", None]
    page.keyboard.press("ArrowRight")
    assert page.evaluate(active) == ["landed_basis", None]
    assert page.locator(".nav-sheet-body.on .kids.on").get_attribute("data-for") == "curves"
    page.keyboard.press("ArrowDown")                                     # 焦點移到另一個有下一級的子菜單：右邊跟着換
    assert page.evaluate(active) == ["benchmarks", None]
    assert page.locator(".nav-sheet-body.on .kids.on").get_attribute("data-for") == "benchmarks"
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")                                         # 回車：過去
    page.wait_for_function("location.hash === '#spreads/benchmarks/SPR_BRENT_WTI'")
    page.wait_for_selector('tr[data-ind="SPR_BRENT_WTI"].sel')
    # 只讀帳號：第三級裡改東西的那一項（推演的「加入分支」）不列
    page.hover('nav button[data-page="outlook"]')
    page.wait_for_selector(".nav-sheet.open")
    page.locator('.nav-sheet-body.on a.l2[data-sub="projection"]').hover()
    page.wait_for_function("document.querySelector('.nav-sheet-body.on .kids.on')?.dataset.for === 'projection'")
    shown = lambda: [a.inner_text().split("\n")[0] for a in page.locator(".nav-sheet-body.on .kids.on a.l3").all()  # noqa: E731
                     if a.is_visible()]
    assert "加入分支" in shown()
    page.evaluate("document.body.classList.add('readonly')")
    assert "加入分支" not in shown() and "情境分支" in shown()
    page.evaluate("document.body.classList.remove('readonly')")
    page.keyboard.press("Escape")
    # 沒有第三級的頁面（財經日曆）：照舊兩欄，沒有右邊那一欄
    page.hover('nav button[data-page="calendar"]')
    page.locator(".nav-sheet-body.on .lead b", has_text="財經日曆").wait_for()
    assert page.locator(".nav-sheet-body.on .nav-l3").count() == 0
    page.keyboard.press("Escape")
    # 赴華到港的「中國庫存和伊朗」原來是子菜單，現在歸在「到港總量與結構」下面：舊網址照樣落到那一塊
    page.goto(f"{servers['front']}/#calendar")
    page.goto(f"{servers['front']}/#arrivals/stocks")
    page.wait_for_selector('[data-anchor="stocks"].landed')
    assert page.locator('[data-anchor="stocks"]').is_visible()
    page.close()
    assert not errors, errors


def test_nav_titles_switch_when_the_pointer_stops_on_them_not_when_it_passes(servers, browser):
    """子菜單那一欄在面板左邊，從靠右的標題（報告）往自己菜單的第一行去，是一條很平的斜線，一路擦過回測、觀點覆盤、推演的標題。
    菜單開着時鼠標橫着進了另一個標題不馬上換：停下來才換，擦過去的不換（原來會換，點下去到了別的頁面）。
    從一個標題的中間直着往下進菜單、從菜單裡往上移到一個標題，都是馬上換。
    頁面的定時器用假時鐘停住：擦過的時候「停了多久」不看機器快慢，只在測試讓時間走的時候才走。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.clock.install()
    page.goto(f"{servers['front']}/#calendar")
    page.wait_for_selector('nav button[data-page="reports"][aria-haspopup]')
    showing = "document.querySelector('.nav-sheet.open .nav-sheet-body.on .lead b')?.textContent ?? null"

    def lead():
        return page.evaluate(showing)

    def centre(key):
        b = page.locator(f'nav button[data-page="{key}"]').bounding_box()
        return round(b["x"] + b["width"] / 2), round(b["y"] + b["height"] / 2)

    def glide(start, end, step=9):
        """一步一步移過去，每一步都是整數像素（真鼠標給瀏覽器的就是整數；很平的斜線上相鄰兩步的 y 多半一樣）。"""
        count = max(1, round(max(abs(end[0] - start[0]), abs(end[1] - start[1])) / step))
        for i in range(1, count + 1):
            page.mouse.move(round(start[0] + (end[0] - start[0]) * i / count),
                            round(start[1] + (end[1] - start[1]) * i / count))

    for height in (25, 38):                                  # 從標題中間出發、從標題下半截出發（後一條線更平）
        page.clock.resume()
        page.mouse.move(700, 800)
        page.wait_for_selector(".nav-sheet:not(.open)", state="attached")
        x, _ = centre("reports")
        page.mouse.move(x, height - 3)
        page.mouse.move(x, height)
        page.locator(".nav-sheet.open .nav-sheet-body.on .lead b", has_text="報告").wait_for()
        first = page.locator(".nav-sheet-body.on a.l2").first
        box = first.bounding_box()
        crossed = page.locator('nav button[data-page="outlook"]').bounding_box()
        assert box["x"] + 40 < crossed["x"]                              # 這條路確實要橫穿好幾個標題
        page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 1)      # 單位是秒
        glide((x, height), (round(box["x"] + 40), round(box["y"] + box["height"] / 2)))
        assert lead() == "報告"
        page.clock.run_for(600)                                          # 再等多久也不會換：鼠標已經在自己的菜單裡了
        assert lead() == "報告" and first.evaluate("el => el.matches(':hover')")
    # 從菜單裡斜着回到自己的標題，路上從下面擦進別的標題：也不換。再橫着移到旁邊的標題上停住：停夠了才換
    here = centre("reports")
    glide((round(box["x"] + 40), round(box["y"] + box["height"] / 2)), here)
    assert lead() == "報告"
    there = centre("backtest")
    glide(here, there)
    assert lead() == "報告"
    page.clock.run_for(60)
    assert lead() == "報告"                                              # 還沒停夠
    page.clock.run_for(200)
    assert lead() == "回測"
    # 橫着移到另一個標題的中間，沒停，接着直着往下進菜單：就是選了它
    other = centre("journal")
    glide(there, other)
    assert lead() == "回測"
    glide(other, (other[0], other[1] + 90))
    assert lead() == "觀點覆盤"
    # 從菜單裡直着往上移到一個標題：馬上換
    target = centre("outlook")
    glide((other[0], other[1] + 90), (target[0], other[1] + 90), step=30)
    assert lead() == "觀點覆盤"
    glide((target[0], other[1] + 90), target)
    assert lead() == "推演"
    page.clock.resume()
    page.keyboard.press("Escape")
    page.close()
    assert not errors, errors


def test_nav_on_a_touch_screen_expands_first(servers, browser):
    """觸屏沒有「停在上面」：點標題第一下只開菜單；有下一級的子菜單點第一下只把右邊換成它的內容，再點一下才過去
    （原來這一下點完焦點落到它上面、被當成已經展開，直接跳走了，其他子菜單的第三級在觸屏上點不到）。"""
    context = browser.new_context(viewport={"width": WIDTH, "height": 900}, has_touch=True)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['front']}/#calendar")
    page.wait_for_selector('nav button[data-page="balance"][aria-haspopup]')
    page.locator('nav button[data-page="balance"]').tap()
    page.wait_for_selector(".nav-sheet.open")
    assert page.evaluate("location.hash") == "#calendar"
    body = page.locator(".nav-sheet-body.on")
    assert body.locator(".kids.on").get_attribute("data-for") == "tables"
    body.locator('a.l2[data-sub="stocks"]').tap()
    page.wait_for_function("document.querySelector('.nav-sheet-body.on .kids.on')?.dataset.for === 'stocks'")
    assert page.evaluate("location.hash") == "#calendar"
    assert "open" in page.locator(".nav-sheet").get_attribute("class")
    body.locator('a.l2[data-sub="stocks"]').tap()
    page.wait_for_function("location.hash === '#balance/stocks'")
    context.close()
    assert not errors, errors


def test_clicking_a_terminal_again_returns_to_everything(servers, browser, tmp_path):
    """卸貨碼頭那張表：點一個碼頭只看它，原地再點一次回到看全部。碼頭多的時候圖例從一行變成幾行，表被往下擠，
    原來第二下點到的是別的行（第一個碼頭的話點到省那一行，把省收了起來）：點的那一行要留在鼠標底下。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import STATUS_NAME, table
    names = [f"Made Up Oil Terminal Number {i:02d}" for i in range(16)]  # 平台不認識的碼頭：都歸在「未分省」
    path = tmp_path / STATUS_NAME.replace("trade status", "destination installation")
    path.write_bytes(table(names, {d: [400.0 - 10 * i for i in range(16)] for d in range(-30, 10)}))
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
        panel = page.locator("[data-split]", has=page.locator("tr.grp")).first
        chart, legend = panel.locator("[data-chart]"), panel.locator("[data-chart] .legend")
        chart.locator("canvas").first.wait_for()
        group, everything = panel.locator("tr.grp"), drawn(chart)
        group.click()
        row = panel.locator("tr.child").first
        row.scroll_into_view_if_needed()
        low, spot = legend.bounding_box()["height"], row.bounding_box()
        x, y = spot["x"] + 80, spot["y"] + spot["height"] / 2
        page.mouse.click(x, y)
        assert drawn(chart) == {names[0]} and "on" in row.get_attribute("class")
        assert legend.bounding_box()["height"] > low                     # 圖例真的變高了（不然這條測試查不到東西）
        assert abs(row.bounding_box()["y"] - spot["y"]) < 1              # 點的那一行沒有被擠走
        page.mouse.click(x, y)                                           # 原地再點
        assert drawn(chart) == everything and "on" not in (row.get_attribute("class") or "")
        assert group.locator(".twist").get_attribute("aria-expanded") == "true"
        assert abs(row.bounding_box()["y"] - spot["y"]) < 1
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors


def sse_body(result: dict, *events: dict) -> str:
    """問答的推送接口返回的內容：幾條進度，最後一條是結果。"""
    return "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n"
                   for e in [*events, {"type": "done", "result": result}])


CHAT_ON = {"configured": True, "provider": "deepseek", "provider_name": "DeepSeek", "model": "deepseek-flash",
           "message": "", "supports_effort": False, "effort": None, "efforts": [], "supports_web": False, "web": False}


def reply(answer: str, **more) -> dict:
    return {"answer": answer, "steps": [], "unknown_numbers": [], "guard_passed": True, "provider": "deepseek",
            "model": "deepseek-flash", "protocol": "native", "effort": None, "web": False, "sources": [], **more}


def test_chat_page_renders_answers_safely_and_keeps_conversations(servers, browser):
    """問答頁：回答裡的 Markdown 排成版（表格、粗體、列表）；夾在裡面的腳本、圖片、事件屬性、不是 http(s) 的鏈接
    都濾掉（模型的回答不是可信的內容）；查了什麼列在「依據」裡；數字核對沒過、次數用完都標出來。
    對話存在瀏覽器裡：刷新還在，能開新對話、切回去、刪掉。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors, dialogs = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
    step = {"tool": "get_values", "args": {"code": "BRENT_M1", "last": 2}, "result": {"values": [["2026-12-22", 81.5]]}}
    hostile = ("**結論**：Brent 81.5 美元/桶。\n\n| 指標 | 值 |\n|---|---:|\n| BRENT_M1 | 81.5 |\n\n"
               "- 第一點\n- 第二點\n\n參考 [好鏈接](https://example.com/a) 和 [壞的](javascript:window.hacked=5)。\n\n"
               "<script>window.hacked = 1</script><img src=x onerror=\"window.hacked = 2\">"
               "<a href=\"javascript:window.hacked=3\">壞鏈接</a> <b onclick=\"window.hacked = 4\">粗</b>")
    answers = [reply(hostile, steps=[step, step]),
               reply("第二個對話的回答，12345。", guard_passed=False, unknown_numbers=["12345"], out_of_steps=True)]
    sent = []

    def answer(route):
        sent.append(route.request.post_data_json)
        result = answers[len(sent) - 1]
        route.fulfill(content_type="text/event-stream", body=sse_body(
            result, {"type": "round", "n": 1}, *({"type": "step", "step": s} for s in result["steps"]),
            {"type": "round", "n": 2}, {"type": "text", "text": "正在寫…"}))
    page.route("**/api/llm", lambda route: route.fulfill(json=CHAT_ON))
    page.route("**/api/chat/stream", answer)
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector("#q")
    assert page.locator("#empty").is_visible() and page.locator("#chips button").count() == 5
    page.locator("#chips button").first.click()                          # 點示例：填進輸入框，不直接發
    assert page.input_value("#q").startswith("現在 Brent") and not sent
    page.fill("#q", "Brent 多少？")
    page.keyboard.press("Enter")
    md = page.locator(".msg-a .md")
    md.locator("table").wait_for()
    assert md.locator("strong").first.inner_text() == "結論" and md.locator("li").count() == 2
    assert md.locator("td[align=right]").inner_text() == "81.5"
    assert page.evaluate("getComputedStyle(document.querySelector('.msg-a td[align=right]')).textAlign") == "right"
    # 不該有的東西都濾掉了，也沒有執行
    assert page.evaluate("window.hacked") is None
    assert not md.locator("script, img, [onclick], [onerror]").count()
    good = md.locator("a", has_text="好鏈接")
    assert good.get_attribute("href") == "https://example.com/a" and good.get_attribute("target") == "_blank"
    assert "noopener" in good.get_attribute("rel")
    assert not md.locator("a[href^='javascript']").count()
    # 依據：連着查同一個工具的合在一起寫；展開能看到每一步
    summary = page.locator(".msg-a details.steps summary")
    assert "查了 2 次數據（get_values ×2）" in summary.inner_text()
    summary.click()
    assert "BRENT_M1" in page.locator(".msg-a details.steps .step").first.inner_text()
    assert page.locator(".msg-u").inner_text() == "Brent 多少？" and not page.locator("#empty").is_visible()
    assert page.locator(".conv .open").all_inner_texts() == ["Brent 多少？"]
    # 新對話：原來的留在列表裡；第二題的回答帶兩個提醒
    page.click("#new")
    assert page.locator("#empty").is_visible() and not page.locator(".msg-a").count()
    page.fill("#q", "另一個問題")
    page.click("#send")
    page.locator(".msg-a .msg.bad", has_text="12345").wait_for()
    assert "查詢次數用完了" in page.locator(".msg-a .msg.warn").inner_text()
    assert sent[1]["history"] == [] and sent[1]["question"] == "另一個問題"           # 新對話不帶上一個對話的內容
    assert page.locator(".conv .open").all_inner_texts() == ["另一個問題", "Brent 多少？"]
    page.reload()                                                        # 存在瀏覽器裡：刷新還在，還停在剛才那個對話
    page.wait_for_selector(".msg-a")
    assert page.locator(".conv.on .open").inner_text() == "另一個問題"
    page.locator(".conv .open", has_text="Brent 多少？").click()         # 切回第一個對話
    page.locator(".msg-a .md table").wait_for()
    page.fill("#q", "接着問")
    answers.append(reply("好。"))
    page.keyboard.press("Enter")
    page.locator(".msg-a .md", has_text="好。").wait_for()
    assert [t["role"] for t in sent[2]["history"]] == ["user", "assistant"]             # 同一個對話裡帶着前面的問答
    page.locator(".conv", has_text="另一個問題").hover()
    page.locator(".conv", has_text="另一個問題").locator(".del").click()
    assert dialogs == ["刪除這個對話？"] and page.locator(".conv .open").all_inner_texts() == ["Brent 多少？"]
    page.close()
    assert not errors, errors


def test_chat_page_shows_progress_and_can_be_stopped(servers, browser):
    """等回答的時候：顯示在查什麼；按「停止」或出錯，問題退回輸入框，不留半截的對話。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    held = []
    page.route("**/api/llm", lambda route: route.fulfill(json=CHAT_ON))
    page.route("**/api/chat/stream", lambda route: held.append(route))   # 不回應：一直在等
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector("#q")
    page.fill("#q", "等很久的問題")
    page.keyboard.press("Enter")
    page.locator(".msg-a.live .progress", has_text="思考中").wait_for()
    assert page.locator("#stop").is_visible() and not page.locator("#send").is_visible()
    page.locator('nav button[data-page="overview"]').click()             # 等的時候切走再回來：還在等
    page.wait_for_function("document.querySelector('.page')?.dataset.page === 'overview'")
    page.locator('nav button[data-page="chat"]').click()
    page.locator(".msg-a.live").wait_for()
    page.click("#stop")
    page.wait_for_selector("#send:not([hidden])")
    assert page.input_value("#q") == "等很久的問題" and not page.locator(".msg-u, .msg-a").count()
    assert not page.locator("#msg .msg").count() and not page.locator(".conv").count()    # 自己停的不算出錯
    # 出錯：訊息顯示出來，問題退回輸入框
    page.unroute("**/api/chat/stream")
    page.route("**/api/chat/stream", lambda route: route.fulfill(
        content_type="text/event-stream",
        body='data: {"type": "round", "n": 1}\n\ndata: {"type": "error", "message": "對方回報錯誤 529"}\n\n'))
    page.fill("#q", "會出錯的問題")
    page.click("#send")
    page.locator("#msg .msg.bad", has_text="529").wait_for()
    assert page.input_value("#q") == "會出錯的問題" and not page.locator(".msg-a").count()
    page.close()
    assert not errors, errors


def test_claude_effort_on_the_admin_and_chat_pages(servers, browser):
    """思考強度（只有 Claude 有）：後台選 Claude 時出現強度的選單、收起思考模式的開關；問答頁的輸入框旁邊可以逐題另選，
    選的那一檔隨問題發出去、記在瀏覽器裡，回答的「依據」那一行標出用的是哪一檔。別家不出現這個選單。"""
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{servers['admin']}/#llm")
    page.wait_for_selector("#c-provider")
    page.select_option("#c-provider", "anthropic")
    assert page.locator("#c-effort-wrap").is_visible() and not page.locator("#c-think-wrap").is_visible()
    assert page.locator("#c-effort option").all_text_contents() == ["預設", "低", "中", "高", "很高", "最高"]
    assert page.locator("#c-web-wrap").is_visible() and not page.locator("#c-web").is_checked()    # 聯網搜索：預設關
    page.select_option("#c-provider", "deepseek")
    assert not page.locator("#c-effort-wrap").is_visible() and page.locator("#c-think-wrap").is_visible()
    assert not page.locator("#c-web-wrap").is_visible()

    efforts = [{"code": c, "name": n} for c, n in (("low", "低"), ("medium", "中"), ("high", "高"), ("xhigh", "很高"),
                                                   ("max", "最高"))]
    state = {"configured": True, "provider": "anthropic", "provider_name": "Claude", "model": "claude-opus-5-6",
             "message": "", "supports_effort": True, "effort": "high", "efforts": efforts, "supports_web": True,
             "web": True}
    sent = []

    def answer(route):
        sent.append(route.request.post_data_json)
        route.fulfill(content_type="text/event-stream", body=sse_body(
            {"answer": "好", "steps": [], "unknown_numbers": [], "guard_passed": True,
             "provider": "anthropic", "model": "claude-opus-5-6", "protocol": "native",
             "effort": sent[-1]["effort"] or "high", "web": True, "sources": [
                 {"url": "https://news.example.com/opec", "title": "OPEC+ 維持產量政策"},
                 {"url": "javascript:alert(1)", "title": "壞鏈接"}]}))
    page.route("**/api/llm", lambda route: route.fulfill(json=state))
    page.route("**/api/chat/stream", answer)
    page.goto(f"{servers['front']}/#chat")
    page.wait_for_selector("#effort")
    # 由低到高排；後台設的那一檔（高）預先選中，它的值是空：照後台的來
    assert page.locator("#effort option").all_text_contents() == [
        "思考：低", "思考：中", "思考：高", "思考：很高", "思考：最高"]
    assert page.locator("#effort").input_value() == ""
    assert page.locator("#effort option:checked").inner_text() == "思考：高"
    page.fill("#q", "第一題")
    page.keyboard.press("Enter")
    page.locator(".msg-a .acts .meta", has_text="思考：高").wait_for()
    # 開着聯網搜索：頁面上標出來；回答引用的網頁列在下面，新分頁打開；不是 http(s) 的鏈接不列
    assert page.locator(".tag", has_text="聯網搜索開").count() == 1
    assert "聯網" in page.locator(".msg-a .acts .meta").first.inner_text()
    links = page.locator(".msg-a .sources a")
    assert links.all_inner_texts() == ["OPEC+ 維持產量政策"]
    assert links.first.get_attribute("href") == "https://news.example.com/opec"
    assert links.first.get_attribute("target") == "_blank" and "noopener" in links.first.get_attribute("rel")
    page.select_option("#effort", "max")
    page.fill("#q", "第二題")
    page.keyboard.press("Enter")
    page.locator(".msg-a .acts .meta", has_text="思考：最高").wait_for()
    assert [(b["question"], b["effort"]) for b in sent] == [("第一題", None), ("第二題", "max")]
    page.reload()                                                        # 選的那一檔記在瀏覽器裡
    page.wait_for_selector("#effort")
    assert page.locator("#effort").input_value() == "max"
    page.evaluate("sessionStorage.clear(); localStorage.clear()")
    state.update(provider="deepseek", provider_name="DeepSeek", model="deepseek-flash", supports_effort=False,
                 effort=None, supports_web=False, web=False)
    page.reload()
    page.wait_for_selector("#q")
    assert not page.locator("#effort").count()                           # 別家沒有這個選單
    assert not page.locator(".tag", has_text="聯網搜索開").count()
    page.close()
    assert not errors, errors


def test_arrivals_can_be_seen_in_tonnes_when_the_kt_tables_are_there(servers, browser, tmp_path):
    """赴華到港右上角的「桶 / 萬噸」：導入過千噸版的表才出現。切到萬噸，總覽、表、圖上的叫法和數都是千噸版的；
    選了什麼記在瀏覽器裡；下面的庫存一直是桶。千噸版撤銷之後切換消失，頁面回到桶，不報錯。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import DAILY, QUALITIES, QUALITY, QUALITY_KT_NAME, QUALITY_NAME, table, tonnes
    files = {QUALITY_NAME: QUALITY, QUALITY_KT_NAME: table(QUALITIES, tonnes(DAILY))}
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def revert(names) -> None:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] in names and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
    try:
        for name, content in files.items():
            path = tmp_path / name
            path.write_bytes(content)
            page.goto(f"{servers['admin']}/#import")
            page.wait_for_selector("#file")
            page.set_input_files("#file", str(path))
            page.click("#go")
            if name == QUALITY_KT_NAME:                                  # 預覽裡說明認成了千噸版，並和千桶版對了一下
                page.locator("text=千噸版").first.wait_for()
                assert "折合 7.20 桶/噸" in page.inner_text("main")
            page.click("#commit")
            page.wait_for_selector(".msg.ok")
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        panel = page.locator("[data-split]").first
        legend = panel.locator("[data-chart] .legend")
        panel.locator("[data-chart] .legend", has_text="萬桶 / 周").wait_for()         # 圖是後到的（庫要另外載入）
        assert page.locator("[data-unit]").all_inner_texts() == ["桶", "萬噸"]
        assert page.locator("[data-unit].on").inner_text() == "桶" and "萬桶 / 周" in legend.inner_text()
        # 單位切換是一個膠囊裡兩格：兩格挨着、等寬、共用一個圓角邊框；上面蓋一層藍底白字的滑塊，只露出選中的那一格
        look = page.locator(".unit-tabs").evaluate("""(el) => {
          const [a, b] = el.querySelectorAll("button"), thumb = el.querySelector(".seg-thumb");
          const css = (x) => getComputedStyle(x);
          return { gap: Math.round(b.getBoundingClientRect().left - a.getBoundingClientRect().right),
                   same: Math.abs(a.getBoundingClientRect().width - b.getBoundingClientRect().width) < 0.5,
                   radius: parseFloat(css(el).borderTopLeftRadius), edge: parseFloat(css(el).borderTopWidth),
                   inner: parseFloat(css(a).borderTopWidth),
                   inside: a.getBoundingClientRect().top > el.getBoundingClientRect().top,
                   buttons: [css(a).backgroundColor, css(b).backgroundColor], fill: css(thumb).backgroundColor,
                   clip: css(thumb).clipPath, slide: parseFloat(css(thumb).transitionDuration),
                   mouse: css(thumb).pointerEvents, words: [...thumb.children].map((x) => x.textContent),
                   index: el.style.getPropertyValue("--seg-i") }; }""")
        assert look["gap"] == 0 and look["same"] and look["radius"] >= 19 and look["edge"] == 1 and look["inner"] == 0
        clear = "rgba(0, 0, 0, 0)"
        assert look["inside"] and look["buttons"] == [clear, clear] and look["fill"] != clear
        assert look["clip"] == "inset(0px 50% 0px 0% round 99px)" and look["index"] == "0"       # 露出左邊那一格
        assert look["slide"] > 0.1 and look["mouse"] == "none"                   # 會滑；點擊落在下面的按鈕上
        assert look["words"] == ["桶", "萬噸"]
        assert "日均 10,000 千桶/日" in panel.inner_text()
        # 換單位時數據沒取到（服務正在重啟）：頁面還是桶，開關要退回桶、不記住沒換成的單位，再點一次能重試（第九輪審計）
        asked = []
        broken = "**/api/arrivals?unit=kt*"
        page.route(broken, lambda route: (asked.append(1), route.fulfill(status=500, body="{}")))
        page.click('[data-unit="kt"]')
        page.locator("#arr-head .msg.bad").wait_for()
        assert page.locator("[data-unit].on").inner_text() == "桶" and "萬桶 / 周" in legend.inner_text()
        assert page.locator(".unit-tabs").evaluate("(el) => el.style.getPropertyValue('--seg-i')") == "0"
        assert page.evaluate("localStorage.getItem('arrivals-unit')") != "kt"
        page.click('[data-unit="kt"]')                                           # 再點一次：確實又去取了一次
        page.wait_for_function("() => document.querySelector('[data-unit].on')?.textContent === '桶'")
        for _ in range(40):
            if len(asked) == 2:
                break
            page.wait_for_timeout(50)
        assert len(asked) == 2
        page.unroute(broken)
        # 點了萬噸、數還沒回來就點回桶：萬噸那一次後來才失敗，不能把已經畫好的桶的頁面換成報錯（第十輪審計 M13）
        held = []
        page.route(broken, lambda route: held.append(route))
        page.click('[data-unit="kt"]')
        for _ in range(60):
            if held:
                break
            page.wait_for_timeout(50)
        page.evaluate("document.querySelector('#arr-head').dataset.old = '1'")
        page.click('[data-unit="kb"]')
        page.locator("#arr-head:not([data-old])").wait_for()                     # 桶的那一次畫完了（整塊是新的）
        page.locator("[data-split] [data-chart] .legend", has_text="萬桶 / 周").first.wait_for()
        held[0].fulfill(status=500, body="{}")
        page.wait_for_timeout(400)
        assert page.locator("#arr-head .msg.bad").count() == 0 and "到了多少" in page.locator("#arr-head").inner_text()
        assert page.locator("[data-unit].on").inner_text() == "桶"
        page.unroute(broken)
        page.click('[data-unit="kt"]')
        page.locator("[data-unit='kt'].on").wait_for()
        # 一點下去滑塊就動（不等數據回來）：序號馬上換成 1，窗口滑到右邊那一格
        assert page.locator(".unit-tabs").evaluate("(el) => el.style.getPropertyValue('--seg-i')") == "1"
        panel = page.locator("[data-split]").first
        panel.locator("[data-chart] .legend", has_text="萬噸 / 周").wait_for()
        clip = "(el) => getComputedStyle(el).clipPath"
        assert page.locator(".unit-tabs .seg-thumb").evaluate(clip) == "inset(0px 0% 0px 50% round 99px)"
        assert page.locator("[data-unit].on").get_attribute("aria-pressed") == "true"
        page.emulate_media(reduced_motion="reduce")                    # 系統關了動態效果：不滑，直接換
        duration = "(el) => getComputedStyle(el).transitionDuration"
        assert page.locator(".unit-tabs .seg-thumb").evaluate(duration) == "0s"
        page.emulate_media(reduced_motion="no-preference")
        assert "日均 1,389 千噸/日" in panel.inner_text() and "歷史 30 天（萬噸）" in panel.inner_text()
        flows = page.locator("#arr-head").inner_text() + panel.inner_text()
        assert "千噸/日" in flows and "萬桶" not in flows and "千桶" not in flows          # 到港的部分沒有剩下的「桶」
        assert "萬噸" not in page.locator("#arr-stocks").inner_text()                     # 庫存那一塊不跟着換
        page.reload()                                                    # 記在瀏覽器裡
        page.click('[data-view="flows"]')
        page.locator("[data-unit='kt'].on").wait_for()
        page.click('[data-view="sd"]')                                   # 山東供需自己挑單位，不跟這個切換：那一頁不出
        assert not page.locator("[data-unit]").first.is_visible()
        revert([QUALITY_KT_NAME])                                        # 千噸版撤銷了：切換消失，回到桶
        page.reload()
        page.click('[data-view="flows"]')
        page.locator("[data-split] [data-chart] .legend", has_text="萬桶 / 周").wait_for()
        assert not page.locator("[data-unit]").count()
    finally:
        revert(list(files))
        page.evaluate("localStorage.removeItem('arrivals-unit')")
        page.close()
    assert not errors, errors


def test_shandong_supply_is_shown_in_tonnes_when_the_kt_terminal_table_is_there(servers, browser, tmp_path):
    """山東供需：旁邊的加工量、港口庫存是萬噸。導入過千噸版的卸貨碼頭表，到港量就按萬噸顯示（Kpler 自己的噸數），
    標題寫明單位；千噸版撤銷後回到萬桶。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import table
    places = ["Rizhao", "Unknown", "Dalian"]
    name = "China daily imports Crude_Co, by destination installation - 2026-12-14 {}.xlsx"
    files = {name.format("02h13"): table(places, {i: [2000.0, 5000.0, 1000.0] for i in range(-30, 15)}),
             name.format("02h20"): table(places, {i: [300.0, 700.0, 150.0] for i in range(-30, 15)})}
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def revert(names) -> None:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] in names and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
    try:
        for filename, content in files.items():
            path = tmp_path / filename
            path.write_bytes(content)
            page.goto(f"{servers['admin']}/#import")
            page.wait_for_selector("#file")
            page.set_input_files("#file", str(path))
            page.click("#go")
            page.click("#commit")
            page.wait_for_selector(".msg.ok")
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="sd"]')
        panel = page.locator("#sd .panel").first
        assert "萬噸 · 按卸貨碼頭" in panel.locator("h2").inner_text()
        first = panel.locator("table tr").nth(1).inner_text().split()
        assert "210.0" in first and "805.0" in first                      # 山東 7 天 × 300 千噸 = 210 萬噸；全國 805
        revert([name.format("02h20")])
        page.reload()
        page.click('[data-view="sd"]')
        panel = page.locator("#sd .panel").first
        assert "萬桶 · 按卸貨碼頭" in panel.locator("h2").inner_text()
        assert "1,400.0" in panel.locator("table tr").nth(1).inner_text()
    finally:
        revert(list(files))
        page.close()
    assert not errors, errors


def test_a_kt_table_without_its_barrel_twin_needs_a_tick_and_then_shows_alone(servers, browser, tmp_path):
    """單獨一份千噸版（沒有同一天的千桶版可核對）：導入頁列在「入庫前要先核對的問題」裡，勾了才入庫。
    只有千噸版的庫，赴華到港頁照樣看得到（單位是噸，不出切換）——原來會顯示成沒導入過。"""
    import json
    import sys
    from urllib.request import Request, urlopen
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_kpler_arrivals import DAILY, QUALITIES, QUALITY_KT_NAME, table, tonnes
    path = tmp_path / QUALITY_KT_NAME
    path.write_bytes(table(QUALITIES, tonnes(DAILY)))
    page = browser.new_page(viewport={"width": WIDTH, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{servers['admin']}/#import")
        page.wait_for_selector("#file")
        page.set_input_files("#file", str(path))
        page.click("#go")
        page.wait_for_selector("#hold")
        assert "沒法核對" in page.inner_text("#hold") and "先導入千桶版" in page.inner_text("#hold")
        page.check("#holdok")
        page.click("#commit")
        page.wait_for_selector(".msg.ok")
        page.goto(f"{servers['front']}/#arrivals")
        page.click('[data-view="flows"]')
        panel = page.locator("[data-split]").first
        panel.locator("[data-chart] .legend", has_text="萬噸 / 周").wait_for()
        assert "日均 1,389 千噸/日" in panel.inner_text() and not page.locator("[data-unit]").count()
    finally:
        with urlopen(f"{servers['admin']}/api/imports") as response:
            mine = [b["id"] for b in json.load(response) if b["filename"] == path.name and b["status"] != "reverted"]
        for batch in mine:
            urlopen(Request(f"{servers['admin']}/api/imports/{batch}/revert", method="POST")).close()
        page.close()
    assert not errors, errors
