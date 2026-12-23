"""第五輪外部審計（2026-12-23，範圍到 5421d6b）復現得出來、修了的問題（後端部分；前端的在 tests/e2e）。
每個測試先寫清楚原來哪裡不對。Kpler 連接器、到港圖的幾條在 test_kpler.py、test_kpler_arrivals.py 裡。"""
import dataclasses
from datetime import date

from crudelab.indicators import IndicatorEngine
from crudelab.parameters import set_value


def test_a_step_indicator_stops_where_its_gated_input_is_missing(session, cfg):
    """gate(配比 × 價格, 配比)：價格從來沒有數，配比 2026-06-01 從 0 改成 0.3。配比是 0 的那一段結果是 0（對的）；
    改成 0.3 之後算不出來，應該沒有結果。第四輪把這種指標當成階梯函數後，算不出來的那一天被丟掉，
    前一段的 0 一直沿用到今天：缺價格的原料看起來成本是 0，摘要也報正常。"""
    set_value(session, "CN_PORT_MISC", 0, valid_from=date(1900, 1, 1))
    set_value(session, "CN_PORT_MISC", 0.3, valid_from=date(2026, 6, 1))
    base = cfg.indicators["TS_BRENT_M1_M3"]
    added = {
        "T_FEED": base.model_copy(update={"code": "T_FEED", "unit": "1",
                                          "formula": "gate(CN_PORT_MISC * IEA_CRUDE_PROD_UAE, CN_PORT_MISC)"}),
        "T_SUM": base.model_copy(update={"code": "T_SUM", "unit": "1", "formula": "T_FEED + CN_VAT_RATE"}),
    }
    engine = IndicatorEngine(session, dataclasses.replace(cfg, indicators={**cfg.indicators, **added}))
    assert engine.value_at("T_FEED", date(2026, 5, 31)) == 0.0                   # 開關是 0：照舊記 0
    assert engine.value_at("T_FEED", date(2026, 6, 1)) is None                   # 開關打開、缺輸入：沒有結果
    assert engine.value_at("T_FEED", date(2026, 12, 1)) is None
    assert engine.value_asof("T_FEED", date(2026, 12, 1), 10) == (None, None)
    # 用到它的上一層也一樣：前一段有結果，之後沒有
    assert engine.value_at("T_SUM", date(2026, 5, 31)) == engine.value_at("CN_VAT_RATE", date(2026, 5, 31))
    assert engine.value_at("T_SUM", date(2026, 12, 1)) is None
    summary = engine.summary("T_FEED")
    assert summary["last_value"] is None and summary["status"] != "ok"
    # 第六輪審計：現在這一段沒有結果時，不能把更早那一段的日期（1900-01-01）當成「預測到哪天」
    assert summary["forecast_until"] is None
    # 開關後來又關上：那天起又是 0
    set_value(session, "CN_PORT_MISC", 0, valid_from=date(2026, 9, 1))
    engine = IndicatorEngine(session, dataclasses.replace(cfg, indicators={**cfg.indicators, **added}))
    assert engine.value_at("T_FEED", date(2026, 8, 31)) is None and engine.value_at("T_FEED", date(2026, 9, 1)) == 0.0
    assert engine.summary("T_FEED")["last_value"] == 0.0
