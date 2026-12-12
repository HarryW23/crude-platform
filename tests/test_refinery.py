from datetime import date

import pytest

from crudelab.indicators import IndicatorEngine, Scenario
from crudelab.ingest import Obs, write_observations
from crudelab.refinery import breakdown

DAY = date(2026, 9, 1)
# 山東地煉模型用到的全部價格。丙烯是 CFR 中國（美元/噸），模型裡折成人民幣含稅價：900 × 5 × 1.13 = 5085
SD_PRICES = {"BRENT_M1": 100, "USDCNY": 5, "SD_GASOLINE_92": 8200, "SD_DIESEL_0_BZ": 7000, "SD_LPG": 4800,
             "PROPYLENE_CFR_CHINA": 900, "SD_PETCOKE": 2400, "SD_BITUMEN_HAIYUN": 3600, "SD_RESID_HS": 3200}
SD_REVENUE = 0.30 * 8200 + 0.40 * 7000 + 0.05 * 4800 + 0.04 * 5085 + 0.07 * 2400 + 0.06 * 3600 + 0.04 * 3200
SD_CT = 0.30 * 2109.76 + 0.40 * 1411.2


def put(session, values: dict[str, float]):
    write_observations(session, [Obs(code, DAY, v) for code, v in values.items()], "manual")
    session.commit()


def test_benchmark_margin_matches_hand_calculation(session, cfg):
    put(session, {"DUBAI_CASH": 70, "SG_NAPHTHA": 66, "SG_GASOLINE_92": 80, "SG_JET_KERO": 88,
                  "SG_GASOIL_10PPM": 90, "SG_HSFO_380": 400,
                  "TD3C_WS": 60, "FFA_TD3C_WS_M1": 50, "FFA_TD3C_USD_M1": 10})
    engine = IndicatorEngine(session, cfg)
    # 迪拜現貨是離岸價：原料成本要加中東運費（點數 60 × 基準費率 10 ÷ 50 × 100 = 20 美元/噸 → 12 美元/噸 ÷ 7.33 桶/噸）
    freight = 60 / 100 * (10 / 50 * 100) / engine.value_at("BBL_PER_T_ARAB_LIGHT", DAY)
    assert engine.compute("FRT_TD3C_BBL").iloc[0] == pytest.approx(freight) and 1 < freight < 2
    expected = 0.07 * 66 + 0.22 * 80 + 0.14 * 88 + 0.36 * 90 + 0.14 * 400 / 6.35 - 70 - freight
    assert engine.compute("RM_SG_COMPLEX_MARGIN").iloc[0] == pytest.approx(expected)
    simple = engine.compute("RM_SG_SIMPLE_MARGIN").iloc[0]
    assert engine.compute("RM_SG_SIMPLE_FEED").iloc[0] == pytest.approx(70 + freight) and simple < expected
    assert "RM_SG_COMPLEX_GROSS" not in cfg.indicators                  # 沒有稅和成本項時不重複列出


def test_china_fuel_margin_matches_hand_calculation(session, cfg):
    put(session, SD_PRICES)
    engine = IndicatorEngine(session, cfg)
    spec = cfg.refineries["CN_FUEL_SD"]

    feed = 100 * 5 * 7.33 * 1.0 * 1.13 + 40                             # Brent 100 美元 × 匯率 5
    revenue, consumption_tax = SD_REVENUE, SD_CT
    vat = (revenue - feed) / 1.13 * 0.13
    surcharge = (consumption_tax + vat) * 0.12
    margin = revenue - feed - consumption_tax - vat - surcharge - 200

    result = breakdown(engine, spec, DAY)
    got = {c["label"]: c["value"] for c in result["components"]}
    assert got == pytest.approx({"產品總收入": revenue, "原料總成本": feed, "產品收入 − 原料成本": revenue - feed,
                                 "消費稅": consumption_tax, "增值稅": vat, "城建及教育附加": surcharge,
                                 "加工費": 200, "毛利": margin})
    signed = sum(c["sign"] * c["value"] for c in result["components"] if c["category"] not in ("subtotal", "total"))
    assert signed == pytest.approx(margin)                              # 拆解各項加總等於毛利
    gasoline = result["products"][0]
    assert gasoline["price"] == pytest.approx(8200) and gasoline["weight"] == 0.30
    assert gasoline["consumption_tax"] == 2109.76 and result["products"][2]["consumption_tax"] is None


def test_model_reports_what_is_missing(session, cfg):
    put(session, {"BRENT_M1": 100, "USDCNY": 5, "SD_GASOLINE_92": 8200})
    engine = IndicatorEngine(session, cfg)
    summary = engine.summary(cfg.refineries["CN_FUEL_SD"].margin)
    assert summary["status"] == "missing_data"
    assert summary["missing_series"] == ["SD_DIESEL_0_BZ", "SD_LPG", "PROPYLENE_CFR_CHINA", "SD_PETCOKE",
                                         "SD_BITUMEN_HAIYUN", "SD_RESID_HS"]
    assert "RM_CN_FUEL_SD_Y_GASOLINE" in summary["unverified_parameters"]
    partial = breakdown(engine, cfg.refineries["CN_FUEL_SD"], DAY)
    assert partial["products"][0]["value"] == pytest.approx(0.30 * 8200) and partial["products"][1]["value"] is None
    assert partial["components"][-1]["value"] is None                   # 毛利不會用不完整的數據硬算


def test_yield_scenario_changes_margin(loaded, cfg):
    spec = cfg.refineries["CN_FUEL_SD"]
    base = IndicatorEngine(loaded, cfg)
    day = base.compute(spec.margin).index[-1].date()
    shifted = IndicatorEngine(loaded, cfg, scenario=Scenario({"RM_CN_FUEL_SD_Y_GASOLINE": 0.32,
                                                              "RM_CN_FUEL_SD_Y_DIESEL": 0.38}))
    b, s = breakdown(base, spec, day), breakdown(shifted, spec, day)
    price = {p["code"]: p["price"] for p in b["products"]}
    assert s["components"][0]["value"] - b["components"][0]["value"] == pytest.approx(
        0.02 * price["GASOLINE"] - 0.02 * price["DIESEL"])
    assert s["components"][-1]["value"] != b["components"][-1]["value"]


def test_yields_cannot_add_up_to_more_than_one_after_an_edit(session, cfg):
    """配置載入時查過收率之和；後台改參數、試算時也要查，否則產品比原料多、毛利虛高卻看不出來。"""
    from crudelab import parameters
    with pytest.raises(parameters.ParameterError, match="收率之和是 1.150，超過 1"):
        parameters.set_value(session, "RM_CN_FUEL_SD_Y_DIESEL", 0.59)           # 0.30 + 0.59 + 其餘 0.26
    with pytest.raises(parameters.ParameterError, match="0 和 1 之間"):
        parameters.set_value(session, "RM_CN_FUEL_SD_Y_DIESEL", -0.1)
    parameters.set_value(session, "RM_CN_FUEL_SD_Y_GASOLINE", 0.20)            # 先調低一個
    parameters.set_value(session, "RM_CN_FUEL_SD_Y_DIESEL", 0.47)              # 再調高另一個：合計 0.93
    parameters.set_value(session, "RM_CN_FUEL_SD_C_OPEX", 350)                 # 不是收率的參數不受影響

    put(session, SD_PRICES)
    spec = cfg.refineries["CN_FUEL_SD"]
    assert breakdown(IndicatorEngine(session, cfg), spec, DAY)["problems"] == []
    over = IndicatorEngine(session, cfg, scenario=Scenario({"RM_CN_FUEL_SD_Y_LPG": 0.40,
                                                            "RM_CN_FUEL_SD_S_CRUDE": 0.9}))
    assert breakdown(over, spec, DAY)["problems"] == [
        "產品收率之和是 1.280，超過 1：產品比原料還多，毛利虛高",
        "原料配比之和是 0.900，不等於 1：原料成本不是一噸（桶）原料的成本"]


def test_nwe_naphtha_uses_its_own_barrel_factor(session, cfg):
    put(session, {"NWE_NAPHTHA": 623, "BRENT_M1": 65})
    assert IndicatorEngine(session, cfg).compute("CRK_NWE_NAPHTHA").iloc[0] == pytest.approx(623 / 8.9 - 65)


def _two_days(session, later: dict[str, float]):
    """24 個交易日的數據：前 23 天都一樣，最後一天換成 later 裡的價格。回傳（第一天, 最後一天）。"""
    from datetime import timedelta
    base = SD_PRICES
    days = [DAY + timedelta(days=i) for i in range(24)]
    write_observations(session, [Obs(code, d, later.get(code, v) if d == days[-1] else v)
                                 for d in days for code, v in base.items()], "manual")
    session.commit()
    return days[0], days[-1]


def test_margin_at_purchase_time_uses_the_crude_cost_of_a_month_ago(session, cfg):
    """按採購時點的毛利：原料成本取 22 個交易日之前的，增值稅和附加跟著重算，其餘不變。"""
    spec = cfg.refineries["CN_FUEL_SD"]
    assert spec.margin_lagged == "RM_CN_FUEL_SD_MARGIN_LAGGED" and cfg.refineries["SG_COMPLEX"].margin_lagged is None
    _first, last = _two_days(session, {"BRENT_M1": 120})                       # 最後一天原油大漲
    engine = IndicatorEngine(session, cfg)
    revenue, consumption_tax = SD_REVENUE, SD_CT

    def margin(sc):
        feed = sc * 7.33 * 1.13 + 40
        vat = (revenue - feed) / 1.13 * 0.13
        return revenue - feed - consumption_tax - vat - (consumption_tax + vat) * 0.12 - 200

    assert engine.value_at(spec.margin, last) == pytest.approx(margin(600))           # 當天口徑：馬上吃到漲價
    assert engine.value_at(spec.margin_lagged, last) == pytest.approx(margin(500))    # 採購時點：加工的還是便宜油
    assert len(engine.compute(spec.margin_lagged)) == 2                               # 前 22 天沒有更早的成本，不出值


def test_attribution_adds_up_to_the_margin_change(session, cfg):
    from crudelab.refinery import attribution
    spec = cfg.refineries["CN_FUEL_SD"]
    first, last = _two_days(session, {"BRENT_M1": 104, "SD_GASOLINE_92": 8500, "SD_DIESEL_0_BZ": 6900})
    engine = IndicatorEngine(session, cfg)
    result = attribution(engine, spec, first, last)
    effects = {r["label"]: r["effect"] for r in result["rows"]}
    assert effects["汽油"] == pytest.approx(0.30 * 300) and effects["柴油"] == pytest.approx(-0.40 * 100)
    assert effects["原油（按 Brent 估算）"] == pytest.approx(-20 * 7.33 * 1.13)             # 成本漲 = 毛利跌
    assert effects["石油焦"] == 0 and effects["加工費"] == 0
    assert result["change"] == pytest.approx(engine.value_at(spec.margin, last) - engine.value_at(spec.margin, first))
    assert sum(effects.values()) == pytest.approx(result["change"])                   # 各項相加等於毛利變化
    gasoline = result["rows"][0]
    assert gasoline["price_effect"] == pytest.approx(90) and gasoline["weight_effect"] == 0


def test_attribution_api(sites, session):
    first, last = _two_days(session, {"SD_GASOLINE_92": 8500})
    front = sites["front"]
    got = front.get("/api/refineries/CN_FUEL_SD/attribution?days=20").json()
    from datetime import timedelta
    assert (got["start"], got["end"]) == (str(first + timedelta(days=3)), str(last))     # 20 天前最近的一天
    assert got["change"] == pytest.approx(sum(r["effect"] for r in got["rows"]))
    assert front.get("/api/refineries/CN_FUEL_SD/attribution?days=300").status_code == 400     # 歷史不夠
    assert front.get("/api/refineries/NOPE/attribution").status_code == 404
    detail = front.get("/api/refineries/CN_FUEL_SD").json()
    assert detail["feed_lag"] == 22 and len(detail["history_lagged"]) == 2
    assert detail["margin_lagged"]["status"] == "ok"


def test_longzhong_profit_is_shown_next_to_the_model_but_feeds_no_signal(session, cfg):
    """隆眾的周度地煉利潤只作對照：有「平台 − 隆眾」的差，但不進任何方向信號。
    隆眾是上周五到本周四的均值、記在周日：平台這邊取同一周的均值去比，不是周日那一天的值。"""
    from datetime import timedelta
    friday = date(2026, 9, 4)
    assert friday.weekday() == 4
    days = [friday + timedelta(days=i) for i in range(9)]                 # 周五到下周六：最後兩天是沒過完的一周
    write_observations(session, [Obs(code, d, v + (i * 10 if code == "SD_GASOLINE_92" else 0))
                                 for i, d in enumerate(days) for code, v in SD_PRICES.items()], "manual")
    sunday = friday + timedelta(days=9)
    write_observations(session, [Obs("LZ_SD_TEAPOT_PROFIT", sunday, -364.46)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    margins = engine.compute("RM_CN_FUEL_SD_MARGIN")
    week = margins[(margins.index >= str(friday)) & (margins.index <= str(friday + timedelta(days=6)))]
    assert len(week) == 7
    gap = engine.compute("REF_SD_MODEL_VS_LZ")
    assert list(gap.index.date) == [sunday]                               # 只在隆眾有數的周日；沒過完的那周不出
    assert gap.iloc[0] == pytest.approx(week.mean() + 364.46)
    assert gap.iloc[0] != pytest.approx(margins[str(days[-1])] + 364.46)
    assert not [s.code for s in cfg.signals.values() if s.input.startswith("REF_SD_")]


def test_week_avg_fri_thu_formula():
    import pandas as pd

    from crudelab import formula as fx
    idx = pd.date_range("2026-09-04", periods=10)                         # 周五 09-04 到下周日 09-13
    x = pd.Series(range(10), index=idx, dtype=float)
    got = fx.evaluate("week_avg_fri_thu(x)", {"x": x})
    assert got.to_dict() == {pd.Timestamp("2026-09-13"): 3.0}            # 0..6 的均值，記在周日；後面三天的周沒過完


def test_weekly_average_indicator_counts_as_weekly(cfg):
    """折成周度的對照指標一周一個數：頻率要算周度，不然剛出的周值過幾天就被按日度的期限當成太舊。"""
    assert cfg.frequency_of("RM_CN_FUEL_SD_MARGIN") == "daily"
    assert cfg.frequency_of("REF_SD_MODEL_WEEK") == cfg.frequency_of("REF_SD_MODEL_VS_LZ") == "weekly"


def test_model_shows_the_industry_reference_next_to_its_own_margin(sites, session, cfg):
    """山東地煉模型的假設還沒核實：頁面並排顯示隆眾的綜合利潤，水平以它為準。"""
    assert cfg.refineries["CN_FUEL_SD"].definition.reference == "REF_SD_PROFIT_LZ"
    write_observations(session, [Obs("LZ_SD_TEAPOT_PROFIT", DAY, -364.46)], "manual")
    session.commit()
    detail = sites["front"].get("/api/refineries/CN_FUEL_SD").json()
    ref = detail["reference"]
    assert ref["code"] == "REF_SD_PROFIT_LZ" and ref["summary"]["last_value"] == pytest.approx(-364.46)
    assert "隆眾" in ref["note"] and detail["history_reference"] == [{"date": str(DAY), "value": -364.46}]
    plain = sites["front"].get("/api/refineries/SG_COMPLEX").json()
    assert plain["reference"] is None and plain["history_reference"] == []


def test_reference_must_be_an_indicator_in_the_models_unit(cfg):
    from crudelab.config import _validate
    spec = cfg.refineries["CN_FUEL_SD"]
    good = spec.definition
    try:
        for bad, message in (("NOPE", "reference NOPE 不是指標"), ("CRK_US_321", "單位是 USD/bbl")):
            object.__setattr__(spec, "definition", good.model_copy(update={"reference": bad}))
            assert any(message in e for e in _validate(cfg))
    finally:
        object.__setattr__(spec, "definition", good)        # cfg 是共用的，改完放回去
    assert not _validate(cfg)


def test_breakdown_shows_the_prices_the_margin_actually_used(session, cfg):
    """真實數據裡各個價格不是同一天更新的：隆眾的現貨周末也報、期貨不報，石油焦有時隔幾天才報。
    毛利會沿用最近幾天的價格算；拆解要顯示同一個數（並註明是哪一天的），不能毛利有結果、明細卻是空的。"""
    from datetime import timedelta

    from crudelab.refinery import attribution
    friday, sunday, monday = DAY + timedelta(days=3), DAY + timedelta(days=5), DAY + timedelta(days=6)
    assert (friday.weekday(), monday.weekday()) == (4, 0)
    spot = {"SD_GASOLINE_92": 8200, "SD_DIESEL_0_BZ": 7000, "SD_LPG": 4800}
    # 現貨周日也報；石油焦周五之後沒報；期貨周一才有
    obs = [Obs(code, d, v + i * 10) for code, v in spot.items() for i, d in enumerate((DAY, friday, sunday))]
    obs += [Obs("SD_PETCOKE", DAY, 2400), Obs("SD_PETCOKE", friday, 2450)]
    obs += [Obs(code, d, v) for code, v in (("BRENT_M1", 100), ("USDCNY", 5), ("SD_BITUMEN_HAIYUN", 3600),
                                            ("PROPYLENE_CFR_CHINA", 900), ("SD_RESID_HS", 3200))
            for d in (DAY, friday, monday)]
    write_observations(session, obs, "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    spec = cfg.refineries["CN_FUEL_SD"]
    margin = engine.value_at(spec.margin, monday)
    assert margin is not None                                            # 周一：現貨沿用周日的，石油焦沿用周五的

    result = breakdown(engine, spec, monday)
    lines = {p["code"]: p for p in result["products"]}
    assert (lines["GASOLINE"]["price"], lines["GASOLINE"]["date"]) == (pytest.approx(8220), str(sunday))
    assert (lines["PETCOKE"]["price"], lines["PETCOKE"]["date"]) == (pytest.approx(2450), str(friday))
    assert (lines["ASPHALT"]["price"], lines["ASPHALT"]["date"]) == (pytest.approx(3600), str(monday))
    assert all(c["value"] is not None for c in result["components"])
    revenue = next(c["value"] for c in result["components"] if c["category"] == "revenue")
    assert sum(p["value"] for p in result["products"]) == pytest.approx(revenue)        # 明細加起來等於合計
    signed = sum(c["sign"] * c["value"] for c in result["components"] if c["category"] not in ("subtotal", "total"))
    assert signed == pytest.approx(margin)

    moved = attribution(engine, spec, DAY, monday)
    assert all(r["effect"] is not None for r in moved["rows"])
    assert sum(r["effect"] for r in moved["rows"]) == pytest.approx(moved["change"])

    tree = engine.trace(spec.margin, monday)                                           # 計算追溯同樣不留空節點
    gasoline = next(c for c in next(c for c in tree["children"] if c["code"] == spec.revenue)["children"]
                    if c["code"] == "RM_CN_FUEL_SD_REV_GASOLINE")
    assert gasoline["value"] == pytest.approx(0.30 * 8220) and f"沿用 {sunday} 的值" in gasoline["note"]

    def empty(node):
        return node.get("value") is None or any(empty(c) for c in node.get("children", []))
    assert not empty(tree)


def test_yield_check_looks_at_the_period_the_new_value_covers(session):
    """補錄歷史版本時查的是那段歷史：新值只管到這個參數的下一個版本為止，期間別的產品換版本也要算進去。"""
    from crudelab import parameters
    set_value = parameters.set_value
    # 現在：汽油 0.30、柴油 0.40、其餘（液化氣、丙烯、石油焦、瀝青、油漿）0.26，合計 0.96
    set_value(session, "RM_CN_FUEL_SD_Y_GASOLINE", 0.25, date(2027, 1, 1))       # 明年起汽油降到 0.25
    set_value(session, "RM_CN_FUEL_SD_Y_DIESEL", 0.47, date(2027, 1, 1))         # 同一天柴油升到 0.47：合計 0.98，可以
    with pytest.raises(parameters.ParameterError, match="收率之和是 1.080，超過 1"):
        set_value(session, "RM_CN_FUEL_SD_Y_DIESEL", 0.52, date(2026, 6, 1))     # 2026-06 起就升：那時汽油還是 0.30
    # 補一段早就過去的歷史（2020 年柴油 0.43）：只管到下一個版本（2027-01-01）之前，期間合計 0.99，可以
    set_value(session, "RM_CN_FUEL_SD_Y_DIESEL", 0.43, date(2020, 1, 1))
    # 汽油補一段歷史 0.33：2019 年合計 0.99 沒問題，但 2020 年柴油是 0.43，合計 1.02，那段歷史裡超了
    with pytest.raises(parameters.ParameterError, match="收率之和（2020-01-01 起）是 1.020"):
        set_value(session, "RM_CN_FUEL_SD_Y_GASOLINE", 0.33, date(2019, 1, 1))
    set_value(session, "RM_CN_FUEL_SD_Y_GASOLINE", 0.31, date(2019, 1, 1))       # 0.31：2020 年起合計正好 1.00，可以
    values = {v.valid_from: v.value for v in parameters.effective_versions(session, "RM_CN_FUEL_SD_Y_GASOLINE")}
    assert values == {date(1900, 1, 1): 0.30, date(2019, 1, 1): 0.31, date(2027, 1, 1): 0.25}


def test_slurry_uses_bitumen_before_the_resid_price_starts(session, cfg):
    """油漿按山東渣油算，渣油 2022-04 才有報價：之前用瀝青 × 0.95 頂替，模型照樣出數；
    有報價之後照常用渣油，缺數照常沒有結果（不回頭用瀝青補）。"""
    from datetime import timedelta
    spec = cfg.refineries["CN_FUEL_SD"]
    later = DAY + timedelta(days=1)
    gap = DAY + timedelta(days=30)                                       # 超過 ffill_limit
    prices = {k: v for k, v in SD_PRICES.items() if k != "SD_RESID_HS"}
    write_observations(session, [Obs(code, d, v) for d in (DAY, later, gap) for code, v in prices.items()]
                       + [Obs("SD_RESID_HS", later, 3200)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    revenue = engine.compute(spec.revenue)
    assert revenue[str(DAY)] == pytest.approx(SD_REVENUE - 0.04 * 3200 + 0.04 * 0.95 * 3600)   # 還沒有渣油報價
    assert revenue[str(later)] == pytest.approx(SD_REVENUE)
    assert str(gap) not in revenue.index

    result = breakdown(engine, spec, DAY)
    slurry = next(p for p in result["products"] if p["code"] == "SLURRY")
    assert slurry["price"] == pytest.approx(0.95 * 3600)
    assert sum(p["value"] for p in result["products"]) == pytest.approx(result["components"][0]["value"])


def test_before_start_formula():
    import pandas as pd

    from crudelab import formula as fx
    idx = pd.date_range("2026-01-01", periods=4)
    x = pd.Series([None, 2.0, None, 4.0], index=idx)
    assert fx.evaluate("before_start(x, 0)", {"x": x}).tolist()[:2] == [0.0, 2.0]
    assert pd.isna(fx.evaluate("before_start(x, 0)", {"x": x}).iloc[2])           # 開始之後的缺數不補
    assert fx.evaluate("before_start(x, 0)", {"x": pd.Series([None] * 4, index=idx, dtype=float)}).tolist() == [0.0] * 4
    y = pd.Series([10.0, 20.0, 30.0, 40.0], index=idx)
    assert fx.evaluate("before_start(x, 0.5 * y)", {"x": x, "y": y}).tolist()[:2] == [5.0, 2.0]   # 之前用另一條頂替
    unit = {"x": (("CNY", 1), ("t", -1)), "y": (("USD", 1), ("t", -1))}.__getitem__
    with pytest.raises(fx.FormulaError, match="before_start 的兩個參數單位不同"):
        fx.infer_unit("before_start(x, y)", unit)


def test_breakdown_stays_on_one_day_when_products_stop_reporting(session, cfg):
    """長假：產品停報超過沿用上限、原油照常交易。那天沒有毛利，拆解退回最近一個有毛利的日子，
    各項都取那一天的（原料不能是今天的、毛利是幾天前的），寫明是哪一天，加起來仍等於毛利。"""
    from datetime import timedelta
    spec = cfg.refineries["CN_FUEL_SD"]
    limit = spec.definition.ffill_limit
    obs = [Obs(code, DAY, v) for code, v in (("SD_GASOLINE_92", 8200), ("SD_DIESEL_0_BZ", 7000), ("SD_LPG", 4800),
                                             ("SD_PETCOKE", 2400), ("SD_BITUMEN_HAIYUN", 3600),
                                             ("PROPYLENE_CFR_CHINA", 900), ("SD_RESID_HS", 3200))]
    obs += [Obs(code, DAY + timedelta(days=i), v + i) for code, v in (("BRENT_M1", 100), ("USDCNY", 5))
            for i in range(limit * 5)]                                   # 原油、匯率每天都有
    write_observations(session, obs, "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    margins = engine.compute(spec.margin)
    last = margins.index[-1].date()
    later = last + timedelta(days=1)
    assert later < DAY + timedelta(days=limit * 5 - 1)       # later 那天原油有價，產品超過沿用上限：沒有毛利
    result = breakdown(engine, spec, later)
    assert result["date"] == str(last)
    values = {c["category"]: c["value"] for c in result["components"]}
    signed = sum(c["sign"] * c["value"] for c in result["components"] if c["category"] not in ("subtotal", "total"))
    assert signed == pytest.approx(values["total"]) == pytest.approx(float(margins.iloc[-1]))
    assert sum(f["value"] for f in result["feeds"]) == pytest.approx(
        next(c["value"] for c in result["components"] if c["category"] == "feed"))
