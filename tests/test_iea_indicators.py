"""IEA 月報數據做出來的指標（config/indicators/iea.yaml）：公式算出來的數對不對、月度和日度怎麼放在一起比。"""
from datetime import date, timedelta

import pandas as pd
import pytest

from crudelab import formula as fx
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations

GROUPS = {"OECD 庫存（IEA）": 14, "OPEC+ 執行（IEA 口徑）": 14, "產量口徑差（IEA − OPEC）": 11,
          "全球煉廠加工量（IEA）": 9, "俄羅斯出口（IEA）": 7, "非 OPEC 供應（IEA）": 9, "煉油毛利對照（IEA）": 4,
          "IEA 的修訂": 9}


def value(engine, code, day):
    return engine.compute(code).get(pd.Timestamp(day))


def test_month_avg_is_the_calendar_month_mean_stamped_on_the_first_and_skips_the_unfinished_month():
    days = pd.to_datetime(["2026-01-02", "2026-01-30", "2026-02-02", "2026-02-27", "2026-03-02"])
    x = pd.Series([10.0, 14.0, 20.0, 30.0, 99.0], index=days)
    out = fx.evaluate("month_avg(X)", {"X": x})
    assert out.to_dict() == {pd.Timestamp("2026-01-01"): 12.0, pd.Timestamp("2026-02-01"): 25.0}   # 3 月還沒過完：不出
    assert fx.evaluate("month_avg(X)", {"X": x.iloc[:0]}).empty
    assert fx.uses_window("month_avg(X)") and fx.calls("abs(month_avg(X))", "month_avg")
    assert not fx.calls("ma(X, 3)", "month_avg")
    with pytest.raises(fx.FormulaError):
        fx.evaluate("month_avg(K)", {"K": 3.0})                                  # 只能放序列或指標
    with pytest.raises(fx.FormulaError):
        fx.parse("month_avg(X, 2)")


def test_every_iea_indicator_is_declared_in_its_group_and_only_uses_iea_data_as_meant(cfg):
    """七組指標各有幾個；都不進綜合分數（新指標不改現有結果）；月均那兩個是月度的中間量。
    2026-12-29 起有一個權重 0 的候選信號（SIG_IEA_OECD_STOCKS）用到其中一個：只算、不參與合成，等回測。"""
    by_group: dict[str, int] = {}
    for ind in cfg.indicators.values():
        if ind.group in GROUPS:
            by_group[ind.group] = by_group.get(ind.group, 0) + 1
    assert by_group == GROUPS
    ours = {c for c, ind in cfg.indicators.items() if ind.group in GROUPS}
    assert not {s.code for s in cfg.signals.values() if s.input in ours and s.weight}
    assert {s.code for s in cfg.signals.values() if s.input in ours} == {"SIG_IEA_OECD_STOCKS"}
    for code in ("REF_NWE_MODEL_MAVG", "REF_SG_MODEL_MAVG"):
        assert cfg.indicators[code].hidden and cfg.frequency_of(code) == "monthly"
    assert cfg.frequency_of("REF_NWE_MODEL_VS_IEA") == "monthly"
    assert cfg.frequency_of("RM_NWE_COMPLEX_MARGIN") == "daily"
    assert cfg.frequency_of("IEA_OECD_STK_COVER") == "quarterly"                 # 月度庫存 ÷ 季度需求


def test_oecd_stock_indicators(session, cfg):
    """對三年同月均值的偏離、同比、可用天數（庫存 ÷ 當季需求）、商業 + 政府。數字是 IEA 2026-08 那期的。"""
    june = {2023: 2787.0, 2024: 2836.0, 2025: 2801.0, 2026: 2753.0}
    points = [Obs("IEA_STK_OECD_TOTAL", date(y, 6, 1), v, vintage=date(2026, 8, 12)) for y, v in june.items()]
    points += [Obs("IEA_GSTK_OECD_TOTAL", date(2025, 6, 1), 1245.0, vintage=date(2026, 8, 12)),
               Obs("IEA_GSTK_OECD_TOTAL", date(2026, 6, 1), 1012.0, vintage=date(2026, 8, 12)),
               Obs("IEA_STK_OECD_TOTAL", date(2026, 5, 1), 2760.0, vintage=date(2026, 8, 12)),
               Obs("IEA_DEM_OECD", date(2026, 4, 1), 44.7, vintage=date(2026, 8, 12))]
    write_observations(session, points, "iea_omr")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert value(engine, "IEA_OECD_STK", "2026-06-01") == 2753.0
    assert value(engine, "IEA_OECD_STK_VS_3Y", "2026-06-01") == pytest.approx(2753 - (2787 + 2836 + 2801) / 3)   # −55
    assert "2025-06-01" not in engine.compute("IEA_OECD_STK_VS_3Y").index          # 前三年不齊：不出
    assert value(engine, "IEA_OECD_STK_YOY", "2026-06-01") == -48.0
    assert value(engine, "IEA_OECD_STK_COVER", "2026-06-01") == pytest.approx(2753 / 44.7)   # 6 月庫存 ÷ 二季度需求
    assert value(engine, "IEA_OECD_STK_COVER", "2026-05-01") == pytest.approx(2760 / 44.7)   # 同一季度：同一個需求
    assert value(engine, "IEA_OECD_GSTK_YOY", "2026-06-01") == -233.0
    assert value(engine, "IEA_OECD_STK_ALL_YOY", "2026-06-01") == -48.0 - 233.0


def test_opec_plus_compliance_and_the_gap_between_iea_and_opec(session, cfg):
    """執行情況 = IEA 產量 − IEA 目標；口徑差 = IEA 產量 − OPEC 二手來源。月份對月份，不把別的月份的數拿來用。"""
    v = date(2026, 11, 13)
    write_observations(session, [Obs("IEA_CRUDE_PROD_SAUDI", date(2026, 9, 1), 8930.0, vintage=v),
                                 Obs("IEA_CRUDE_PROD_SAUDI", date(2026, 10, 1), 9990.0, vintage=v),
                                 Obs("IEA_TARGET_SAUDI", date(2026, 10, 1), 10480.0, vintage=v)], "iea_omr")
    write_observations(session, [Obs("CRUDE_PROD_SAUDI", date(2026, 10, 1), 9190.0, vintage=date(2026, 11, 11))],
                       "opec_momr")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert engine.compute("IEA_OVER_TARGET_SAUDI").to_dict() == {pd.Timestamp("2026-10-01"): -490.0}   # 9 月沒有目標
    assert engine.compute("IEA_VS_OPEC_PROD_SAUDI").to_dict() == {pd.Timestamp("2026-10-01"): 800.0}


def test_runs_exports_and_supply_growth(session, cfg):
    v = date(2026, 8, 12)
    points = []
    for code, last_year, this_year in [("IEA_RUNS_WORLD", 84.2, 81.1), ("IEA_RU_EXP_TOTAL", 7.4, 7.0),
                                       ("IEA_RU_EXP_CHINA", 2.1, 2.4), ("IEA_RU_EXP_INDIA", 2.2, 1.6),
                                       ("IEA_PROD_US", 20.8, 21.3), ("IEA_PROD_CANADA", 6.0, 6.2),
                                       ("IEA_PROD_BRAZIL", 3.8, 4.1), ("IEA_PROD_GUYANA", 0.7, 0.9),
                                       ("IEA_PROD_ARGENTINA", 0.9, 1.0)]:
        points += [Obs(code, date(2025, 7, 1), last_year, vintage=v), Obs(code, date(2026, 7, 1), this_year, vintage=v)]
    write_observations(session, points, "iea_omr")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert value(engine, "IEA_RUNS_WORLD_YOY", "2026-07-01") == pytest.approx(-3.1)
    assert value(engine, "IEA_RU_EXP_TOTAL_YOY", "2026-07-01") == pytest.approx(-0.4)
    assert value(engine, "IEA_RU_EXP_CHINA_INDIA", "2026-07-01") == pytest.approx(4.0)
    assert value(engine, "IEA_RU_EXP_CHINA_INDIA_SHARE", "2026-07-01") == pytest.approx(4.0 / 7.0 * 100)
    assert value(engine, "IEA_RU_EXP_INDIA_YOY", "2026-07-01") == pytest.approx(-0.6)
    assert value(engine, "IEA_PROD_US_YOY", "2026-07-01") == pytest.approx(0.5)
    assert value(engine, "IEA_PROD_AMERICAS5", "2026-07-01") == pytest.approx(33.5)
    assert value(engine, "IEA_PROD_AMERICAS5_YOY", "2026-07-01") == pytest.approx(33.5 - 32.2)


def test_model_margin_is_averaged_over_the_month_before_it_is_compared_with_ieas(session, cfg):
    """平台的日度毛利折成月均（記在當月 1 日）再減 IEA 那個月的毛利指標；還沒過完的月份、IEA 還沒有數的月份都不出。"""
    quotes = {"DATED_BRENT": 80.0, "NWE_NAPHTHA": 700.0, "NWE_EUROBOB": 800.0, "NWE_JET": 850.0,
              "NWE_DIESEL_10PPM": 820.0, "RDAM_HSFO_35": 450.0}
    points, day = [], date(2026, 6, 1)
    while day <= date(2026, 8, 5):                                   # 6、7 月整月，8 月只有幾天
        if day.weekday() < 5:
            bump = 2.0 if day.month == 7 and day.day > 15 else 0.0   # 7 月下半月原油貴 2 美元：月均毛利低 1 美元左右
            points += [Obs(code, day, price + (bump if code == "DATED_BRENT" else 0.0))
                       for code, price in quotes.items()]
        day += timedelta(days=1)
    write_observations(session, points, "manual")
    write_observations(session, [Obs("IEA_MARGIN_NWE_LS_CRK", date(2026, 6, 1), 9.5, vintage=date(2026, 8, 12)),
                                 Obs("IEA_MARGIN_NWE_LS_CRK", date(2026, 7, 1), 8.0, vintage=date(2026, 8, 12))],
                       "iea_omr")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    daily = engine.compute("RM_NWE_COMPLEX_MARGIN")
    june, july = daily["2026-06"].mean(), daily["2026-07"].mean()
    assert june - july == pytest.approx(2.0 * (daily["2026-07-16":"2026-07-31"].count() / daily["2026-07"].count()))
    assert engine.compute("REF_NWE_MODEL_MAVG").to_dict() == pytest.approx(
        {pd.Timestamp("2026-06-01"): june, pd.Timestamp("2026-07-01"): july})      # 8 月沒過完：不出
    assert engine.compute("REF_NWE_MODEL_VS_IEA").to_dict() == pytest.approx(
        {pd.Timestamp("2026-06-01"): june - 9.5, pd.Timestamp("2026-07-01"): july - 8.0})


def test_month_avg_with_a_parameter_and_monthly_indicators_inside_formulas(session, cfg):
    """兩條引擎規則：
    - month_avg 的結果記在每月 1 日；1 日是周末時輸入裡沒有這一天，和參數相乘不能因此整月沒有結果
    - 公式裡引用月度「指標」（一期一個數）時和引用月度序列一樣：只用於自己那一期，日度的數整個月都對得上"""
    import copy

    import pandas as pd

    from crudelab.indicators import IndicatorEngine
    from crudelab.ingest import Obs, write_observations
    from crudelab.schema import IndicatorDef
    days = pd.bdate_range("2026-07-01", "2026-09-10")                    # 2026-08-01 是周六
    write_observations(session, [Obs("BRENT_M1", d.date(), 80.0 + d.month) for d in days], "manual")
    session.commit()
    mine = copy.copy(cfg)
    mine.indicators = {**cfg.indicators,
                       "T_MAVG": IndicatorDef(code="T_MAVG", name_zh="月均", module="spread", unit="USD/bbl",
                                              formula="month_avg(BRENT_M1)"),
                       "T_MAVG_T": IndicatorDef(code="T_MAVG_T", name_zh="月均（噸）", module="spread", unit="USD/t",
                                                formula="month_avg(BRENT_M1) * BBL_PER_T_GASOIL"),
                       "T_VS_MAVG": IndicatorDef(code="T_VS_MAVG", name_zh="對月均", module="spread", unit="USD/bbl",
                                                 formula="BRENT_M1 - T_MAVG")}
    engine = IndicatorEngine(session, mine)
    assert {str(d.date()): v for d, v in engine.compute("T_MAVG").items()} == {"2026-07-01": 87.0, "2026-08-01": 88.0}
    per_tonne = engine.compute("T_MAVG_T")
    assert [str(d.date()) for d in per_tonne.index] == ["2026-07-01", "2026-08-01"]     # 8 月 1 日是周六也在
    assert per_tonne.iloc[-1] == pytest.approx(88.0 * 7.45)
    gap = engine.compute("T_VS_MAVG")
    assert len(gap) == len(days[days < "2026-09-01"]) and set(gap.round(6)) == {0.0}    # 7、8 月每天都有；9 月沒有月均
