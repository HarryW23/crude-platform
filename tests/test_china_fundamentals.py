"""中國基本面（鋼聯數據終端導出的隆眾、海關、統計局數據）：月度數據歸到當月 1 日、質量單位、中國原油平衡表、運費。"""
from datetime import date, datetime

import pandas as pd
import pytest
from openpyxl import Workbook

from crudelab import formula as fx
from crudelab.imports import commit_batch, preview_file
from crudelab.indicators import IndicatorEngine
from crudelab.ingest import Obs, load_points, to_series, write_observations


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
    """只對一個期間生效的序列（官價）不自動歸位：月中的日期多半是公佈日，歸到那個月會歸錯。"""
    lines = ["Date,ARAB_LIGHT_OSP_ASIA", "2026-11-05,1.2", "2026-12-05,1.4"]
    preview = preview_file(session, settings, "\n".join(lines).encode(), "osp.csv", "reuters_xls")
    with pytest.raises(Exception, match="日期 2026-11-05 不對"):
        commit_batch(session, preview["batch_id"])


def test_middle_east_freight_comes_from_the_vendor_series(session, cfg):
    """中東→中國運費直接用隆眾折好的美元/桶，不再等 Worldscale 基準費率；晚一周更新，最新值沿用 10 天。"""
    tuesday, next_thursday = date(2026, 11, 24), date(2026, 12, 3)
    write_observations(session, [Obs("FRT_ME_CN", tuesday, 31.71), Obs("OMAN_M1", next_thursday, 80.0),
                                 Obs("DUBAI_CASH", next_thursday, 82.0),
                                 Obs("ARAB_LIGHT_OSP_ASIA", date(2026, 12, 1), 2.0)], "manual")
    session.commit()
    engine = IndicatorEngine(session, cfg)
    assert engine.summary("FRT_TD3C_BBL")["status"] == "ok"
    assert engine.summary("FRT_TD3C_BBL_WS")["missing_parameters"] == ["FLAT_TD3C"]     # 核對用的那條照舊要基準費率
    cif = engine.compute("CIF_CN_ARAB_LIGHT").dropna()               # 離岸（81 + 官價 2）+ 9 天前的運費 31.71
    assert (cif.index[-1].date(), float(cif.iloc[-1])) == (next_thursday, pytest.approx(83 + 31.71))
    rule = next(o for o in cfg.freshness.overrides if o.series == "FRT_ME_CN")
    assert rule.max_days == 10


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
    """路透的「官價」是當天基準 + 當月升貼水，每天都變：設成日度序列，舊代碼留作別名。沒有序列再用「當月」那套歸併。"""
    for grade in ("ARAB_LIGHT", "ARAB_MEDIUM", "ARAB_HEAVY", "BASRAH_MEDIUM"):
        s = cfg.series[f"{grade}_OSP_ASIA_DAILY"]
        assert (s.frequency, s.within_period, s.lseg.period) == ("daily", False, None)
        assert f"{grade}_OSP_ASIA_PRICE" in s.aliases and f"{grade}_OSP_ASIA_PRICE" not in cfg.series
    assert not [s.code for s in cfg.series.values() if s.lseg and s.lseg.period]
    assert cfg.indicators["CIF_CN_ARAB_LIGHT_DAILY"].formula == "ARAB_LIGHT_OSP_ASIA_DAILY + FRT_TD3C_BBL"
    assert cfg.indicators["CIF_CN_ARAB_LIGHT"].formula == "OUT_ARAB_LIGHT + FRT_TD3C_BBL"        # 結算口徑不動
