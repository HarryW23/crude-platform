"""第十輪外部審計（Gemini，30422e8）確認是 bug 的那幾條的回歸測試。名字後面的編號是那份報告裡的編號。

計算這一組的修正都不改現有指標、信號已經算得出來的數：改前改後在真實數據上逐個比過（469 個指標、22 個信號）。
只有「原來是空的、現在有值」（M3）和「原來是錯的」（H2 負數價格的收益、M2 一直不變的序列的分數、
M4 周度序列的月均）會變。
"""
import dataclasses
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from crudelab import analytics, backtest, parameters, signals
from crudelab import formula as fx
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.schema import HorizonDef


def with_indicators(cfg, **formulas):
    """在正式配置上臨時加幾個指標（公式 → 無量綱的指標）。"""
    base = next(iter(cfg.indicators.values()))
    added = {code: base.model_copy(update={"code": code, "unit": "1", "formula": formula, "hidden": False,
                                           "ffill_limit": 0, "valid_within": None})
             for code, formula in formulas.items()}
    return dataclasses.replace(cfg, indicators={**cfg.indicators, **added})


# ------------------------------ H2：負數價格的遠期收益 ------------------------------

def test_forward_returns_are_blank_unless_both_prices_are_positive_h2():
    """價差類的目標會是負數。-2 跌到 -4：兩個負數相除是正的，取對數得到 +0.69，方向反了。兩頭都要是正數才算。"""
    days = pd.bdate_range("2026-01-05", periods=6)
    prices = pd.Series([-2.0, -4.0, -1.0, 2.0, 4.0, 3.0], index=days)
    one = [HorizonDef(code="D1", name_zh="1 天", calendar_days=1, trading_days=1)]
    got = backtest.forward_returns(prices, days, one)["D1"]
    assert got.iloc[:3].isna().all()                              # 負 → 負、負 → 負、負 → 正：都算不出
    assert got.iloc[3] == pytest.approx(np.log(2)) and got.iloc[4] == pytest.approx(np.log(3 / 4))
    assert np.isnan(got.iloc[5])                                  # 之後沒有數


# ------------------------------ M2：全是空值、一直不變的序列 ------------------------------

def test_rolling_scores_of_an_all_blank_series_is_empty_m2():
    days = pd.bdate_range("2026-01-05", periods=2)
    out = signals.rolling_scores(pd.Series([np.nan, np.nan], index=days), 730, 30, 1)
    assert out.empty and list(out.columns) == ["value", "mean", "std", "n", "z", "score", "trend_t"]


@pytest.mark.parametrize("detrend", ["none", "linear"])
def test_a_series_that_never_moves_gets_no_score_m2(detrend):
    """值一直不變，沒有偏高偏低可言。去趨勢的殘差是大數相減出來的，會剩一點浮點誤差，原來拿它去除、憑空得到分數。"""
    days = pd.bdate_range("2025-01-01", periods=300)
    out = signals.rolling_scores(pd.Series(450000.3, index=days), 730, 30, 1, detrend)
    assert out["score"].notna().sum() == 0
    # 有起伏的序列照常有分數，而且和沒加這條保護時一樣（只多了一個「窗口裡不是全一樣」的條件）
    moving = pd.Series(450000.3 + np.sin(np.arange(300) / 7.0) * 500, index=days)
    assert signals.rolling_scores(moving, 730, 30, 1, detrend)["score"].notna().sum() == 300 - 29


# ------------------------------ M3：同期值落在空值上 ------------------------------

def test_year_ago_skips_blank_days_and_takes_the_nearest_real_one_m3():
    """幾條序列對齊以後，這條序列去年那天是空的（國內假日，別的市場有數）：前一天有數，四天以內，就用前一天的。"""
    days = pd.DatetimeIndex(["2025-04-03", "2025-04-04", "2026-04-03", "2026-04-04"])
    series = pd.Series([7000.0, np.nan, 7400.0, 7500.0], index=days)
    got = analytics.year_ago(series)
    assert got["2026-04-04"] == 7000.0 and got["2026-04-03"] == 7000.0
    assert np.isnan(got["2025-04-03"])                            # 更早沒有數：照舊是空的
    whole = pd.Series([1.0, 2.0, 3.0], index=pd.DatetimeIndex(["2025-01-06", "2025-01-07", "2026-01-06"]))
    assert analytics.year_ago(whole)["2026-01-06"] == 1.0         # 沒有空值的序列和原來一樣


def test_yoy_inside_a_formula_survives_a_holiday_a_year_ago_m3(session, cfg):
    last, this = date(2025, 4, 4), date(2026, 4, 4)               # 去年 4 月 4 日國內放假，Brent 照常有價
    points = [Obs("SD_GASOLINE_92", last - timedelta(days=1), 7000.0), Obs("SD_GASOLINE_92", this, 7500.0),
              Obs("BRENT_M1", last - timedelta(days=1), 70.0), Obs("BRENT_M1", last, 71.0), Obs("BRENT_M1", this, 80.0)]
    write_observations(session, points, "manual")
    session.commit()
    engine = IndicatorEngine(session, with_indicators(cfg, T_YOY="yoy(SD_GASOLINE_92) + 0 * BRENT_M1"))
    got = engine.compute("T_YOY")
    assert {d.date(): v for d, v in got.items()} == {this: 500.0}


# ------------------------------ M4：周度序列的月均 ------------------------------

def test_names_only_inside_a_function():
    assert fx.names_only_inside("month_avg(A) * P", "month_avg") == {"A"}
    assert fx.names_only_inside("month_avg(A) - A", "month_avg") == set()
    assert fx.names_only_inside("month_avg(lag(A, 1) + B) / C", "month_avg") == {"A", "B"}
    assert fx.names_only_inside("A + B", "month_avg") == set()


def test_month_average_of_a_weekly_series_only_counts_its_own_month_m4(session, cfg):
    """周度的數管 7 天。月均的結果記在 1 日，1 日是為了記結果加進來的：上個月最後一周的數不能沿用到這一天，
    再被算進這個月的平均（原來 2 月 = (400000 + 4 × 500000) ÷ 5 = 480000）。"""
    fridays = [date(2026, 1, 23), date(2026, 1, 30), date(2026, 2, 6), date(2026, 2, 13), date(2026, 2, 20),
               date(2026, 2, 27), date(2026, 3, 6)]
    values = [400000.0, 400000.0, 500000.0, 500000.0, 500000.0, 500000.0, 600000.0]
    write_observations(session, [Obs("EIA_CRUDE_STOCKS", d, v) for d, v in zip(fridays, values, strict=True)], "manual")
    session.commit()
    assert cfg.series["EIA_CRUDE_STOCKS"].resolved_valid_days >= 2          # 夠得着 2 月 1 日
    engine = IndicatorEngine(session, with_indicators(cfg, T_MAVG="month_avg(EIA_CRUDE_STOCKS)"))
    got = engine.compute("T_MAVG")
    assert {d.date(): v for d, v in got.items()} == {date(2026, 1, 1): 400000.0, date(2026, 2, 1): 500000.0}


# ------------------------------ L3：階梯指標最新一段缺參數 ------------------------------

def test_a_stepped_indicator_that_lost_its_latest_step_to_a_missing_parameter_says_so_l3(session, cfg):
    """開關從 0 改成 1 之後，要用的參數卻沒有值：最新這一段算不出來。原因是缺參數，原來寫成了「日期對不上」。"""
    parameters.set_value(session, "OPEC_IN_DEAL_UAE", 0, date(2020, 1, 1))
    parameters.set_value(session, "OPEC_IN_DEAL_UAE", 1, date(2026, 6, 1))
    session.commit()
    engine = IndicatorEngine(session, with_indicators(cfg, T_STEP="gate(OPEC_CAPACITY_UAE * 1, OPEC_IN_DEAL_UAE)"))
    summary = engine.summary("T_STEP")
    assert summary["missing_parameters"] == ["OPEC_CAPACITY_UAE"]
    assert summary["status"] == "missing_parameter" and summary["last_value"] is None


# ------------------------------ H3：IEA 月報 HTML 版的註腳 ------------------------------

def test_iea_html_footnotes_are_stripped_again_h3():
    """HTML 版的表頭、行名末尾帶註腳編號（「Iran 4」「Oct 2026 Supply 1」）。後來加 PDF 解析時，文件下面又定義了一個
    同名的 FOOTNOTE，把上面這個蓋掉了：行名認不出、供應和目標那幾列全丟。PDF 那個改了名字，兩邊各用各的。"""
    from crudelab.connectors import iea_omr
    assert iea_omr._name("Iran 4") == "Iran"
    assert iea_omr.FOOTNOTE.sub("", "Total OPEC-8") == "Total OPEC-8"          # 連着寫的數字不是註腳
    header = ["", "Oct 2026 Supply 1", "Nov 2026 Supply 2", "Nov 2026 Implied Target 3", "Sustainable Capacity 4"]
    assert iea_omr._columns(header) == {1: ("supply", date(2026, 10, 1)), 2: ("supply", date(2026, 11, 1)),
                                        3: ("target", date(2026, 11, 1)), 4: ("capacity", None)}
    # PDF 那邊照舊：先接回小數，再去掉開頭的註腳
    assert iea_omr._joined("4 2. 30 - 0.01") == "2.30 -0.01"


# ------------------------------ M6：壓縮包沒壞、裡面的 XML 是壞的 ------------------------------

def _xlsx_with_broken(member: str) -> bytes:
    import io
    import zipfile

    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["date", "A"])
    wb.active.append(["2026-01-01", 1.0])
    whole, out = io.BytesIO(), io.BytesIO()
    wb.save(whole)
    with zipfile.ZipFile(whole) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item, b"<broken" if item.filename == member else src.read(item.filename))
    return out.getvalue()


@pytest.mark.parametrize("member", ["[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml",
                                    "xl/styles.xml"])
def test_an_xlsx_with_broken_xml_inside_is_refused_politely_m6(tmp_path, member):
    """文件是完好的壓縮包，裡面某個 XML 是殘缺的：讀的時候拋的是 XML 解析錯誤（SyntaxError 的子類），
    原來沒接住，預覽接口直接 500。現在和「打不開的文件」一樣說明原因；先試讀的幾個連接器當作「不是我的表」。"""
    from crudelab.connectors import excel, kpler_arrivals, kpler_trades, mysteel
    path = tmp_path / "broken.xlsx"
    path.write_bytes(_xlsx_with_broken(member))
    with pytest.raises(ValueError, match="文件無法"):
        excel.read_grids(path)
    assert mysteel.is_export(path) is False
    assert kpler_arrivals.read(path, "China daily imports Crude_Co, by grade - 2026-12-14 02h13.xlsx") is None
    assert kpler_trades.read(path) is None


def test_uploading_an_xlsx_with_broken_xml_gets_a_reason_not_a_crash_m6(admin):
    files = {"file": ("broken.xlsx", _xlsx_with_broken("xl/worksheets/sheet1.xml"),
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    response = admin.post("/api/imports/preview", files=files, data={"source_code": "auto"})
    assert response.status_code == 400 and "文件無法" in response.text


# ------------------------------ L5：文件名裡的日期在未來 ------------------------------

def test_a_report_dated_in_the_future_by_its_file_name_is_refused_at_preview_l5(session, settings):
    """IEA 月報的報告期可以從文件名裡取。取出來是未來的日期時，原來預覽照過、到入庫那一步才報錯。"""
    import sys
    from pathlib import Path

    from crudelab.imports import ImportFlowError, preview_file
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_iea_omr import page
    ahead = date.today() + timedelta(days=40)
    name = f"{ahead.day}{ahead:%b}{ahead.year}_OilMarketReport.html".upper().replace(".HTML", ".html")
    with pytest.raises(ImportFlowError, match="晚於今天"):
        preview_file(session, settings, page(published="").encode(), name, "auto")


# ------------------------------ L6：導出腳本指定的字段整列是空的 ------------------------------

def test_export_script_treats_an_all_blank_named_field_as_nothing_fetched_l6():
    """清單裡指定了字段（例如官價取升貼水那一列）：有這一列但整列是空的，原來當作取到了、寫一列空的出去，
    問題清單裡也沒有它。現在和沒有這個字段一樣：回 None，調用的地方會記進問題清單。"""
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("lseg_export_a10", Path(__file__).resolve().parents[1] / "scripts"
                                                  / "lseg_export.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    days = pd.bdate_range("2026-12-01", periods=3)
    frame = pd.DataFrame({"TRDPRC_1": [80.0, 81.0, 82.0], "OFF_CLOSE": [np.nan] * 3}, index=days)
    assert script.pick_field(frame, "OFF_CLOSE") is None                     # 指定的那一列沒有數
    assert script.pick_field(frame, "TRDPRC_1") == "TRDPRC_1"
    assert script.pick_field(frame, "NO_SUCH") is None
    assert script.pick_field(frame, None) == "TRDPRC_1"                      # 沒指定：照舊挑第一個有數的


# ------------------------------ H4、M5：Kpler 自己的拆分表上「去掉還沒到的貨」 ------------------------------

def _arrival_splits(session, settings, tables: dict, cargoes, twice: bool = False) -> dict:
    """導入一次下載：船貨狀態表、兩個季度的逐筆清單（twice：清單導完以後狀態表再導一次），
    再導 tables 裡的 Kpler 原表。回傳頁面上各種拆分。"""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_kpler_trades import export, load, name_of, quarter, status_table

    from crudelab import arrivals
    load(session, settings, status_table(cargoes), name_of("trade status"))
    for year, q in ((2026, 4), (2027, 1)):
        load(session, settings, export(quarter(cargoes, year, q)), f"export-{year}Q{q}.xlsx")
    if twice:
        load(session, settings, status_table(cargoes), name_of("trade status"))
    for split, content in tables.items():
        load(session, settings, content, name_of(split))
    return {s["split"]: s for s in arrivals.summary(session, "China")["splits"]}


def test_a_port_table_is_not_split_by_status_with_terminal_names_h4(session, settings):
    """Kpler 自己的按卸貨港表：平台算不出「還沒到的貨各落在哪個港」（逐筆清單只按碼頭、來源國、油種、品質分），
    原來拿碼頭名去頂。沒有碼頭的在途貨記在 Unknown 上，表裡正好也有 Unknown 這一列，查不出來，
    結果減錯了對象。現在這種拆分不出「去掉還沒到的貨」的開關。"""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_kpler_trades import AS_OF, fleet, flows
    cargoes = fleet()
    for c in cargoes:
        if c["status"] != "Delivered":
            c["terminal"] = ""                                      # 還沒到的都沒有碼頭
    arrived = next(c for c in cargoes if c["status"] == "Delivered" and (AS_OF - c["day"]).days == 5)
    arrived["port"] = "Unknown"                                     # 表裡有 Unknown 這一列（一筆已到的貨沒認出港）
    ports = sorted({c["port"] for c in cargoes})
    splits = _arrival_splits(session, settings, {"destination port": flows(cargoes, lambda c: c["port"], ports)},
                             cargoes)
    port = splits["destination_port"]
    assert port["derived"] is False and port["by_status"] is False
    assert not any("transit_kb" in bar for bar in port["weekly"])
    assert splits["origin_country"]["by_status"] is True           # 清單算出來的幾種照常


def test_a_table_that_runs_past_the_status_table_is_not_split_by_status_m5(session, settings):
    """Kpler 自己的拆分表比船貨狀態表排得遠：多出來的那幾周清單管不到，分不出在途還是排期。
    原來照樣出開關，那幾周沒有「還沒到」的數，會被當成全是已到的畫成實心。"""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_kpler_trades import WINDOW, fleet, flows
    cargoes = fleet(last=date(2027, 3, 31))
    origins = sorted({c["origin"] or "Unknown" for c in cargoes})
    longer = flows(cargoes, lambda c: c["origin"] or "Unknown", origins, days=(WINDOW[0], WINDOW[1] + 21))
    splits = _arrival_splits(session, settings, {"origin country": longer},
                             [c for c in cargoes if c["day"] <= date(2027, 2, 12)])
    assert splits["origin_country"]["derived"] is False and splits["origin_country"]["by_status"] is False
    same = flows(cargoes, lambda c: c["origin"] or "Unknown", origins)          # 排到同一天的照常分
    from test_kpler_trades import load, name_of

    from crudelab import arrivals
    load(session, settings, same, name_of("origin country", clock="02h20"))
    again = {s["split"]: s for s in arrivals.summary(session, "China")["splits"]}
    assert again["origin_country"]["derived"] is False and again["origin_country"]["by_status"] is True


def test_importing_the_same_status_table_twice_keeps_the_split_by_status_m5(session, settings):
    """同一份船貨狀態表導了兩次：清單記在先導的那一份名下，頁面用的是後導的那一份。
    原來拿後導的去找清單，找不到，Kpler 自己的拆分表上的開關就沒了。"""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_kpler_trades import fleet, flows
    cargoes = fleet()
    origins = sorted({c["origin"] or "Unknown" for c in cargoes})
    table = flows(cargoes, lambda c: c["origin"] or "Unknown", origins)
    splits = _arrival_splits(session, settings, {"origin country": table}, cargoes, twice=True)
    assert splits["origin_country"]["derived"] is False and splits["origin_country"]["by_status"] is True
    bar = next(b for b in splits["origin_country"]["weekly"] if b.get("transit_kb"))
    assert set(bar["transit_kb"]) <= set(bar["kb"])


# ------------------------------ H5：壞公式衝破配置檢查 ------------------------------

def test_a_window_formula_over_a_broken_formula_is_reported_not_raised_h5(cfg):
    """一個指標的公式寫錯了，另一個用 lag() 引用它：檢查頻率時又去解析那條壞公式，原來拋的是 FormulaError
    而不是配置錯誤，「配置寫錯了就繼續用上一份」的保護接不住。現在只報那條壞公式，不衝出去。"""
    from crudelab.config import _validate_indicators
    base = next(iter(cfg.indicators.values()))
    bad = {"BAD_A": base.model_copy(update={"code": "BAD_A", "formula": "1 + * 2"}),
           "BAD_B": base.model_copy(update={"code": "BAD_B", "formula": "lag(BAD_A, 1)"})}
    errors = _validate_indicators(dataclasses.replace(cfg, indicators={**cfg.indicators, **bad}))
    assert any("BAD_A" in e for e in errors)


# ------------------------------ H6：Claude 沒有任何憑證 ------------------------------

def test_claude_without_any_credentials_says_not_configured_h6(monkeypatch, tmp_path):
    """密鑰文件裡沒有 ANTHROPIC_API_KEY，環境變量和登錄檔裡也沒有：SDK 要到發請求時才拋 TypeError。
    原來查模型直接 500，問答說成「連接中途斷了」（還會觸發「連不上」的自動暫停）。現在照「還沒配置」報。"""
    pytest.importorskip("anthropic")
    from crudelab.llm.base import LLMNotConfigured
    from crudelab.llm.limits import _pause_rule
    from crudelab.llm.providers import AnthropicProvider
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    provider = AnthropicProvider("claude-opus-5-6", None, timeout=5)
    for call in (provider.list_models, lambda: provider.complete("s", "u", max_tokens=50)):
        with pytest.raises(LLMNotConfigured, match="ANTHROPIC_API_KEY") as caught:
            call()
        assert caught.value.status == 409
    assert _pause_rule(409, 0, None, "anthropic") is None         # 不算對方出錯：不暫停


# ------------------------------ M7、M8：問答的工具結果 ------------------------------

def test_infinite_numbers_never_reach_the_model_or_the_page_m7():
    from crudelab.llm import chat
    assert chat._r(float("inf")) is None and chat._r(float("-inf")) is None
    assert chat._r({"a": [1.23456, float("inf")], "b": np.float64("-inf")}) == {"a": [1.2346, None], "b": None}
    import json
    json.dumps(chat._r({"x": float("inf")}), allow_nan=False)      # 合法的 JSON


def test_a_tool_whose_query_was_refused_rolls_the_session_back_m8(session, cfg, monkeypatch):
    """查庫被拒絕以後要把事務收掉：PostgreSQL 上不收的話，同一個會話後面的查詢和寫操作日誌都會失敗。"""
    from sqlalchemy import text

    from crudelab.llm import chat

    def broken(ctx):
        ctx.session.execute(text("select * from no_such_table_at_all"))

    rolled = []
    real = session.rollback
    monkeypatch.setattr(session, "rollback", lambda: (rolled.append(1), real())[1])
    monkeypatch.setitem(chat.TOOLS, "broken", (broken, *chat.TOOLS["get_signals"][1:]))
    ctx = chat._Ctx(session, cfg, IndicatorEngine(session, cfg))
    out = chat._run_tool(ctx, "broken", {})
    assert "查詢被拒絕" in out["error"] and rolled == [1]
    assert session.execute(text("select 1")).scalar() == 1         # 會話還能用


# ------------------------------ M9、L1：兩個會變成 500 的輸入 ------------------------------

def test_an_absurd_duration_is_refused_before_the_date_overflows_m9():
    from pydantic import ValidationError

    from crudelab.api.routes.geo import ImpactIn
    assert ImpactIn(target="X", delta=1.0, duration_days=3650).duration_days == 3650
    with pytest.raises(ValidationError):
        ImpactIn(target="X", delta=1.0, duration_days=9999999)


def test_a_malformed_origin_header_is_refused_not_a_crash_l1(admin):
    response = admin.post("/api/imports/999999/revert", headers={"Origin": "http://[invalid"})
    assert response.status_code == 403


# ------------------------------ L2：推送問答時的錯誤訊息要脫敏 ------------------------------

def test_stream_errors_are_redacted_like_every_other_error_l2(sites, monkeypatch):
    import json
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_chat_stream import Talker

    from crudelab.api.routes import chat as chat_route
    from crudelab.llm import LLMError
    leaked = "sk-ant-api03-" + "x" * 40                           # 假的，樣子像密鑰  # secret-scan: ok
    monkeypatch.setattr(chat_route, "get_provider", lambda *a, **k: Talker(LLMError(f"對方拒絕了 key={leaked}")))
    response = sites["front"].post("/api/chat/stream", json={"question": "信號？"})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "error" and leaked not in response.text and "對方拒絕了" in events[-1]["message"]


# ------------------------------ M15：大模型設定裡留下來的接口地址 ------------------------------

def test_a_leftover_base_url_does_not_block_or_leak_into_other_providers_m15(session):
    """後台「大模型」頁從「其他兼容接口」換到別家以後，接口地址那一格藏起來了，裡面的舊值卻照樣送上來：
    換成「不使用」會被「接口地址必須是 https」拒絕；換成 DeepSeek 會把舊地址存進去。接口地址只有兼容接口用。"""
    from crudelab.llm import registry
    from crudelab.llm.base import LLMNotConfigured
    registry.save_choice(session, "none", "", False, "tester", base_url="http://localhost:11434/v1")      # 原來是 400
    saved = registry.save_choice(session, "deepseek", "deepseek-chat", False, "tester", base_url="https://old.example/v1")
    assert not saved.get("base_url")
    with pytest.raises(LLMNotConfigured, match="https"):                    # 兼容接口照舊要 https
        registry.save_choice(session, "compatible", "m", False, "tester", base_url="http://localhost:11434/v1")
    kept = registry.save_choice(session, "compatible", "m", False, "tester", base_url="https://api.example/v1")
    assert kept["base_url"] == "https://api.example/v1"
    again = registry.save_choice(session, "compatible", "m2", False, "tester")          # 沒填新地址：沿用已存的
    assert again["base_url"] == "https://api.example/v1"
