"""中國基本面（鋼聯數據終端導出的隆眾、海關、統計局數據）：月度數據歸到當月 1 日、質量單位、中國原油平衡表、運費。"""
from datetime import date, datetime

import pandas as pd
import pytest
from openpyxl import Workbook

from crudelab import formula as fx
from crudelab.imports import commit_batch, preview_file
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, load_points, to_series, write_observations
from crudelab.models import Series


def export(path, names, units, rows, frequency="月") -> bytes:
    """照終端導出的版式做一個表：首行「鋼聯數據」，然後指標名稱、單位、頻度三行，再是數據。"""
    wb = Workbook()
    ws = wb.active
    for row in (["钢联数据"], ["指标名称", *names], ["单位", *units], ["频度", *[frequency] * len(names)], *rows):
        ws.append(row)
    wb.save(path)
    return path.read_bytes()


def test_per_day_turns_a_monthly_total_into_a_daily_rate(cfg):
    x = pd.Series([310.0, 280.0, 300.0], index=pd.to_datetime(["2026-01-01", "2026-02-01", "2026-04-01"]))
    assert fx.evaluate("per_day(X)", {"X": x}).tolist() == [10.0, 10.0, 10.0]         # 31、28、30 天
    assert cfg.indicators["RU_CN_MAINT_LOSS"].unit == "kb/d"                           # 萬噸 ÷ 日 × 千桶/萬噸
    wt_per_day = fx.infer_unit("per_day(CN_CRUDE_PRODUCTION)", lambda name: cfg.dim(cfg.unit_of(name)))
    assert wt_per_day == cfg.dim("wt/d")
    with pytest.raises(fx.FormulaError, match="第一個參數必須是序列"):
        fx.evaluate("per_day(K)", {"K": 73.3})


def test_month_end_dates_are_filed_under_the_first_of_the_month(session, cfg, settings, tmp_path):
    """終端把月度數據記在月末；平台的月度數據都記在當月 1 日。單位（萬噸、千克、噸）和頻度都核對得過。"""
    names = ["原油：产量：中国（月）", "原油：表观消费量：中国（月）", "中国：原油：加工量（月）",
             "石油原油及从沥青矿物提取的原油：进口数量合计：全球→中国（月）", "原油：进口数量：俄罗斯→中国（月）"]
    rows = [[datetime(2026, 8, 31), 1843.3, 5610.1, 5907.3, 37928411949, 11223379.0],
            [datetime(2026, 9, 30), 1821.0, 5527.9, 5747.7, 37095537406, 9940931.6],
            [datetime(2026, 10, 31), 1845.4, 6039.2, 5830.2, 41937864741, 10031379.3]]
    body = export(tmp_path / "m.xlsx", names, ["万吨", "万吨", "万吨", "千克", "吨"], rows)
    preview = preview_file(session, settings, body, "m.xlsx", "mysteel_xls")
    assert preview["hold"] == [], preview["hold"]
    assert any("5 條月度 / 季度序列在文件裡的日期不是期間第一天" in w and "已歸到" in w for w in preview["warnings"])
    assert commit_batch(session, preview["batch_id"])["inserted"] == 15
    points = to_series(load_points(session, ["CN_CRUDE_PRODUCTION"]), "CN_CRUDE_PRODUCTION")
    assert {str(d.date()): v for d, v in points.items()} == {"2026-08-01": 1843.3, "2026-09-01": 1821.0,
                                                             "2026-10-01": 1845.4}
    again = preview_file(session, settings, body, "again.xlsx", "mysteel_xls")
    assert commit_batch(session, again["batch_id"])["unchanged"] == 15                 # 再導一次：不會多出月末那套

    engine = IndicatorEngine(session, cfg)
    october = "2026-10-01"
    line = {c: round(float(engine.compute(f"BAL_CN_CRUDE_{c}")[october])) for c in
            ("S_PRODUCTION", "S_NET_IMPORTS", "D_RUNS", "BALANCE")}
    assert line == {"S_PRODUCTION": 4363, "S_NET_IMPORTS": 9916, "D_RUNS": 13786, "BALANCE": 494}   # 千桶/日
    assert round(float(engine.compute("CN_CRUDE_IMPORTS_KBD")[october])) == 9916       # 海關的千克折出來是同一個數
    assert round(float(engine.compute("CN_CRUDE_IMP_RUSSIA_SHARE")[october]), 1) == 23.9
    assert not any(s.input.startswith("BAL_CN_CRUDE") for s in cfg.signals.values())  # 只作觀察


def test_a_wrong_unit_in_the_export_holds_the_import(session, settings, tmp_path):
    body = export(tmp_path / "u.xlsx", ["原油：产量：中国（月）"], ["万桶"],
                  [[datetime(2026, 9, 30), 1821.0], [datetime(2026, 10, 31), 1845.4]])
    preview = preview_file(session, settings, body, "u.xlsx", "mysteel_xls")
    notes = preview["warnings"] + preview["hold"]                    # 平台不認得的單位寫法：說明沒有核對
    assert any("CN_CRUDE_PRODUCTION" in w and "不認得這個寫法" in w for w in notes)
    body = export(tmp_path / "w.xlsx", ["原油：产量：中国（月）"], ["千克"],
                  [[datetime(2026, 9, 30), 1821.0], [datetime(2026, 10, 31), 1845.4]])
    held = preview_file(session, settings, body, "w.xlsx", "mysteel_xls")["hold"]
    assert any("CN_CRUDE_PRODUCTION" in h and "對不上" in h for h in held)


def test_official_prices_dated_mid_month_are_still_refused(session, settings):
    """只對一個期間生效的序列（官價）不自動歸位：月中的日期多半是公佈日，歸到那個月會歸錯。
    （配了路透「當月」代碼的官價每天有一個數，另行歸併：見 lseg.period。這裡用沒有這個標記的序列。）"""
    session.get(Series, "BASRAH_HEAVY_OSP_ASIA").external_ids = {}
    session.flush()
    lines = ["Date,BASRAH_HEAVY_OSP_ASIA", "2026-11-05,1.2", "2026-12-05,1.4"]
    preview = preview_file(session, settings, "\n".join(lines).encode(), "osp.csv", "reuters_xls")
    with pytest.raises(Exception, match="日期 2026-11-05 不對"):
        commit_batch(session, preview["batch_id"])


def test_middle_east_freight_is_reuters_points_times_the_derived_flat_rate(session, cfg):
    """運費一律用路透的數：TD3C 的 WS 點 × 從運費遠期算出來的基準費率 ÷ 桶噸比。隆眾折好的那條只作對照。"""
    day = date(2026, 12, 3)
    write_observations(session, [Obs("TD3C_WS", day, 1000.0), Obs("FFA_TD3C_WS_M1", day, 985.235),
                                 Obs("FFA_TD3C_USD_M1", day, 199.116), Obs("FRT_ME_CN", day, 30.77),
                                 Obs("OMAN_M1", day, 80.0), Obs("DUBAI_CASH", day, 82.0),
                                 Obs("ARAB_LIGHT_OSP_ASIA", date(2026, 12, 1), 2.0)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    freight = 1000.0 / 100 * (199.116 / 985.235 * 100) / 7.31
    assert float(engine.compute("FRT_TD3C_BBL")[str(day)]) == pytest.approx(freight) and round(freight, 2) == 27.65
    assert engine.summary("FRT_TD3C_BBL")["missing_parameters"] == []                  # 不用手填基準費率
    assert float(engine.compute("FRT_TD3C_BBL_LZ")[str(day)]) == 30.77                 # 隆眾的：對照
    assert "FRT_ME_CN" not in engine.dependencies("CIF_CN_ARAB_LIGHT")[0]              # 不進到岸成本
    cif = engine.compute("CIF_CN_ARAB_LIGHT").dropna()                                 # 離岸（81 + 官價 2）+ 運費
    assert float(cif.iloc[-1]) == pytest.approx(83 + freight)
    assert "FLAT_TD3C" not in cfg.parameters                                           # 手填的基準費率已經沒有了


def test_shandong_model_prices_diesel_and_bitumen_off_shandong_spot(cfg):
    products = {p.code: p.price for p in cfg.refineries["CN_FUEL_SD"].definition.products}
    assert (products["DIESEL"], products["ASPHALT"]) == ("SD_DIESEL_0_BZ", "SD_BITUMEN_HAIYUN")
    assert cfg.indicators["REF_SD_GM_GASOLINE_LZ"].group == cfg.indicators["REF_SD_PROFIT_LZ"].group   # 並排顯示
    used = {s.input for s in cfg.signals.values()}
    assert not used & {"REF_SD_GM_GASOLINE_LZ", "CN_TEAPOT_TANK_RATE", "RU_CN_SD_TEAPOT_RUNS", "US_RIGS_OIL"}


def test_monthly_series_fed_daily_values_is_called_out(session, settings):
    """平台裡設成月度、文件裡卻每天一個不同的數：只留月底那天等於把一天的價當成整個月的，預覽裡要說出來。
    （2026-12 之前路透的官價折算價就是這樣被存錯的。）"""
    lines = ["Date,CN_CRUDE_PRODUCTION", "2026-10-28,1840", "2026-10-29,1851", "2026-10-30,1845.4", "2026-11-27,1830"]
    preview = preview_file(session, settings, "\n".join(lines).encode(), "d.csv", "excel_other")
    note = next(w for w in preview["warnings"] if w.startswith("CN_CRUDE_PRODUCTION"))
    assert "有 1 個期間每個都有幾個不同的值（例如 2026-10）" in note and "很可能其實是日度數據" in note


def test_a_price_series_that_is_mostly_negative_is_called_out(session, cfg, settings):
    """複權過的連續合約：歷史價被整體平移，早年成片是負數。照樣導入，但預覽裡提醒水平不能用。"""
    lines = ["Date,LU_M1,WTI_M1"] + [f"2020-07-{d:02d},{-600 + d},{40 + d / 10}" for d in range(1, 11)]
    lines[3] = "2020-07-03,-597,-37.63"                                  # 單獨一天是負的（WTI 2020-04 那種）不提醒
    preview = preview_file(session, settings, "\n".join(lines).encode(), "lu.csv", "reuters_xls")
    notes = [w for w in preview["warnings"] if "是負數" in w]
    assert len(notes) == 1 and notes[0].startswith("LU_M1") and "10 個值是負數" in notes[0] and "複權" in notes[0]
    assert cfg.series["LU_M1"].lseg.ric == "ILUoi1"                      # 主力連續；ILUcv1 是複權的，不能用


def test_official_price_series_from_reuters_are_daily(cfg):
    """路透的「官價」（TRDPRC_1）是當天基準 + 當月升貼水，每天都變：設成日度序列，舊代碼留作別名。
    「當月」那套歸併只給同一個代碼下的升貼水字段（FUT_BASIS）用：一個月裡不變。"""
    for grade in ("ARAB_LIGHT", "ARAB_MEDIUM", "ARAB_HEAVY", "BASRAH_MEDIUM"):
        s = cfg.series[f"{grade}_OSP_ASIA_DAILY"]
        assert (s.frequency, s.within_period, s.lseg.period) == ("daily", False, None)
        assert f"{grade}_OSP_ASIA_PRICE" in s.aliases and f"{grade}_OSP_ASIA_PRICE" not in cfg.series
    current = {s.code: s.lseg.field for s in cfg.series.values() if s.lseg and s.lseg.period}
    grades = ("ARAB_LIGHT", "ARAB_MEDIUM", "ARAB_HEAVY", "BASRAH_MEDIUM", "BASRAH_HEAVY")
    assert cfg.series["BASRAH_HEAVY_OSP_ASIA"].lseg.ric == "BASH-OSP-A"
    assert current == {f"{g}_OSP_ASIA": "FUT_BASIS" for g in grades}
    assert cfg.indicators["CIF_CN_ARAB_LIGHT_DAILY"].formula == "ARAB_LIGHT_OSP_ASIA_DAILY + FRT_TD3C_BBL"
    assert cfg.indicators["CIF_CN_ARAB_LIGHT"].formula == "OUT_ARAB_LIGHT + FRT_TD3C_BBL"        # 結算口徑不動


def test_a_month_is_never_filled_from_the_month_before(session, cfg, settings, tmp_path):
    """月度數據更新到的月份不一樣（海關分國數據常比總量晚一個月）：最新一個月不能拿上個月的數頂上去算。"""
    rows = [(date(2026, 9, 1), 1821.0, 5527.9, 5747.7, 3.71e10, 9.94e6),
            (date(2026, 10, 1), 1845.4, None, 5830.2, 4.19e10, None)]            # 10 月：表觀消費、分國進口還沒出
    codes = ("CN_CRUDE_PRODUCTION", "CN_CRUDE_APPARENT", "CN_CRUDE_RUNS_NBS", "CN_CRUDE_IMPORTS", "CN_CRUDE_IMP_RUSSIA")
    points = [Obs(c, r[0], v) for r in rows for c, v in zip(codes, r[1:], strict=True) if v is not None]
    write_observations(session, points, "mysteel_xls")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    for code in ("BAL_CN_CRUDE_S_NET_IMPORTS", "BAL_CN_CRUDE_BALANCE", "CN_CRUDE_IMP_RUSSIA_SHARE"):
        assert [str(d.date()) for d in engine.compute(code).dropna().index] == ["2026-09-01"], code   # 10 月不出數
    production = engine.compute("BAL_CN_CRUDE_S_PRODUCTION").dropna()
    assert [str(d.date()) for d in production.index] == ["2026-09-01", "2026-10-01"]
    assert all(s.within_period for s in cfg.series.values() if s.provider == "mysteel" and s.frequency == "monthly")
    from crudelab.ingest import IngestError
    with pytest.raises(IngestError, match="日期 2026-10-31 不對"):                     # 手動錄入也得記在當月 1 日
        write_observations(session, [Obs("CN_CRUDE_PRODUCTION", date(2026, 10, 31), 1850.0)], "manual")


def test_gate_and_per_day_are_used_as_meant(cfg):
    x = pd.Series([5.0, float("nan"), 7.0], index=pd.to_datetime(["2026-04-01", "2026-05-01", "2026-06-01"]))
    flag = pd.Series([1.0, 0.0, 0.0], index=x.index)
    assert fx.evaluate("gate(X, F)", {"X": x, "F": flag}).tolist() == [5.0, 0.0, 0.0]   # 開關是 0：有沒有數都記 0
    assert fx.evaluate("gate(X, F)", {"X": x, "F": 1.0}).fillna(-1).tolist() == [5.0, -1.0, 7.0]
    assert fx.names_inside("per_day(A - B) * K + C", "per_day") == ["A", "B"]
    for code, ind in cfg.indicators.items():                              # per_day 裡只放月度序列（載入配置時也查）
        for name in fx.names_inside(ind.formula, "per_day"):
            assert cfg.series[name].frequency == "monthly", (code, name)


def test_flat_rate_is_derived_from_the_two_versions_of_a_freight_forward(session, cfg):
    """基準費率不手填：運費遠期近月合約的 美元/噸 ÷ 點數 × 100（2026-12-07 路透上 12 月合約的真實報價）。"""
    day = date(2026, 12, 4)
    pairs = {"TD3C": (985.235, 199.116), "TD20": (385.576, 68.324), "TD25": (633.610, 136.036)}
    quotes = {"TD20_WS": 380.0}
    for route, (points, dollars) in pairs.items():
        quotes |= {f"FFA_{route}_WS_M1": points, f"FFA_{route}_USD_M1": dollars}
    write_observations(session, [Obs(code, day, value) for code, value in quotes.items()], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    flats = {r: round(float(engine.compute(f"FLAT_{r}_FFA")[str(day)]), 2) for r in ("TD3C", "TD20", "TD25")}
    assert flats == {"TD3C": 20.21, "TD20": 17.72, "TD25": 21.47}
    assert cfg.indicators["FLAT_TD20_FFA"].unit == "USD/t"
    freight = engine.summary("FRT_TD20_BBL")                    # 西非→歐洲：不再缺參數
    assert freight["status"] == "ok" and freight["missing_parameters"] == []
    assert round(freight["last_value"], 2) == round(380.0 / 100 * (68.324 / 385.576 * 100) / 7.40, 2)
    assert not {"FLAT_TD15", "FLAT_TD20", "FLAT_TD25"} & set(cfg.parameters)


def test_flat_rate_is_not_carried_into_the_next_year(session, cfg):
    """基準費率每年 1 月 1 日換新：新年頭一個交易日遠期沒報價時，不能拿去年的費率去乘今年的點數
    （缺值沿用前幾天是通用規則，12-31 到 01-02 只隔兩天，正好夠得著）。那天的運費留空；年內照常沿用。"""
    old, new = 21.84, 21.47
    quotes = [(date(2025, 12, 18), old), (date(2025, 12, 19), old),              # 12 月合約
              (date(2025, 12, 29), new), (date(2025, 12, 30), new), (date(2025, 12, 31), new),   # 近月合約已換成 1 月的
              (date(2026, 1, 5), new)]                                           # 01-02 沒有遠期報價
    points = [Obs("FFA_TD3C_WS_M1", d, 100.0) for d, _ in quotes]
    points += [Obs("FFA_TD3C_USD_M1", d, rate) for d, rate in quotes]
    points += [Obs("TD3C_WS", date(2025, 12, 19), 70.0), Obs("TD3C_WS", date(2025, 12, 22), 75.0),
               Obs("TD3C_WS", date(2026, 1, 2), 80.0), Obs("TD3C_WS", date(2026, 1, 5), 82.0)]
    write_observations(session, points, "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    flat, freight = engine.compute("FLAT_TD3C_FFA"), engine.compute("FRT_TD3C_BBL")
    per_tonne = engine.value_at("BBL_PER_T_ARAB_LIGHT", date(2026, 1, 2))
    assert round(float(flat["2025-12-31"]), 2) == old                     # 12 月下旬沿用今年的（hold_year_end），沒有變
    assert float(freight["2025-12-22"]) == pytest.approx(75.0 / 100 * old / per_tonne)    # 年內缺報價：照常沿用前一個
    assert pd.Timestamp(2026, 1, 2) not in freight.dropna().index         # 新年頭一天沒有遠期報價：留空，不用去年的
    assert float(freight["2026-01-05"]) == pytest.approx(82.0 / 100 * new / per_tonne)
    # 往下一層：到岸成本這類允許沿用 14 天的指標，那天拿到的是年前最後一個算出來的運費（美元/桶，是當時真實的價），
    # 不是空的，也不是用錯費率算的（第九輪審計指出原先「依賴運費的指標當天都留空」的說法不準）
    assert engine.value_asof("FRT_TD3C_BBL", date(2026, 1, 2), 14) == (
        pytest.approx(75.0 / 100 * old / per_tonne), date(2025, 12, 22))
    assert engine.value_asof("FRT_TD3C_BBL", date(2026, 1, 2), 3) == (None, None)
    # 拆解、追溯和計算同一個規矩：那天基準費率這個節點是空的，並說明為什麼沒有沿用
    assert engine.value_asof("FLAT_TD3C_FFA", date(2026, 1, 2), 3) == (None, None)
    assert engine.value_asof("FLAT_TD3C_FFA", date(2025, 12, 22), 3) == (pytest.approx(old), date(2025, 12, 19))
    node = next(c for c in engine.trace("FRT_TD3C_BBL", date(2026, 1, 2))["children"] if c["code"] == "FLAT_TD3C_FFA")
    assert node["value"] is None and "只在當年有效" in node["note"] and "2025-12-31" in node["note"]
    # 四條基準費率都標了；別的指標都沒有這個標記
    assert {c for c, i in cfg.indicators.items() if i.valid_within == "year"} == {
        "FLAT_TD3C_FFA", "FLAT_TD15_FFA", "FLAT_TD20_FFA", "FLAT_TD25_FFA"}


def test_hold_year_end_keeps_this_years_value_through_december():
    """近月合約 12 月下旬就換成 1 月的：從它算出來的「按年換的數」那幾天沿用今年的，1 月才換。"""
    days = pd.to_datetime(["2025-12-18", "2025-12-19", "2025-12-24", "2025-12-31", "2026-01-02", "2026-06-30"])
    x = pd.Series([21.84, 21.84, 21.47, 21.47, 21.47, 21.47], index=days)
    assert fx.evaluate("hold_year_end(X)", {"X": x}).tolist() == [21.84, 21.84, 21.84, 21.84, 21.47, 21.47]
    late_only = pd.Series([5.0, 6.0], index=pd.to_datetime(["2025-12-22", "2025-12-23"]))     # 之前沒有值：原樣
    assert fx.evaluate("hold_year_end(X)", {"X": late_only}).tolist() == [5.0, 6.0]
    mid_year = pd.Series([25.86, 20.41, 20.41], index=pd.to_datetime(["2020-03-30", "2020-03-31", "2020-12-10"]))
    assert fx.evaluate("hold_year_end(X)", {"X": mid_year}).tolist() == [25.86, 20.41, 20.41]    # 年中改費率照常
