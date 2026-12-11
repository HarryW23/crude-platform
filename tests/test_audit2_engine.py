"""第二份審計報告（2026-12-11）的回歸測試：指標引擎、煉廠計算、換月（#8–#14）。"""
from datetime import date, timedelta

import pytest
from test_refinery import SD_PRICES

from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, write_observations
from crudelab.refinery import attribution, breakdown


def test_breakdown_over_a_long_holiday_uses_one_date_for_every_line(session, cfg):
    """#8：國內長假成品油停報、Brent 照常交易。假期後段毛利沿用的是幾天前算出來的那個數：
    拆解的每一項都要取那一天的，不能原料取今天、毛利取前幾天、收入是空的。"""
    last = date(2026, 9, 30)
    days = [last + timedelta(days=i) for i in range(0, 14)]
    obs = [Obs(code, d, v) for code, v in SD_PRICES.items() for d in (date(2026, 9, 1), last)]
    obs += [Obs(code, d, v + i) for code, v in (("BRENT_M1", 100), ("USDCNY", 5)) for i, d in enumerate(days) if i]
    write_observations(session, obs, "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    spec = cfg.refineries["CN_FUEL_SD"]
    on = days[12]                                # 10 月 12 日：成品油停報 12 天，毛利最後一個數是 10 月 10 日的
    assert engine.value_at(spec.margin, on) is None
    margin, used = engine.value_asof(spec.margin, on, spec.definition.ffill_limit)
    assert margin is not None and last < used < on

    result = breakdown(engine, spec, on)
    assert result["basis_date"] == str(used)
    assert all(c["value"] is not None for c in result["components"])
    revenue = next(c["value"] for c in result["components"] if c["category"] == "revenue")
    assert sum(p["value"] for p in result["products"]) == pytest.approx(revenue)
    signed = sum(c["sign"] * c["value"] for c in result["components"] if c["category"] not in ("subtotal", "total"))
    assert signed == pytest.approx(margin)
    feed = next(c["value"] for c in result["components"] if c["category"] == "feed")
    assert feed == pytest.approx(engine.value_at(spec.feed, used))

    moved = attribution(engine, spec, date(2026, 9, 1), on)
    assert sum(r["effect"] for r in moved["rows"]) == pytest.approx(moved["change"])


def test_ranged_shift_on_a_daily_indicator_that_uses_a_monthly_price(session, cfg):
    """#9：OUT_ARAB_LIGHT 每天有值，只是引用了月度官價。6 月 15–28 日加 10 美元：區間裡每天 +10，區間外不動
    （原來被當成月度序列按天數折算，整個 6 月每天都 +4.67）。"""
    from crudelab.indicators import RangedShift, Scenario
    days = [date(2026, 6, d) for d in range(1, 31)]
    obs = [Obs(code, d, 80.0) for code in ("OMAN_M1", "DUBAI_CASH") for d in days]
    obs.append(Obs("ARAB_LIGHT_OSP_ASIA", date(2026, 6, 1), 2.0))
    write_observations(session, obs, "manual")
    session.commit()
    base = IndicatorEngine(session, cfg).compute("OUT_ARAB_LIGHT")
    assert len(base) == 30
    ranged = (RangedShift("OUT_ARAB_LIGHT", date(2026, 6, 15), date(2026, 6, 28), 10.0),)
    moved = IndicatorEngine(session, cfg, scenario=Scenario(ranged=ranged)).compute("OUT_ARAB_LIGHT")
    diff = (moved - base).round(6)
    assert set(diff[diff.index.day.isin(range(15, 29))]) == {10.0}
    assert set(diff[~diff.index.day.isin(range(15, 29))]) == {0.0}


def test_month_avg_times_a_parameter_keeps_months_that_start_on_a_weekend(session, cfg):
    """#10：month_avg 記在每月 1 日。2025-02-01、03-01 是周六：乘上參數後那兩個月不能消失。"""
    import copy

    from crudelab.schema import IndicatorDef
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(120)]
    write_observations(session, [Obs("BRENT_M1", d, 70.0) for d in days if d.weekday() < 5], "manual")
    session.commit()
    mine = copy.copy(cfg)
    mine.indicators = {**cfg.indicators, "T_MAVG": IndicatorDef(
        code="T_MAVG", name_zh="x", module="spread", unit="USD/t", formula="month_avg(BRENT_M1) * BBL_PER_T_GASOIL")}
    values = IndicatorEngine(session, mine).compute("T_MAVG")
    assert [str(d.date()) for d in values.index] == ["2025-01-01", "2025-02-01", "2025-03-01"]
    assert set(values.round(6)) == {round(70.0 * 7.45, 6)}


def test_roll_dates_include_a_roll_on_the_start_day(cfg):
    """#12：起始日正好是換月日（或換月前的周末）時，那一次換月不能漏。"""
    from crudelab import contracts as c
    for curve in cfg.curves.values():
        rule = c.roll_of(curve)
        days = c.roll_dates(rule, date(2026, 1, 1), date(2027, 6, 30))
        assert len(days) >= 12, curve.code
        for day in days[1:4]:
            assert c.roll_dates(rule, day, day) == [day], curve.code
            assert day in c.roll_dates(rule, day - timedelta(days=2), day + timedelta(days=5)), curve.code


def test_a_parameter_version_that_starts_in_the_future_is_not_the_latest_value(session, cfg):
    """#13：只由參數算出來的指標（消費稅），錄了一個明年才生效的稅率：現在的「最新值」還是今天生效的那一版。"""
    from crudelab.models import ParameterVersion
    engine = IndicatorEngine(session, cfg)
    code = "RM_CN_FUEL_SD_CT"
    now = engine.summary(code)["last_value"]
    assert now is not None
    future = date.today() + timedelta(days=200)
    for key in ("CN_CT_GASOLINE", "CN_CT_DIESEL"):
        session.add(ParameterVersion(key=key, value=9999.0, valid_from=future, created_by="t", note="明年起"))
    session.commit()
    summary = IndicatorEngine(session, cfg).summary(code)
    assert summary["last_value"] == pytest.approx(now) and summary["forecast_until"] == future.isoformat()


def test_stock_cover_reports_the_missing_period_by_month(session, cfg, monkeypatch):
    """#40 和已知的小毛病：OECD 庫存可用天數 = 月度庫存 ÷ 季度需求，一個月一個數。需求有預測、庫存還沒出時，
    提示要說「哪個月還不能算」，不是「4 季度還不全」。"""
    v = date(2026, 11, 12)
    points = [Obs("IEA_STK_OECD_TOTAL", date(2026, m, 1), 2750.0 + m, vintage=v) for m in (7, 8, 9)]
    points += [Obs("IEA_DEM_OECD", date(2026, m, 1), 45.0, vintage=v) for m in (7, 10)]
    points += [Obs("IEA_DEM_OECD", date(2027, 1, 1), 45.5, vintage=v)]
    write_observations(session, points, "iea_omr")
    session.commit()
    monkeypatch.setattr(IndicatorEngine, "_today", lambda self: date(2026, 11, 20))
    engine = IndicatorEngine(session, cfg)
    assert [str(d.date()) for d in engine.compute("IEA_OECD_STK_COVER").index] == ["2026-07-01", "2026-08-01",
                                                                                 "2026-09-01"]
    info = engine.estimate_info("IEA_OECD_STK_COVER")
    assert info["frequency"] == "monthly" and info["pending"]["period"] == "2026-11-01"
    assert "季度" not in info["pending"]["text"] and "2026 年 11 月" in info["pending"]["text"]
    assert [m["code"] for m in info["pending"]["missing"]] == ["IEA_STK_OECD_TOTAL"]
