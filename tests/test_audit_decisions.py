"""審計裡核實為真、但會改動現有數字的兩項（2026-12-05 他同意改）：
情境調整加在月度序列上按重疊天數折算；公允價值的因子過期就不出擬合值。"""
from datetime import date, timedelta

import pandas as pd

from crudelab import fair_value, signals
from crudelab.indicators import IndicatorEngine, RangedShift, Scenario, _overlap_share
from crudelab.ingest import Obs, write_observations

OPEC = "BAL_GLOBAL_S_OPEC"


def effect(session, cfg, *ranged) -> dict[str, float]:
    base = IndicatorEngine(session, cfg).compute(OPEC)
    scenario = Scenario(ranged=tuple(RangedShift(OPEC, *r) for r in ranged))
    diff = IndicatorEngine(session, cfg, scenario=scenario).compute(OPEC) - base
    return {str(ts.date())[:7]: round(float(v), 6) for ts, v in diff.items() if abs(v) > 1e-12}


def test_a_dated_adjustment_on_a_monthly_series_counts_the_days_it_covers(loaded, cfg):
    june, july = date(2026, 6, 1), date(2026, 7, 1)
    # 月中開始的 14 天中斷：以前影響是 0（區間裡沒有哪個月的 1 日）
    assert effect(loaded, cfg, (date(2026, 6, 15), date(2026, 6, 28), -0.3)) == {"2026-06": round(-0.3 * 14 / 30, 6)}
    # 6 月 2 日起 30 天：以前 6 月是 0、7 月卻扣了整月
    assert effect(loaded, cfg, (date(2026, 6, 2), july, -3.0)) == {"2026-06": round(-3.0 * 29 / 30, 6),
                                                                   "2026-07": round(-3.0 * 1 / 31, 6)}
    # 整月的調整不變；1 日開始的 14 天不再算成整月
    assert effect(loaded, cfg, (june, date(2026, 6, 30), -1.0)) == {"2026-06": -1.0}
    assert effect(loaded, cfg, (june, date(2026, 6, 14), -1.0)) == {"2026-06": round(-14 / 30, 6)}
    # 不寫結束日期 = 一直持續：開始的那個月按剩下的天數算，之後每個月都是整月
    opened = effect(loaded, cfg, (date(2026, 6, 16), None, -1.0))
    assert opened["2026-06"] == -0.5 and opened["2026-07"] == -1.0 and "2026-05" not in opened
    # 幾條調整各算各的，再相加
    both = effect(loaded, cfg, (june, date(2026, 6, 15), -1.0), (date(2026, 6, 16), date(2026, 6, 30), -2.0))
    assert both == {"2026-06": -1.5}


def test_overlap_share_for_quarters_and_daily_series_are_untouched(loaded, cfg):
    quarters = pd.DatetimeIndex(["2026-04-01", "2026-07-01"])
    share = _overlap_share(quarters, "quarterly", date(2026, 6, 1), date(2026, 7, 31))
    assert [round(float(v), 6) for v in share] == [round(30 / 91, 6), round(31 / 92, 6)]
    # 日度序列照舊：區間裡的每一天加減整個量，區間外不動
    ranged = (RangedShift("BRENT_M1", date(2026, 10, 20), date(2026, 10, 21), 5.0),)
    base = IndicatorEngine(loaded, cfg).series_values("BRENT_M1")
    moved = IndicatorEngine(loaded, cfg, scenario=Scenario(ranged=ranged)).series_values("BRENT_M1")
    changed = (moved - base)[(moved - base).abs() > 1e-12]
    assert set(changed.round(6)) == {5.0} and changed.index.min() >= pd.Timestamp("2026-10-20")
    assert changed.index.max() <= pd.Timestamp("2026-10-21")


def test_ranged_shift_on_a_daily_indicator_that_uses_a_monthly_price(loaded, cfg):
    """到岸成本、本月裝船價這類指標每天都有值，只是公式裡用了月度官價（頻率因此算月度）：
    分時段的調整照日度處理，區間內每天加足、區間外不動，不能按月攤薄到整個月。"""
    from crudelab.ingest import Obs, write_observations
    days = pd.bdate_range("2026-06-01", "2026-07-31")
    obs = [Obs(code, d.date(), 80.0) for code in ("OMAN_M1", "DUBAI_CASH") for d in days]
    obs += [Obs("ARAB_LIGHT_OSP_ASIA", date(2026, m, 1), 2.0) for m in (6, 7)]
    write_observations(loaded, obs, "manual")
    loaded.commit()
    assert cfg.frequency_of("OUT_ARAB_LIGHT") == "monthly"
    base = IndicatorEngine(loaded, cfg).compute("OUT_ARAB_LIGHT")["2026-06-01":"2026-07-31"]
    assert len(base) == len(days)
    start, end = date(2026, 6, 15), date(2026, 6, 28)
    ranged = (RangedShift("OUT_ARAB_LIGHT", start, end, 10.0),)
    moved = IndicatorEngine(loaded, cfg, scenario=Scenario(ranged=ranged)).compute("OUT_ARAB_LIGHT")[
        "2026-06-01":"2026-07-31"]
    diff = (moved - base).round(6)
    within = (diff.index >= pd.Timestamp(start)) & (diff.index <= pd.Timestamp(end))
    assert set(diff[within]) == {10.0} and set(diff[~within]) == {0.0}


def test_a_stale_factor_gives_no_fair_value(loaded, cfg):
    """因子（庫存）斷更很久之後，那些日子不再拿舊值算公允價值；因子還新鮮的日子不受影響。"""
    model = cfg.fair_values["BRENT_FV"]
    stocks = "STK_US_CRUDE_VS_5Y"
    limit = signals.stale_days(cfg, stocks)
    before = fair_value.aligned_frame(IndicatorEngine(loaded, cfg), cfg, model)
    last = before.index.max().date()
    assert before[stocks].notna().iloc[-1]                              # 演示數據裡庫存一直更新到最後
    # 之後 60 個工作日只有價格在更新，庫存沒有新數
    extra = [d for d in (last + timedelta(days=i) for i in range(1, 85)) if d.weekday() < 5][:60]
    write_observations(loaded, [Obs(code, d, 70.0 + i * 0.01 + (0.5 if code == "BRENT_M1" else 0))
                                for code in ("BRENT_M1", "BRENT_M3") for i, d in enumerate(extra)], "manual")
    loaded.commit()
    after = fair_value.aligned_frame(IndicatorEngine(loaded, cfg), cfg, model)
    assert after.loc[before.index, stocks].equals(before[stocks])       # 原來的日子一個數不變
    tail = after.loc[after.index > before.index.max(), stocks]
    kept = tail.dropna()
    assert 0 < len(kept) < len(tail)                                    # 剛斷的那幾周還沿用，過了期限就空
    newest = IndicatorEngine(loaded, cfg).values(stocks).dropna().index.max()
    assert (kept.index.max() - newest).days <= limit < (tail[tail.isna()].index.min() - newest).days
    fit = fair_value.fit_at(after, after.index.max(), model)
    assert fit.fair is None and any(stocks in r or "庫存" in r for r in fit.reasons)
