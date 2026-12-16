"""審計修復的回歸測試（指標、推演、情境、回測、信號、報告這一塊）。

每個測試對應審計報告裡的一項，名字後面的編號是那份報告裡的編號。這些修復都不改已經算得出來的數：
只有「原來是空的、現在有值」的兩處（gate 的輸入缺數、只有風險溢價的事件）結果會變。
"""
import dataclasses
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from crudelab import (
    backtest,
    events,
    freshness,
    journal,
    parameters,
    projection,
    reports,
    scenarios,
    signals,
    stats_models,
)
from crudelab import formula as fx
from crudelab.config import _validate
from crudelab.fair_value import Fit
from crudelab.indicators import IndicatorEngine, Scenario
from crudelab.ingest import Obs, write_observations
from crudelab.models import CalendarEvent, ScenarioRow, utcnow
from crudelab.report_docx import to_docx

TODAY = date.today()
MEMBERS = ("SAUDI", "IRAQ", "UAE", "KUWAIT", "RUSSIA", "KAZAKHSTAN", "ALGERIA", "OMAN")
APRIL, MAY, JUNE = date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1)


def weekdays(n: int, end: date = TODAY) -> list[date]:
    """到 end 為止的 n 個自然日裡的工作日，從早到晚。"""
    return [d for d in (end - timedelta(days=i) for i in range(n - 1, -1, -1)) if d.weekday() < 5]


def flat_brent(session, level: float = 80.0) -> None:
    """有一點波動的 Brent 首月價格（算得出波動率），最後一天是 level。"""
    days = weekdays(140)
    values = [level + (i % 3) for i in range(len(days) - 1)] + [level]
    write_observations(session, [Obs("BRENT_M1", d, v) for d, v in zip(days, values, strict=True)], "manual")
    session.commit()


# ------------------------------ H10：gate 的輸入缺數 ------------------------------

def test_gate_still_works_when_the_gated_input_was_never_filled_h10(session, cfg):
    """阿聯酋已退出協議，它的配額、產能從來沒填過：合計照樣算得出來（退出之後它本來就不計入）。"""
    for country in MEMBERS:
        if country != "UAE":
            parameters.set_value(session, f"OPEC_QUOTA_{country}", 1000, date(2026, 1, 1))
    for country in ("SAUDI", "IRAQ", "KUWAIT"):
        parameters.set_value(session, f"OPEC_CAPACITY_{country}", 2000, date(2026, 1, 1))
    write_observations(session, [Obs(f"CRUDE_PROD_{c}", m, 1100) for c in MEMBERS for m in (APRIL, MAY, JUNE)],
                       "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert engine.compute("OPEC_OVER_UAE").empty                      # 它自己那條還是算不出來
    total = engine.compute("OPEC_OVER_TOTAL")
    # 4 月它還在協議裡、又沒有數：那個月沒有結果（不拿 0 頂替）。退出之後七國合計
    assert {ts.date(): v for ts, v in total.items()} == {MAY: 700.0, JUNE: 700.0}
    assert {ts.date(): v for ts, v in engine.compute("OPEC_SPARE_DEAL").items()} == {MAY: 2700.0, JUNE: 2700.0}
    summary = engine.summary("OPEC_OVER_TOTAL")
    assert summary["status"] == "ok" and summary["missing_parameters"] == ["OPEC_QUOTA_UAE"]     # 缺什麼照樣列出來


def test_gate_still_works_when_the_gated_series_has_no_data_h10(session, cfg):
    for country in MEMBERS:
        parameters.set_value(session, f"OPEC_QUOTA_{country}", 1000, date(2026, 1, 1))
    write_observations(session, [Obs(f"CRUDE_PROD_{c}", m, 1100) for c in MEMBERS if c != "UAE"
                                 for m in (APRIL, MAY, JUNE)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert {ts.date(): v for ts, v in engine.compute("OPEC_OVER_TOTAL").items()} == {MAY: 700.0, JUNE: 700.0}
    assert engine.summary("OPEC_OVER_TOTAL")["missing_series"] == ["CRUDE_PROD_UAE"]


def test_a_missing_input_outside_gate_still_empties_the_indicator_h10(session, cfg):
    """不在 gate 裡的輸入缺數，和原來一樣整個指標沒有結果。"""
    for country in MEMBERS:
        if country != "SAUDI":
            parameters.set_value(session, f"OPEC_QUOTA_{country}", 1000, date(2026, 1, 1))
    write_observations(session, [Obs(f"CRUDE_PROD_{c}", m, 1100) for c in MEMBERS for m in (APRIL, MAY)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert engine.compute("OPEC_OVER_TOTAL").empty
    assert engine.summary("OPEC_OVER_TOTAL")["status"] == "missing_parameter"


# ------------------------------ H12：中國日度序列的交易日曆 ------------------------------

CN_DAILY = ("CN_JET_EXWORKS", "FU_M1", "LU_M1", "BU_M1", "BENZENE_EC", "PP_CN", "LLDPE_CN", "PTA_CN", "MEG_CN")


def test_china_daily_series_follow_the_china_calendar_h12(session, cfg):
    """國慶長假休市不算斷更：節前最後一天的數，到節後第一個交易日只算晚了 1 天。"""
    assert all(cfg.series[c].calendar == "CN" for c in CN_DAILY)
    write_observations(session, [Obs(c, date(2026, 9, 30), 5000.0) for c in CN_DAILY], "manual")
    session.commit()
    rows = {r["code"]: r for r in freshness.check(session, cfg, datetime(2026, 10, 8, 4))["rows"]}
    assert all(rows[c]["status"] == "fresh" and rows[c]["lag"] <= 1 for c in CN_DAILY)


# ------------------------------ H14：報告 ------------------------------

def _month_ahead(k: int) -> date:
    i = TODAY.year * 12 + TODAY.month - 1 + k
    return date(i // 12, i % 12 + 1, 1)


def test_report_survives_an_indicator_with_only_future_data_h14(session, cfg):
    """只有預測期的指標（狀態是 ok、但沒有「最新一期」）：報告照樣生成，日期那格顯示「—」。"""
    write_observations(session, [Obs(c, _month_ahead(k), v) for k in (1, 2) for c, v in
                                 (("STEO_OPEC_SUPPLY", 33.0), ("STEO_NONOPEC_SUPPLY", 70.0),
                                  ("STEO_OECD_DEMAND", 46.0), ("STEO_NONOECD_DEMAND", 56.0))], "manual")
    session.commit()
    summary = IndicatorEngine(session, cfg).summary("GLB_SUPPLY")
    assert summary["status"] == "ok" and summary["last_date"] is None
    report = reports.generate(session, cfg, "daily")
    row = next(line for line in report.markdown.splitlines() if line.startswith(f"| {summary['name_zh']} |"))
    assert row.split("|")[2].strip() == "—"


def test_report_includes_the_positioning_module_h14(loaded, cfg):
    report = reports.generate(loaded, cfg, "daily")
    groups = report.facts["indicators"]["positioning"]
    lines = report.markdown.splitlines()
    assert "## 資金持倉" in lines
    section = lines[lines.index("## 資金持倉"):lines.index("## 地緣事件")]
    assert all(f"### {group}" in section for group in groups)
    ready = [i["name_zh"] for items in groups.values() for i in items if i["status"] == "ok"]
    assert ready and all(any(line.startswith(f"| {name} |") for line in section) for name in ready)


# ------------------------------ H15：歸檔還在用的情境 ------------------------------

def _event_with_scenario(session, cfg):
    event = events.create(session, cfg, title="海峽受阻", status="ongoing", bias=1, probability=0.2)
    events.apply_playbook(session, cfg, event.id, "SUPPLY_OUTAGE", date(TODAY.year, TODAY.month, 1))
    row = projection.create(session, "主推演")
    projection.sync_events(session, cfg, row.id)
    session.commit()
    return event, row


def test_archiving_a_scenario_in_use_is_refused_h15(sites, session, cfg):
    event, row = _event_with_scenario(session, cfg)
    code = f"EVT_{event.id}"
    refused = sites["front"].delete(f"/api/scenarios/{code}")
    assert refused.status_code == 409
    assert "事件「海峽受阻」" in refused.json()["detail"] and "推演「主推演」的分支" in refused.json()["detail"]
    session.expire_all()
    assert session.get(ScenarioRow, code).archived_at is None

    events.update(session, cfg, event.id, {"status": "resolved"})          # 事件結束、分支移除之後才能歸檔
    case = next(c for c in projection.cases(session, row.id) if c.scenario_code == code)
    projection.remove_case(session, case.id)
    session.commit()
    assert sites["front"].delete(f"/api/scenarios/{code}").status_code == 200


def test_an_archived_scenario_no_longer_breaks_projection_events_and_reports_h15(session, cfg):
    """已經被歸檔的（修復之前留下的庫）：用到它的分支留空並說明，其餘照常；還原歸檔之前的時點時它還在。"""
    flat_brent(session)
    event, row = _event_with_scenario(session, cfg)
    code = f"EVT_{event.id}"
    before = utcnow()
    # 兩次讀時鐘可能是同一微秒。明確區分歸檔前與歸檔時刻。
    session.get(ScenarioRow, code).archived_at = before + timedelta(microseconds=1)
    session.commit()

    result = projection.compute(session, cfg, row.id)
    broken = next(c for c in result["cases"] if c["scenario_code"] == code)
    base = next(c for c in result["cases"] if c["scenario_code"] is None)
    assert all(cell["central"] is None and "已經歸檔" in cell["reason"] for cell in broken["horizons"].values())
    assert base["horizons"]["M1"]["central"] == pytest.approx(80.0)
    assert any(code in p and "已經歸檔" in p for p in result["problems"])
    assert all(v is None for v in result["expected"].values())

    impact = projection.event_impacts(session, cfg)["events"][event.id]
    assert all(cell["if_happens"] is None and "已經歸檔" in cell["reason"] for cell in impact.values())
    assert "## 價格推演" in reports.generate(session, cfg, "daily").markdown

    with pytest.raises(scenarios.ScenarioError):
        scenarios.load(session, cfg, code)
    assert scenarios.load(session, cfg, code, as_of=before).ranged          # 歸檔之前的時點：當時還在
    with pytest.raises(scenarios.ScenarioError):
        scenarios.load(session, cfg, code, as_of=utcnow() + timedelta(seconds=1))


# ------------------------------ H16 / H17：回測 ------------------------------

def test_fair_value_backtest_skips_non_positive_prices_h16(cfg):
    """直接對價格回歸的模型，公允價值可以是負的：那一天不計，回測不中斷。"""
    model = cfg.fair_values["BRENT_FV"].model_copy(update={"transform": "level"})
    dates = pd.bdate_range("2026-01-05", periods=5)
    horizons = backtest.horizons_of(cfg)
    fwd = pd.DataFrame({h.code: np.zeros(5) for h in horizons}, index=dates)
    for price, fair, usable in ((80.0, 60.0, 5), (80.0, -400.0, 0), (0.5, -1.0, 0)):
        fits = {t: Fit(model="BRENT_FV", status="ok", price=price, fair=fair, deviation=price - fair, phi=0.9, z=1.0)
                for t in dates}
        out, _ = backtest._evaluate_fair_value(cfg, model, fits, dates, fwd, horizons, 1, "observation")
        assert out["drift"]["M3"]["n"] == usable


def test_relation_backtest_is_marked_approximate_in_both_modes_h17(loaded, cfg):
    """關係模型在「按入庫時間」下也是用今天看到的數值算的：用到月度數據就標近似，不分方式。"""
    engine = IndicatorEngine(loaded, cfg)
    dates = engine.adjusted_series("BRENT_M1")[0].index[-30:]
    code = "BRENT_STRUCTURE_VS_OECD_STOCKS"
    assert cfg.frequency_of(cfg.relations[code].x) == "monthly"
    out = {mode: backtest.evaluate_relation(cfg, engine, code, dates, backtest.horizons_of(cfg), 1, mode)
           for mode in ("observation", "vintage")}
    assert out["observation"]["approx"] is True and out["vintage"]["approx"] is True
    assert out["observation"]["by_horizon"] == out["vintage"]["by_horizon"]            # 只是標記，數字一樣


# ------------------------------ H18：歷史時點的地緣信號 ------------------------------

def test_signals_at_a_past_time_leave_out_events_created_later_h18(session, cfg):
    events.create(session, cfg, title="今天才建的事件", status="ongoing", bias=2, started_on=TODAY)
    session.commit()

    def geo(as_of):
        out = signals.compute(session, IndicatorEngine(session, cfg, as_of=as_of))
        return next(m for m in out["modules"] if m["module"] == "geo")

    now = geo(None)
    assert now["score"] == 0.5 and len(now["signals"]) == 1 and "note" not in now
    past = geo(utcnow() - timedelta(days=30))
    assert past["score"] is None and past["signals"] == [] and "當時已經建立" in past["note"]
    assert geo(utcnow() + timedelta(seconds=1))["score"] == 0.5


# ------------------------------ H22：同步地緣事件 ------------------------------

def test_sync_counts_manual_branches_without_a_scenario_h22(session, cfg):
    """只填了價格調整、沒有情境的手動分支，機率也已經被佔掉：基準只拿剩下的。"""
    row = projection.create(session, "P")
    projection.add_case(session, cfg, row.id, "我的上行風險", None, 0.4, price_adjustment=5.0)
    events.create(session, cfg, title="E", status="ongoing", bias=1, probability=0.3, price_premium=4.0)
    session.commit()
    out = projection.sync_events(session, cfg, row.id)
    rows = {c.label: c.probability for c in projection.cases(session, row.id)}
    assert rows == {"基準": pytest.approx(0.3), "我的上行風險": 0.4, "地緣：E": 0.3}
    assert out["baseline_probability"] == pytest.approx(0.3) and sum(rows.values()) == pytest.approx(1.0)

    events.create(session, cfg, title="E2", status="ongoing", bias=1, probability=0.5, price_premium=1.0)
    session.commit()
    with pytest.raises(projection.ProjectionError, match="120%"):       # 0.3 + 0.5 + 手動的 0.4
        projection.sync_events(session, cfg, row.id)


def test_sync_does_not_mistake_a_manual_price_branch_for_the_baseline(session, cfg):
    """基準分支被刪掉後，剩下的手動加價分支不是基準：同步時機率不能被改寫，基準另建。"""
    row = projection.create(session, "P")
    for c in projection.cases(session, row.id):
        projection.remove_case(session, c.id)
    projection.add_case(session, cfg, row.id, "我的上行風險", None, 0.3, price_adjustment=10.0)
    events.create(session, cfg, title="E", status="ongoing", bias=1, probability=0.2, price_premium=4.0)
    session.commit()
    projection.sync_events(session, cfg, row.id)
    rows = {c.label: (c.probability, c.price_adjustment) for c in projection.cases(session, row.id)}
    assert rows == {"我的上行風險": (0.3, 10.0), "地緣：E": (0.2, 4.0), "基準": (pytest.approx(0.5), 0.0)}


def test_a_refused_sync_leaves_the_branches_alone_h22(session, cfg):
    """機率超過 100% 被拒絕時，原來的事件分支原樣留着（原來是先移除、再檢查）。"""
    row = projection.create(session, "P")
    first = events.create(session, cfg, title="E1", status="ongoing", bias=1, probability=0.3, price_premium=4.0)
    session.commit()
    projection.sync_events(session, cfg, row.id)
    session.commit()
    events.update(session, cfg, first.id, {"probability": 0.7})
    events.create(session, cfg, title="E2", status="ongoing", bias=1, probability=0.6, price_premium=4.0)
    session.commit()
    with pytest.raises(projection.ProjectionError):
        projection.sync_events(session, cfg, row.id)
    assert [(c.label, c.probability) for c in projection.cases(session, row.id)] == [
        ("基準", pytest.approx(0.7)), ("地緣：E1", 0.3)]


# ------------------------------ H23：觀點記錄的波動率 ------------------------------

def test_journal_uses_the_projection_volatility_method_h23(session, cfg):
    made = date(2026, 6, 1)
    days = pd.bdate_range("2025-01-01", "2026-06-01")
    rng = np.random.default_rng(3)
    path = 80 * np.exp(np.cumsum(rng.normal(0, 0.02, len(days))))
    write_observations(session, [Obs("BRENT_M1", d.date(), float(v)) for d, v in zip(days, path, strict=True)],
                       "manual")
    session.commit()
    adjusted = IndicatorEngine(session, cfg).adjusted_series("BRENT_M1")[0]
    settings = cfg.projection
    assert settings.volatility_method == "historical"
    stored = journal.create(session, cfg, horizon="W1", direction=1, today=made).daily_vol
    # 預設的 historical：存下來的和原來的算法一位不差，和推演頁顯示的波動率也是同一個數
    assert stored == projection._volatility(adjusted, settings.volatility_lookback, settings.volatility_min_points)
    assert stored == pytest.approx(stats_models.latest_volatility(adjusted, settings), rel=1e-12)

    ewma = dataclasses.replace(cfg, projection=settings.model_copy(update={"volatility_method": "ewma"}))
    other = journal.create(session, ewma, horizon="W1", direction=1, today=made).daily_vol
    assert other == stats_models.latest_volatility(adjusted, ewma.projection) and other != stored


# ------------------------------ H24：Word 導出 ------------------------------

def test_docx_export_drops_control_characters_h24():
    """從 PDF、Excel 貼進來的控制字符（XML 不允許）：去掉，Word 照樣寫得出來。"""
    import io

    from docx import Document
    md = "# 標\x0b題\n\n事件\x00「海峽\x1f受阻」\x7f。\n\n| 事件 | 狀態 |\n|---|---|\n| 甲\x08乙 | 持續中 |\n"
    doc = Document(io.BytesIO(to_docx(md, title="報\x0c告")))
    assert doc.core_properties.title == "報告"
    text = [p.text for p in doc.paragraphs]
    assert "標題" in text and "事件「海峽受阻」。" in text
    assert doc.tables[0].rows[1].cells[0].text == "甲乙"


# ------------------------------ M25 / Low 3 / Low 12：配置檢查 ------------------------------

def _errors_with(cfg, formula: str, unit: str) -> list[str]:
    ind = cfg.indicators["TS_BRENT_M1_M3"].model_copy(update={"code": "T_X", "formula": formula, "unit": unit})
    return [e for e in _validate(dataclasses.replace(cfg, indicators={**cfg.indicators, "T_X": ind})) if "T_X" in e]


def test_names_inside_leaves_out_function_names_m25(cfg):
    assert sorted(fx.names_inside("per_day(lag(A, 1) - B) + C", "per_day")) == ["A", "B"]
    assert fx.names_inside("gate(ma(A, 3), F)", "gate") == ["A"]
    assert _errors_with(cfg, "per_day(lag(CN_CRUDE_PRODUCTION, 1))", "wt/d") == []      # 原來把 lag 當成名字而拒絕


@pytest.mark.parametrize("formula", ["1 + 1", "2 ** 3", "1 / 0"])
def test_constant_only_formula_is_rejected_at_load_m25(cfg, formula):
    errors = _errors_with(cfg, formula, "1")
    assert len(errors) == 1 and "只有常數" in errors[0]


def test_pure_parameter_indicator_is_not_a_daily_input_low3(cfg):
    """只由參數算出來的指標和參數一樣沒有自己的頻率：和周度序列一起用按期數的函數，不算混了頻率。"""
    pure = "RM_CN_FUEL_SD_CT"
    assert all(n in cfg.parameters for n in fx.names(cfg.indicators[pure].formula))
    assert cfg.frequency_of("EIA_CRUDE_STOCKS") == "weekly"
    assert _errors_with(cfg, f"diff(EIA_CRUDE_STOCKS, 1) * {pure}", "CNY*kb/t") == []
    mixed = _errors_with(cfg, "diff(EIA_CRUDE_STOCKS, 1) * TS_BRENT_M1_M3", "kb*USD/bbl")
    assert len(mixed) == 1 and "頻率不同" in mixed[0]                     # 真的混了日度和周度：照樣拒絕


def test_projection_horizons_and_calibration_horizon_are_checked_low12(cfg):
    assert _validate(cfg) == []
    horizons = cfg.projection.horizons
    doubled = dataclasses.replace(cfg, projection=cfg.projection.model_copy(
        update={"horizons": [*horizons, horizons[0]]}))
    assert any("期限代碼重複" in e and horizons[0].code in e for e in _validate(doubled))
    unknown = dataclasses.replace(cfg, backtest=cfg.backtest.model_copy(update={"calibration_horizon": "Y1"}))
    assert any("calibration_horizon Y1" in e for e in _validate(unknown))


def test_calendar_tracked_flag_needs_the_required_text_low12(client, session):
    """標題對上了、但沒有 require 的那段字（單位）：不會被換算成序列，日曆上也不標「追蹤」。"""
    for key, title in (("a", "美国至11月14日当周EIA原油库存(万桶)"), ("b", "美国至11月14日当周EIA原油库存变动"),
                       ("c", "美国10月季调后非农就业人口(万人)")):
        session.add(CalendarEvent(source="jin10", key=key, pub_time=utcnow() + timedelta(hours=1), title=title, star=4))
    session.commit()
    tracked = {e["title"]: e["tracked"] for e in client.get("/api/calendar").json()["events"]}
    assert list(tracked.values()) == [True, False, False]


# ------------------------------ M26：情境下的追溯 ------------------------------

def test_trace_under_a_scenario_shows_the_values_actually_used_m26(session, cfg):
    day = date(2026, 11, 2)
    write_observations(session, [Obs("BRENT_M1", day, 80.0), Obs("BRENT_M3", day, 78.0),
                                 Obs("GASOIL_ICE_M1", day, 745.0)], "manual")
    session.commit()
    parameters.set_value(session, "BBL_PER_T_GASOIL", 7.45, date(2020, 1, 1))
    session.commit()
    base = IndicatorEngine(session, cfg)
    plain = base.trace("TS_BRENT_M1_M3", day)
    assert plain["value"] == 2.0 and [c["value"] for c in plain["children"]] == [80.0, 78.0]
    assert "note" not in plain and all("note" not in c for c in plain["children"])           # 沒有情境：和原來一樣

    shifted = IndicatorEngine(session, cfg, scenario=Scenario(shifts={"BRENT_M1": 5.0, "TS_BRENT_M1_M3": 1.0}))
    node = shifted.trace("TS_BRENT_M1_M3", day)
    m1, m3 = node["children"]
    assert (m1["value"], m3["value"]) == (85.0, 78.0) and "含情境調整 +5（原始值 80）" in m1["note"]
    assert "note" not in m3
    assert node["value"] == 8.0 and "含情境調整 +1（公式算出來是 7）" in node["note"]        # 85 − 78，再加指標自己的 1
    assert {k: v for k, v in m1.items() if k not in ("value", "note")} == \
           {k: v for k, v in plain["children"][0].items() if k != "value"}

    crack = base.trace("CRK_ICE_GASOIL", day)
    assert crack["value"] == pytest.approx(745 / 7.45 - 80)
    swapped = IndicatorEngine(session, cfg, scenario=Scenario(parameters={"BBL_PER_T_GASOIL": 5.0}))
    node = swapped.trace("CRK_ICE_GASOIL", day)
    param = next(c for c in node["children"] if c["code"] == "BBL_PER_T_GASOIL")
    assert param["value"] == 5.0 and "原來是 7.45" in param["note"]
    assert node["value"] == pytest.approx(745 / 5.0 - 80)


# ------------------------------ M27：只有風險溢價的事件 ------------------------------

def test_premium_only_event_has_an_impact_without_balance_data_m27(session, cfg):
    """沒有情境、只有風險溢價的事件：平衡表沒有數據也算得出影響，和同步成推演分支之後看到的一樣。"""
    flat_brent(session)
    event = events.create(session, cfg, title="溢價", status="ongoing", bias=1, probability=0.5, price_premium=5.0)
    session.commit()
    assert IndicatorEngine(session, cfg).compute(cfg.projection.balance_indicator).empty
    impact = projection.event_impacts(session, cfg)["events"][event.id]
    assert all(cell["if_happens"] == pytest.approx(5.0) and cell["expected"] == pytest.approx(2.5)
               for cell in impact.values())
    row = projection.create(session, "P")
    projection.sync_events(session, cfg, row.id)
    centrals = {c["label"]: c["horizons"]["M1"]["central"] for c in projection.compute(session, cfg, row.id)["cases"]}
    assert centrals["地緣：溢價"] - centrals["基準"] == pytest.approx(5.0)
    # 有平衡調整的情境、平衡表又沒有數據：照樣算不出來（不當成沒有影響）
    target = cfg.projection.balance_indicator
    hit = projection.adhoc(session, cfg, Scenario(shifts={target: -1.0}))["horizons"]["M1"]
    assert hit["central"] is None and "沒有數據" in hit["reason"]


# ------------------------------ M28(4)：信號權重不能是負數 ------------------------------

def test_negative_signal_weights_are_refused_m28(admin, session, cfg):
    key = next(iter(cfg.signals.values())).weight_parameter
    refused = admin.post(f"/api/parameters/{key}/versions", json={"value": -0.5})
    assert refused.status_code == 400 and "不能是負數" in refused.json()["detail"]
    module_key = cfg.projection.module_weights["geo"]
    assert admin.post(f"/api/parameters/{module_key}/versions", json={"value": -1}).status_code == 400
    assert admin.post(f"/api/parameters/{key}/versions", json={"value": 0}).status_code == 200      # 0 = 不參與
    with pytest.raises(parameters.ParameterError, match="不能是負數"):
        parameters.set_value(session, key, -0.5)
    with pytest.raises(parameters.ParameterError, match="不能是負數"):
        parameters.set_value(session, module_key, -1, cfg=cfg)
    other = cfg.projection.sensitivity_parameter                       # 別的參數可以是負數
    assert parameters.set_value(session, other, -0.01, cfg=cfg).value == -0.01


def test_pure_parameter_indicator_latest_value_ignores_versions_not_yet_in_force(session, cfg):
    """只由參數算出來的指標（消費稅）：錄了一個下個月才生效的稅率，「最新值」仍是現在生效的那個。"""
    from datetime import date, timedelta

    from crudelab.indicators import IndicatorEngine
    from crudelab.models import ParameterVersion
    pure = "RM_CN_FUEL_SD_CT"
    now = IndicatorEngine(session, cfg).summary(pure)["last_value"]
    assert now is not None
    for key in fx.names(cfg.indicators[pure].formula):
        session.add(ParameterVersion(key=key, valid_from=date.today() + timedelta(days=30), value=9999.0,
                                     created_by="t"))
    session.commit()
    after = IndicatorEngine(session, cfg).summary(pure)
    assert after["last_value"] == pytest.approx(now) and after["last_date"] <= date.today().isoformat()
